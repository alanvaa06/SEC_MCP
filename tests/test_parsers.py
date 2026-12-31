"""The parsers of figures, over small samples of what each source looks like."""

import gzip
from datetime import date
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import pytest

from sec_filings_mcp.errors import InvalidInputError
from sec_filings_mcp.parse.datasets import matching_rows, parse_dataset_list
from sec_filings_mcp.parse.facts import Concept, Period, Span
from sec_filings_mcp.parse.fails import plain_symbol, read_fails, read_price_ranges
from sec_filings_mcp.parse.filing_index import parse_filing_index
from sec_filings_mcp.parse.holdings import parse_information_table
from sec_filings_mcp.parse.identifiers import normalize_cik, parse_filing_ref
from sec_filings_mcp.parse.insider_market import SALE, read_market_trades
from sec_filings_mcp.parse.insiders import parse_insider_report
from sec_filings_mcp.parse.instance import (
    Dimension,
    InstanceFact,
    facts_of,
    mark_of_main,
    registrants,
)
from sec_filings_mcp.parse.numbers import number
from sec_filings_mcp.parse.pay import (
    CeoPay,
    PayRow,
    parse_summary_compensation,
    pay_ratio,
    read_pay_versus_performance,
    stated_currency,
)
from sec_filings_mcp.parse.pay_text import read_pay_as_text
from sec_filings_mcp.parse.reports import (
    Report,
    ReportEntry,
    ReportRow,
    StatementName,
    find_statements,
    name_in,
    parse_filing_summary,
    parse_report,
    part_of,
    part_without,
)
from sec_filings_mcp.parse.splits import (
    split_among_holders,
    split_at_switch,
    split_at_switch_among_holders,
    split_in_price,
    split_of_position,
)
from sec_filings_mcp.parse.submissions import Filing, own_reports
from sec_filings_mcp.parse.switches import (
    Switch,
    carried_over,
    find_switches,
    read_spells,
    same_security,
)
from tests.replay import FIXTURES


@pytest.mark.parametrize("value", ["320193", "0000320193", "CIK0000320193", 320193])
def test_ciks_have_ten_digits(value: str | int) -> None:
    assert normalize_cik(value) == "0000320193"


@pytest.mark.parametrize("value", ["AAPL", "", "12345678901", "0"])
def test_what_is_not_a_cik(value: str) -> None:
    with pytest.raises(InvalidInputError):
        normalize_cik(value)


@pytest.mark.parametrize(
    ("value", "cik"),
    [
        ("0000320193-25-000079", None),
        ("000032019325000079", None),
        (
            "https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl.htm",
            "0000320193",
        ),
    ],
)
def test_accession_numbers(value: str, cik: str | None) -> None:
    found = parse_filing_ref(value)
    assert (found.accession, found.cik) == ("0000320193-25-000079", cik)


def _row(
    value: float, filed: str, accession: str, form: str = "10-K", **period: str
) -> dict[str, Any]:
    return {"val": value, "filed": filed, "accn": accession, "form": form, **period}


def test_a_restatement_is_a_new_version() -> None:
    year = {"start": "2023-01-01", "end": "2023-12-31"}
    concept = Concept(
        "us-gaap", "Revenues", "Revenues", "",
        {"USD": [
            _row(100, "2024-02-01", "a", **year),
            _row(100, "2024-05-01", "b", **year),
            _row(90, "2025-02-01", "c", **year),
        ]},
    )  # fmt: skip
    (versions,) = concept.versions("USD").values()
    assert [(fact.value, fact.source.accession) for fact in versions] == [(100, "a"), (90, "c")]


@pytest.mark.parametrize(
    ("name", "filed", "read"),
    [
        ("PaymentsToAcquireBusinessesNetOfCashAcquired", [-37, -37, 37], [37]),
        ("PaymentsToAcquireBusinessesNetOfCashAcquired", [-37, -37], [-37]),
        ("NetIncomeLoss", [-8, -8, -8, 8], [-8]),
        ("NetIncomeLoss", [-8, 8], [-8, 8]),
    ],
)
def test_the_same_amount_with_the_opposite_sign(
    name: str, filed: list[float], read: list[float]
) -> None:
    year = {"start": "2013-01-01", "end": "2013-12-31"}
    rows = [_row(v, f"{2014 + n}-02-10", str(n), **year) for n, v in enumerate(filed)]
    (versions,) = Concept("us-gaap", name, name, "", {"USD": [*rows]}).versions("USD").values()
    assert [fact.value for fact in versions] == read


@pytest.mark.parametrize(
    ("value", "is_new"),
    [
        (9_050_000, True),  # Restated.
        (9_100_000, False),  # The same, rounded in a note.
        (-9_101_641, False),
        (1_831_286, False),  # Last year's quarter, with the dates of the year.
    ],
)
def test_a_quarterly_report_seldom_changes_a_whole_year(value: float, is_new: bool) -> None:
    year = {"start": "2025-01-01", "end": "2025-12-31"}
    concept = Concept(
        "us-gaap", "Revenues", "Revenues", "",
        {"USD": [
            _row(1_831_286, "2025-04-24", "a", "10-Q", start="2025-01-01", end="2025-03-31"),
            _row(9_101_641, "2026-02-19", "b", **year),
            _row(value, "2026-04-23", "c", "10-Q", **year),
        ]},
    )  # fmt: skip
    _, versions = concept.versions("USD").values()
    assert [fact.value for fact in versions] == [9_101_641, *[value] * is_new]


@pytest.mark.parametrize(
    ("start", "end", "span"),
    [
        (None, date(2025, 9, 27), Span.INSTANT),
        (date(2025, 6, 29), date(2025, 9, 27), Span.QUARTER),
        (date(2024, 9, 29), date(2025, 6, 28), Span.NINE_MONTHS),
        (date(2022, 9, 25), date(2023, 9, 30), Span.YEAR),  # 53 weeks.
        (date(2025, 1, 1), date(2025, 1, 31), Span.OTHER),
    ],
)
def test_span_of_a_period(start: date | None, end: date, span: Span) -> None:
    assert Period(end, start).span is span


PEOPLE_AND_ROWS = {
    "PG": (8, 18, ("Shailesh G. Jejurikar", 2026, 1_387_500, 18_976_742)),
    "HD": (7, 14, ("Edward P. Decker", 2025, 1_400_000, 16_191_127)),
    "IBM": (5, 14, ("A. Krishna", 2025, 1_500_000, 37_989_685)),
    "GS": (5, 14, ("David Solomon", 2025, 2_000_000, 118_891_684)),
    "EIX": (5, 11, ("Pedro J. Pizarro", 2025, 1_417_041, 16_544_559)),
    "PLUG": (5, 12, ("Jose Luis Crespo", 2025, 397_471, 2_618_833)),
    "OVLY": (3, 6, ("Christopher M. Courtney", 2025, 566_500, 1_065_419)),
    "PEP": (6, 15, ("Ramon L. Laguarta", 2025, 1_804_615, 23_903_545)),
    "PARA": (7, 10, ("Mark Musburger", 2024, 106_714, 231_714)),
    "NYT": (5, 15, ("Meredith Kopit Levien", 2023, 945_962, 10_280_085)),
    "AMC": (5, 12, ("Mark Way", 2025, 695_818, 2_587_600)),
    "BJ": (5, 15, ("Bob Eddy", 2025, 1_432_701, 16_678_036)),
    "CHWY": (4, 9, ("Sumit Singh", 2025, 1_200_000, 25_721_751)),
    "FIZZ": (3, 9, ("Joseph G. Caporella", 2026, 975_000, 1_929_382)),
    "SGP": (5, 15, ("Fred Hassan", 2008, 1_720_250, 12_903_389)),
    "DBI": (6, 16, ("Jay L. Schottenstein", 2025, 1_010_962, 6_410_223)),
}
WRONG_IN_THE_FILING = {"PLUG": 1, "AMC": 1, "FIZZ": 3}
"""Rows whose parts do not add up to the total in the proxy itself."""


@pytest.mark.parametrize("ticker", PEOPLE_AND_ROWS)
def test_pay_tables(ticker: str) -> None:
    """Each company lays the same table out in its own way."""
    people, count, (name, year, salary, total) = PEOPLE_AND_ROWS[ticker]
    page = gzip.decompress((FIXTURES / "pay" / f"{ticker}.html.gz").read_bytes())
    rows = parse_summary_compensation(page)
    assert len(rows) == count
    assert len({row.name for row in rows}) == people
    (row,) = [row for row in rows if (row.name, row.year) == (name, year)]
    assert (row.parts["salary"], row.total) == (salary, total)
    wrong = [row for row in rows if not row.adds_up and not row.is_blank]
    assert len(wrong) == WRONG_IN_THE_FILING.get(ticker, 0)


def test_a_year_of_dashes_is_not_a_year_of_no_pay() -> None:
    """Companies show dashes for years in which they did not have to report on someone."""
    page = gzip.decompress((FIXTURES / "pay" / "DBI.html.gz").read_bytes())
    (blank,) = [row for row in parse_summary_compensation(page) if row.is_blank]
    assert (blank.name, blank.year, blank.parts, blank.total) == (
        "Andrea O'Donnell",
        2023,
        {},
        None,
    )


@pytest.mark.parametrize(
    ("name", "people", "count", "first", "title"),
    [
        ("XOM", 5, 13, ("D.W. Woods", 2025, 2_058_000, 32_998_628), "Chairman and CEO"),
        ("plain", 5, 9, ("James T. Barry", 2008, 226_730, 262_000), "President and CEO"),
    ],
)
def test_pay_tables_written_as_text(
    name: str, people: int, count: int, first: tuple[str, int, int, int], title: str
) -> None:
    text = gzip.decompress((FIXTURES / "pay" / f"{name}.txt.gz").read_bytes()).decode()
    rows = read_pay_as_text(text)
    assert (len({row.name for row in rows}), len(rows)) == (people, count)
    assert (rows[0].name, rows[0].year, rows[0].parts["salary"], rows[0].total) == first
    assert rows[0].title == title
    assert all(row.adds_up for row in rows)


@pytest.mark.parametrize(
    ("text", "ratio"),
    [
        ("The resulting pay ratio was approximately 0.12 to 1.", 0.12),
        ("Our CEO's pay was four hundred and fifty-seven times that of our median employee.", 457),
        ("Our CEO's pay was one thousand two hundred times that of our median employee.", 1200),
    ],
)
def test_unusual_pay_ratios(text: str, ratio: float) -> None:
    found = pay_ratio(f"CEO Pay Ratio\n{text}")
    assert found is not None
    assert found[0] == ratio


def test_a_proxy_may_say_its_amounts_are_not_in_us_dollars() -> None:
    said = "All dollar amounts are in Canadian dollars (“C$” or “$”) unless stated otherwise"
    assert stated_currency(f"Some definitions. {said}. US$ means US dollars.") == said
    assert stated_currency("Mr. Smith's salary of £500,000 is paid in British pounds.") is None
    both = "References to “$” are to United States dollars and all to “C$” to Canadian dollars."
    assert stated_currency(both) is None


YEAR = Period(date(2025, 12, 31), date(2025, 1, 1))


def _pay_fact(
    concept: str, value: float | str, period: Period = YEAR, person: str = ""
) -> InstanceFact:
    axes = (("ecd:IndividualAxis", person),) if person else ()
    return InstanceFact(f"ecd:{concept}", period, value, None, axes)


def test_each_ceo_gets_their_own_pay() -> None:
    """A company with three CEOs in a year tagged one with the name of another (Opendoor 2025)."""
    summary = [
        PayRow("Kaz Nejatian", "CEO", 2025, {}, 741_137_105),
        PayRow("Shrisha Radhakrishna", "CTO", 2025, {}, 1_956_293),
    ]
    facts = [
        _pay_fact("PeoTotalCompAmt", 741_137_105.0),
        _pay_fact("PeoTotalCompAmt", 1_955_693.0, person="open:KazNejatianMember"),
        _pay_fact("PeoTotalCompAmt", 4_909_110.0, person="open:CarrieWheelerMember"),
        _pay_fact("PeoTotalCompAmt", 0.0, person="open:EricWuMember"),
        _pay_fact("PeoName", "Eric Wu"),
        _pay_fact("TotalShareholderRtnAmt", 19.0),
        _pay_fact("CoSelectedMeasureName", "Adjusted EBITDA** is"),
    ]
    found = read_pay_versus_performance(facts, summary)
    assert found is not None
    assert {ceo.name: ceo.total for ceo in found.years[0].ceos} == {
        "Kaz Nejatian": 741_137_105,
        "Shrisha Radhakrishna": 1_955_693,
        "Carrie Wheeler": 4_909_110,
    }
    assert found.measure == "Adjusted EBITDA"


def test_ceos_are_told_apart_by_the_way_they_are_tagged() -> None:
    """Two brothers ran a company; another tagged a total with the wrong person, and a third the
    average of the others with a person."""
    summary = [PayRow("Kevin A. Plank", "CEO", 2025, {}, 10_964_002)]
    facts = [
        _pay_fact("PeoTotalCompAmt", 13_029_835.0, person="hei:EricAMendelsonMember"),
        _pay_fact("PeoTotalCompAmt", 12_889_041.0, person="hei:VictorHMendelsonMember"),
        _pay_fact("PeoName", "Eric A. Mendelson", person="hei:EricAMendelsonMember"),
        _pay_fact("PeoName", "Victor H. Mendelson", person="hei:VictorHMendelsonMember"),
        _pay_fact("PeoTotalCompAmt", 10_964_002.0, person="ua:StephanieLinnartzMember"),
        _pay_fact("PeoActuallyPaidCompAmt", 6_932_085.0, person="ua:KevinPlankMember"),
        _pay_fact("PeoTotalCompAmt", 10_964_002.0, person="ua:KevinPlankMember"),
        _pay_fact("NonPeoNeoAvgTotalCompAmt", 4_782_536.0, person="ecd:NonPeoNeoMember"),
    ]
    found = read_pay_versus_performance(facts, summary)
    assert found is not None
    (year,) = found.years
    assert year.ceos == (
        CeoPay("Eric A. Mendelson", 13_029_835, None),
        CeoPay("Victor H. Mendelson", 12_889_041, None),
        CeoPay("Kevin A. Plank", 10_964_002, 6_932_085),
    )
    assert year.values == {"others_total": 4_782_536}


def test_a_ceo_whose_name_is_not_tagged_has_none() -> None:
    found = read_pay_versus_performance([_pay_fact("PeoTotalCompAmt", 31.0)], [])
    assert found is not None
    assert found.years[0].ceos == (CeoPay(None, 31, None),)


def test_a_ceo_who_leaves_does_not_split_the_year() -> None:
    until, since = date(2025, 10, 3), date(2025, 10, 4)
    facts = [
        _pay_fact("PeoTotalCompAmt", 31.0, Period(until, date(2025, 1, 1)), "vz:VestbergMember"),
        _pay_fact("PeoTotalCompAmt", 34.0, Period(date(2025, 12, 31), since), "vz:SchulmanMember"),
        _pay_fact("PeoTotalCompAmt", 34.0, person="vz:SchulmanMember"),
        _pay_fact("NonPeoNeoAvgTotalCompAmt", 13.0),
        _pay_fact("TotalShareholderRtnAmt", 93.65, Period(date(2025, 12, 31), date(2021, 1, 1))),
    ]
    found = read_pay_versus_performance(facts, [])
    assert found is not None
    (year,) = found.years
    assert (year.start, year.end) == (date(2025, 1, 1), date(2025, 12, 31))
    assert {ceo.name: ceo.total for ceo in year.ceos} == {
        "Vestberg": 31,
        "Schulman": 34,
    }
    assert year.values == {"others_total": 13, "tsr": 93.65}


def test_returns_tagged_for_other_years_are_left_out() -> None:
    before = Period(date(2024, 12, 31), date(2024, 1, 1))
    first = Period(date(2023, 12, 31), date(2023, 1, 1))
    facts = [
        _pay_fact("PeoTotalCompAmt", 15.0),
        _pay_fact("PeoTotalCompAmt", 37.0, before),
        _pay_fact("TotalShareholderRtnAmt", 114.0, before),
        _pay_fact("PeerGroupTotalShareholderRtnAmt", 154.0, before),
        _pay_fact("TotalShareholderRtnAmt", 102.0, first),
        _pay_fact("PeerGroupTotalShareholderRtnAmt", 145.0, first),
    ]
    found = read_pay_versus_performance(facts, [])
    assert found is not None
    assert found.has_misdated_returns
    assert [(year.end.year, dict(year.values)) for year in found.years] == [(2025, {}), (2024, {})]


def test_pay_ratio_in_words() -> None:
    text = "For 2025, the ratio of the pay of our CEO to that of our median employee was 533 to 1."
    found = pay_ratio(text)
    assert found
    assert found[0] == 533


FORM_4 = b"""<ownershipDocument>
<issuer><issuerCik>320193</issuerCik><issuerName>Apple Inc.</issuerName></issuer>
<reportingOwner><reportingOwnerId><rptOwnerCik>1</rptOwnerCik><rptOwnerName>DOE JANE</rptOwnerName>
</reportingOwnerId><reportingOwnerRelationship><isDirector>1</isDirector>
</reportingOwnerRelationship></reportingOwner><aff10b5One>true</aff10b5One>
<nonDerivativeTable><nonDerivativeTransaction>
<securityTitle><value>Common Stock</value></securityTitle>
<transactionDate><value>2026-12-08</value></transactionDate>
<transactionCoding><transactionCode>S</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>2398</value></transactionShares>
<transactionPricePerShare><value>350.37</value></transactionPricePerShare>
<transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
</transactionAmounts><postTransactionAmounts><sharesOwnedFollowingTransaction>
<value>18006</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
</nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>"""


def test_shares_disposed_of_are_negative() -> None:
    report = parse_insider_report(FORM_4)
    (line,) = report.positions
    assert (line.code, line.shares, line.price, line.owned_after) == ("S", -2398, 350.37, 18006)
    assert report.is_planned
    assert report.insiders[0].role == "Director"


INFORMATION_TABLE = b"""<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf">
<infoTable><nameOfIssuer>APPLE INC</nameOfIssuer><titleOfClass>COM</titleOfClass>
<cusip>37833100</cusip><value>1500</value><shrsOrPrnAmt><sshPrnamt>10000</sshPrnamt>
<sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt><putCall>PUT</putCall></infoTable>
<infoTable><nameOfIssuer>NONE</nameOfIssuer><cusip>000000000</cusip><value>0</value></infoTable>
</informationTable>"""


@pytest.mark.parametrize(
    ("filed", "value"), [(date(2023, 1, 2), 1_500_000), (date(2023, 1, 3), 1_500)]
)
def test_13f_values_changed_scale_in_2023(filed: date, value: int) -> None:
    (holding,) = parse_information_table(INFORMATION_TABLE, filed)
    assert holding.value == value
    assert holding.key == ("037833100", "SH", "Put")


@pytest.mark.parametrize(
    ("shares", "price", "split"),
    [(10.02, 0.11, 10), (2.0, 0.52, 2), (1.0, 0.5, 1), (1.4, 1.0, 1), (4.0, 1.0, 1)],
)
def test_a_split_needs_price_and_shares_to_agree(shares: float, price: float, split: int) -> None:
    assert split_among_holders(shares, price) == split


@pytest.mark.parametrize(
    ("before", "after", "split"),
    [
        (1112.17, 110.29, 10),  # Netflix, 2025-11-18.
        (178.80, 59.59, 3),  # Walmart, 2024-02-28.
        (225.00, 90.00, None),  # GameStop, 2021-02-03: a crash.
        (76.79, 147.98, None),
        (100.00, 97.00, None),
    ],
)
def test_the_price_of_a_day_may_look_like_a_split(
    before: float, after: float, split: int | None
) -> None:
    assert split_in_price(before / after) == split


def test_a_bad_day_is_not_a_split() -> None:
    assert split_of_position(drop=2.0, amount=1000, amount_before=1000) == 1
    assert split_of_position(drop=2.0, amount=2000, amount_before=1000) == 2


def test_names_and_dates_of_bulk_files() -> None:
    folder = "/files/data/"
    names = {
        "01sep2026-30nov2026_form13f.zip": (date(2026, 9, 1), date(2026, 11, 30)),
        "2023q4_form13f.zip": (date(2023, 10, 1), date(2023, 12, 31)),
        "2006q1_form345.zip": (date(2006, 1, 1), date(2006, 3, 31)),
        "cnsfails202402b.zip": (date(2024, 2, 16), date(2024, 2, 29)),
        "cnsfails201910a_0.zip": (date(2019, 10, 1), date(2019, 10, 15)),
        "cnsp_sec_fails_2009q2.zip": (date(2009, 4, 1), date(2009, 6, 30)),
    }
    links = "".join(f'<a href="{folder}{name}">x</a>' for name in [*names, "readme.zip"])
    found = {
        dataset.url.rpartition("/")[2]: (dataset.first, dataset.last)
        for dataset in parse_dataset_list(links.encode())
    }
    assert found == names


def _archive(path: Path, **tables: str) -> Path:
    with ZipFile(path, "w") as bundle:
        for name, text in tables.items():
            bundle.writestr(f"folder/{name}.tsv", text)
    return path


def test_rows_are_found_without_loading_the_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sec_filings_mcp.parse.datasets._CHUNK", 7)
    table = "ID\tCUSIP\tVALUE\n1\tAAA\t5\n2\tBBB\t6\n3\tAAA\t7"
    archive = _archive(tmp_path / "a.zip", INFOTABLE=table)
    rows = matching_rows(archive, "INFOTABLE", "AAA")
    assert [(row["ID"], row["VALUE"]) for row in rows] == [("1", "5"), ("3", "7")]


FAILS = """SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY (FAILS)|DESCRIPTION|PRICE
20210126|36467W109|GME|2099572|GAMESTOP CORP (HLDG CO) CL A|76.79
20210127|36467W109|GME|1972862|GAMESTOP CORP (HLDG CO) CL A|147.98
20210126|874039100|TSM|100|TAIWAN SEMICONDUCTOR SPON ADS|.
Trailer record count 3
"""


HEADER = "SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY (FAILS)|DESCRIPTION|PRICE"


def _switches(tmp_path: Path, *rows: str) -> dict[str, Switch]:
    archive = _archive(tmp_path / "f.zip", cnsfails="\r\n".join([HEADER, *rows]))
    return find_switches([read_spells(archive)])


def test_a_ticker_goes_on_under_a_new_cusip(tmp_path: Path) -> None:
    switches = _switches(
        tmp_path,
        "20241002|512807108|LRCX|10|LAM RESEARCH CORP|801.10",
        "20241003|512807108|LRCX|10|LAM RESEARCH CORP|814.09",
        "20241004|512807306|LRCX|10|LAM RESH CORP COM NEW (DE)|81.11",
        "20241001|09247X101|BLK|10|BLACKROCK INC|934.02",
        "20241003|09290D101|BLK|10|BLACKROCK INC FDG INC COM|957.25",
        # Another company took the ticker months after the first one left it.
        "20260407|19423L672|SPCX|10|COLLABORATIVE INVT SER TR|21.98",
        "20260615|84615Q103|SPCX|10|SPACE EXPL TECHNOLOGIES CORP|160.95",
    )
    assert {old: switch.cusip for old, switch in switches.items()} == {
        "512807108": "512807306",
        "09247X101": "09290D101",
    }
    assert same_security("09290D101", switches) == ["09247X101", "09290D101"]
    before: dict[tuple[str, ...], float]
    before = {("512807108", ""): 100.0, ("09247X101", ""): 7.0, ("09247X101", "Put"): 5.0}
    now: dict[tuple[str, ...], float] = {("512807306", ""): 1_150.0, ("09290D101", ""): 6.0}
    assert carried_over(before, now, switches) == {
        ("512807306", ""): (("512807108", ""), 10),
        ("09290D101", ""): (("09247X101", ""), 1),
    }


@pytest.mark.parametrize(
    ("change", "amount", "before", "expected"),
    [
        (1.02, 90, 100, 1),
        (0.0996, 1_150, 100, 10),
        (8.7, 1_000, 9_000, 1 / 9),  # The price is off, but the holder did not trade.
        (8.7, 1_100, 9_000, None),
        (0.8, 100, 100, 1),
    ],
)
def test_the_ratio_of_a_split_with_a_new_cusip(
    change: float, amount: float, before: float, expected: float | None
) -> None:
    assert split_at_switch(change, amount, before) == expected


def test_the_typical_holder_tells_the_ratio_of_a_reverse_split() -> None:
    assert split_at_switch_among_holders(8.7, 0.108) == 1 / 9
    assert split_at_switch_among_holders(24.6, 0.0409) == 1 / 25
    assert split_at_switch_among_holders(24.6, 1.0) is None


@pytest.mark.parametrize(
    ("listed", "in_the_file"),
    [("BRK-B", "BRKB"), ("brk.b", "BRKB"), ("JPM-PC", "JPMPRC"), ("JPMPRC", "JPMPRC"),
     ("ETI-P", "ETIPR"), ("LZM-WT", "LZMWS"), ("JENA-UN", "JENAU"), ("CELG-RI", "CELGRT"),
     ("AAPL", "AAPL")],
)  # fmt: skip
def test_symbols_as_the_files_on_fails_write_them(listed: str, in_the_file: str) -> None:
    assert plain_symbol(listed) == in_the_file


def test_fails_to_deliver(tmp_path: Path) -> None:
    archive = _archive(tmp_path / "f.zip", cnsfails=FAILS)
    first, second = read_fails(archive, {"36467W109"})
    assert (first.day, first.shares, first.price) == (date(2021, 1, 26), 2_099_572, 76.79)
    assert second.shares == 1_972_862
    (missing,) = read_fails(archive, {"874039100"})
    assert missing.price is None
    assert read_price_ranges(archive) == {"GME": (76.79, 147.98, False)}


def test_an_amended_trade_counts_once(tmp_path: Path) -> None:
    columns = "ACCESSION_NUMBER\tTRANS_CODE\tSECURITY_TITLE\tTRANS_DATE\tTRANS_SHARES"
    archive = _archive(
        tmp_path / "i.zip",
        SUBMISSION="ACCESSION_NUMBER\tDOCUMENT_TYPE\tFILING_DATE\tDATE_OF_ORIG_SUB\tISSUERCIK\t"
        "ISSUERNAME\tAFF10B5ONE\n"
        "a\t4\t02-JUL-2026\t\t1\tAcme\t0\nb\t4/A\t09-JUL-2026\t02-JUL-2026\t1\tAcme\t1\n",
        FOOTNOTES="ACCESSION_NUMBER\tFOOTNOTE_ID\tFOOTNOTE_TXT\nb\tF1\tSold in a private sale.\n",
        REPORTINGOWNER="ACCESSION_NUMBER\tRPTOWNERCIK\tRPTOWNER_RELATIONSHIP\n"
        "a\t7\tDirector\nb\t7\tDirector\n",
        NONDERIV_TRANS=f"{columns}\tTRANS_PRICEPERSHARE\tSHRS_OWND_FOLWNG_TRANS\tTRANS_CODE_FN\n"
        "a\tS\tCommon\t01-JUL-2026\t100\t5000\t900\t\n"
        "b\tS\tCommon\t01-JUL-2026\t100\t50\t900\tF1\n"
        "b\tP\tCommon\t01-JUL-2026\t100\t50\t900\t\n",
    )
    (trade,) = read_market_trades(archive, SALE)
    assert (trade.price, trade.value, trade.is_planned) == (50, 5000, True)
    assert trade.way == "private deal"


@pytest.mark.parametrize(
    ("text", "value"),
    [("1000.0", 1000), ("$1,234.50", 1234.5), ("6.3%", 6.3), ("N/A", None), ("", None),
     (None, None), ("nan", None), ("-5", -5)],
)  # fmt: skip
def test_numbers_as_filers_write_them(text: str | None, value: float | None) -> None:
    assert number(text) == value


def test_codes_are_found_in_any_case(tmp_path: Path) -> None:
    archive = _archive(
        tmp_path / "a.zip", INFOTABLE="ID\tCUSIP\tN\n1\t00217d100\t\n2\t00217D100\t\n"
    )
    assert [row["ID"] for row in matching_rows(archive, "INFOTABLE", "00217D100")] == ["1", "2"]


PARENT, UTILITY, GAS = "0000000001", "0000000002", "0000000003"
OF_UTILITY = ("dei:LegalEntityAxis", "so:UtilityMember")
OF_GAS = ("dei:LegalEntityAxis", "so:GasMember")


def _fact(concept: str, value: float | str, *dimensions: Dimension) -> InstanceFact:
    return InstanceFact(concept, YEAR, value, None, dimensions)


def test_companies_of_a_joint_report_are_told_apart() -> None:
    cover = [
        _fact("dei:EntityCentralIndexKey", PARENT),
        _fact("dei:EntityCentralIndexKey", UTILITY, OF_UTILITY),
        _fact("dei:EntityRegistrantName", "Parent"),
        _fact("dei:EntityRegistrantName", "Utility", OF_UTILITY),
        _fact("dei:EntityRegistrantName", "Gas", OF_GAS),
    ]
    companies = {PARENT: None, UTILITY: OF_UTILITY, GAS: OF_GAS}
    assert registrants(cover, [PARENT, UTILITY, GAS]) == companies
    # FirstEnergy leaves out a subsidiary's CIK; of two such, the name alone would be a guess.
    del cover[1]
    assert registrants(cover, [PARENT, UTILITY, GAS]) == {PARENT: None}


@pytest.mark.parametrize(
    ("heading", "date_name", "form"),
    [
        ("<strong>Form 10-K/A</strong> - Annual report", "Filing Date", "10-K/A"),
        ("<strong>Form 1-A POS</strong> -", "Filing Date", "1-A POS"),
        ("<strong>Form EFFECT</strong> - Notice of Effectiveness", "Effectiveness Date", "EFFECT"),
    ],
)
def test_the_landing_page_of_any_form(heading: str, date_name: str, form: str) -> None:
    page = f"""<div id="formName">{heading} </div>
        <div class="infoHead">Accepted</div><div class="info">2024-10-15 00:15:03</div>
        <div class="infoHead">{date_name}</div><div class="info">2024-10-11</div>"""
    index = parse_filing_index(page.encode(), "9999999995-24-003160", "https://www.sec.gov/x")
    assert (index.form, index.filed) == (form, date(2024, 10, 11))


def test_a_subsidiary_has_only_its_own_facts() -> None:
    retail = ("us-gaap:ProductOrServiceAxis", "so:RetailMember")
    facts = [
        _fact("dei:DocumentType", "10-K"),
        _fact("us-gaap:Revenues", 100),
        _fact("us-gaap:Revenues", 40, OF_UTILITY),
        _fact("us-gaap:Revenues", 30, OF_UTILITY, retail),
        _fact("us-gaap:Revenues", 9, OF_GAS),
    ]
    assert facts_of(facts, OF_UTILITY) == [
        _fact("dei:DocumentType", "10-K"),
        _fact("us-gaap:Revenues", 40),
        _fact("us-gaap:Revenues", 30, retail),
    ]


def test_a_main_company_that_marks_its_own_facts() -> None:
    of_parent = ("dei:LegalEntityAxis", "so:ParentMember")
    equity = ("us-gaap:StatementEquityComponentsAxis", "us-gaap:CommonStockMember")
    facts = [
        _fact("us-gaap:Assets", 100, of_parent),
        _fact("us-gaap:Liabilities", 60, of_parent),
        _fact("us-gaap:Assets", 40, OF_UTILITY),
        *5 * [_fact("us-gaap:StockholdersEquity", 1, equity)],
        *5 * [_fact("us-gaap:Assets", 40, OF_UTILITY)],
    ]
    assert mark_of_main(facts, [OF_UTILITY]) == of_parent
    assert mark_of_main([*facts, _fact("us-gaap:Assets", 100)], [OF_UTILITY]) is None
    assert mark_of_main([_fact("us-gaap:Assets", 40, OF_UTILITY)], [OF_UTILITY]) is None


def test_the_reports_of_bond_issuers_are_not_the_utilitys() -> None:
    def filing(form: str, filed: date, size: int) -> Filing:
        return Filing(f"{form} {filed}", form, filed, YEAR.end, "", (), "", "", size, True)

    issuer = filing("10-K", date(2026, 3, 27), 700_000)
    own = filing("10-K", date(2026, 2, 24), 45_000_000)
    amendment = filing("10-K/A", date(2026, 4, 1), 90_000)
    assert own_reports([amendment, issuer, own]) == [amendment, own]


@pytest.mark.parametrize(
    ("name", "titles"),
    [
        ("income", ["Statements of Income", "Statements of Operations and Comprehensive Income"]),
        ("comprehensive_income", ["Statements of Operations and Comprehensive Income"]),
        ("equity", ["Statements of Changes in Equity", "Statements of Partners' Capital"]),
        ("cash_flow", ["Statements of Cash Flows"]),
        ("balance", ["Balance Sheets"]),
    ],
)
def test_statements_are_found_by_title(name: StatementName, titles: list[str]) -> None:
    entries = [
        ReportEntry(number, title, "statement", f"R{number}.htm")
        for number, title in enumerate([
            "Statements of Operations and Comprehensive Income",
            "Statements of Income",
            "Statements of Income (Parenthetical)",
            "Balance Sheets",
            "Statements of Cash Flows",
            "Statements of Capitalization",
            "Statements of Changes in Equity",
            "Statements of Partners' Capital",
        ])
    ]  # fmt: skip
    assert [entry.title for entry in find_statements(entries, name)] == titles


@pytest.mark.parametrize(
    ("menu", "kind", "title"),
    [
        ("Statements", "Statement", "CONSOLIDATED STATEMENTS OF CONDITION"),
        (None, "Statement", "Balance Sheet"),
        # As SEC filed the first balance sheets that followed a page on the auditor.
        ("Uncategorized", "Statement", "Consolidated Balance Sheets"),
        ("Notes", "Disclosure", "Consolidated Balance Sheets"),
    ],
)
def test_a_balance_sheet_is_found_where_the_menu_hides_it(
    menu: str | None, kind: str, title: str
) -> None:
    def report(number: int, menu: str | None, kind: str, title: str) -> str:
        category = f"<MenuCategory>{menu}</MenuCategory>" if menu else ""
        return (
            f"<Report><HtmlFileName>R{number}.htm</HtmlFileName>{category}<ShortName>{title}"
            f"</ShortName><LongName>100{number} - {kind} - {title}</LongName></Report>"
        )

    reports = [
        report(1, "Cover", "Document", "Cover"),
        report(2, menu, kind, title),
        report(3, "Cover", "Statement", f"{title} (Parenthetical)"),
        report(4, "Notes", "Disclosure", "Balance Sheet Components"),
        report(5, "Details", "Disclosure", "Balance Sheet Components (Details)"),
    ]
    body = f"<FilingSummary><MyReports>{''.join(reports)}</MyReports></FilingSummary>"
    entries = parse_filing_summary(body.encode())
    assert [entry.number for entry in find_statements(entries, "balance")] == [2]


def test_headings_have_a_bar_between_members_but_not_before_a_unit() -> None:
    cells = [
        ("Common Stock ", "SCE"),
        ("Common Stock ", "USD ($)"),
        ("Dec. 31, 2025 ", "CAD"),
        ("Dec. 31, 2025 ", "USD ($) ", "$ / shares"),
        ("Total",),
    ]
    head = "".join(
        "<th class='th'>" + "".join(f"<div>{part}</div>" for part in cell) + "</th>"
        for cell in cells
    )
    values = "".join("<td class='nump'>1</td>" for _ in cells)
    page = (
        f"<table class='report'><tr><th class='tl'><div><strong>Equity</strong></div></th>{head}"
        f"</tr><tr><td class='pl'><a onclick=\"Show.showAR( this, 'defref_us-gaap_Assets', window )"
        f'">Assets</a></td>{values}</tr></table>'
    )
    assert parse_report(page.encode(), "R4.htm").columns == (
        "Common Stock | SCE",
        "Common Stock USD ($)",
        "Dec. 31, 2025 CAD",
        "Dec. 31, 2025 USD ($) $ / shares",
        "Total",
    )


def test_the_part_of_one_company_in_a_joint_statement() -> None:
    entity, product = "dei:LegalEntityAxis", "us-gaap:ProductOrServiceAxis"
    rows = [
        ReportRow("Revenues", "us-gaap:Revenues", (100,)),
        ReportRow("Commitments", "us-gaap:CommitmentsAndContingencies", (None,)),
        ReportRow("Retail", f"{product}=so_RetailMember", (None,)),
        ReportRow("Revenues", "us-gaap:Revenues", (60,)),
        ReportRow("Utility Company", f"{entity}=so_UtilityMember", (None,)),
        ReportRow("Revenues", "us-gaap:Revenues", (40,)),
        ReportRow("Retail | Utility Company", f"{product}=so_RetailMember", (None,)),
        ReportRow("Revenues", "us-gaap:Revenues", (30,)),
        ReportRow("Gas", f"{entity}=so_GasMember", (None,)),
        ReportRow("Revenues", "us-gaap:Revenues", (9,)),
    ]
    income = Report("Income", ("2025",), tuple(rows))
    assert name_in(income, OF_UTILITY) == "Utility Company"
    assert name_in(income, ("dei:LegalEntityAxis", "so:WaterMember")) == ""
    part = part_of(income, {"Utility", "Utility Co"})
    assert part is not None
    assert [(row.label, *row.values) for row in part.rows] == [
        ("Revenues", 40),
        ("Retail", None),
        ("Revenues", 30),
    ]
    main = part_without(income, {"Utility", "Gas"})
    assert main is not None
    assert main.rows == tuple(rows[:4])
    assert part_of(income, set()) is None


def test_the_columns_of_one_company_in_a_joint_statement_of_equity() -> None:
    columns = (
        "Total",
        "Common Stock",
        "Utility",
        "Common Stock | Utility | Class A",
        "Utility | X",
    )
    rows = (
        ReportRow(
            "Changes", "us-gaap:IncreaseDecreaseInStockholdersEquityRollForward", (None,) * 5
        ),
        ReportRow("Net income", "us-gaap:NetIncomeLoss", (50, None, 20, None, None)),
        ReportRow("Shares issued", "us-gaap:StockIssued", (7, 7, None, None, None)),
        ReportRow("From the parent", "so:FromParent", (None, None, 5, None, 5)),
    )
    equity = Report("Equity", columns, rows)
    part = part_of(equity, {"Utility Company"})
    assert part is not None
    assert part.columns == ("Total", "Common Stock | Class A", "X")
    assert [(row.label, *row.values) for row in part.rows] == [
        ("Changes", None, None, None),
        ("Net income", 20, None, None),
        ("From the parent", 5, None, 5),
    ]
    main = part_without(equity, {"Utility"})
    assert main is not None
    assert main.columns == ("Total", "Common Stock")
    assert [row.label for row in main.rows] == ["Changes", "Net income", "Shares issued"]
    assert part_of(equity, {"Gas"}) is None


def test_a_statement_about_another_company_is_not_the_main_ones() -> None:
    main = ReportRow("Revenues", "us-gaap:Revenues", (100,))
    rows = (
        ReportRow("Revenues", "us-gaap:Revenues", (None,)),
        ReportRow("Utility", "dei:LegalEntityAxis=so_UtilityMember", (None,)),
        ReportRow("Revenues", "us-gaap:Revenues", (40,)),
    )
    assert part_without(Report("Income", ("2025",), rows), {"Utility"}) is None
    assert part_without(Report("Income - Utility, Inc.", ("2025",), (main,)), {"Utility"}) is None
    assert part_without(Report("Income - Parent", ("2025",), (main,)), {"Utility"}) is not None
