"""How reports of ownership are put together: what repeats, and what replaces what."""

from dataclasses import replace
from datetime import date

import pytest

from sec_filings_mcp.parse.insiders import Position, balances
from sec_filings_mcp.parse.off_market import way_of_trading
from sec_filings_mcp.parse.repeats import ReportedTrade, replaced, shared
from sec_filings_mcp.parse.stakes import Owner, Stake
from sec_filings_mcp.parse.submissions import Filing
from sec_filings_mcp.tools.insiders import by_day
from sec_filings_mcp.tools.stakes import last_of_each, retired_cusips, size_changes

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


def test_a_group_is_one_position_whoever_reports_for_it() -> None:
    """Names of a group change with the filer: `Eric Li` was `Shufu Li`."""

    def group(filed: date, cusip: str, *names: str) -> tuple[Filing, Stake]:
        filing, stake = _stake("9", "", cusip, filed, "ADS" if filed.year > 2025 else "")
        members = (Owner(name, 1, 90 - number) for number, name in enumerate(names))
        return filing, replace(stake, filer_cik=f"{filed.year}", owners=tuple(members))

    now = group(date(2026, 9, 8), "00B", "Eric Li", "Volvo Car Corporation", "PSD Investment")
    with_old_cusip = group(date(2026, 7, 2), "00A", "Eric Li", "VOLVO CAR CORP", "PSD Investment")
    before = group(date(2024, 5, 10), "00A", "Shufu Li", "Volvo Car Corp", "PSD Investment")
    alone = group(date(2022, 5, 10), "00A", "Snita Holding", "Volvo Car Corp")
    reports = [now, with_old_cusip, before, alone]
    assert last_of_each(reports, set(), by_issuer=False) == [now, alone]


def test_a_split_shows_in_the_size_of_the_class() -> None:
    """Carvana split its stock 5 for 1 in May 2026. The owner of its other class has all of it."""

    def stake(shares: float, percent: float) -> Stake:
        _, stake = _stake("9", "", "00A", JULY)
        return replace(stake, owners=(Owner("", shares, percent),))

    reports = [
        (date(2026, 9, 30), stake(79_936_843, 11.1)),
        (date(2026, 6, 30), stake(63_427_023, 8.9)),
        (date(2026, 3, 31), stake(10_377_287, 7.25)),
        (date(2026, 3, 31), stake(7_446_815, 5.2)),
        (date(2026, 1, 31), stake(677_118, 100)),
        (date(2025, 6, 30), stake(5_657_525, 4.2)),
        (date(2025, 6, 30), stake(0, 0)),
    ]
    (change,) = size_changes(reports)
    assert (change.last_before, change.first_after) == (date(2026, 3, 31), date(2026, 6, 30))
    assert change.after / change.before == pytest.approx(5, abs=0.1)
    assert size_changes(reports[2:]) == []


def test_stakes_in_two_classes_of_shares_both_count() -> None:
    reports = [
        _stake("9", "Fund", "00B", date(2024, 1, 31), "Class B Common Stock"),
        _stake("9", "Fund", "00A", date(2024, 1, 30), "Class A Common Stock"),
        _stake("9", "Fund", "00B", date(2023, 1, 31), "Class B Common Stock"),
        _stake("9", "Fund", "00A", date(2023, 1, 30), "Class A Common Stock"),
    ]
    assert retired_cusips(reports) == set()
    assert last_of_each(reports, set(), by_issuer=False) == reports[:2]


def _sale(shares: float, owned_after: float, nature: str = "") -> Position:
    return Position("Common", "S", JULY, -shares, 10.0, owned_after, nature, is_derivative=False)


@pytest.mark.parametrize(
    ("lines", "left"),
    [
        ([_sale(10, 90), _sale(20, 70)], 70),
        ([_sale(20, 70), _sale(10, 90)], 70),
        ([_sale(10, 90, "trust"), _sale(20, 500, "trust")], None),
    ],
    ids=["oldest first", "newest first", "two trusts"],
)
def test_the_balance_after_the_trades_of_a_day(lines: list[Position], left: float | None) -> None:
    ((merged, count),) = by_day(lines)
    assert (merged.shares, count, merged.owned_after) == (-30, 2, left)


@pytest.mark.parametrize(
    ("code", "note", "way"),
    [
        ("P", "Purchased pursuant to a directed share program in the Issuer's IPO.",
         "public offering"),
        ("P", "Shares acquired from the Dividend Reinvestment Plan", "purchase plan"),
        ("P", "The shares were acquired in a private transaction.", "private deal"),
        ("P", "Pursuant to a tender offer that expired at 5:00 p.m. on April 1, 2025.",
         "tender offer"),
        ("P", "Includes 24 shares acquired pursuant to the dividend reinvestment plan.", ""),
        ("P", "Held by a private investment fund. The price is a weighted average.", ""),
        ("S", "Sold under a lock-up agreement entered into in connection with the IPO.", ""),
        ("S", "Consists of shares acquired under the Employee Stock Purchase Plan.", ""),
        ("S", "Sold in an underwritten secondary offering.", "public offering"),
        ("G", "A gift made in a private transaction.", ""),
    ],
)  # fmt: skip
def test_footnotes_tell_how_a_trade_was_made(code: str, note: str, way: str) -> None:
    assert way_of_trading(code, [note]) == way
