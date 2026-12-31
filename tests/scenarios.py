"""The tool calls the tests make: `tests.record` saves what the SEC answers to each."""

from typing import Any

APPLE_2025 = "0000320193-25-000079"
APPLE_2024 = "0000320193-24-000123"
JOINT_REPORT = "0001628280-26-070205"
"""By American States Water and its subsidiary Golden State Water."""
AS_THE_SUBSIDIARY = "https://www.sec.gov/Archives/edgar/data/92116/000162828026070205/"

SCENARIOS: dict[str, tuple[str, dict[str, Any]]] = {
    "find_apple": ("find_company", {"query": "apple"}),
    "find_by_cik": ("find_company", {"query": "1067983"}),
    "find_nothing": ("find_company", {"query": "zzxqj nonexistent"}),
    "find_namesakes": ("find_company", {"query": "costco"}),
    "find_an_old_ticker": ("find_company", {"query": "TWTR"}),
    "find_a_renamed_company": ("find_company", {"query": "EQR"}),
    "find_a_replaced_company": ("find_company", {"query": "Google"}),
    "find_a_legal_name": ("find_company", {"query": "MERRILL LYNCH & CO INC"}),
    "find_who_reports": ("find_company", {"query": "Walgreens Boots Alliance"}),
    "find_misspelled": ("find_company", {"query": "Berkshire Hathway"}),
    "find_successor": ("find_company", {"query": "XOM"}),
    "annual_reports": ("list_filings", {"company": "AAPL", "forms": ["10-K"], "limit": 3}),
    "earnings_releases": ("list_filings", {"company": "AAPL", "items": ["2.02"], "limit": 2}),
    "search": (
        "search_filings",
        {
            "query": '"substantial doubt" tariffs',
            "forms": ["10-K"],
            "filed_from": "2026-01-01",
            "filed_to": "2026-06-30",
            "limit": 5,
        },
    ),
    "filing": ("get_filing", {"filing": APPLE_2025}),
    "quarterly_report": ("get_filing", {"filing": "0000320193-25-000073"}),
    "current_report": ("get_filing", {"filing": "0000320193-26-000024"}),
    "report_from_1996": ("get_filing", {"filing": "0000320193-96-000023"}),
    "risk_factors": ("read_filing", {"filing": APPLE_2025, "section": "1A", "max_chars": 4000}),
    "annual_report_of_a_replaced_filer": ("get_filing", {"filing": "XOM 10-K 2024"}),
    "latest_annual_report": ("get_filing", {"filing": "AAPL 10-K"}),
    "exhibit": (
        "read_filing",
        {"filing": "0000320193-26-000024", "document": "EX-99.1", "max_chars": 3000},
    ),
    "structured_form": ("read_filing", {"filing": "0001959173-26-007235", "max_chars": 3000}),
    "search_by_item": (
        "search_filings",
        {"items": ["4.02"], "filed_from": "2026-06-01", "filed_to": "2026-06-30", "limit": 5},
    ),
    "search_one_company": (
        "search_filings",
        {"company": "AAPL", "query": "tariffs", "order": "newest", "limit": 2},
    ),
    "search_an_industry": (
        "search_filings",
        {
            "sic": "3711",
            "forms": ["10-K"],
            "query": '"going concern"',
            "filed_from": "2026-01-01",
            "filed_to": "2026-06-30",
            "limit": 2,
        },
    ),
    "search_amendments": ("search_filings", {"query": "café", "forms": ["10-K/A"], "limit": 3}),
    "item_in_the_proxy": ("read_filing", {"filing": APPLE_2025, "section": "11"}),
    "report_in_an_exhibit": ("read_filing", {"filing": "0000051143-25-000015", "section": "7"}),
    "note_by_number": (
        "read_filing",
        {"filing": APPLE_2025, "section": "note 7", "max_chars": 2000},
    ),
    "note_by_title": (
        "read_filing",
        {"filing": APPLE_2025, "section": "income taxes", "max_chars": 2000},
    ),
    "note_compared": (
        "compare_filings",
        {"baseline": APPLE_2024, "filing": APPLE_2025, "section": "Note 13", "limit": 3},
    ),
    "compared_backwards": (
        "compare_filings",
        {"baseline": APPLE_2025, "filing": APPLE_2024, "section": "note 13", "limit": 1},
    ),
    "passages": ("search_in_filing", {"filing": APPLE_2025, "query": "tariffs", "limit": 3}),
    "what_changed": (
        "compare_filings",
        {"baseline": APPLE_2024, "filing": APPLE_2025, "section": "1A", "limit": 10},
    ),
    "annual": ("get_financials", {"company": "AAPL", "periods": 3, "as_of": "2025-12-31"}),
    "quarterly": (
        "get_financials",
        {"company": "AAPL", "frequency": "quarterly", "periods": 5, "as_of": "2025-12-31"},
    ),
    "trailing": (
        "get_financials",
        {"company": "AAPL", "frequency": "ttm", "periods": 1, "as_of": "2025-08-31"},
    ),
    "before_restated": (
        "get_financials",
        {"company": "NVDA", "periods": 2, "as_of": "2024-03-31"},
    ),
    "after_a_merger": (
        "get_financials",
        {
            "company": "1999001",
            "metrics": ["revenue", "net_income", "total_assets", "shareholders_equity"],
            "periods": 4,
            "as_of": "2026-06-30",
        },
    ),
    "split_adjusted": ("get_financials", {"company": "NVDA", "periods": 3, "as_of": "2025-03-31"}),
    "foreign": ("get_financials", {"company": "TSM", "periods": 2}),
    "bank": (
        "get_financials",
        {"company": "OVLY", "metrics": ["key", "industry", "ratios"], "periods": 2},
    ),
    "subsidiary": (
        "get_financials",
        {
            "company": "92116",
            "metrics": ["revenue", "net_income", "total_assets"],
            "frequency": "quarterly",
            "periods": 4,
            "as_of": "2026-12-15",
        },
    ),
    "untagged_report": (
        "get_financials",
        {"company": "2007855", "metrics": ["revenue"], "periods": 2, "as_of": "2026-06-30"},
    ),
    "as_first_reported": (
        "get_financials",
        {
            "company": "AAPL",
            "basis": "original",
            "metrics": ["revenue", "eps_diluted"],
            "periods": 6,
            "as_of": "2025-12-31",
        },
    ),
    "restated": (
        "get_concept_history",
        {
            "company": "AAPL",
            "concept": "us-gaap:EarningsPerShareDiluted",
            "span": "quarter",
            "restated_only": True,
            "as_of": "2025-12-31",
            "limit": 4,
        },
    ),
    "concepts_by_words": ("get_concept_history", {"company": "AAPL", "concept": "inventory"}),
    "concept": (
        "get_concept_history",
        {
            "company": "AAPL",
            "concept": "PaymentsToAcquirePropertyPlantAndEquipment",
            "span": "year",
            "limit": 5,
        },
    ),
    "concept_before_a_split": (
        "get_concept_history",
        {
            "company": "NVDA",
            "concept": "us-gaap:EarningsPerShareDiluted",
            "span": "year",
            "limit": 4,
            "as_of": "2025-03-31",
        },
    ),
    "statement": ("get_statement", {"filing": APPLE_2025, "report": "income statement"}),
    "statement_from_2010": ("get_statement", {"filing": "0001193125-10-238044"}),
    # Its heading says "$ in Thousands" of whole Canadian dollars.
    "statement_in_a_wrong_scale": (
        "get_statement",
        {"filing": "0001104659-26-140239", "report": "balance", "limit": 13},
    ),
    "statement_list": ("get_statement", {"filing": APPLE_2025, "report": "list", "limit": 10}),
    "joint_statement": ("get_statement", {"filing": JOINT_REPORT}),
    "subsidiary_statement": ("get_statement", {"filing": AS_THE_SUBSIDIARY}),
    "subsidiary_equity": ("get_statement", {"filing": AS_THE_SUBSIDIARY, "report": "equity"}),
    "subsidiary_breakdown": ("get_breakdown", {"filing": AS_THE_SUBSIDIARY}),
    "segments": ("get_breakdown", {"filing": APPLE_2025}),
    "revenue_by_product": (
        "get_breakdown",
        {
            "filing": APPLE_2025,
            "axis": "ProductOrServiceAxis",
            "concept": "RevenueFromContractWithCustomerExcludingAssessedTax",
        },
    ),
    "screen": (
        "screen_companies",
        {
            "metrics": ["revenue", "net_income"],
            "period": "2024",
            "sort_by": "revenue",
            "limit": 5,
        },
    ),
    "screen_of_a_fourth_quarter": (
        "screen_companies",
        {"metrics": ["revenue", "eps_diluted"], "period": "2024Q4", "limit": 5},
    ),
    "screen_of_balances": (
        "screen_companies",
        {
            "metrics": ["net_income", "total_assets", "return_on_assets"],
            "period": "2025",
            "filters": [{"metric": "net_income", "min": 105e9, "max": 125e9}],
        },
    ),
    "screen_of_a_profit_in_a_proxy": (
        "screen_companies",
        {
            "metrics": ["net_income"],
            "period": "2025",
            "filters": [{"metric": "net_income", "min": 4.4e9, "max": 4.5e9}],
        },
    ),
    "screen_of_a_joint_report": (
        "screen_companies",
        {
            "metrics": ["total_assets"],
            "period": "2026Q3",
            "filters": [{"metric": "total_assets", "min": 2.814e9, "max": 2.815e9}],
        },
    ),
    "screen_of_gross_margins": (
        "screen_companies",
        {
            "metrics": ["gross_margin"],
            "period": "2025",
            "filters": [{"metric": "gross_margin", "min": 0.6}],
        },
    ),
    "industry_screen": (
        "screen_companies",
        {"metrics": ["revenue", "gross_margin"], "period": "2024", "sic": "3571", "limit": 3},
    ),
    "peers": (
        "screen_companies",
        {
            "metrics": ["operating_cash_flow", "net_margin", "us-gaap:InventoryNet"],
            "period": "2025Q3",
            "companies": ["AAPL", "NVDA"],
        },
    ),
    "insider_trades": (
        "get_insider_activity",
        {"company": "AAPL", "filed_from": "2026-08-01", "filed_to": "2026-12-15"},
    ),
    "insiders_abroad": (
        "get_insider_activity",
        {"company": "TSM", "filed_from": "2026-12-09", "filed_to": "2026-12-28", "limit": 6},
    ),
    "all_insider_transactions": (
        "get_insider_activity",
        {
            "company": "AAPL",
            "show": "all_transactions",
            "filed_from": "2026-08-01",
            "filed_to": "2026-12-15",
        },
    ),
    "planned_sales": (
        "get_insider_activity",
        {
            "company": "AAPL",
            "show": "planned_sales",
            "filed_from": "2026-08-01",
            "filed_to": "2026-12-15",
        },
    ),
    "insider_holdings": (
        "get_insider_activity",
        {
            "company": "AAPL",
            "show": "holdings",
            "filed_from": "2026-08-01",
            "filed_to": "2026-12-15",
        },
    ),
    "large_owners": ("get_large_owners", {"company": "GME"}),
    "stake_history": ("get_large_owners", {"company": "GME", "view": "history", "limit": 5}),
    "stakes_held": (
        "get_large_owners",
        {"company": "1067983", "view": "stakes_held", "filed_from": "2026-11-01"},
    ),
    "berkshire": ("get_13f_portfolio", {"manager": "1067983", "quarter": "2026Q3", "limit": 10}),
    "manager_by_name": (
        "get_13f_portfolio",
        {"manager": "Bridgewater Associates", "quarter": "2026Q3", "limit": 3},
    ),
    "berkshire_changes": (
        "get_13f_portfolio",
        {"manager": "1067983", "quarter": "2026Q3", "view": "changes", "limit": 10},
    ),
    "berkshire_in_thousands": (
        "get_13f_portfolio",
        {"manager": "1067983", "quarter": "2022Q3", "limit": 2},
    ),
    "apple_holders": ("get_13f_holders", {"security": "AAPL", "quarter": "2026Q3", "limit": 5}),
    "apple_sellers": (
        "get_13f_holders",
        {"security": "AAPL", "quarter": "2026Q3", "sort_by": "sold", "limit": 5},
    ),
    "apple_puts": (
        "get_13f_holders",
        {"security": "AAPL", "quarter": "2026Q3", "option": "Put", "limit": 5},
    ),
    "moog_b_holders": ("get_13f_holders", {"security": "MOG-B", "quarter": "2026Q3", "limit": 3}),
    "exxon_holders": ("get_13f_holders", {"security": "XOM", "quarter": "2026Q3", "limit": 5}),
    "fund": ("get_fund_holdings", {"fund": "ARKK", "limit": 10}),
    "holding_of_a_fund": ("get_fund_holdings", {"fund": "ARKK", "contains": "tesla"}),
    "nothing_in_a_fund": ("get_fund_holdings", {"fund": "ARKK", "contains": "swap"}),
    "fund_a_year_ago": ("get_fund_holdings", {"fund": "ARKK", "as_of": "2025-12-31", "limit": 2}),
    "fund_changes": ("get_fund_holdings", {"fund": "ARKK", "view": "changes", "limit": 10}),
    "short_seller": ("get_fund_holdings", {"fund": "BTAL", "limit": 3}),
    "leveraged_fund": ("get_fund_holdings", {"fund": "TQQQ", "limit": 5}),
    "pay": ("get_executive_pay", {"company": "AAPL"}),
    "pay_from_a_replaced_filer": ("get_executive_pay", {"company": "XOM"}),
    "pay-unread": ("get_executive_pay", {"company": "PFE", "as_of": "2008-12-31"}),
    "insider_ranking": ("rank_insider_trades", {"quarter": "2026Q3", "limit": 5}),
    "fails": (
        "get_fails_to_deliver",
        {"security": "GME", "settled_from": "2021-01-16", "settled_to": "2021-01-31"},
    ),
}

PAY_TABLES = {
    "PG": ("PG DEF 14A", "names over several lines, one column per part"),
    "HD": ("HD DEF 14A", "titles on rows of their own"),
    "IBM": ("IBM DEF 14A", "years from oldest to newest"),
    "GS": ("GS DEF 14A", "amounts far from their dollar signs"),
    "EIX": ("EIX DEF 14A", "several years in one cell"),
    "PLUG": ("PLUG DEF 14A", "a table that goes on after a page break"),
    "OVLY": ("OVLY DEF 14A", "a small company"),
    "PEP": ("PEP DEF 14A", "subtotals of the incentive plans"),
    "PARA": ("PARA 10-K", "name and title repeated every year"),
    "NYT": ("0000071691-26-000016", "years with a footnote mark"),
    "AMC": ("0001104659-26-093412", "a second total, without some awards"),
    "BJ": ("BJ DEF 14A", "years as FY25"),
    "CHWY": ("CHWY DEF 14A", "years as FY25"),
    "FIZZ": ("0001437749-26-029176", "the header in a table of its own"),
    "SGP": ("0000950123-09-007279", "cells that add up the awards of a year"),
    "DBI": ("0001319947-26-000032", "years without pay for some people"),
}
"""Proxies whose pay tables are laid out differently from each other."""
PAY_AS_TEXT = {
    "XOM": ("0001193125-26-147614", "words placed one by one on the page"),
    "plain": ("0000909012-09-000574", "a plain-text proxy"),
}
"""Proxies that have the pay table as text."""
