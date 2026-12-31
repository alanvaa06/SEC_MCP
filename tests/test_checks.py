"""Figures that a user already has, checked against those reported."""

import json
import logging
import os
import sys
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from sec_filings_mcp.cli import set_up_logging
from sec_filings_mcp.config import Settings
from sec_filings_mcp.parse.concept_names import _ALSO_CALLED, metrics_called
from sec_filings_mcp.parse.facts import CompanyFacts
from sec_filings_mcp.parse.figures import Financials
from sec_filings_mcp.parse.identifiers import company_facts_url
from sec_filings_mcp.parse.metrics import BY_NAME, METRICS, RATIOS
from sec_filings_mcp.tools.checks import _Checker, is_adjusted
from tests.helpers import HEADERS, call_of, record, records, web
from tests.replay import Recordings, read_fixture
from tests.scenarios import APPLE_2024, APPLE_2025, SCENARIOS

CHARACTERS_PER_TOKEN = 4
VERDICTS = ("match", "rounded", "restated", "mismatch", "no_data")

Row = dict[str, Any]


def given(metric: str, period: str, value: str, **more: Any) -> Row:
    return {"metric": metric, "period": period, "value": value, **more}


async def check(
    client: Client[Any], company: str, *figures: Any, **arguments: Any
) -> dict[str, Any]:
    result = await client.call_tool(
        "check_figures", {"company": company, "figures": list(figures), **arguments}
    )
    assert isinstance(result.structured_content, dict)
    return result.structured_content


async def check_one(client: Client[Any], company: str, figure: Any, **arguments: Any) -> Row:
    result = await check(client, company, figure, **arguments)
    (row,) = records(result["checks"])
    assert result["counts"] == {name: int(name == row["verdict"]) for name in VERDICTS}
    return row


async def test_a_figure_as_filed(client: Client[Any]) -> None:
    """Net sales, as printed in the statement of operations of the fiscal 2025 10-K."""
    result = await check(
        client, "AAPL", given("revenue", "FY2025", "416,161", ref="B7"), scale="millions"
    )
    assert records(result["checks"]) == [
        {
            "ref": "B7",
            "metric": "revenue",
            "period": "FY2025",
            "given": "416,161",
            "reported": 416_161_000_000,
            "unit": "USD",
            "verdict": "match",
            "accession": APPLE_2025,
        }
    ]
    assert records(result["filings"]) == [
        {"accession": APPLE_2025, "form": "10-K", "filed": "2025-10-31"}
    ]
    assert result["company"]["cik"] == "0000320193"
    assert result["currency"] == "USD"
    assert result["concepts"] == {"revenue": "RevenueFromContractWithCustomerExcludingAssessedTax"}
    assert "warnings" not in result


@pytest.mark.parametrize(
    ("value", "scale", "verdict"),
    [
        ("416.2", "billions", "rounded"),
        ("416", "billions", "rounded"),
        ("417", "billions", "mismatch"),
        ("416.1", "billions", "mismatch"),
        ("416161000000", "units", "match"),
        ("$416,161", "millions", "match"),
        ("4.16161E+11", "units", "match"),
        ("416,161.0", "millions", "match"),
    ],
)
async def test_the_digits_written_set_the_rounding(
    client: Client[Any], value: str, scale: str, verdict: str
) -> None:
    row = await check_one(client, "AAPL", given("revenue", "FY2025", value), scale=scale)
    assert row["verdict"] == verdict
    assert row["reported"] == 416_161_000_000
    assert row["given"] == value


async def test_a_mismatch_says_by_how_much(client: Client[Any]) -> None:
    high = await check_one(client, "AAPL", given("revenue", "FY2025", "417"), scale="billions")
    assert high["note"] == "0.2% above"
    low = await check_one(client, "AAPL", given("revenue", "FY2025", "400"), scale="billions")
    assert low["note"] == "3.88% below"


@pytest.mark.parametrize(
    ("value", "scale", "hint"),
    [
        ("416,161", "thousands", "1,000 times too small: agrees in millions"),
        ("416,161", "units", "1,000,000 times too small: agrees in millions"),
        ("416,161", "billions", "1,000 times too large: agrees in millions"),
        ("416.2", "millions", "1,000 times too small: agrees in billions"),
        ("(416,161)", "millions", "agrees with the opposite sign"),
        ("(416,161)", "thousands", "agrees with the opposite sign and in millions"),
        ("391,035", "millions", "agrees with FY2024"),
        ("102,466", "millions", "agrees with Q4 FY2025"),
        ("383.3", "billions", "agrees with FY2023"),
    ],
)
async def test_a_hint_never_changes_the_verdict(
    client: Client[Any], value: str, scale: str, hint: str
) -> None:
    row = await check_one(client, "AAPL", given("revenue", "FY2025", value), scale=scale)
    assert row["verdict"] == "mismatch"
    assert row["note"].endswith(f"; {hint}")
    assert row["reported"] == 416_161_000_000


@pytest.mark.parametrize(
    ("company", "scale", "figure", "hint"),
    [
        (
            "WMT", "millions", given("total equity", "FY2025", "97,421"),
            "another concept: StockholdersEquityIncludingPortionAttributableToNoncontrolling",
        ),
        ("AAPL", "millions", given("Gross margin", "FY2025", "195,201"),
         "agrees with gross_profit: gross_margin is a ratio"),
        ("FDX", "millions", given("total_assets", "FY2015", "36,531"),
         "agrees with 0001193125-16-650267, which later filings changed"),
        ("AAPL", "millions", given("free_cash_flow", "FY2025", "1"), "may define it otherwise"),
        ("NVDA", "thousands", given("total_liabilities", "FY2015", "2,783,387"), "is rounded"),
    ],
)  # fmt: skip
async def test_a_true_figure_of_another_kind_is_explained(
    client: Client[Any], company: str, scale: str, figure: Row, hint: str
) -> None:
    row = await check_one(client, company, figure, scale=scale)
    assert row["verdict"] == "mismatch"
    assert hint in row["note"]


async def test_the_percentage_of_an_absurd_figure_stays_short(client: Client[Any]) -> None:
    row = await check_one(client, "AAPL", given("revenue", "FY2025", "9.99E+99"))
    assert row["note"] == "over 1,000,000% above"


async def test_a_quarter_mistaken_for_the_year_to_date(client: Client[Any]) -> None:
    """Nine months of 2025 were $313,695 million; the third quarter alone was $94,036 million."""
    result = await check(
        client,
        "AAPL",
        given("revenue", "Q3 FY2025", "313,695"),
        given("revenue", "Q3 FY2025", "94,036"),
        given("revenue", "TTM Q3 FY2025", "408,625"),
        given("revenue", "Q4 FY2025", "416,161"),
        scale="millions",
    )
    to_date, quarter, trailing, year = records(result["checks"])
    assert to_date["verdict"] == "mismatch"
    assert "agrees with the nine months to 2025-06-28" in to_date["note"]
    assert (quarter["verdict"], quarter["reported"]) == ("match", 94_036_000_000)
    assert (trailing["verdict"], trailing["reported"]) == ("match", 408_625_000_000)
    assert trailing["note"].startswith("computed: last fiscal year plus this year to date")
    assert "agrees with FY2025" in year["note"]
    assert result["counts"]["mismatch"] == 2


async def test_a_coincidence_of_few_digits_is_no_hint(client: Client[Any]) -> None:
    """In billions, 390 rounds no other year; 0.4 trillion would round several."""
    row = await check_one(client, "AAPL", given("revenue", "FY2025", "4E+11"))
    assert row["verdict"] == "rounded"
    row = await check_one(client, "AAPL", given("revenue", "FY2020", "3.9E+11"))
    assert row["verdict"] == "mismatch"
    assert "agrees" not in row["note"]


async def test_a_split_restates_earnings_per_share(client: Client[Any]) -> None:
    figure = given("eps_diluted", "FY2024", "11.93")
    result = await check(client, "NVDA", figure)
    (row,) = records(result["checks"])
    assert row["verdict"] == "restated"
    assert (row["reported"], row["unit"]) == (1.19, "USD/shares")
    assert row["accession"] == "0001045810-25-000023"
    assert "first reported 11.93 in 0001045810-24-000029" in row["note"]
    assert "10-for-1 split" in row["note"]
    cited = {row["accession"]: row["filed"] for row in records(result["filings"])}
    assert cited == {"0001045810-25-000023": "2025-02-26", "0001045810-24-000029": "2024-02-21"}

    then = await check_one(client, "NVDA", figure, as_of="2024-03-31")
    assert (then["verdict"], then["reported"]) == ("match", 11.93)
    assert then["accession"] == "0001045810-24-000029"

    now = await check_one(client, "NVDA", given("eps_diluted", "FY2024", "1.19"))
    assert now["verdict"] == "match"


async def test_a_figure_already_adjusted_for_a_split(client: Client[Any]) -> None:
    """No filing has restated fiscal 2022 since the split: it still says $3.85."""
    result = await check(
        client, "NVDA", given("eps_diluted", "FY2022", "0.385"),
        given("shares_diluted", "FY2022", "25,350", scale="millions"),
    )  # fmt: skip
    for row in records(result["checks"]):
        assert row["verdict"] == "mismatch"
        assert row["note"].endswith("; agrees once adjusted for the 10-for-1 split")
    assert any("10-for-1 split" in warning for warning in result["warnings"])


async def test_restatements_that_are_no_split(client: Client[Any]) -> None:
    """In 2010 Apple restated 2009 for new rules on revenue; in 2018, 2017's restricted cash."""
    result = await check(
        client,
        "AAPL",
        given("revenue", "FY2009", "36,537"),
        given("revenue", "FY2009", "42,905"),
        given("revenue", "FY2009", "36.5", scale="billions"),
        given("operating_cash_flow", "FY2017", "63,598"),
        given("free_cash_flow", "FY2017", "51,147"),
        scale="millions",
    )
    first, latest, rounded, cash, free = records(result["checks"])
    assert first["verdict"] == "restated"
    assert (first["reported"], first["accession"]) == (42_905_000_000, "0001193125-10-012091")
    assert "first reported 36,537,000,000 in 0001193125-09-214859" in first["note"]
    assert "split" not in first["note"]
    assert latest["verdict"] == "match"
    assert rounded["verdict"] == "restated"
    assert "first reported 36,537,000,000" in rounded["note"]
    assert (cash["verdict"], cash["reported"]) == ("restated", 64_225_000_000)
    assert "63,598,000,000 in 0000320193-17-000070" in cash["note"]
    assert (free["verdict"], free["reported"]) == ("restated", 51_774_000_000)
    forms = {row["accession"]: row["form"] for row in records(result["filings"])}
    assert forms["0001193125-10-012091"] == "10-K/A"
    assert forms["0001193125-09-214859"] == "10-K"


@pytest.mark.parametrize(
    ("company", "scale", "metric", "period", "value", "accession"),
    [
        # Apple tagged these cash flows with another concept from its next report on.
        ("AAPL", "millions", "operating_cash_flow", "Q1 FY2017", "27,056", "0001628280-17-000717"),
        ("AAPL", "millions", "free_cash_flow", "Q1 FY2017", "23,722", "0001628280-17-000717"),
        ("AAPL", "millions", "operating_cash_flow", "FY2016", "65,824", "0001628280-16-020309"),
        ("AMZN", "millions", "debt_repaid", "FY2019", "2,684", "0001018724-20-000004"),
        ("AMZN", "millions", "free_cash_flow", "FY2017", "6,479", "0001018724-18-000005"),
        ("NVDA", "thousands", "total_liabilities", "FY2015", "2,783,386", "0001045810-15-000036"),
    ],
)
async def test_what_was_first_reported_is_what_the_first_report_said(
    client: Client[Any], company: str, scale: str, metric: str, period: str, value: str,
    accession: str,
) -> None:  # fmt: skip
    result = await check(client, company, given(metric, period, value), scale=scale)
    (row,) = records(result["checks"])
    assert row["verdict"] == "restated"
    assert f" in {accession}" in row["note"]
    assert row["accession"] != accession
    assert accession in {one["accession"] for one in records(result["filings"])}
    if metric == "total_liabilities":
        assert row["note"].endswith("a later filing rounds it")


@pytest.mark.parametrize("cik", ["0000320193", "0001018724", "0001045810", "0001048911"])
def test_what_was_in_force_then_is_known_today(cik: str) -> None:
    """Each figure of an annual report, as it stood that day, is a match or restated today."""
    facts = CompanyFacts(json.loads(read_fixture(company_facts_url(cik))))
    today = Financials(facts)
    checked = 0
    for column in today.columns("annual", 8)[1:]:
        filed = min(
            fact.source.filed
            for concept in ("us-gaap:Assets", "us-gaap:NetIncomeLoss")
            for fact in facts.concepts[concept].facts("USD")
            if fact.period.end == column.end
        )
        then = Financials(facts.until(filed))
        figures = [
            given(metric.name, column.label, f"{Decimal(str(figure.value)):f}")
            for metric in METRICS
            if (figure := then.figure(metric, column)) and today.figure(metric, column)
        ]
        checker = _Checker(facts, "units")
        verdicts = {(row["metric"], checker.check(row)["verdict"]) for row in figures}
        assert {verdict for _, verdict in verdicts} <= {"match", "restated"}, verdicts
        checked += len(figures)
    assert checked > 150


async def test_before_a_restatement_the_first_figure_is_the_one_in_force(
    client: Client[Any],
) -> None:
    row = await check_one(
        client, "AAPL", given("revenue", "FY2009", "36,537"), scale="millions", as_of="2009-12-31"
    )
    assert row["verdict"] == "match"


@pytest.mark.parametrize("company", ["AAPL", "NVDA", "TSM", "1618921"])
async def test_agrees_with_get_financials(client: Client[Any], company: str) -> None:
    """Every value it gives is a match, or rounds a ratio, and never needs a word of excuse."""
    arguments = {"company": company, "metrics": ["all"], "periods": 4}
    found = await client.call_tool("get_financials", arguments)
    assert isinstance(found.structured_content, dict)
    _, _, *labels = found.structured_content["values"]["columns"]
    figures = [
        given(metric, label, f"{Decimal(str(value)):f}")
        for metric, _, *values in found.structured_content["values"]["rows"]
        for label, value in zip(labels, values, strict=True)
        if value is not None
    ]
    assert len(figures) > 100
    for start in range(0, len(figures), 50):
        result = await check(client, company, *figures[start : start + 50])
        for row in records(result["checks"]):
            expected = {"match", "rounded"} if row["metric"] in RATIOS else {"match"}
            assert row["verdict"] in expected, row


async def test_a_wrong_sign_in_a_filing_is_no_restatement(client: Client[Any]) -> None:
    """Walmart's report on fiscal 2011 tagged the taxes it paid as negative."""
    row = await check_one(client, "WMT", given("income_tax", "FY2011", "-7,579"), scale="millions")
    assert (row["verdict"], row["reported"]) == ("restated", 7_579_000_000)
    assert row["note"].endswith("one of the two filings has the wrong sign")


async def test_two_readings_of_one_filing_are_no_restatement(client: Client[Any]) -> None:
    """The notes that NVIDIA had moved to current liabilities: the same 10-K says both."""
    row = await check_one(
        client, "NVDA", given("long_term_debt", "FY2016", "1,413"), scale="millions"
    )
    assert (row["verdict"], row["reported"]) == ("mismatch", 0)
    assert "%" not in row["note"]


async def test_a_foreign_company_in_its_own_currency(client: Client[Any]) -> None:
    result = await check(
        client,
        "TSM",
        given("revenue", "FY2024", "2,894,307.7"),
        given("revenue", "FY2024", "NT$2,894.3", scale="billions"),
        given("eps_diluted", "FY2024", "44.67"),
        given("revenue", "FY2024", "US$90.1", scale="billions"),
        given("revenue", "Q3 FY2024", "759.7", scale="billions"),
        scale="millions",
    )
    assert result["currency"] == "TWD"
    exact, rounded, per_share, dollars, quarter = records(result["checks"])
    assert (exact["verdict"], exact["unit"]) == ("match", "TWD")
    assert exact["reported"] == 2_894_307_700_000
    assert rounded["verdict"] == "rounded"
    assert (per_share["verdict"], per_share["unit"]) == ("match", "TWD/shares")
    assert dollars["verdict"] == "no_data"
    assert "TWD" in dollars["note"]
    assert dollars["reported"] is None
    assert quarter["verdict"] == "no_data"
    assert "6-K" in quarter["note"]


async def test_ratios_ignore_the_scale(client: Client[Any]) -> None:
    """Gross margin: 195,201 of 416,161 is 46.905%."""
    result = await check(
        client,
        "AAPL",
        given("gross_margin", "FY2025", "46.9%"),
        given("gross_margin", "FY2025", "0.469"),
        given("gross_margin", "FY2025", "46.9"),
        given("gross_margin", "FY2025", "30.5%"),
        given("current_ratio", "FY2025", "0.89x"),
        given("revenue", "FY2025", "46.9%"),
        given("net_margin", "FY2024", "(23.97)%"),
        scale="millions",
    )
    percent, fraction, bare, wrong, multiple, amount, sign = records(result["checks"])
    assert percent["verdict"] == fraction["verdict"] == multiple["verdict"] == "rounded"
    assert percent["unit"] == "ratio"
    assert percent["reported"] == pytest.approx(195_201 / 416_161, abs=1e-6)
    assert percent["accession"] == APPLE_2025
    assert bare["verdict"] == "mismatch"
    assert bare["note"].endswith("; agrees as a percentage: 46.9%")
    assert wrong["verdict"] == "mismatch"
    assert "agrees" not in wrong["note"]
    assert (amount["verdict"], amount["reported"]) == ("no_data", None)
    assert sign["verdict"] == "mismatch"
    assert "opposite sign" in sign["note"]
    assert result["concepts"]["gross_margin"] == "gross_profit / revenue"
    assert result["concepts"]["gross_profit"] == "GrossProfit"


async def test_negatives(client: Client[Any]) -> None:
    result = await check(
        client,
        "AAPL",
        given("financing_cash_flow", "FY2025", "(120,686)"),
        given("financing_cash_flow", "FY2025", "-120.7", scale="billions"),
        given("financing_cash_flow", "FY2025", "120,686"),
        given("capital_expenditure", "FY2025", "(12,715)"),
        scale="millions",
    )
    brackets, minus, positive, payment = records(result["checks"])
    assert (brackets["verdict"], brackets["reported"]) == ("match", -120_686_000_000)
    assert minus["verdict"] == "rounded"
    assert positive["verdict"] == "mismatch"
    assert positive["note"].endswith("; agrees with the opposite sign")
    assert payment["verdict"] == "mismatch"
    assert payment["note"].endswith(
        "; agrees with the opposite sign: costs and payments are positive here"
    )


async def test_rows_that_cannot_be_checked_do_not_stop_the_others(client: Client[Any]) -> None:
    result = await check(
        client,
        "AAPL",
        given("revenue", "FY2025", "416,161", ref="1"),
        given("zebra stripes", "FY2025", "1", ref="2"),
        given("adjusted EBITDA", "FY2025", "144,748", ref="3"),
        given("revenue", "FY1985", "1,918", ref="4"),
        given("net income", "FY2025", "112,010", ref="5"),
        given("EPS", "FY2025", "7.46", ref="6"),
        given("revenue", "the year 2025", "416,161", ref="7"),
        given("revenue", "FY2025", "416.161,00", ref="8"),
        given("revenue", "2025-09-30", "416,161", ref="9"),
        given("eps_diluted", "FY2025", "7.46", ref="10"),
        given("eps_diluted", "Q4 FY2025", "1.85", ref="11"),
        given("premiums_earned", "FY2025", "5", ref="12"),
        scale="millions",
    )
    rows = records(result["checks"])
    assert [row["ref"] for row in rows] == [str(number) for number in range(1, 13)]
    notes = {row["ref"]: row["note"] for row in rows if row["verdict"] == "no_data"}
    assert {row["ref"] for row in rows if row["verdict"] == "match"} == {"1", "5", "10"}
    assert set(notes) == {"2", "3", "4", "6", "7", "8", "9", "11", "12"}
    assert "get_concept_history" in notes["2"]
    assert "adjusted" in notes["3"]
    assert "list_filings" in notes["3"]
    assert "operating_income" not in notes["3"]
    assert "FY2007" in notes["4"] or "FY2009" in notes["4"]
    assert "eps_diluted, eps_basic" in notes["6"]
    assert "Q3 FY2025" in notes["7"]
    assert "1,234.56" in notes["8"]
    assert "2025-09-27" in notes["9"]
    assert "FY2025" in notes["11"]
    assert "get_statement" in notes["12"]
    assert result["counts"] == {
        "match": 3, "rounded": 0, "restated": 0, "mismatch": 0, "no_data": 9
    }  # fmt: skip
    for row in rows:
        assert (row["reported"] is None) == (row["verdict"] == "no_data")
    assert record(result["checks"], ref="5")["metric"] == "net_income"
    (names,) = [text for text in result["warnings"] if "free_cash_flow" in text]
    assert "gross_margin" in names


@pytest.mark.parametrize(
    ("figure", "advice"),
    [
        ({"metric": "revenue", "period": "FY2025", "value": 416161}, "`value` must be text"),
        ({"metric": "revenue", "period": 2025, "value": "1"}, "`period` must be text"),
        ({"metric": "revenue", "value": "1"}, "`period` is missing"),
        (given("revenue", "FY2025", "1", currency="EUR"), "no field `currency`"),
        (given("revenue", "FY2025", "1", scale="trillions"), "billions"),
        (given("revenue", "FY2025", "1" * 200), "`value` is over"),
        (given("r" * 500, "FY2025", "1"), "`metric` is over"),
        (given("revenue", "FY2025", "1", ref="r" * 500), "`ref` is over"),
        ("revenue FY2025 416,161", "metric, period and value"),
        (None, "metric, period and value"),
    ],
)
async def test_a_malformed_row_is_only_that_row(
    client: Client[Any], figure: Any, advice: str
) -> None:
    good = given("revenue", "FY2025", "416,161", scale="millions")
    result = await check(client, "AAPL", figure, good)
    bad, fine = records(result["checks"])
    assert bad["verdict"] == "no_data"
    assert advice in bad["note"]
    assert fine["verdict"] == "match"
    assert len(json.dumps(bad)) < 500


@pytest.mark.parametrize("field", ["ref", "metric", "period", "value"])
async def test_half_an_emoji_is_only_that_row(client: Client[Any], field: str) -> None:
    broken = given("revenue", "FY2025", "1", ref="B7") | {field: "x\ud83d"}
    good = given("revenue", "FY2025", "416,161")
    text = json.dumps([broken, good])
    result = await client.call_tool(
        "check_figures", {"company": "AAPL", "scale": "millions", "figures": text}
    )
    assert isinstance(result.structured_content, dict)
    rows = records(result.structured_content["checks"])
    assert rows[0]["given" if field == "value" else field].startswith("x")
    assert rows[1]["verdict"] == "match"


async def test_a_day_that_closes_a_year_means_the_year(client: Client[Any]) -> None:
    result = await check(
        client,
        "AAPL",
        given("revenue", "2025-09-27", "416,161"),
        given("total_assets", "2025-09-27", "359,241"),
        given("revenue", "2025-06-28", "94,036"),
        given("revenue", "q3 fy2025", "94,036"),
        scale="millions",
    )
    rows = records(result["checks"])
    assert [row["verdict"] for row in rows] == ["match"] * 4
    assert [row["period"] for row in rows] == ["FY2025", "FY2025", "Q3 FY2025", "Q3 FY2025"]


async def test_a_computed_figure_names_every_filing(client: Client[Any]) -> None:
    result = await check(client, "AAPL", given("revenue", "Q4 FY2025", "102,466"), scale="millions")
    (row,) = records(result["checks"])
    assert (row["verdict"], row["accession"]) == ("match", APPLE_2025)
    assert "computed: year to date minus" in row["note"]
    assert "0000320193-25-000073" in row["note"]
    assert {one["accession"] for one in records(result["filings"])} == {
        APPLE_2025, "0000320193-25-000073"
    }  # fmt: skip


async def test_its_own_scale_replaces_the_general_one(client: Client[Any]) -> None:
    result = await check(
        client,
        "AAPL",
        given("revenue", "FY2024", "391.0", scale="billions"),
        given("shares_diluted", "FY2024", "15,408,095", scale="thousands"),
        given("eps_diluted", "FY2024", "6.08", scale="billions"),
        given("net_income", "FY2024", "93,736"),
        scale="millions",
    )
    assert [row["verdict"] for row in records(result["checks"])] == [
        "rounded", "match", "match", "match"
    ]  # fmt: skip
    assert [row["accession"] for row in records(result["filings"])] == [APPLE_2024]


async def test_a_row_number_is_a_reference(client: Client[Any]) -> None:
    row = await check_one(client, "AAPL", given("eps_diluted", "FY2025", "7.46", ref=12))
    assert (row["ref"], row["verdict"]) == ("12", "match")


async def test_units_are_the_default_scale(client: Client[Any]) -> None:
    row = await check_one(client, "AAPL", given("revenue", "FY2025", "416161000000"))
    assert row["verdict"] == "match"


async def test_a_list_written_as_text(client: Client[Any]) -> None:
    """Some clients send lists as JSON inside a string."""
    result = await client.call_tool(
        "check_figures",
        {
            "company": "AAPL",
            "figures": json.dumps([given("revenue", "FY2025", "416,161")]),
            "scale": "millions",
        },
    )
    assert isinstance(result.structured_content, dict)
    assert result.structured_content["counts"]["match"] == 1


@pytest.mark.parametrize("figures", [[], [given("revenue", "FY2025", "1")] * 51])
async def test_from_one_to_fifty(client: Client[Any], figures: list[Row]) -> None:
    result = await client.call_tool(
        "check_figures", {"company": "AAPL", "figures": figures}, raise_on_error=False
    )
    assert result.is_error
    assert "figures" in str(result.content)


async def test_no_common_name_is_taken_for_an_adjusted_figure() -> None:
    named = [name for names in _ALSO_CALLED.values() for name in names.split(", ")]
    for name in (*BY_NAME, *RATIOS, *named):
        assert not is_adjusted(name), name


@pytest.mark.parametrize(
    "name",
    [
        "adjusted EBITDA", "adjusted_ebitda", "Adj. EPS", "non-GAAP EPS", "Non GAAP net income",
        "underlying profit", "core earnings", "normalized EPS", "pro forma revenue",
        "organic revenue", "recurring revenue", "revenue ex-TAC", "revenue excluding fuel",
        "constant currency revenue", "EBITDA ajustado", "utilidad recurrente",
    ],
)  # fmt: skip
async def test_adjusted_figures_are_never_checked(client: Client[Any], name: str) -> None:
    row = await check_one(client, "AAPL", given(name, "FY2025", "1"))
    assert row["verdict"] == "no_data"
    assert "adjusted" in row["note"]


@pytest.mark.parametrize(
    ("name", "metric"),
    [
        ("Losses and loss adjustment expenses", "claims_incurred"),
        ("Long-term debt, excluding current portion", "long_term_debt"),
        ("Total shareholders' equity", "shareholders_equity"),
        ("Total net sales", "revenue"),
        ("Op. margin", "operating_margin"),
    ],
)
def test_lines_of_a_statement_are_not_taken_for_adjusted(name: str, metric: str) -> None:
    assert not is_adjusted(name)
    assert metrics_called(name) == (metric,)


async def test_fifty_figures_stay_small(client: Client[Any]) -> None:
    tool, arguments = SCENARIOS["checked_fifty"]
    assert len(arguments["figures"]) == 50
    result = await client.call_tool(tool, arguments)
    assert isinstance(result.structured_content, dict)
    assert len(result.structured_content["checks"]["rows"]) == 50
    assert set(result.structured_content["counts"].values()) == {50, 0}
    assert _tokens(result.structured_content) < 5_000


@pytest.mark.parametrize(
    "kind",
    ["unknown", "restated", "computed", "trailing", "absurd", "hinted", "no_gap", "metrics"],
)
async def test_the_longest_answers_stay_small(client: Client[Any], kind: str) -> None:
    """Fifty rows, each with the longest note of its kind and the longest reference."""
    company, figures = "AAPL", list[Row]()
    if kind == "unknown":
        figures = [given(f"{n:02} {'zebra stripes ' * 4}"[:50], "TTM Q4 FY2025", "1" * 25)
                   for n in range(50)]  # fmt: skip
    elif kind == "restated":
        company = "NVDA"
        figures = [given("eps_diluted", "FY2024", "11.93") for _ in range(50)]
    elif kind in {"computed", "trailing", "absurd"}:
        prefix = "" if kind == "computed" else "TTM "
        quarters = [f"{prefix}Q{q} FY{y}" for y in range(2010, 2027) for q in (4, 3, 2)]
        name, value = "operating_cash_flow", "1"
        if kind == "absurd":
            name, value = "free_cash_flow", "9.9999999999999999999E+99"
        figures = [given(name, one, value) for one in quarters[:50]]
    elif kind == "hinted":
        years = [2024, 2023, 2022, 2021, 2020]
        figures = [given("capital_expenditure", f"FY{y}", "(12,715)") for y in years] * 10
    elif kind == "no_gap":
        company = "NVDA"
        quarters = [f"{t}Q{q} FY{y}" for y in range(2016, 2026) for q in (1, 2, 3) for t in ("",)]
        figures = [given("eps_diluted", f"TTM {one}", "1") for one in quarters]
        figures += [given("shares_diluted", f"TTM {one}", "1") for one in quarters]
        figures = figures[:50]
    else:
        names = [*BY_NAME, *RATIOS][:50]
        figures = [given(name, "FY2025", "(1,234.5)") for name in names]
    for number, figure in enumerate(figures):
        figure["ref"] = f"Income statement 2025!$AB${number:03}"[:30]
    result = await check(client, company, *figures, scale="millions")
    assert len(result["checks"]["rows"]) == 50
    assert _tokens(result) < 5_000, result["counts"]


def _tokens(result: Any) -> float:
    return len(json.dumps(result)) / CHARACTERS_PER_TOKEN


async def test_the_definition_stays_small(client: Client[Any]) -> None:
    (tool,) = [one for one in await client.list_tools() if one.name == "check_figures"]
    shown = {"n": tool.name, "d": tool.description, "i": tool.input_schema}
    assert _tokens(shown) <= 500
    row = tool.input_schema["properties"]["figures"]["items"]
    assert set(row["required"]) == {"metric", "period", "value"}
    assert row["properties"]["value"]["type"] == "string"


SECRET = given("secret-metric", "FY2025", "918,273.645", ref="secret-cell")


@pytest.fixture
def debugging() -> Iterator[None]:
    """Log all that the command line logs with `--log-level debug`."""
    loggers = [logging.getLogger(name) for name in list(logging.root.manager.loggerDict)]
    before = [(logger, logger.level, logger.propagate) for logger in loggers]
    for logger in loggers:
        logger.setLevel(logging.NOTSET)
        logger.propagate = True
    set_up_logging("debug")
    yield
    for logger, level, propagates in before:
        logger.setLevel(level)
        logger.propagate = propagates


async def test_figures_of_the_user_are_not_logged(
    client: Client[Any], debugging: None, caplog: pytest.LogCaptureFixture, settings: Settings
) -> None:
    """Neither those checked, nor those refused with the whole call."""
    caplog.set_level(logging.DEBUG)
    known = SECRET | {"metric": "revenue"}
    result = await check(client, "AAPL", known, SECRET, 918273.645, scale="millions")
    assert result["counts"]["mismatch"] == 1
    for figures in ([SECRET] * 51, SECRET, 918273.645):
        refused = await client.call_tool(
            "check_figures", {"company": "AAPL", "figures": figures}, raise_on_error=False
        )
        assert refused.is_error
    # The client logs too, but it is not ours.
    logged = "\n".join(
        f"{one.getMessage()} {one.exc_text or ''}"
        for one in caplog.records
        if not one.name.startswith(("mcp.client", "fastmcp.client"))
    )
    assert "Invalid arguments for tool 'check_figures'" in logged
    assert "secret" not in logged
    assert "273" not in logged
    kept = b"".join(path.read_bytes() for path in settings.cache_dir.rglob("*") if path.is_file())
    assert kept
    assert b"secret-" not in kept
    assert b"918,273" not in kept


@pytest.mark.usefixtures("debugging", "recorded_day")
async def test_nor_over_http(
    settings: Settings, recordings: Recordings, caplog: pytest.LogCaptureFixture
) -> None:
    """Clients of the protocol before 2026 get events, which the library logs one by one."""
    caplog.set_level(logging.DEBUG)
    figures = [SECRET | {"metric": "revenue"}]
    older = HEADERS | {"mcp-protocol-version": "2025-06-18"}
    answers = list[httpx2.Response]()
    async with web(settings, recordings) as http:
        for body in (
            call_of("check_figures", {"company": "AAPL", "figures": figures}),
            call_of("check_figures", {"company": "AAPL", "figures": figures * 51}),
            call_of("check_figures", {"company": "AAPL"}) | {"method": figures},
        ):
            answers.append(await http.post("/mcp", json=body, headers=older))
    checked, refused, malformed = answers
    assert checked.headers["content-type"].startswith("text/event-stream")
    assert "secret-cell" in checked.text
    assert "at most 50 items" in refused.text
    assert malformed.status_code == 400
    logged = "\n".join(f"{one.getMessage()} {one.exc_text or ''}" for one in caplog.records)
    assert "Invalid arguments for tool 'check_figures'" in logged
    assert "secret" not in logged


async def test_nor_by_the_server_that_users_start(tmp_path: Path) -> None:
    env = os.environ | {
        "SEC_USER_AGENT": "Test Suite test@example.com",
        "SEC_MCP_CACHE_DIR": str(tmp_path / "cache"),
        "COLUMNS": "10000",
    }
    log = tmp_path / "log"
    command = ["-m", "sec_filings_mcp", "--log-level", "debug"]
    async with Client(StdioTransport(sys.executable, command, env=env, log_file=log)) as client:
        result = await client.call_tool(
            "check_figures", {"company": "AAPL", "figures": [SECRET] * 51}, raise_on_error=False
        )
    assert result.is_error
    assert "Invalid arguments for tool 'check_figures'" in log.read_text()
    assert "secret" not in log.read_text()


async def test_the_comparison_is_exact(client: Client[Any]) -> None:
    """A float has no 0.1, and would put half of the last digit on either side."""
    row = await check_one(client, "AAPL", given("eps_diluted", "FY2025", "7.460000000000000001"))
    assert row["verdict"] == "mismatch"
    assert Decimal(str(row["reported"])) == Decimal("7.46")
