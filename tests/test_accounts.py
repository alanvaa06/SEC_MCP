"""Whose accounts a report has, on total assets made up for one rule at a time."""

from datetime import date
from typing import Any

from sec_filings_mcp.edgar.accounts import filings_of_others, first_with_assets, total_assets

MERGED = date(2026, 1, 2)
BUYER, BOUGHT = 52_589_000_000, 60_233_000_000


def _reports(*rows: tuple[str, str, str, float]) -> dict[str, Any]:
    """Return the facts of reports: accession number, form, last day, total assets."""
    return {
        "facts": {
            "us-gaap": {
                "Assets": {
                    "units": {
                        "USD": [
                            {
                                "accn": accn,
                                "form": form,
                                "filed": accn[-10:],
                                "end": end,
                                "val": val,
                            }
                            for accn, form, end, val in rows
                        ]
                    }
                }
            }
        }
    }


NEW_FILER = _reports(
    ("a 2025-11-20", "10-Q", "2025-09-30", 0),
    ("b 2026-03-02", "10-K", "2024-12-31", BUYER),
    ("c 2026-03-02", "8-K", "2024-12-31", BOUGHT),
    ("d 2026-05-06", "10-Q", "2024-12-31", BUYER * 1.01),
)


def test_total_assets_are_those_of_reports() -> None:
    """Not the zero of a shell, nor what an 8-K has of a company that was bought."""
    assert total_assets(NEW_FILER, MERGED) == {"2024-12-31": {BUYER, BUYER * 1.01}}
    assert total_assets({"facts": {}}, MERGED) == {}


def test_a_filer_begins_with_the_first_report_that_has_the_accounts() -> None:
    assert first_with_assets(NEW_FILER, {"2024-12-31": {BUYER}}) == date(2026, 3, 2)
    assert first_with_assets(NEW_FILER, {"2024-12-31": {BOUGHT}}) is None


def test_an_8k_with_the_accounts_of_another_company_is_left_out() -> None:
    """Later reports still say of the day what the one before the 8-K did."""
    assert filings_of_others(NEW_FILER) == {"c 2026-03-02"}


def test_an_8k_that_restates_the_companys_own_accounts_stays() -> None:
    """Nor is it another's if no later report has the day."""
    day = "2024-12-31"
    before = ("a 2025-02-10", "10-K", day, 100_000_000)
    recast = ("b 2025-06-10", "8-K", day, 130_000_000)
    assert not filings_of_others(_reports(before, recast))
    assert not filings_of_others(_reports(before, recast, ("c 2025-08-10", "10-Q", day, 130e6)))
