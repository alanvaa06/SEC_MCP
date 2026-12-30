"""Figures from XBRL, checked against the filings they come from."""

from typing import Any

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from tests.conftest import Call
from tests.helpers import record, records
from tests.scenarios import APPLE_2025

APPLE_2025_10Q3 = "0000320193-25-000073"


async def test_annual_figures_of_apple(call: Call) -> None:
    """As printed in the statements of operations and cash flows of the fiscal 2025 10-K."""
    result = await call("annual")
    values = result["values"]
    assert values["columns"] == ["metric", "unit", "FY2025", "FY2024", "FY2023"]
    expected = {
        "revenue": (416_161_000_000, 391_035_000_000, 383_285_000_000),
        "gross_profit": (195_201_000_000, 180_683_000_000, 169_148_000_000),
        "operating_income": (133_050_000_000, 123_216_000_000, 114_301_000_000),
        "net_income": (112_010_000_000, 93_736_000_000, 96_995_000_000),
        "eps_diluted": (7.46, 6.08, 6.13),
        "capital_expenditure": (12_715_000_000, 9_447_000_000, 10_959_000_000),
    }
    for metric, figures in expected.items():
        row = record(values, metric=metric)
        assert (row["FY2025"], row["FY2024"], row["FY2023"]) == figures, metric


async def test_every_period_names_its_filing(call: Call) -> None:
    result = await call("annual")
    assert record(result["periods"], period="FY2025") == {
        "period": "FY2025",
        "start": "2024-09-29",
        "end": "2025-09-27",
        "accession": APPLE_2025,
        "form": "10-K",
        "filed": "2025-10-31",
    }
    assert result["currency"] == "USD"
    assert result["concepts"]["revenue"] == "RevenueFromContractWithCustomerExcludingAssessedTax"


async def test_fourth_quarter_is_computed_and_says_so(call: Call) -> None:
    """No 10-Q covers it: it is the year less nine months. EPS does not subtract."""
    result = await call("quarterly")
    fourth = result["values"]["columns"][2]
    assert fourth == "Q4 FY2025"
    assert record(result["values"], metric="revenue")[fourth] == 102_466_000_000
    assert record(result["values"], metric="eps_diluted")[fourth] is None
    (note,) = [
        row
        for row in records(result["differences"])
        if "revenue" in row["metric"] and fourth in row["period"]
    ]
    assert note["why"].startswith("computed: year to date minus")


async def test_trailing_year_cites_the_latest_quarterly_report(call: Call) -> None:
    result = await call("trailing")
    (period,) = records(result["periods"])
    assert (period["accession"], period["form"]) == (APPLE_2025_10Q3, "10-Q")
    # Nine months of 2025, plus fiscal 2024, less nine months of 2024.
    assert 313_695 + 391_035 - 296_105 == 408_625
    revenue = record(result["values"], metric="revenue")
    assert revenue[period["period"]] == 408_625_000_000


async def test_as_of_returns_what_was_public_then(call: Call) -> None:
    """NVIDIA split its shares ten for one in June 2024."""
    before = await call("before_restated")
    after = await call("split_adjusted")
    assert record(before["values"], metric="eps_diluted")["FY2024"] == 11.93
    assert record(after["values"], metric="eps_diluted")["FY2024"] == 1.19
    assert record(before["values"], metric="net_income")["FY2024"] == 29_760_000_000
    (split,) = (row for row in records(after["differences"]) if "eps_diluted" in row["metric"])
    assert split["why"] == "restated for the 10-for-1 split"
    assert max(row["filed"] for row in records(before["periods"])) <= "2024-03-31"


async def test_foreign_company_reports_in_its_currency(call: Call) -> None:
    result = await call("foreign")
    assert result["currency"] == "TWD"
    assert record(result["periods"], period="FY2025")["form"] == "20-F"
    assert record(result["values"], metric="revenue")["FY2025"] == 3_809_054_300_000


async def test_concept_history(call: Call) -> None:
    result = await call("concept")
    assert result["concept"] == "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment"
    assert result["unit"] == "USD"
    row = record(result["values"], period="FY2025")
    assert row["value"] == 12_715_000_000
    assert (row["accession"], row["filed"], row["version"]) == (APPLE_2025, "2025-10-31", 1)


@pytest.mark.parametrize(
    ("scenario", "net_sales", "concept"),
    [
        (
            "statement",
            [416_161_000_000, 391_035_000_000, 383_285_000_000],
            "RevenueFromContractWithCustomerExcludingAssessedTax",
        ),
        (
            "statement_from_2010",
            [65_225_000_000, 42_905_000_000, 37_491_000_000],
            "SalesRevenueNet",
        ),
    ],
)
async def test_statement_as_presented(
    call: Call, scenario: str, net_sales: list[int], concept: str
) -> None:
    result = await call(scenario)
    assert result["title"] == "CONSOLIDATED STATEMENTS OF OPERATIONS"
    first = result["values"]["rows"][0]
    assert first == ["Net sales", concept, *net_sales]


async def test_statement_list(call: Call) -> None:
    result = await call("statement_list")
    assert record(result["reports"], report=5)["title"] == "CONSOLIDATED BALANCE SHEETS"
    assert result["page"]["total"] == 70


async def test_breakdown_lists_axes(call: Call) -> None:
    axes = [row["axis"] for row in records((await call("segments"))["axes"])]
    assert "us-gaap:StatementBusinessSegmentsAxis" in axes
    assert "srt:ProductOrServiceAxis" in axes


async def test_breakdown_adds_up_to_the_total(call: Call) -> None:
    result = await call("revenue_by_product")
    by_member = {row["member"]: row["12m to 2025-09-27"] for row in records(result["values"])}
    assert by_member["iPhone"] == 209_586_000_000
    assert by_member["Products"] + by_member["Services"] == by_member["(total)"]
    assert by_member["(total)"] == 416_161_000_000


async def test_screen_companies(call: Call) -> None:
    result = await call("screen")
    rows = records(result["companies"])
    assert [row["ticker"] for row in rows] == ["WMT", "AMZN", "UNH", "AAPL", "CVS"]
    apple = record(result["companies"], ticker="AAPL")
    assert (apple["revenue"], apple["net_income"]) == (391_035_000_000, 93_736_000_000)
    assert apple["end"] == "2024-09-28"


async def test_a_screen_shows_the_balance_of_the_year_end(call: Call) -> None:
    """Of September 27, 2025 for Apple and January 25, 2026 for Nvidia, not of December."""
    result = await call("screen_of_balances")
    shown = [(r["ticker"], r["total_assets"], r["end"]) for r in records(result["companies"])]
    assert shown == [
        ("NVDA", 206_803_000_000, "2026-01-25"),
        ("AAPL", 359_241_000_000, "2025-09-27"),
    ]
    assert any("December 31" in warning for warning in result["warnings"])


async def test_a_screen_reads_profits_from_the_annual_report(call: Call) -> None:
    """FedEx's proxy statement tags its net income of $4,433 million as $4,433."""
    result = await call("screen_of_a_profit_in_a_proxy")
    fedex = record(result["companies"], ticker="FDX")
    assert fedex["net_income"] == 4_433_000_000
    assert fedex["accession"] == "0001048911-26-000105"
    assert "computed" not in fedex


async def test_a_screen_leaves_out_wrong_gross_profits(call: Call) -> None:
    """Cracker Barrel would lead with 69%: it tags its food as cost of revenue, not its staff."""
    result = await call("screen_of_gross_margins")
    assert {"META", "MSFT", "KO"} <= {row["ticker"] for row in records(result["companies"])}
    assert not [row for row in records(result["companies"]) if row["ticker"] == "CBRL"]


async def test_a_bank_has_lines_and_ratios_of_its_own(call: Call) -> None:
    result = await call("bank")
    values = result["values"]
    assert record(values, metric="deposits")["FY2025"] == 1_792_962_000
    assert record(values, metric="revenue")["FY2025"] == 74_615_000 + 7_114_000
    assert record(values, metric="return_on_assets")["FY2025"] == 0.0118
    assert result["concepts"]["revenue"] == "InterestIncomeExpenseNet + NoninterestIncome"


async def test_words_find_concepts(call: Call) -> None:
    result = await call("concepts_by_words")
    assert result["matches"]["rows"][0][0] == "us-gaap:InventoryNet"
    assert "values" not in result


async def test_a_screen_computes_fourth_quarters(call: Call) -> None:
    """Amazon's release of 2025-02-06: fourth-quarter net sales of $187.8 billion."""
    result = await call("screen_of_a_fourth_quarter")
    rows = records(result["companies"])
    assert [row["ticker"] for row in rows] == ["AMZN", "WMT", "AAPL", "UNH", "CVS"]
    amazon, apple = rows[0], rows[2]
    assert (amazon["revenue"], amazon["computed"]) == (187_792_000_000, "revenue")
    assert (apple["revenue"], apple["computed"]) == (124_300_000_000, "")
    assert amazon["eps_diluted"] is None
    assert any("`computed`" in warning for warning in result["warnings"])


async def test_peers_have_quarters_reported_only_since_the_start_of_the_year(call: Call) -> None:
    """The cash flow of a quarter: 111,482 in fiscal 2025 less 81,754 by June, for Apple."""
    result = await call("peers")
    apple = record(result["companies"], ticker="AAPL")
    assert apple["operating_cash_flow"] == 29_728_000_000
    assert apple["us-gaap:InventoryNet"] == 5_718_000_000
    assert apple["end"] == "2025-09-27"
    assert "operating_cash_flow" in apple["computed"]


async def test_a_ranking_that_would_mislead_is_refused(client: Client[Any]) -> None:
    with pytest.raises(ToolError, match="name up to 40 `companies`"):
        await client.call_tool(
            "screen_companies", {"metrics": ["free_cash_flow"], "period": "2025Q3"}
        )
