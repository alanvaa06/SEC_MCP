"""Finding companies, funds, managers and people."""

from datetime import date
from typing import Annotated

from fastmcp import Context
from pydantic import Field

from sec_filings_mcp.edgar.companies import Company
from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.submissions import FilerHistory, Filing, own_reports
from sec_filings_mcp.tools.output import Output, Table, table
from sec_filings_mcp.tools.registry import Toolset, services

toolset = Toolset()

_PERIODIC = ("10-K", "10-Q", "8-K", "20-F", "40-F", "6-K", "DEF 14A", "S-1", "13F-HR", "NPORT-P")


class FormerName(Output):
    """A name the filer no longer uses."""

    name: str
    until: date


class CompanyProfile(Output):
    """What EDGAR knows about a filer."""

    cik: str
    name: str
    tickers: list[str] = Field(default_factory=list)
    exchanges: list[str] = Field(default_factory=list)
    industry: str | None = Field(None, description="SIC code and description.")
    filer_category: str | None = None
    fiscal_year_end: str | None = Field(None, description="MM-DD as filed; may drift by days.")
    state_of_incorporation: str | None = None
    location: str | None = None
    former_names: list[FormerName] = Field(default_factory=list)
    latest_filings: Table | None = Field(None, description="Newest filing of each main form.")


class FoundCompanies(Output):
    """Filers that match, best first."""

    profile: CompanyProfile | None = Field(None, description="Given when one filer clearly fits.")
    matches: Table | None = None
    note: str | None = None


@toolset.tool("Find a company")
async def find_company(
    query: Annotated[
        str,
        Field(
            description="Ticker, CIK, or a name, present or former, or how it starts. People and "
            "funds work too.",
            min_length=1,
            max_length=150,
        ),
    ],
    context: Context,
    limit: Annotated[int, Field(description="Most matches to list.", ge=1, le=25)] = 10,
) -> FoundCompanies:
    """Identify a filer and get its profile: CIK, tickers, industry, fiscal year end, former names
    and its latest 10-K, 10-Q, 8-K and proxy.

    Covers listed companies, private filers, investment managers, funds and insiders. Other tools
    accept a ticker directly, so call this only when the ticker is unknown, a name is ambiguous,
    or the profile itself is wanted.
    """
    companies = services(context).companies
    matches = await companies.find(query, limit)
    chosen = await _clear_choice(context, query, matches)
    profile = _profile(chosen, await companies.history(chosen.cik)) if chosen else None
    others = [match for match in matches if chosen is None or match.cik != chosen.cik]
    last_filed = await companies.last_filed(others)
    return FoundCompanies(
        profile=profile,
        matches=table(
            ("cik", "name", "tickers", "exchange", "last_filed"),
            (
                {
                    "cik": match.cik,
                    "name": match.name,
                    "tickers": ", ".join(match.tickers),
                    "exchange": match.exchange,
                    "last_filed": last_filed.get(match.cik),
                }
                for match in others
            ),
        )
        if others
        else None,
        note=await companies.succession_note(chosen.cik)
        if chosen
        else (None if matches else "No filer matches. Try fewer words, or the legal name."),
    )


async def _clear_choice(context: Context, query: str, matches: list[Company]) -> Company | None:
    try:
        return await services(context).companies.resolve(query)
    except NotFoundError:
        return matches[0] if len(matches) == 1 else None


def _profile(company: Company, history: FilerHistory) -> CompanyProfile:
    data = history.profile
    business = (data.get("addresses") or {}).get("business") or {}
    year_end = data.get("fiscalYearEnd") or ""
    newest: dict[str, Filing] = {}
    for filing in own_reports(history.filings):
        if filing.form in _PERIODIC:
            newest.setdefault(filing.form, filing)
    return CompanyProfile(
        cik=company.cik,
        name=data["name"],
        tickers=data.get("tickers") or [],
        exchanges=sorted({exchange for exchange in data.get("exchanges") or [] if exchange}),
        industry=" ".join(filter(None, (data.get("sic"), data.get("sicDescription")))),
        filer_category=(data.get("category") or "").replace("<br>", "; "),
        fiscal_year_end=f"{year_end[:2]}-{year_end[2:]}" if len(year_end) == 4 else None,
        state_of_incorporation=data.get("stateOfIncorporationDescription"),
        location=", ".join(
            filter(None, (business.get("city"), business.get("stateOrCountryDescription")))
        ),
        former_names=[
            FormerName(name=former["name"], until=former["to"][:10])
            for former in (data.get("formerNames") or [])[:6]
        ],
        latest_filings=table(
            ("form", "accession", "filed", "period"),
            (
                {
                    "form": form,
                    "accession": filing.accession,
                    "filed": filing.filed,
                    "period": filing.period,
                }
                for form, filing in newest.items()
            ),
        )
        if newest
        else None,
    )
