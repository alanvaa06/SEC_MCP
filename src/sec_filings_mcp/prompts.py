"""Starting points a person can pick in their client."""

from collections.abc import Collection
from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

CompanyName = Annotated[str, Field(description="Company name or ticker.")]

_HOUSE_RULES = (
    "Cite the form, its filing date and accession number for every figure. Report what is missing "
    "as missing, and keep what the filings say apart from what you infer."
)


def company_brief(company: CompanyName) -> str:
    """Brief on a company: business, results, risks, owners."""
    return (
        f"Write a one-page brief on {company} from its SEC filings.\n"
        "1. find_company, then get_financials for five years and for the last quarters.\n"
        "2. list_filings for the latest 10-K (20-F if foreign); read its business section, and "
        "its management discussion for why the numbers moved.\n"
        "3. compare_filings on the risk factors of the last two annual reports: what is new?\n"
        "4. get_breakdown for revenue by segment, and get_large_owners.\n"
        "5. list_filings for 8-Ks since the last periodic report.\n"
        f"{_HOUSE_RULES}"
    )


def quarter_review(company: CompanyName) -> str:
    """What changed in a company's last reported quarter."""
    return (
        f"Review the last quarter {company} reported to the SEC.\n"
        "1. get_financials by quarter: compare with the same quarter a year before, not only with "
        "the previous one.\n"
        "2. list_filings for the 8-K with item 2.02; read its press release exhibit for guidance "
        "and adjusted measures, and say which figures are not GAAP.\n"
        "3. Read the discussion of results in the 10-Q or 10-K; use get_breakdown by segment.\n"
        "4. get_insider_activity since the quarter ended.\n"
        f"{_HOUSE_RULES}"
    )


def insider_check(company: CompanyName) -> str:
    """Whether insider trading at a company says anything."""
    return (
        f"Judge what insiders at {company} have been doing with their shares.\n"
        "1. get_insider_activity for the last year.\n"
        "2. Set aside grants, tax withholding, option exercises and sales under 10b5-1 plans: "
        "they were not decisions about the price that day.\n"
        "3. For what is left, give who, their role, how much of their holding, and the date.\n"
        "4. list_filings for 8-Ks around those dates.\n"
        "Say plainly if there is no signal. "
        f"{_HOUSE_RULES}"
    )


def manager_moves(
    manager: Annotated[str, Field(description="Fund manager, such as Berkshire Hathaway.")],
) -> str:
    """What an institutional manager bought and sold last quarter."""
    return (
        f"Summarize the last 13F of {manager}.\n"
        "1. get_13f_portfolio with view=holdings, then view=changes.\n"
        "2. For the largest changes, get_13f_holders: were others moving the same way?\n"
        "3. get_large_owners for any holding above 5% of a company.\n"
        "Remind the reader that a 13F is a snapshot up to 45 days old, of US-listed long positions "
        "only. "
        f"{_HOUSE_RULES}"
    )


_PROMPTS = (
    (company_brief, "Company brief", {"filings", "financials", "ownership"}),
    (quarter_review, "Quarter review", {"filings", "financials", "ownership"}),
    (insider_check, "Insider check", {"filings", "ownership"}),
    (manager_moves, "13F manager moves", {"ownership"}),
)
"""Each with its title and the toolsets whose tools it names."""


def register(server: FastMCP[Any], toolsets: Collection[str]) -> None:
    """Offer the prompts that the loaded tools can answer."""
    for prompt, title, needed in _PROMPTS:
        if needed <= set(toolsets):
            server.prompt(prompt, title=title)
