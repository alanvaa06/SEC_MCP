"""How reports of ownership are put together: what repeats, and what replaces what."""

from datetime import date

import pytest

from sec_filings_mcp.parse.insiders import Position, balances
from sec_filings_mcp.parse.repeats import ReportedTrade, replaced, shared
from sec_filings_mcp.parse.stakes import Owner, Stake
from sec_filings_mcp.parse.submissions import Filing
from sec_filings_mcp.tools.stakes import last_of_each, retired_cusips

JULY = date(2026, 7, 1)


def _trade(accession: str, insider: str, shares: float, **changes: object) -> ReportedTrade:
    fields: dict[str, object] = {
        "accession": accession,
        "issuer_cik": "1",
        "insiders": frozenset({insider}),
        "filed": date(2026, 7, 2),
        "amends": None,
        "has_large_owner": False,
        "code": "S",
        "day": JULY,
        "security": "Common Stock",
        "shares": shares,
        "price": 50.0,
        "owned_after": 900.0,
        **changes,
    }
    return ReportedTrade(**fields)  # type: ignore[arg-type]


def test_an_amendment_replaces_the_lines_it_corrects() -> None:
    first = _trade("a", "ann", 100)
    untouched = _trade("a", "ann", 30, day=date(2026, 6, 30))
    later = {"filed": date(2026, 7, 9), "amends": date(2026, 7, 2)}
    assert replaced([first, untouched, _trade("b", "ann", 100, price=5.0, **later)]) == {first}
    assert replaced([first, untouched, _trade("b", "bob", 100, **later)]) == set()


def test_an_amendment_corrects_the_report_it_names() -> None:
    first = _trade("a", "ann", 100)
    second = _trade("b", "ann", 100, filed=date(2026, 7, 6))
    amendment = _trade("c", "ann", 90, filed=date(2026, 7, 9), amends=date(2026, 7, 6))
    assert replaced([first, second, amendment]) == {second}


def test_a_group_reports_its_trade_more_than_once() -> None:
    fund = _trade("a", "fund", 100, has_large_owner=True)
    split = [
        _trade("b", "partner", 40, owned_after=300.0),
        _trade("b", "partner", 60, owned_after=600.0),
    ]
    assert shared([fund, *split]) == set(split)


def test_directors_with_equal_lots_each_traded() -> None:
    ann, bob = _trade("a", "ann", 100), _trade("b", "bob", 100, owned_after=700.0)
    assert shared([ann, bob]) == set()
    sold_all = [_trade("a", "ann", 100, owned_after=0.0), _trade("b", "bob", 100, owned_after=0.0)]
    assert shared(sold_all) == set()


def _line(shares: float, after: float, code: str = "S") -> Position:
    return Position("Common Stock", code, JULY, shares, None, after, "", is_derivative=False)


@pytest.mark.parametrize(
    ("lines", "left"),
    [
        ([_line(9000, 109_000, "M"), _line(-4000, 105_000), _line(-5000, 100_000)], [100_000]),
        ([_line(-5000, 100_000), _line(-4000, 105_000), _line(9000, 109_000, "M")], [100_000]),
        ([_line(-10, 90), _line(-10, 490), _line(-20, 470)], [90, 470]),
        ([_line(-10, 80), _line(-10, 80)], [80]),
    ],
    ids=["exercised and sold", "newest first", "two accounts", "balance of the day on every line"],
)
def test_what_is_left_after_the_trades_of_a_day(lines: list[Position], left: list[float]) -> None:
    assert balances(lines, one_account=False) == left


def _stake(
    filer: str, name: str, cusip: str, filed: date, security: str = ""
) -> tuple[Filing, Stake]:
    owner = Owner(name=name, shares=1, percent=6, sole_voting=None)
    stake = Stake("1", "Acme", security, cusip, filed, filer, (owner,), "")
    return Filing(
        f"{filer}-{cusip}-{filed}", "SC 13G", filed, None, "", (), "", "", 0, False
    ), stake


def test_a_new_cusip_does_not_leave_the_old_stake_behind() -> None:
    now = _stake("9", "BlackRock, Inc.", "00B", date(2024, 1, 31), "Common Stock")
    before = _stake("8", "BLACKROCK INC", "00A", date(2021, 1, 29))
    gone = _stake("7", "OLD CAPITAL LLC", "00A", date(2020, 1, 29))
    reports = [now, before, gone]
    assert retired_cusips(reports) == {"00A"}
    assert last_of_each(reports, {"00A"}, by_issuer=False) == [now, gone]


def test_stakes_in_two_classes_of_shares_both_count() -> None:
    reports = [
        _stake("9", "Fund", "00B", date(2024, 1, 31), "Class B Common Stock"),
        _stake("9", "Fund", "00A", date(2024, 1, 30), "Class A Common Stock"),
        _stake("9", "Fund", "00B", date(2023, 1, 31), "Class B Common Stock"),
        _stake("9", "Fund", "00A", date(2023, 1, 30), "Class A Common Stock"),
    ]
    assert retired_cusips(reports) == set()
    assert last_of_each(reports, set(), by_issuer=False) == reports[:2]
