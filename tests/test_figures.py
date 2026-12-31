"""How figures are named and computed, on facts made up for one rule at a time."""

from collections.abc import Sequence
from datetime import date, timedelta
from itertools import count
from typing import Any

import pytest

from sec_filings_mcp.parse.facts import CompanyFacts, Period, Span
from sec_filings_mcp.parse.figures import Column, Financials, Frequency
from sec_filings_mcp.parse.instance import InstanceFact, parse_instance
from sec_filings_mcp.parse.metrics import BY_NAME
from sec_filings_mcp.parse.reports import parse_report
from sec_filings_mcp.tools.caveats import caveats, is_doubtful_profit, missing, scale_warnings
from sec_filings_mcp.tools.financials import newest_value
from sec_filings_mcp.tools.statements import breakdown_rows, choose_axis

REVENUE = "Revenues"
CASH_FLOW = "NetCashProvidedByUsedInOperatingActivities"
SHARES = "WeightedAverageNumberOfDilutedSharesOutstanding"
SPLIT_RATIO = "StockholdersEquityNoteStockSplitConversionRatio1"


class Books:
    """Facts of a company, filed one report at a time."""

    def __init__(self) -> None:
        self._concepts: dict[str, dict[str, Any]] = {}
        self._numbers = count(1)

    def file(
        self, form: str, filed: str, year: int, name: str,
        *values: tuple[str, str | None, str, float], unit: str = "USD",
    ) -> None:  # fmt: skip
        """File a report with values: concept, first day, last day, amount."""
        accession = f"0000000001-{filed[2:4]}-{next(self._numbers):06}"
        for concept, start, end, value in values:
            body = self._concepts.setdefault(concept, {"units": {}})
            row = {"end": end, "val": value, "accn": accession, "form": form,
                   "filed": filed, "fy": year, "fp": name}  # fmt: skip
            body["units"].setdefault(unit, []).append(row | ({"start": start} if start else {}))

    since = date.min
    """When the filer took over from another, whose reports the ones from before are."""

    @property
    def facts(self) -> CompanyFacts:
        """All that was filed."""
        return CompanyFacts({"facts": {"us-gaap": self._concepts}}, self.since)

    def read(self, *, original: bool = False) -> Financials:
        """Read them back."""
        return Financials(self.facts, original=original)


def _figures(financials: Financials, metric: str, frequency: Frequency) -> dict[str, float | None]:
    columns = financials.columns(frequency, 12)
    series = financials.series(BY_NAME[metric], columns)
    return {
        column.label: figure.value if figure else None
        for column, figure in zip(columns, series.figures, strict=True)
    }


def _years(books: Books, *years: int) -> None:
    for year in years:
        books.file(
            "10-K",
            f"{year + 1}-02-10",
            year,
            "FY",
            (REVENUE, f"{year}-01-01", f"{year}-12-31", 100),
        )


def test_a_concept_tagged_as_a_flow_and_as_a_balance_is_described() -> None:
    """Purple Innovation tags proceeds from options for the year and as of its last day."""
    books = Books()
    proceeds = "ProceedsFromStockOptionsExercised"
    of_the_day = (proceeds, None, "2022-12-31", 208)
    books.file("10-K", "2023-03-22", 2022, "FY", of_the_day)
    books.file("10-K", "2024-03-12", 2023, "FY", (proceeds, "2022-01-01", "2022-12-31", 210))
    concept = books.facts.concept(proceeds)
    assert concept
    described = newest_value(concept)
    assert (described["latest_value"], described["periods"]) == (210, 2)


def test_a_changed_fiscal_year_leaves_a_transition_period() -> None:
    """The six months in between belong to no year, and keep the later years named right."""
    books = Books()
    for year in (2023, 2024):
        books.file(
            "10-K", f"{year}-08-14", year, "FY", (REVENUE, f"{year - 1}-07-01", f"{year}-06-30", 80)
        )
    books.file("10-KT", "2025-03-03", 2024, "FY", *5 * [(REVENUE, "2024-07-01", "2024-12-31", 50)])
    books.file("10-Q", "2025-05-08", 2025, "Q1", (REVENUE, "2025-01-01", "2025-03-31", 26))
    assert _figures(books.read(), "revenue", "annual") == {
        "6M to 2024-12-31": 50,
        "FY2024": 80,
        "FY2023": 80,
    }
    assert "Q1 FY2025" in _figures(books.read(), "revenue", "quarterly")


@pytest.mark.parametrize(
    ("start", "end", "said", "name"),
    [
        ("2025-01-01", "2025-12-31", 2024, "FY2025"),  # Huntsman's 10-K names the wrong year.
        ("2024-02-04", "2025-02-01", 2024, "FY2024"),
        ("2024-06-01", "2025-05-31", 2025, "FY2025"),
        ("2024-10-01", "2025-09-30", 2026, "FY2026"),
    ],
)
def test_the_name_of_a_year_is_the_filers_where_it_can_be(
    start: str, end: str, said: int, name: str
) -> None:
    books = Books()
    books.file("10-K", "2026-02-10", said, "FY", (REVENUE, start, end, 100))
    assert _figures(books.read(), "revenue", "annual") == {name: 100}


def test_a_company_without_annual_reports_has_quarters() -> None:
    books = Books()
    books.file(
        "10-Q", "2026-08-05", 2026, "Q2",
        (REVENUE, "2026-04-01", "2026-06-30", 12), (REVENUE, "2026-01-01", "2026-06-30", 22),
    )  # fmt: skip
    assert _figures(books.read(), "revenue", "quarterly") == {"Q2 FY2026": 12}


@pytest.mark.parametrize(
    ("closes", "name"), [(date(2025, 12, 28), "FY2025"), (date(2026, 1, 3), "FY2025")]
)
def test_a_year_of_52_weeks_is_named_for_the_months_in_it(closes: date, name: str) -> None:
    books = Books()
    starts = closes - timedelta(days=363)
    books.file(
        "10-K", "2026-02-20", 2025, "FY", (REVENUE, starts.isoformat(), closes.isoformat(), 9)
    )
    assert _figures(books.read(), "revenue", "annual") == {name: 9}


def test_four_months_are_not_a_quarter() -> None:
    """A company that moves its year end reports on the odd months along with the quarter."""
    books = Books()
    _years(books, 2024)
    books.file(
        "10-Q", "2025-05-10", 2025, "Q1",
        (REVENUE, "2024-12-01", "2025-03-31", 40), (REVENUE, "2025-01-01", "2025-03-31", 30),
    )  # fmt: skip
    assert _figures(books.read(), "revenue", "quarterly")["Q1 FY2025"] == 30


def _a_year_of_cash_flows(books: Books, first_half: float, half_a_year_before: float) -> None:
    books.file("10-Q", "2024-05-08", 2024, "Q1", (CASH_FLOW, "2024-01-01", "2024-03-31", 90))
    books.file(
        "10-Q", "2024-08-08", 2024, "Q2",
        (CASH_FLOW, "2024-01-01", "2024-06-30", 200), (REVENUE, "2024-04-01", "2024-06-30", 220),
    )  # fmt: skip
    books.file(
        "10-K", "2025-02-10", 2024, "FY",
        (CASH_FLOW, "2024-01-01", "2024-12-31", 420), (REVENUE, "2024-01-01", "2024-12-31", 900),
    )  # fmt: skip
    books.file("10-Q", "2025-05-08", 2025, "Q1", (CASH_FLOW, "2025-01-01", "2025-03-31", 100))
    books.file(
        "10-Q", "2025-08-08", 2025, "Q2",
        (CASH_FLOW, "2025-01-01", "2025-06-30", first_half),
        (CASH_FLOW, "2024-01-01", "2024-06-30", half_a_year_before),
        (REVENUE, "2025-04-01", "2025-06-30", 230),
    )  # fmt: skip


def test_a_quarter_is_the_year_to_date_less_the_quarters_before() -> None:
    books = Books()
    _a_year_of_cash_flows(books, 230, 200)
    financials = books.read()
    assert _figures(financials, "operating_cash_flow", "quarterly")["Q2 FY2025"] == 130
    assert _figures(financials, "operating_cash_flow", "ttm")["TTM Q2 FY2025"] == 450
    assert not financials.gaps


def test_totals_before_and_after_a_sale_are_not_subtracted() -> None:
    """The half year leaves out a business just sold, and the first quarter still has it."""
    books = Books()
    _a_year_of_cash_flows(books, 150, 130)
    financials = books.read()
    assert _figures(financials, "operating_cash_flow", "quarterly")["Q2 FY2025"] is None
    assert "TTM Q2 FY2025" not in _figures(financials, "operating_cash_flow", "ttm")
    reasons = {financials.gaps["operating_cash_flow", of] for of in ("Q2 FY2025", "TTM Q2 FY2025")}
    assert all("filed 2025-08-08, restated earlier periods" in reason for reason in reasons)
    original = books.read(original=True)
    assert _figures(original, "operating_cash_flow", "quarterly")["Q2 FY2024"] == 110


def test_the_last_quarter_of_a_restated_year_is_on_the_basis_of_the_others() -> None:
    """A later report restates the whole year, but never the quarters it is made of."""
    books = Books()
    for quarter, (end, total) in enumerate(
        [("03-31", 880), ("06-30", 1_750), ("09-30", 2_610)], start=1
    ):
        books.file(
            "10-Q", f"2022-{quarter * 3 + 1:02}-25", 2022, f"Q{quarter}",
            (REVENUE, "2022-01-01", f"2022-{end}", total),
        )  # fmt: skip
    for filed, total in (("2023-02-08", 3_420), ("2025-02-05", 2_620)):
        books.file(
            "10-K", filed, int(filed[:4]) - 1, "FY", (REVENUE, "2022-01-01", "2022-12-31", total)
        )
    financials = books.read()
    assert _figures(financials, "revenue", "quarterly")["Q4 FY2022"] == 810
    assert _figures(financials, "revenue", "annual")["FY2022"] == 2_620


def _sold_business(books: Books, half_restated: float) -> None:
    """File reports of a company that sold half of itself in 2025, after two like quarters."""
    first, half, year = ("2024-01-01", "2024-03-31"), "2024-06-30", "2024-12-31"
    books.file("10-Q", "2024-05-08", 2024, "Q1", (REVENUE, *first, 100))
    books.file("10-Q", "2024-08-08", 2024, "Q2", (REVENUE, "2024-01-01", half, 200))
    books.file("10-K", "2025-02-10", 2024, "FY", (REVENUE, "2024-01-01", year, 400))
    books.file(
        "10-Q", "2025-08-08", 2025, "Q2",
        (REVENUE, "2025-01-01", "2025-06-30", half_restated),
        (REVENUE, "2024-01-01", half, half_restated),
    )  # fmt: skip
    books.file("10-K", "2026-02-10", 2025, "FY", (REVENUE, "2024-01-01", year, 200))


def test_a_trailing_year_is_not_put_together_from_two_bases() -> None:
    """Honeywell restated 2024 without a business that its reports on 2025 still had."""
    books = Books()
    _sold_business(books, half_restated=200)
    financials = books.read()
    assert financials.figure(BY_NAME["revenue"], TO_JUNE) is None
    (reason,) = financials.gaps.values()
    assert "filed 2026-02-10, restated earlier periods" in reason
    original = books.read(original=True)
    figure = original.figure(BY_NAME["revenue"], TO_JUNE)
    assert figure
    assert figure.value == 400


def test_a_slip_in_a_report_between_does_not_restate_a_year() -> None:
    """Church & Dwight tagged a line of its quarterly reports as the revenue of the year before."""
    books = Books()
    first, half, year = ("2024-01-01", "2024-03-31"), "2024-06-30", ("2024-01-01", "2024-12-31")
    books.file("10-Q", "2024-05-08", 2024, "Q1", (REVENUE, *first, 100))
    books.file("10-Q", "2024-08-08", 2024, "Q2", (REVENUE, "2024-01-01", half, 200))
    books.file("10-K", "2025-02-10", 2024, "FY", (REVENUE, *year, 400))
    books.file(
        "10-Q", "2025-08-08", 2025, "Q2",
        (REVENUE, "2025-01-01", "2025-06-30", 210), (REVENUE, "2024-01-01", half, 200),
        (REVENUE, *year, 17),
    )  # fmt: skip
    books.file("10-K", "2026-02-10", 2025, "FY", (REVENUE, *year, 400))
    figure = books.read().figure(BY_NAME["revenue"], TO_JUNE)
    assert figure
    assert figure.value == 410


def test_a_trailing_year_restated_as_a_whole_is_computed() -> None:
    books = Books()
    _sold_business(books, half_restated=100)
    financials = books.read()
    figure = financials.figure(BY_NAME["revenue"], TO_JUNE)
    assert figure
    assert figure.value == 200


TO_JUNE = Column("TTM", date(2025, 6, 30), date(2024, 7, 1), Span.YEAR, is_trailing=True)


@pytest.mark.parametrize(
    ("first", "later", "last_quarter"),
    [(4_774_000, 4_963_000, 2_128_000), (4_774_321, 4_774_000, 2_316_679)],
)
def test_a_year_repeated_after_its_quarters_were_restated_holds_for_them(
    first: float, later: float, last_quarter: float
) -> None:
    """Tesla restated nine months, and then gave the same year again. Rounding restates nothing."""
    books = Books()
    nine, year = ("2024-01-01", "2024-09-30"), ("2024-01-01", "2024-12-31")
    for quarter, end in enumerate(("2024-03-31", "2024-06-30"), start=1):
        books.file(
            "10-Q", f"2024-{quarter * 3 + 1:02}-24", 2024, f"Q{quarter}",
            ("NetIncomeLoss", "2024-01-01", end, quarter * 1_400_000),
        )  # fmt: skip
    books.file("10-Q", "2024-10-24", 2024, "Q3", ("NetIncomeLoss", *nine, first))
    books.file("10-K", "2025-01-30", 2024, "FY", ("NetIncomeLoss", *year, 7_091_000))
    books.file("10-Q", "2025-10-23", 2025, "Q3", ("NetIncomeLoss", *nine, later))
    books.file("10-K", "2026-01-29", 2025, "FY", ("NetIncomeLoss", *year, 7_091_000))
    found = _figures(books.read(), "net_income", "quarterly")
    assert found["Q4 FY2024"] == last_quarter


def _two_years(books: Books, *of_2023: tuple[str, float, str, float]) -> None:
    """File reports on 2023 and 2024, with what each says of 2023 and under which concept."""
    year = ("2023-01-01", "2023-12-31")
    profit = ("NetIncomeLoss", *year, 10)
    firsts = [(concept, *year, value) for concept, value, _, _ in of_2023]
    later = [(concept, *year, value) for _, _, concept, value in of_2023]
    books.file("10-K", "2024-02-10", 2023, "FY", profit, *firsts)
    books.file("10-K", "2025-02-10", 2024, "FY", profit, *later)


def test_a_year_restated_under_another_concept_is_as_last_reported() -> None:
    """NN Inc. sold a business, and tagged the sales that were left with a new concept."""
    books = Books()
    _two_years(
        books,
        (REVENUE, 770, "RevenueFromContractWithCustomerExcludingAssessedTax", 524),
        ("PaymentsToAcquirePropertyPlantAndEquipment", 60, "PaymentsToAcquireProductiveAssets", 80),
        ("RepaymentsOfLongTermDebt", 50, "RepaymentsOfDebt", 45),
        ("ResearchAndDevelopmentExpense", 90, "ResearchAndDevelopmentExpenseSoftware", 4),
    )
    now, first = books.read(), books.read(original=True)
    assert _figures(now, "revenue", "annual")["FY2023"] == 524
    assert _figures(first, "revenue", "annual")["FY2023"] == 770
    assert _figures(now, "capital_expenditure", "annual")["FY2023"] == 80
    # Less debt was repaid under the other concept: a line of it, and not all.
    assert _figures(now, "debt_repaid", "annual")["FY2023"] == 50
    assert _figures(now, "research_and_development", "annual")["FY2023"] == 90
    [column] = [column for column in now.columns("annual", 4) if column.label == "FY2023"]
    figure = now.series(BY_NAME["revenue"], [column]).figures[0]
    assert figure
    assert figure.first
    assert figure.first.value == 770


def test_a_new_filer_reports_in_its_own_way() -> None:
    """Its reports are not compared with those of the filer it replaced, and they come first."""
    books = Books()
    half, year_before = ("2025-01-01", "2025-06-30"), ("2024-01-01", "2024-06-30")
    books.file(
        "10-Q", "2024-08-08", 2024, "Q2",
        (CASH_FLOW, *year_before, 200), (REVENUE, "2024-04-01", "2024-06-30", 220),
    )  # fmt: skip
    equity = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
    books.file(
        "10-K", "2025-02-10", 2024, "FY",
        (REVENUE, "2024-01-01", "2024-12-31", 900), ("Assets", None, "2024-12-31", 5_000),
        ("StockholdersEquity", None, "2024-12-31", 700),
    )  # fmt: skip
    books.since = date(2025, 5, 1)
    books.file(
        "10-Q", "2025-05-08", 2025, "Q1",
        (CASH_FLOW, "2025-01-01", "2025-03-31", 100), ("Assets", None, "2024-12-31", 5_000),
        (equity, None, "2024-12-31", 720),
    )  # fmt: skip
    books.file(
        "10-Q", "2025-08-08", 2025, "Q2",
        (CASH_FLOW, *half, 230), (CASH_FLOW, *year_before, 130),
        (REVENUE, "2025-04-01", "2025-06-30", 230),
    )  # fmt: skip
    financials = books.read()
    assert _figures(financials, "operating_cash_flow", "quarterly")["Q2 FY2025"] == 130
    assert _figures(financials, "shareholders_equity", "annual")["FY2024"] == 720


def test_an_amount_rounded_later_is_not_restated() -> None:
    books = Books()
    values = (57_706_053_000, 57_706_000_000, 57_706_053_000, 57_707_000_000)
    for month, value in enumerate(values, start=2):
        books.file("10-K", f"2025-{month:02}-10", 2024, "FY", ("Assets", None, "2024-12-31", value))
    concept = books.facts.concept("Assets")
    assert concept
    [versions] = concept.versions("USD").values()
    assert [version.value for version in versions] == [57_706_053_000, 57_707_000_000]


def test_nothing_is_left_of_a_total_that_only_rounds_the_one_before() -> None:
    """Entegris repaid all in the first half of the year. Then it went over to millions."""
    books = Books()
    for quarter, end, total in (("Q2", "2024-06-30", 698_311_000), ("Q3", "2024-09-30", 698.3e6)):
        repaid = ("RepaymentsOfDebt", "2024-01-01", end, total)
        profit = ("NetIncomeLoss", f"2024-0{int(end[6]) - 2}-01", end, 9)
        books.file("10-Q", f"{end[:5]}{int(end[5:7]) + 1:02}-08", 2024, quarter, repaid, profit)
    assert _figures(books.read(), "debt_repaid", "quarterly")["Q3 FY2024"] == 0


def test_a_split_is_seen_in_restated_share_counts() -> None:
    books = Books()
    _years(books, 2022, 2023)
    for year, counts in {2022: (100, 98), 2023: (1010, 1000)}.items():
        books.file(
            "10-K", f"{year + 1}-02-10", year, "FY",
            (SHARES, f"{year}-01-01", f"{year}-12-31", counts[0]),
            (SHARES, f"{year - 1}-01-01", f"{year - 1}-12-31", counts[1]),
            unit="shares",
        )  # fmt: skip
    books.file(
        "10-Q", "2024-05-01", 2024, "Q1",
        (SHARES, "2022-01-01", "2022-12-31", 1000), (SHARES, "2021-01-01", "2021-12-31", 980),
        unit="shares",
    )  # fmt: skip
    (split,) = books.read().splits
    assert (split.name, split.first_after) == ("10-for-1", date(2024, 2, 10))


def test_counts_in_the_wrong_scale_are_pointed_out() -> None:
    books = Books()
    for year, shares in {2023: 50_000, 2024: 50}.items():
        period = (f"{year}-01-01", f"{year}-12-31")
        report = ("10-K", f"{year + 1}-02-10", year, "FY")
        books.file(*report, ("NetIncomeLoss", *period, 100_000))
        books.file(*report, ("EarningsPerShareDiluted", *period, 2.01), unit="USD/shares")
        books.file(*report, (SHARES, *period, shares), unit="shares")
    financials = books.read()
    columns = financials.columns("annual", 2)
    shown = [financials.series(BY_NAME[name], columns) for name in ("shares_diluted", "net_income")]
    (warning,) = scale_warnings(financials, shown, columns)
    assert warning.startswith(
        "shares_diluted for FY2024: net income divided by EPS gives a count 1,000 times larger"
    )


def _caveats(books: Books, *names: str, periods: int = 2) -> list[str]:
    financials = books.read()
    columns = financials.columns("annual", periods)
    shown = [financials.series(BY_NAME[name], columns) for name in names]
    return caveats(financials, shown, columns)


def test_a_figure_repeated_a_thousand_times_larger_is_no_restatement() -> None:
    books = Books()
    first, second = ("2023-01-01", "2023-12-31"), ("2024-01-01", "2024-12-31")
    books.file("20-F", "2024-04-01", 2023, "FY", (REVENUE, *first, 23_024_458))
    books.file(
        "20-F", "2025-04-01", 2024, "FY",
        (REVENUE, *second, 17_858_732_000), (REVENUE, *first, 23_024_458_000),
    )  # fmt: skip
    (warning,) = _caveats(books, "revenue")
    assert warning.startswith("revenue FY2023: 20-F 0000000001-25-000002 gives exactly 1,000 times")


def test_costs_with_the_wrong_sign_or_without_a_part_are_pointed_out() -> None:
    books = Books()
    for year, values in {
        2023: {"Depreciation": 582, "InterestExpense": 90},
        2024: {
            "Depreciation": 591,
            "AmortizationOfIntangibleAssets": 8_045,
            "InterestExpense": -91,
        },
    }.items():
        period = (f"{year}-01-01", f"{year}-12-31")
        books.file(
            "10-K", f"{year + 1}-02-10", year, "FY",
            (REVENUE, *period, 50_000), *((name, *period, value) for name, value in values.items()),
        )  # fmt: skip
    negative, partial = _caveats(books, "interest_expense", "depreciation_amortization")
    assert "interest_expense for FY2024" in negative
    assert partial.startswith("depreciation_amortization for FY2023 may leave a part out")
    assert "AmortizationOfIntangibleAssets" in partial


def test_an_insurers_claims_are_not_in_its_cost_of_goods() -> None:
    books = Books()
    period = ("2024-01-01", "2024-12-31")
    books.file(
        "10-K", "2025-02-10", 2024, "FY", (REVENUE, *period, 163_000),
        ("CostOfGoodsAndServicesSold", *period, 2_729),
        ("PolicyholderBenefitsAndClaimsIncurredNet", *period, 128_000),
    )  # fmt: skip
    (warning,) = _caveats(books, "cost_of_revenue", periods=1)
    assert "claims_incurred" in warning


def test_a_total_of_the_segments_does_not_fit_the_income_before_taxes() -> None:
    books = Books()
    for year, profit in {2023: 14_600, 2024: 19_728}.items():
        period = (f"{year}-01-01", f"{year}-12-31")
        books.file(
            "10-K", f"{year + 1}-02-10", year, "FY", (REVENUE, *period, 100_000),
            ("OperatingIncomeLoss", *period, profit), ("InterestExpense", *period, 1_906),
            ("IncomeLossFromContinuingOperationsBeforeIncomeTaxes"
             "ExtraordinaryItemsNoncontrollingInterest", *period, 12_694),
        )  # fmt: skip
    financials = books.read()
    columns = financials.columns("annual", 2)
    series = financials.series(BY_NAME["operating_income"], columns)
    doubtful = [
        is_doubtful_profit(financials, figure, column)
        for column, figure in zip(columns, series.figures, strict=True)
        if figure
    ]
    assert doubtful == [True, False]


def test_earnings_per_share_of_twelve_months_are_explained_not_called_absent() -> None:
    books = Books()
    for year, name, start, end, filed, values in [
        (2024, "FY", "2024-01-01", "2024-12-31", "2025-02-10", (100, 2.0)),
        (2024, "Q1", "2024-01-01", "2024-03-31", "2024-05-01", (24, 0.5)),
        (2025, "Q1", "2025-01-01", "2025-03-31", "2025-05-01", (26, 0.6)),
    ]:
        report = ("10-K" if name == "FY" else "10-Q", filed, year, name)
        books.file(*report, (REVENUE, start, end, values[0]))
        books.file(*report, ("EarningsPerShareDiluted", start, end, values[1]), unit="USD/shares")
    financials = books.read()
    chosen = [BY_NAME["eps_diluted"], BY_NAME["revenue"]]
    (note,) = missing(financials, chosen, ["eps_diluted"], financials.columns("ttm", 1))
    assert note.startswith("eps_diluted only where the twelve months are a fiscal year")


HEADINGS = """<table class="report">
<tr><th class="tl" colspan="1" rowspan="2"><div><strong>{title}</strong></div></th>{above}</tr>
<tr>{below}</tr>
<tr class="re"><td class="pl"><a onclick="Show.showAR(this, 'defref_us-gaap_Revenues', window);">
Revenue</a></td>{values}</tr></table>
<table id="defref_us-gaap_Revenues">
<tr><td><strong> Data Type:</strong></td><td>xbrli:monetaryItemType</td></tr></table>
"""


def test_names_over_columns_also_cover_the_footnote_marks() -> None:
    page = HEADINGS.format(
        title="Income - USD ($)<br> $ in Millions",
        above='<th class="th" colspan="3">3 Months Ended</th><th class="th" colspan="3">'
        "9 Months Ended</th>",
        below=2 * '<th class="th">Sep. 30, 2026</th><th class="th" colspan="2">Sep. 30, 2025</th>',
        values="".join(
            f'<td class="nump">{value}</td>'
            + ('<td class="fn"><sup>[1]</sup></td>' if mark else "")
            for value, mark in (("$ 4", False), ("3", True), ("12", False), ("9", True))
        ),
    )
    report = parse_report(page.encode(), "R2.htm")
    assert report.columns == (
        "3 Months Ended Sep. 30, 2026", "3 Months Ended Sep. 30, 2025",
        "9 Months Ended Sep. 30, 2026", "9 Months Ended Sep. 30, 2025",
    )  # fmt: skip
    assert report.rows[0].values == (4_000_000, 3_000_000, 12_000_000, 9_000_000)


@pytest.mark.parametrize(
    ("scales", "columns", "amounts", "values"),
    [
        (
            "$ in Thousands, $ in Millions", ("MXN ($)", "USD ($)", "MXN ($)"),
            ("$ 943,638", "$ 52", "$ 869,220"), (943_638_000, 52_000_000, 869_220_000),
        ),
        (
            "$ in Thousands, € in Millions, $ in Millions", ("USD ($)", "MXN ($)", "EUR (€)"),
            ("$ 1,700", "$ 2,417,009", "€ 75"), (1_700_000_000, 2_417_009_000, 75_000_000),
        ),
        (
            "₫ in Millions", ("VND (₫)", "USD ($)", "VND (₫)"),
            ("₫ 90,178,628", "$ 3,589,770,630", "44,019,015"),
            (90_178_628_000_000, 3_589_770_630, 44_019_015_000_000),
        ),
        (
            "$ in Thousands", ("USD ($)", "MXN ($)", "MXN ($)"),
            ("$ (285,732,000)", "$ (5,699,975)", "3,733,894"),
            (-285_732_000, -5_699_975_000, 3_733_894_000),
        ),
        (
            "In Millions", ("USD ($)", "JPY (¥)", "JPY (¥)"),
            ("$ 234,601", "¥ 22,064,192", "¥ 18,583,653"),
            (234_601_000_000, 22_064_192_000_000, 18_583_653_000_000),
        ),
        (
            "€ in Thousands", ("USD ($)", "USD ($)", "USD ($)"),
            ("$ 417,657,000", "$ 84,624,000", "$ 99"), (417_657_000, 84_624_000, 99),
        ),
    ],
)  # fmt: skip
def test_each_currency_has_its_own_scale(
    scales: str, columns: Sequence[str], amounts: Sequence[str], values: Sequence[int]
) -> None:
    page = HEADINGS.format(
        title=f"Income<br> {scales}",
        above='<th class="th" colspan="3">12 Months Ended</th>',
        below="".join(
            f'<th class="th"><div>Dec. 31, 2025</div><div>{currency}</div></th>'
            for currency in columns
        ),
        values="".join(f'<td class="num">{amount}</td>' for amount in amounts),
    )
    body = page.encode("ascii", "xmlcharrefreplace")
    tagged: dict[str, set[float]] = {}
    for currency, value in zip(columns, values, strict=True):
        tagged.setdefault(currency[:3], set()).add(abs(value))
    assert parse_report(body, "R4.htm", tagged=tagged).rows[0].values == values


def test_a_gross_profit_left_behind_by_a_restatement_is_computed_anew() -> None:
    """The company sold a business: later reports restate its sales and costs, and no more."""
    books = Books()
    year = ("2025-01-01", "2025-12-31")
    books.file(
        "10-K", "2026-02-10", 2025, "FY",
        (REVENUE, *year, 100), ("CostOfRevenue", *year, 60), ("GrossProfit", *year, 40),
    )  # fmt: skip
    assert _figures(books.read(), "gross_profit", "annual") == {"FY2025": 40}
    books.file(
        "10-K/A", "2026-09-10", 2025, "FY", (REVENUE, *year, 50), ("CostOfRevenue", *year, 35)
    )
    assert _figures(books.read(), "gross_profit", "annual") == {"FY2025": 15}
    assert _figures(books.read(original=True), "gross_profit", "annual") == {"FY2025": 40}


def test_a_gross_profit_that_leaves_costs_out_is_not_given() -> None:
    books = Books()
    year = ("2025-01-01", "2025-12-31")
    books.file(
        "10-K", "2026-02-10", 2025, "FY",
        (REVENUE, *year, 100), ("CostOfRevenue", *year, 30), ("OperatingIncomeLoss", *year, 5),
    )  # fmt: skip
    financials = books.read()
    assert _figures(financials, "gross_profit", "annual") == {"FY2025": None}
    assert "65% of revenue" in financials.gaps["gross_profit", "FY2025"]


def _split_company() -> Books:
    """Four quarterly dividends of a dollar, a 2-for-1 split, and one report after it."""
    books = Books()
    dividend, per_share = "CommonStockDividendsPerShareDeclared", "USD/shares"
    for number, (start, end, filed) in enumerate(
        [
            ("2024-01-01", "2024-03-31", "2024-05-01"),
            ("2024-04-01", "2024-06-30", "2024-08-01"),
            ("2024-07-01", "2024-09-30", "2024-11-01"),
        ],
        start=1,
    ):
        report = ("10-Q", filed, 2024, f"Q{number}")
        books.file(*report, (REVENUE, start, end, 25))
        books.file(*report, (dividend, start, end, 1.0), unit=per_share)
        books.file(*report, (SHARES, start, end, 1000), unit="shares")
    year = ("2024-01-01", "2024-12-31")
    books.file("10-K", "2025-02-10", 2024, "FY", (REVENUE, *year, 100))
    books.file("10-K", "2025-02-10", 2024, "FY", (dividend, *year, 4.0), unit=per_share)
    books.file("10-K", "2025-02-10", 2024, "FY", (SHARES, *year, 1000), unit="shares")
    after = ("10-Q", "2025-05-01", 2025, "Q1")
    quarter, before = ("2025-01-01", "2025-03-31"), ("2024-01-01", "2024-03-31")
    books.file(*after, (REVENUE, *quarter, 30), (REVENUE, *before, 25))
    books.file(*after, (dividend, *quarter, 0.5), unit=per_share)
    counts = [(SHARES, *period, 2000.0) for period in (quarter, before, year)]
    books.file(*after, *counts, unit="shares")
    return books


def test_the_last_report_before_a_restated_one_does_not_reflect_a_split() -> None:
    financials = _split_company().read()
    columns = financials.columns("annual", 1)
    (dividends,) = financials.series(BY_NAME["dividends_per_share"], columns).figures
    assert dividends
    assert dividends.value == 4.0
    (split,) = financials.splits_since(dividends.terms[0].fact)
    assert split.name == "2-for-1"


@pytest.mark.parametrize(
    ("tagged", "count_after", "split"),
    [
        (0.2, 5200, "5-for-1"),  # Carvana gives new shares per old one upside down.
        (5, 5200, "5-for-1"),
        (0.071, 75, "1-for-14"),
        (5, 1040, None),  # Declared, and not reflected yet.
        (1, 1040, None),
    ],
)
def test_a_split_is_known_from_its_ratio_when_no_count_was_restated(
    tagged: float, count_after: float, split: str | None
) -> None:
    books = Books()
    year = (SHARES, "2025-01-01", "2025-12-31", 1000)
    books.file("10-K", "2026-02-18", 2025, "FY", year, unit="shares")
    after = ("10-Q", "2026-07-29", 2026, "Q2")
    books.file(*after, (SHARES, "2026-04-01", "2026-06-30", count_after), unit="shares")
    books.file(*after, (SPLIT_RATIO, None, "2026-05-08", tagged), unit="pure")
    assert [found.name for found in books.read().splits] == ([split] if split else [])


def test_earnings_per_share_date_a_split_that_no_count_shows() -> None:
    """Alphabet gave no share count of all its classes between 2015 and 2024."""
    books = Books()
    earnings = "EarningsPerShareDiluted"
    of_2020, of_2021 = ("2020-01-01", "2020-12-31"), ("2021-01-01", "2021-12-31")
    unit = "USD/shares"
    books.file("10-K", "2015-02-10", 2014, "FY",
               (SHARES, "2014-01-01", "2014-12-31", 1000), unit="shares")  # fmt: skip
    books.file("10-K", "2022-02-02", 2021, "FY",
               (earnings, *of_2021, 112.2), (earnings, *of_2020, 58.61), unit=unit)  # fmt: skip
    after = ("10-K", "2023-02-03", 2022, "FY")
    books.file(*after, (earnings, *of_2021, 5.61), (earnings, *of_2020, 2.93), unit=unit)
    books.file(*after, (SPLIT_RATIO, None, "2022-07-15", 20), unit="pure")
    books.file("10-Q", "2024-07-24", 2024, "Q2",
               (SHARES, "2024-04-01", "2024-06-30", 20_500), unit="shares")  # fmt: skip
    (split,) = books.read().splits
    assert split.name == "20-for-1"
    assert split.first_after == date(2023, 2, 3)


def test_amounts_per_share_are_not_added_up_across_a_split() -> None:
    financials = _split_company().read()
    columns = financials.columns("ttm", 1)
    series = financials.series(BY_NAME["dividends_per_share"], columns)
    assert series.figures == [None]
    assert "2-for-1 split came between the reports" in " ".join(financials.gaps.values())


def test_a_company_that_tags_only_years_has_no_quarters() -> None:
    """The last quarter would have to be a year less three quarters that nobody reported."""
    books = Books()
    for year in (2023, 2024):
        books.file(
            "20-F", f"{year + 1}-03-30", year, "FY",
            (REVENUE, f"{year}-01-01", f"{year}-12-31", 100),
        )  # fmt: skip
    financials = books.read()
    assert len(financials.columns("annual", 4)) == 2
    assert not financials.columns("quarterly", 4)
    assert not financials.columns("ttm", 4)


def test_the_currency_a_company_left_is_remembered() -> None:
    books = Books()
    for year in (2021, 2022):
        books.file(
            "20-F", f"{year}-08-04", year, "FY",
            (REVENUE, f"{year - 1}-07-01", f"{year}-06-30", 100), unit="GBP",
        )  # fmt: skip
    last = ("2022-07-01", "2023-06-30")
    books.file("20-F", "2023-08-04", 2023, "FY", (REVENUE, *last, 130), ("Assets", *last, 900))
    assert books.facts.currency == "USD"
    assert books.facts.former_currency == ("GBP", date(2022, 8, 4))


UNITS = """<table class="report">
<tr><th class="tl" colspan="1" rowspan="1"><div><strong>{title}</strong></div></th>{columns}</tr>
{rows}</table>
"""
_KINDS = {
    "money": ("us-gaap_Revenues", "xbrli:monetaryItemType"),
    "count": ("us-gaap_NumberOfRealEstateProperties", "xbrli:decimalItemType"),
    "area": ("us-gaap_AreaOfRealEstateProperty", "dtr-types:areaItemType"),
    "text": ("dei_EntityTaxIdentificationNumber", "dei:employerIdItemType"),
}


def _units_page(title: str, columns: Sequence[str], rows: Sequence[tuple[str, str, str]]) -> bytes:
    link = "<a onclick=\"Show.showAR(this, 'defref_{}', window);\">{}</a>"
    page = UNITS.format(
        title=title,
        columns="".join(f'<th class="th"><div>{column}</div></th>' for column in columns),
        rows="".join(
            f'<tr class="re"><td class="pl">{link.format(_KINDS[kind][0], label)}</td>'
            f'<td class="nump">{amount}</td></tr>'
            for kind, label, amount in rows
        ),
    )
    return page.encode() + b"".join(
        f'<table id="defref_{concept}"><tr><td><strong> Data Type:</strong></td>'
        f"<td>{kind}</td></tr></table>".encode()
        for concept, kind in _KINDS.values()
    )


@pytest.mark.parametrize(
    ("title", "column", "rows", "values"),
    [
        (
            "Lease (Details)<br> ft² in Thousands, robotaxi in Millions, $ in Millions",
            "Dec. 31, 2025 USD ($) ft² robotaxi",
            [
                ("money", "Rent", "$ 12"), ("area", "Area | ft²", "350"),
                ("count", "Cars | robotaxi", "2"),
            ],
            (12_000_000, 350_000, 2_000_000),
        ),
        (
            "Lease (Details)<br> $ in Millions", "Dec. 31, 2025 USD ($) ft²",
            [("money", "Rent", "$ 12"), ("area", "Area | ft²", "350")], (12_000_000, 350),
        ),
        (
            "Cover - USD ($)<br> $ in Millions", "Dec. 31, 2025",
            [("text", "Tax number", "94-2404110"), ("money", "Float", "$ 3")],
            ("94-2404110", 3_000_000),
        ),
    ],
)  # fmt: skip
def test_each_unit_has_its_own_scale(
    title: str, column: str, rows: Sequence[tuple[str, str, str]], values: Sequence[float | str]
) -> None:
    report = parse_report(_units_page(title, [column], rows), "R4.htm")
    assert tuple(row.values[0] for row in report.rows) == values


INSTANCE = b"""<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
 xmlns:us-gaap="http://fasb.org/us-gaap/2025" xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
<xbrli:context id="c"><xbrli:entity/><xbrli:period><xbrli:instant>2025-12-31</xbrli:instant>
</xbrli:period></xbrli:context>
<xbrli:unit id="u"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
<us-gaap:LongTermDebt contextRef="c" unitRef="u" decimals="-8">40000000000</us-gaap:LongTermDebt>
<us-gaap:LongTermDebt contextRef="c" unitRef="u" decimals="-6">39973000000</us-gaap:LongTermDebt>
<us-gaap:LongTermDebt contextRef="c" unitRef="u" decimals="-9">40000000000</us-gaap:LongTermDebt>
</xbrli:xbrl>"""


def test_the_most_exact_of_the_values_of_a_fact_is_kept() -> None:
    (fact,) = parse_instance(INSTANCE)
    assert fact.value == 39_973_000_000


def _segment_fact(value: float, *members: tuple[str, str], unit: str = "USD") -> InstanceFact:
    period = Period(date(2025, 12, 31), date(2025, 1, 1))
    return InstanceFact("us-gaap:Revenues", period, value, unit, tuple(sorted(members)))


def test_an_axis_of_another_taxonomy_with_a_stray_figure_is_not_chosen() -> None:
    stray, used = "srt:StatementGeographicalAxis", "ifrs-full:GeographicalAreasAxis"
    facts = [_segment_fact(1, (stray, "country:BR"))]
    assert choose_axis(facts, "geography") == stray
    facts += [_segment_fact(9, (used, "country:GB")), _segment_fact(8, (used, "country:IN"))]
    assert choose_axis(facts, "geography") == used


def test_sales_of_a_segment_with_and_without_those_to_others_are_two_rows() -> None:
    engines = ("us-gaap:StatementBusinessSegmentsAxis", "x:EnginesMember")
    parts = ("us-gaap:StatementBusinessSegmentsAxis", "x:PartsMember")
    segments = ("srt:ConsolidationItemsAxis", "us-gaap:OperatingSegmentsMember")
    facts = [
        _segment_fact(90, engines), _segment_fact(100, engines, segments),
        _segment_fact(40, parts), _segment_fact(40, parts, segments),
        _segment_fact(35, parts, unit="EUR"), _segment_fact(130),
    ]  # fmt: skip
    rows, (column,) = breakdown_rows(facts[:-1], engines[0], {}, facts)
    shown = [(row["member"], row["also_by"], row["unit"], row[column]) for row in rows]
    assert shown == [
        ("Engines", None, "USD", 90), ("Parts", None, "USD", 40), ("Parts", None, "EUR", 35),
        ("(total)", None, "USD", 130), ("Engines", "Operating Segments", "USD", 100),
    ]  # fmt: skip
