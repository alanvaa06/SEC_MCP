"""Insiders, large owners, 13F managers, funds and pay, through an MCP client."""

from datetime import date
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from sec_filings_mcp.edgar import institutions
from tests.conftest import Call
from tests.helpers import record, records

APPLE_CUSIP = "037833100"


async def test_insider_trades(call: Call) -> None:
    result = await call("insider_trades")
    (sales,) = records(result["totals"])
    assert sales == {
        "action": "sale",
        "insiders": 8,
        "trades": 42,
        "shares": 503_642,
        "value": 171_862_146.75,
    }
    trade = record(result["rows"], accession="0001140361-26-047716")
    assert (trade["shares"], trade["price"]) == (-2398, 350.37)
    assert trade["planned"] is True


async def test_trades_of_a_day_are_one_row(call: Call) -> None:
    result = await call("insider_trades")
    rows = records(result["rows"])
    assert sum(row["trades"] or 1 for row in rows) == 42
    assert round(sum(row["value"] for row in rows), 2) == -171_862_146.75
    keys = [(row["accession"], row["date"], row["security"], row.get("held")) for row in rows]
    assert len(keys) == len(set(keys))


async def test_depositary_shares_and_purchase_plans_have_their_own_totals(call: Call) -> None:
    """At TSMC a depositary share stands for five ordinary ones, and costs five times as much."""
    result = await call("insiders_abroad")
    totals = {(row.get("how"), row.get("ads")): row for row in records(result["totals"])}
    assert set(totals) == {(None, None), (None, True), ("purchase plan", None)}
    assert (totals[None, True]["shares"], totals[None, True]["value"]) == (300, 107_700)
    assert (totals[None, None]["shares"], totals[None, None]["value"]) == (2000, 127_310)


async def test_all_transactions_include_awards_and_taxes(call: Call) -> None:
    actions = {row["action"] for row in records((await call("all_insider_transactions"))["rows"])}
    assert "sale" in actions
    assert len(actions) > 2


async def test_holdings_are_the_newest_of_each_kind(call: Call) -> None:
    result = await call("insider_holdings")
    direct, by_spouse = (
        row for row in records(result["rows"]) if row["insider"] == "LEVINSON ARTHUR D"
    )
    assert (direct["shares"], by_spouse["shares"], by_spouse["held"]) == (
        3559576,
        56000,
        "By Spouse",
    )
    grants = record(result["rows"], insider="Borders Ben", derivative=True)
    assert (grants["shares"], grants["accounts"]) == (4413, 4)
    assert any("may hold others" in warning for warning in result["warnings"])


async def test_planned_sales_point_out_a_mistyped_value(call: Call) -> None:
    """The notice says that 218,078 shares are worth $3,329,584: about 15 dollars each."""
    result = await call("planned_sales")
    odd = record(result["rows"], accession="0001959173-26-007235")
    assert (odd["shares"], odd["value"]) == (218_078, 3_329_584)
    (warning,) = [text for text in result["warnings"] if "mistake" in text]
    assert "0001959173-26-007235 gives 15.27 a share" in warning


async def test_each_large_owner_appears_once(call: Call) -> None:
    """Ryan Cohen has reported alone and through RC Ventures: only the last report counts."""
    result = await call("large_owners")
    owners = records(result["stakes"])
    (cohen,) = [row for row in owners if "Cohen" in row["owner"] or "RC Ventures" in row["owner"]]
    assert (cohen["shares"], cohen["percent"], cohen["form"]) == (42_492_652, 8.4, "13D/A")
    assert result["purposes"][cohen["accession"]]


async def test_a_stake_through_time(call: Call) -> None:
    rows = records((await call("stake_history"))["stakes"])
    assert {row["owner"] for row in rows} == {"Cohen Ryan"}
    assert [row["filed"] for row in rows] == sorted((row["filed"] for row in rows), reverse=True)
    assert (rows[0]["shares"], rows[0]["percent"]) == (42_492_652, 8.4)


async def test_stakes_that_a_company_holds(call: Call) -> None:
    result = await call("stakes_held")
    delta = record(result["stakes"], issuer="DELTA AIR LINES, INC.")
    assert (delta["shares"], delta["percent"], delta["event"]) == (64_450_000, 9.8, "2026-09-30")
    assert delta["with"].startswith("Warren E. Buffett")


async def test_portfolio(call: Call) -> None:
    result = await call("berkshire")
    apple = record(result["holdings"], cusip=APPLE_CUSIP)
    assert (apple["shares"], apple["value"]) == (227_917_808, 75_901_188_420)
    assert apple["weight"] == round(apple["value"] / result["total_value"], 4)
    assert result["filings"]["rows"] == [["0001193125-26-463399", "13F-HR", "2026-11-16"]]
    assert sum(result["summary"][k] for k in ("new", "added", "reduced", "unchanged")) == 30


async def test_portfolio_changes(call: Call) -> None:
    result = await call("berkshire_changes")
    rows = records(result["holdings"])
    assert all(row["status"] != "unchanged" for row in rows)
    bank = record(result["holdings"], issuer="BANK OF AMER CORP")
    assert bank["change"] == -27_533_107


async def test_values_filed_in_thousands_become_dollars(call: Call) -> None:
    """In November 2022 the form said 123,661,679 for Apple, in thousands."""
    result = await call("berkshire_in_thousands")
    apple = record(result["holdings"], cusip=APPLE_CUSIP)
    assert apple["value"] == 123_661_679_000
    assert 138 < apple["value"] / apple["shares"] < 139


async def test_holders_of_a_security(call: Call) -> None:
    result = await call("apple_holders")
    assert result["cusip"] == APPLE_CUSIP
    berkshire_paid = 75_901_188_420 / 227_917_808
    price = record(result["totals"], quarter_end="2026-09-30")["price"]
    assert abs(price - berkshire_paid) < 0.01
    first = records(result["holders"])[0]
    assert (first["manager"], first["cik"]) == ("BlackRock, Inc.", "0002012383")
    assert first["accession"] == "0002012383-26-003985"


async def test_holders_who_sold_the_most(call: Call) -> None:
    changes = [row["change"] for row in records((await call("apple_sellers"))["holders"])]
    assert changes == sorted(changes)
    assert changes[0] == -6_902_857


async def test_options_are_counted_apart_from_shares(call: Call) -> None:
    shares = record((await call("apple_sellers"))["holders"], cik="0000886982")
    puts = record((await call("apple_puts"))["holders"], cik="0000886982")
    assert (shares["shares"], puts["shares"]) == (104_841_248, 11_271_700)


async def test_a_new_cusip_does_not_make_holders_new(call: Call) -> None:
    """Exxon moved from New Jersey to Texas in July 2026, and got another CUSIP."""
    result = await call("exxon_holders")
    assert result["cusip"] == "30233Q108"
    assert len(result["totals"]["rows"]) == 2
    assert result["changes"]["new"] < result["changes"]["added"]
    state_street = record(result["holders"], cik="0000093751")
    assert (state_street["shares"], state_street["change"]) == (212_719_297, 5_907_771)
    assert "30231G102 became 30233Q108 around 2026-07-06" in " ".join(result["warnings"])


async def test_a_class_without_fails_is_found_through_another(call: Call) -> None:
    result = await call("moog_b_holders")
    assert (result["security"], result["cusip"]) == ("MOOG INC CL B", "615394301")
    assert result["totals"]["rows"][0] == ["2026-09-30", 21, 153_781, 59_645_586, 388]


async def test_a_class_that_managers_do_not_name_is_asked_about(
    client: Client[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    unnamed = {"615394202": "COM", "615394301": "COM"}
    monkeypatch.setattr(institutions, "_classes", lambda path, issuer: unnamed)
    with pytest.raises(ToolError, match=r"have: 615394202 \(COM\), 615394301 \(COM\)\."):
        await client.call_tool("get_13f_holders", {"security": "MOG-B", "quarter": "2026Q3"})


async def test_fund(call: Call) -> None:
    result = await call("fund")
    assert result["fund"]["series_id"] == "S000042977"
    assert result["total_assets"] - result["total_liabilities"] == result["net_assets"]
    tesla = record(result["holdings"], ticker="TSLA")
    assert abs(tesla["value"] / result["net_assets"] * 100 - tesla["weight"]) < 0.01
    months = records(result["flows"])
    assert all(abs(m["sales"] + m["reinvested"] - m["redemptions"] - m["net"]) <= 1 for m in months)


async def test_one_holding_of_a_fund(call: Call) -> None:
    result = await call("holding_of_a_fund")
    (tesla,) = records(result["holdings"])
    assert (tesla["ticker"], tesla["weight"]) == ("TSLA", 11.284)
    assert "returns" not in result


async def test_a_fund_as_it_was_known(call: Call) -> None:
    report = (await call("fund_a_year_ago"))["report"]
    assert (report["filed"], report["as_of"]) == ("2025-12-29", "2025-10-31")


async def test_fund_changes(call: Call) -> None:
    result = await call("fund_changes")
    assert result["compared_with"] == "2026-07-31"
    assert record(result["holdings"], ticker="SHOP")["change"] == -855_788


async def test_a_search_in_a_fund_without_matches_says_so(call: Call) -> None:
    result = await call("nothing_in_a_fund")
    assert result["page"]["total"] == 0
    assert "holdings has those words" in result["warnings"][0]


async def test_a_fund_that_sells_short_shows_both_sides(call: Call) -> None:
    result = await call("short_seller")
    sides = {r["group"]: r["weight"] for r in records(result["exposure"]) if r["by"] == "side"}
    assert sides["long"] > 50
    assert sides["short"] < -50
    assert records(result["holdings"])[0]["side"] == "short"


async def test_a_fund_that_borrows_holds_swaps(call: Call) -> None:
    result = await call("leveraged_fund")
    swap = next(row for row in records(result["holdings"]) if row["type"] == "equity derivative")
    assert swap["contract"].startswith("swap on NASDAQ-100 Index (pays FEDL01) notional ")
    assert result["returns"]["rows"] == [["TQQQ", -3.81, -20.46, 11.45]]


async def test_executive_pay(call: Call) -> None:
    result = await call("pay")
    cook = record(result["summary"], name="Tim Cook", year=2025)
    parts = ("salary", "stock_awards", "incentive_plan", "other")
    assert sum(cook[part] for part in parts) == cook["total"] == 74_294_811
    assert result["ceo_pay_ratio"]["ceo_to_median"] == 533
    assert result["source"]["form"] == "DEF 14A"


async def test_pay_before_the_first_proxy_is_from_the_replaced_filer(call: Call) -> None:
    result = await call("pay_from_a_replaced_filer")
    assert record(result["summary"], name="D.W. Woods", year=2025)["total"] == 32_998_628
    assert result["warnings"][0] == (
        "From a report of EXXON MOBIL CORP (CIK 34088), the filer that ExxonMobil Holdings Corp "
        "replaced."
    )


async def test_pay_of_an_older_proxy_says_so(call: Call) -> None:
    """Pfizer split the table of its 2008 proxy in two halves that this tool cannot read."""
    result = await call("pay-unread")
    assert result["source"]["filed"] == "2007-03-15"
    (warning,) = result["warnings"]
    assert "filed on 2008-03-14" in warning
    assert "filing='0000930413-08-001708'" in warning


async def test_insider_ranking_leaves_out_ordinary_shares_of_adrs(call: Call) -> None:
    result = await call("insider_ranking")
    rows = records(result["companies"])
    assert rows[0]["ticker"] == "AMRZ"
    assert "TSM" not in {row["ticker"] for row in rows}
    off_market, unlike_listed = result["warnings"]
    assert "105 by purchase plan" in off_market
    assert "TSM (17)" in unlike_listed


async def test_fails_to_deliver(call: Call) -> None:
    result = await call("fails")
    assert result["cusip"] == "36467W109"
    (peak,) = records(result["peak"])
    assert (peak["date"], peak["shares"]) == ("2021-01-26", 2_099_572)
    days = [date.fromisoformat(row["date"]) for row in records(result["days"])]
    assert days == sorted(days, reverse=True)
