"""Finding, reading and comparing filings, through an MCP client."""

from datetime import date
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from sec_filings_mcp.edgar.filings import OpenFiling
from sec_filings_mcp.edgar.old_tickers import choose_holder
from sec_filings_mcp.parse.filing_index import Document, FilingIndex
from sec_filings_mcp.parse.forms import parse_request
from sec_filings_mcp.sec.search import SearchPage
from sec_filings_mcp.tools.pointers import annual_report, canadian_report
from tests.conftest import Call
from tests.helpers import record, records
from tests.scenarios import APPLE_2025


async def test_find_company_by_name_puts_the_listed_company_first(call: Call) -> None:
    found = await call("find_apple")
    assert found["profile"]["cik"] == "0000320193"
    assert found["profile"]["tickers"] == ["AAPL"]
    assert {"name": "APPLE COMPUTER INC", "until": "2007-01-04"} in found["profile"]["former_names"]
    assert record(found["matches"], cik="0001418121")["name"] == "Apple Hospitality REIT, Inc."


async def test_find_company_by_cik(call: Call) -> None:
    found = await call("find_by_cik")
    assert found["profile"]["name"] == "BERKSHIRE HATHAWAY INC"
    assert "matches" not in found


async def test_find_company_says_what_to_try_next(call: Call) -> None:
    assert "legal name" in (await call("find_nothing"))["note"]


async def test_a_listed_company_comes_before_its_namesakes(call: Call) -> None:
    found = await call("find_namesakes")
    assert found["profile"]["tickers"] == ["COST"]
    assert record(found["matches"], cik="0000734198")["name"] == "COSTCO CO INC"


async def test_search_in_one_company_newest_first(call: Call) -> None:
    rows = records((await call("search_one_company"))["results"])
    assert {row["cik"] for row in rows} == {"0000320193"}
    assert [row["form"] for row in rows] == ["10-K", "10-Q"]


async def test_search_in_an_industry(call: Call) -> None:
    result = await call("search_an_industry")
    assert result["page"]["total"] == 10
    assert record(result["results"], form="10-K", cik="0001425287")["company"].startswith(
        "Workhorse"
    )


async def test_a_baseline_filed_later_is_pointed_out(call: Call) -> None:
    assert "`baseline` is the later filing" in (await call("compared_backwards"))["note"]


async def test_a_ticker_nobody_has_today_finds_who_had_it(call: Call) -> None:
    acquired = await call("find_an_old_ticker")
    assert acquired["profile"]["cik"] == "0001418091"
    assert "seems to have been the ticker of TWITTER, INC., CIK 1418091." in acquired["note"]
    renamed = await call("find_a_renamed_company")
    assert renamed["profile"]["tickers"] == ["VMRK"]
    assert "was the ticker of EQUITY RESIDENTIAL, now VIVMARK RESIDENTIAL" in renamed["note"]


@pytest.mark.parametrize(
    ("symbol", "pages", "expected"),
    [
        # Bristol-Myers bought Celgene, and now names the ticker in more filings.
        (
            "CELG",
            [
                (149, {"BRISTOL MYERS SQUIBB CO  (BMY, CELG-RI)  (CIK 0000014272)": 124}),
                (84, {"CELGENE CORP /DE/  (CIK 0000816284)": 38, "BMS  (CIK 0000014272)": 12}),
            ],
            "CELGENE CORP /DE/",
        ),
        (
            "SIVB",
            [(106, {"SVB FINANCIAL GROUP  (SIVBQ)  (CIK 0000719739)": 90})],
            "SVB FINANCIAL GROUP",
        ),
        (
            "FRC",
            [
                (
                    151,
                    {
                        "CHEESECAKE FACTORY INC  (CAKE)  (CIK 0000887596)": 35,
                        "CatchMark Timber Trust, Inc.  (CIK 0001341141)": 14,
                    },
                )
            ],
            None,
        ),
        (
            "UTX",
            [
                (
                    48,
                    {
                        "UNITED TECHNOLOGIES CORP /DE/  (RTX)  (CIK 0000101829)": 20,
                        "RAYTHEON TECHNOLOGIES CORP  (RTX)  (CIK 0000101829)": 11,
                        "VISCOUNT SYSTEMS INC  (CIK 0001158387)": 4,
                    },
                )
            ],
            "UNITED TECHNOLOGIES CORP /DE/",
        ),
    ],
)
def test_who_had_a_ticker_is_read_from_the_counts(
    symbol: str, pages: list[tuple[int, dict[str, int]]], expected: str | None
) -> None:
    holder = choose_holder(symbol, [SearchPage(total, True, [], by) for total, by in pages])
    assert (holder.name if holder else None) == expected


def _quotes(**filings: int) -> SearchPage:
    """Return the page of a search for a quoted symbol, with a count for each filer."""
    by_filer = {
        f"{name.replace('_', ' ')}  (CIK {cik:010d})": count
        for cik, (name, count) in enumerate(filings.items(), 1)
    }
    return SearchPage(sum(filings.values()), True, [], by_filer)


@pytest.mark.parametrize(
    ("symbol", "quotes", "expected"),
    [
        ("BSC", _quotes(BEAR_STEARNS_COMPANIES=68, OmniLit=22), "BEAR STEARNS COMPANIES"),
        ("GPS", _quotes(GAP_INC=336, BANC_OF_AMERICA_COMMERCIAL_MORTGAGE=47), "GAP INC"),
        ("TWX", _quotes(BANKRATE_INC=47, TIME_WARNER_INC=22), "TIME WARNER INC"),
        ("WYE", _quotes(PROGENICS_PHARMACEUTICALS=62, WYETH=58, CITIUS_ONCOLOGY=14), "WYETH"),
        ("JAVA", _quotes(SUN_MICROSYSTEMS=20, Guidance_Software=15), None),
    ],
)
def test_who_had_a_ticker_quotes_it_with_the_exchange(
    symbol: str, quotes: SearchPage, expected: str | None
) -> None:
    """Those that merely name the symbol lose to those that do so after the exchange."""
    naming = SearchPage(40, True, [], {"JAMMIN JAVA CORP.  (CIK 0000000099)": 30})
    holder = choose_holder(symbol, [naming], [quotes])
    assert (holder.name if holder else None) == expected


def test_a_ticker_may_have_had_two_holders() -> None:
    last = SearchPage(9, True, [], {"HashiCorp, Inc.  (HCP)  (CIK 0001720671)": 9})
    holder = choose_holder("HCP", [last], [_quotes(HCP_INC=85, First_American=20)])
    assert holder
    assert holder.before
    assert (holder.name, holder.is_certain) == ("HashiCorp, Inc.", True)
    assert (holder.before.name, holder.before.is_certain) == ("HCP INC", False)


@pytest.mark.parametrize(
    ("text", "company", "form", "ended"),
    [
        ("AAPL 10-K", "AAPL", "10-K", ""),
        ("AAPL latest 10-K", "AAPL", "10-K", ""),
        ("Palo Alto Networks 10-K", "Palo Alto Networks", "10-K", ""),
        ("Old National Bancorp 10-K 2024", "Old National Bancorp", "10-K", "2024"),
        ("The New York Times proxy statement 2026", "The New York Times", "DEF 14A", "2026"),
        ("JPM 10-Q 2025 Q3", "JPM", "10-Q", "2025Q3"),
        ("JPM 10-Q Q3 2025", "JPM", "10-Q", "2025Q3"),
        ("SPY NPORT-P 2025-03", "SPY", "NPORT-P", "2025-03"),
        ("Motel 6 S-1", "Motel 6", "S-1", ""),
        ("BRK.B SC 13D/A", "BRK.B", "SC 13D/A", ""),
    ],
)
def test_a_filing_is_asked_for_in_words(text: str, company: str, form: str, ended: str) -> None:
    request = parse_request(text)
    assert request
    assert (request.company, request.form, request.ended) == (company, form, ended)


@pytest.mark.parametrize("text", ["AAPL", "Penn National Gaming", "National Presto Industries"])
def test_a_name_alone_asks_for_no_filing(text: str) -> None:
    assert parse_request(text) is None


async def test_a_company_that_was_replaced_names_the_one_that_did(call: Call) -> None:
    found = await call("find_a_replaced_company")
    assert found["profile"]["cik"] == "0001288776"
    assert "in a 10-K sent by Alphabet Inc. (GOOGL)" in found["note"]


async def test_a_full_legal_name_is_enough(call: Call) -> None:
    """One of its trusts is listed, and the bank is not."""
    assert (await call("find_a_legal_name"))["profile"]["cik"] == "0000065100"


async def test_the_namesake_that_reports_is_the_company(call: Call) -> None:
    found = await call("find_who_reports")
    assert found["profile"]["cik"] == "0001618921"
    assert record(found["matches"], cik="0001669077")["last_filed"] == "2025-02-10"


async def test_a_misspelled_name_finds_the_nearest(call: Call) -> None:
    assert (await call("find_misspelled"))["profile"]["cik"] == "0001067983"


async def test_a_successor_names_the_company_it_replaced(call: Call) -> None:
    assert "34088 (EXXON MOBIL CORP)" in (await call("find_successor"))["note"]


async def test_a_report_from_before_is_the_replaced_companys(call: Call) -> None:
    filing = (await call("annual_report_of_a_replaced_filer"))["filing"]
    assert (filing["accession"], filing["period"]) == ("0000034088-25-000010", "2024-12-31")


async def test_list_filings_by_form(call: Call) -> None:
    result = await call("annual_reports")
    rows = records(result["filings"])
    assert [row["period"] for row in rows] == ["2026-09-26", "2025-09-27", "2024-09-28"]
    assert rows[1] == {
        "accession": APPLE_2025,
        "form": "10-K",
        "filed": "2025-10-31",
        "period": "2025-09-27",
    }
    assert result["page"] == {"next_offset": 3}


async def test_list_filings_by_8k_item(call: Call) -> None:
    result = await call("earnings_releases")
    assert all("2.02" in row["items"].split(",") for row in records(result["filings"]))
    assert result["item_names"]["2.02"] == "Results of Operations and Financial Condition"


async def test_search_filings(call: Call) -> None:
    result = await call("search")
    assert result["page"] == {"total": 821, "next_offset": 5}
    rows = records(result["results"])
    assert len(rows) == 5
    assert all("2026-01-01" <= row["filed"] <= "2026-06-30" for row in rows)
    assert all(row["form"] == "10-K" for row in rows)


async def test_annual_report_has_every_item(call: Call) -> None:
    result = await call("filing")
    sections = [row["section"] for row in records(result["sections"])]
    notes = [name for name in sections if name.startswith("note ")]
    assert notes == [f"note {number}" for number in range(1, 14)]
    assert sections.index("note 1") == sections.index("8") + 1
    assert [name for name in sections if name not in notes] == [
        "front", "1", "1A", "1B", "1C", "2", "3", "4", "5", "6", "7", "7A", "8", "9", "9A", "9B",
        "9C", "10", "11", "12", "13", "14", "15", "16",
    ]  # fmt: skip
    assert record(result["sections"], section="1A")["characters"] == 67_652
    assert record(result["documents"], type="EX-21.1")["name"] == "a10-kexhibit21109272025.htm"
    assert result["accepted"] == "2025-10-31T10:01:26Z"
    assert "get_financials" in result["notes"][0]


async def test_quarterly_report_names_items_by_part(call: Call) -> None:
    sections = records((await call("quarterly_report"))["sections"])
    names = [row["section"] for row in sections if not row["section"].startswith("note ")]
    assert names[:5] == ["front", "I-1", "I-2", "I-3", "I-4"]
    assert "II-1A" in names


async def test_current_report_explains_its_items(call: Call) -> None:
    result = await call("current_report")
    assert result["items"]["2.02"] == "Results of Operations and Financial Condition"
    assert record(result["documents"], type="EX-99.1")


async def test_report_from_1996_exists_only_as_a_text_submission(call: Call) -> None:
    result = await call("report_from_1996")
    assert result["filing"]["period"] == "1996-09-27"
    assert record(result["sections"], section="7")["characters"] > 50_000
    assert "notes" not in result  # XBRL began in 2009: there is nothing structured to offer.


async def test_read_filing_goes_on_where_it_stopped(call: Call) -> None:
    page = await call("risk_factors")
    assert page["section"] == "1A Risk Factors"
    assert page["text"].startswith("Item 1A. Risk Factors\n")
    assert len(page["text"]) <= 4000
    skipped = page["next_offset"] - page["offset"] - len(page["text"])
    assert skipped == 1  # The line break between the two pages.
    assert page["end"] - page["offset"] == 67_652


async def test_a_note_to_the_financial_statements_is_read_by_number_or_title(call: Call) -> None:
    by_number = await call("note_by_number")
    assert by_number["section"] == "note 7 Income Taxes"
    assert by_number["text"].startswith("Note 7 – Income Taxes\n")
    assert await call("note_by_title") == by_number


async def test_a_note_that_does_not_exist_names_those_that_do(client: Client[Any]) -> None:
    with pytest.raises(ToolError, match=r"note 13 \(Segment Information and Geographic Data\)"):
        await client.call_tool("read_filing", {"filing": APPLE_2025, "section": "note 40"})


async def test_notes_in_the_annual_report_are_looked_for_there(client: Client[Any]) -> None:
    ibm = "0000051143-25-000015"
    with pytest.raises(ToolError, match="document='EX-13'"):
        await client.call_tool("read_filing", {"filing": ibm, "section": "note G"})


async def test_a_note_is_compared_with_the_one_of_the_same_title(call: Call) -> None:
    result = await call("note_compared")
    assert result["section"] == "note 13 Segment Information and Geographic Data"
    assert result["characters"] == [3_270, 4_038]  # Without the report of the auditor after it.


async def test_passages_can_be_opened_at_their_offset(call: Call) -> None:
    found = await call("passages")
    in_risk_factors = record(found["passages"], section="1A", offset=28_707)
    assert "tariffs" in in_risk_factors["text"]
    assert found["page"]["total"] > 3


async def test_compare_filings(call: Call) -> None:
    result = await call("what_changed")
    assert result["summary"] == {"added": 6, "removed": 15, "reworded": 53}
    assert result["similarity"] == 0.921
    assert {row["kind"] for row in records(result["changes"])} >= {"added"}
    assert result["baseline"]["filed"] < result["filing"]["filed"]


async def test_company_and_form_stand_for_the_latest_filing(call: Call) -> None:
    result = await call("latest_annual_report")
    assert result["filing"]["accession"] == "0000320193-26-000026"
    assert result["filing"]["period"] == "2026-09-26"


async def test_an_item_that_only_refers_to_an_exhibit_says_so(call: Call) -> None:
    assert "document='EX-13'" in (await call("report_in_an_exhibit"))["note"]


async def test_an_item_left_to_the_proxy_names_it(call: Call) -> None:
    note = (await call("item_in_the_proxy"))["note"]
    assert note.endswith("DEF 14A 0001308179-26-000008, filed 2026-01-08.")


@pytest.mark.parametrize(
    ("form", "sizes", "expected"),
    [
        ("10-K", {"EX-13": 900_000, "EX-31": 9_000}, "EX-13"),
        # Abroad EX-13.1 certifies, and the annual report is EX-15.1, as at AstraZeneca.
        ("20-F", {"EX-13.1": 12_928, "EX-15.1": 1_273_967, "EX-15.2": 4_779}, "EX-15.1"),
        ("20-F", {"EX-13.1": 4_468, "EX-15.1": 2_304}, None),
        ("10-K", {"EX-15": 90_000}, None),
    ],
)
def test_which_exhibit_is_the_annual_report(
    form: str, sizes: dict[str, int], expected: str | None
) -> None:
    assert annual_report(filing_with(form, sizes)) == expected


def filing_with(form: str, sizes: dict[str, int]) -> OpenFiling:
    """Make a filing from the types and sizes of its documents."""
    documents = tuple(
        Document(number, kind, "", f"{kind}.htm", "", size)
        for number, (kind, size) in enumerate(sizes.items(), 1)
    )
    index = FilingIndex("0", form, date(2026, 2, 24), None, None, (), (), documents)
    return OpenFiling("0", index)


def test_a_canadian_report_names_the_exhibits_with_its_parts() -> None:
    sizes = {"40-F": 2_119_380, "EX-1": 481_379, "EX-2": 18_941_754, "EX-31.1": 200_000}
    assert (canadian_report(filing_with("40-F", sizes)) or "").endswith("'EX-1' or 'EX-2'.")
    assert canadian_report(filing_with("10-K", sizes)) is None


async def test_search_amendments_and_words_with_accents(call: Call) -> None:
    rows = records((await call("search_amendments"))["results"])
    assert {row["form"] for row in rows} == {"10-K/A"}


async def test_read_an_exhibit(call: Call) -> None:
    result = await call("exhibit")
    assert result["document"] == "EX-99.1 a8-kex991q4202609262026.htm"
    assert result["text"].startswith("Exhibit 99.1\nApple reports fourth quarter results\n")


async def test_a_form_filed_as_data_reads_as_an_outline(call: Call) -> None:
    text = (await call("structured_form"))["text"]
    assert "    issuerName: Apple Inc.\n" in text
    assert "    noOfUnitsSold: 218078\n" in text


async def test_search_by_item_without_words(call: Call) -> None:
    result = await call("search_by_item")
    rows = records(result["results"])
    assert len(rows) == 5
    assert all("4.02" in row["items"].split(",") for row in rows)
    assert result["item_names"]["4.02"].startswith("Non-Reliance")
