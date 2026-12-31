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


async def test_concept_history_tells_of_a_split(call: Call) -> None:
    result = await call("concept_before_a_split")
    before, after = (
        record(result["values"], period="FY2024", version=version)["value"] for version in (1, 2)
    )
    assert (before, after) == (11.93, 1.19)
    assert "split its stock 10-for-1" in result["warnings"][0]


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


async def test_a_heading_with_a_wrong_scale_is_seen_from_the_other_statements(call: Call) -> None:
    """The company has 116 million dollars, not the 116 billion that the page speaks of."""
    values = (await call("statement_in_a_wrong_scale"))["values"]
    assert record(values, line="Total assets")["Sep. 30, 2026 CAD ($)"] == 116_070_875


async def test_a_joint_report_gives_each_company_its_own_statement(call: Call) -> None:
    """Revenue of $192.5 million for American States Water, $139.9 of it from Golden State."""
    main, part = await call("joint_statement"), await call("subsidiary_statement")
    quarter = "3 Months Ended Sep. 30, 2026"
    revenue = [
        [row[quarter] for row in records(result["values"]) if row.get("concept") == "Revenues"]
        for result in (main, part)
    ]
    assert revenue == [[192_535_000], [139_916_000]]
    assert "For another's, pass the filing as its CIK" in main["warnings"][0]
    assert part["warnings"][0].endswith("The figures are those of Golden State Water CO.")


async def test_a_joint_statement_of_equity_has_a_column_for_each_company(call: Call) -> None:
    result = await call("subsidiary_equity")
    assert records(result["values"])[1] == {
        "line": "Beginning balances at Dec. 31, 2024",
        "concept": "StockholdersEquity",
        "Total": 805_833_000,
        "Common Stock Including Additional Paid in Capital": 413_797_000,
        "Retained Earnings": 392_036_000,
    }


async def test_a_breakdown_of_a_joint_report_is_of_the_company_named(call: Call) -> None:
    axes = (await call("subsidiary_breakdown"))["axes"]
    assert record(axes, axis="us-gaap:StatementBusinessSegmentsAxis")["members"] == "Water:"
    assert "dei:LegalEntityAxis" not in {row["axis"] for row in records(axes)}


async def test_a_subsidiary_does_not_get_the_figures_of_its_parent(call: Call) -> None:
    """The SEC's company facts show the parent's as its own: assets of $2,815 million."""
    result = await call("subsidiary")
    values = result["values"]
    assert record(values, metric="total_assets")["Q3 FY2026"] == 2_427_365_000
    assert record(values, metric="net_income")["Q3 FY2026"] == 33_910_000
    fourth = {"metric": "revenue, net_income", "period": "Q4 FY2025"}
    assert record(result["differences"], **fourth)["why"].startswith("computed")
    assert "reports jointly with AMERICAN STATES WATER CO" in result["warnings"][0]


async def test_a_report_without_xbrl_is_named(call: Call) -> None:
    assert (
        "nothing here is from it: 10-K 0002007855-25-000010"
        in ((await call("untagged_report"))["warnings"][0])
    )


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


async def test_an_empty_screen_tells_which_filter_is_too_strict(client: Client[Any]) -> None:
    asked = {
        "metrics": ["revenue"], "period": "2024",
        "filters": [{"metric": "revenue", "min": 6e11}, {"metric": "net_income", "min": 9e10}],
    }  # fmt: skip
    result = (await client.call_tool("screen_companies", asked)).structured_content
    assert result
    assert result["page"] == {"total": 0}
    assert any("lets through: revenue 2, net_income" in w for w in result["warnings"])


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


async def test_a_screen_gives_a_joint_report_to_its_main_company(call: Call) -> None:
    """The SEC's table has the assets of American States Water under its subsidiary."""
    (row,) = records((await call("screen_of_a_joint_report"))["companies"])
    assert (row["ticker"], row["cik"], row["total_assets"]) == ("AWR", "0001056903", 2_814_521_000)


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


@pytest.mark.parametrize(
    ("words", "in_the_us", "abroad"),
    [
        (
            "capital expenditures",
            "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment",
            "ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
        ),
        ("net income", "us-gaap:NetIncomeLoss", "ifrs-full:ProfitLossAttributableToOwnersOfParent"),
        ("EPS", "us-gaap:EarningsPerShareDiluted", "ifrs-full:DilutedEarningsLossPerShare"),
        ("total assets", "us-gaap:Assets", "ifrs-full:Assets"),
    ],
)
async def test_common_names_find_concepts_of_either_taxonomy(
    client: Client[Any], words: str, in_the_us: str, abroad: str
) -> None:
    for company, concept in (("AAPL", in_the_us), ("TSM", abroad)):
        result = await client.call_tool(
            "get_concept_history", {"company": company, "concept": words}
        )
        assert result.structured_content
        assert result.structured_content["matches"]["rows"][0][0] == concept


async def test_common_names_of_metrics(client: Client[Any]) -> None:
    asked = {"company": "AAPL", "metrics": ["net sales", "capex", "ROE", "EBITDA"], "periods": 1}
    result = (await client.call_tool("get_financials", asked)).structured_content
    assert result
    assert [row[0] for row in result["values"]["rows"]] == [
        "revenue", "operating_income", "depreciation_amortization", "capital_expenditure",
        "return_on_equity",
    ]  # fmt: skip
    assert result["warnings"] == [
        "'EBITDA' is not a metric: see operating_income, depreciation_amortization."
    ]


async def test_more_common_names_of_metrics(client: Client[Any]) -> None:
    asked = {"company": "AAPL", "metrics": ["opex", "R&D", "SG&A", "tax", "ocf"], "periods": 1}
    result = (await client.call_tool("get_financials", asked)).structured_content
    assert result
    assert {row[0] for row in result["values"]["rows"]} == {
        "operating_expenses", "research_and_development", "selling_general_admin", "income_tax",
        "operating_cash_flow",
    }  # fmt: skip


async def test_figures_from_before_a_merger_are_those_of_the_filer_it_replaced(call: Call) -> None:
    """The new Six Flags goes on with the accounts of Cedar Fair, not of the old Six Flags.

    It also filed the accounts of the old Six Flags, in an 8-K.
    """
    result = await call("after_a_merger")
    assert record(result["periods"], period="FY2023")["accession"] == "0000811532-24-000035"
    expected = {
        "revenue": (2_708_926_000, 1_798_668_000),
        "total_assets": (9_130_516_000, 2_240_533_000),
        "shareholders_equity": (2_041_863_000, -582_962_000),
    }
    for metric, figures in expected.items():
        row = record(result["values"], metric=metric)
        assert (row["FY2024"], row["FY2023"]) == figures, metric
    assert result["warnings"] == [
        "Figures filed before 2024-07-01 are from the reports of CEDAR FAIR L P (CIK 811532), "
        "whose accounts this company carries on."
    ]


async def test_common_names_in_a_breakdown(client: Client[Any]) -> None:
    """With or without an axis; by the words of the company's own label if need be."""
    regions = {"filing": APPLE_2025, "axis": "region", "concept": "net sales"}
    result = (await client.call_tool("get_breakdown", regions)).structured_content
    assert result
    assert {row["member"] for row in records(result["values"])} >= {"U.S.", "(total)"}
    axes = {"filing": APPLE_2025, "concept": "long-lived assets"}
    result = (await client.call_tool("get_breakdown", axes)).structured_content
    assert result
    assert [row["axis"] for row in records(result["axes"])] == ["srt:StatementGeographicalAxis"]


async def test_a_concept_left_behind_says_so(client: Client[Any]) -> None:
    """Apple used SalesRevenueNet until 2018; the plain word finds what it uses now."""
    asked = {"company": "AAPL", "concept": "us-gaap:SalesRevenueNet"}
    result = (await client.call_tool("get_concept_history", asked)).structured_content
    assert result
    assert any("no longer reports this concept" in warning for warning in result["warnings"])
    words = {"company": "AAPL", "concept": "revenues"}
    result = (await client.call_tool("get_concept_history", words)).structured_content
    assert result
    first = result["matches"]["rows"][0][0]
    assert first == "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"


async def test_a_screen_computes_fourth_quarters(call: Call) -> None:
    """Amazon's release of 2025-02-06: fourth-quarter net sales of $187.8 billion."""
    result = await call("screen_of_a_fourth_quarter")
    rows = records(result["companies"])
    assert [row["ticker"] for row in rows] == ["AMZN", "WMT", "AAPL", "UNH", "CVS"]
    amazon, apple = rows[0], rows[2]
    assert (amazon["revenue"], amazon["computed"]) == (187_792_000_000, "revenue")
    assert (apple["revenue"], apple["computed"]) == (124_300_000_000, None)
    assert amazon["eps_diluted"] is None
    assert any("`computed`" in warning for warning in result["warnings"])


async def test_figures_as_first_reported(call: Call) -> None:
    result = await call("as_first_reported")
    periods = records(result["periods"])
    assert [row["filed"][:4] for row in periods] == ["2025", "2024", "2023", "2022", "2021", "2020"]
    assert record(result["values"], metric="eps_diluted")["FY2020"] == 3.28


async def test_only_what_was_restated(call: Call) -> None:
    """The four-for-one split of August 2020."""
    result = await call("restated")
    values = [(row["period"], row["version"], row["value"]) for row in records(result["values"])]
    assert values == [
        ("Q3 FY2020", 2, 0.65), ("Q3 FY2020", 1, 2.58),
        ("Q2 FY2020", 2, 0.64), ("Q2 FY2020", 1, 2.55),
    ]  # fmt: skip


async def test_an_industry_is_ranked_apart(call: Call) -> None:
    """NVIDIA is in the recorded tables too, under another code."""
    (apple,) = records((await call("industry_screen"))["companies"])
    assert (apple["cik"], apple["industry"]) == ("0000320193", "Electronic Computers")
    assert apple["gross_margin"] == 0.4621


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
