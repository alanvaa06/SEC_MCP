"""Mutual funds and ETFs: finding one, and the portfolios it has reported."""

import asyncio
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from sec_filings_mcp.edgar.companies import Companies
from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.forms import is_form
from sec_filings_mcp.parse.funds import (
    FundClass,
    FundReport,
    newest_fund_list,
    parse_fund_list,
    parse_fund_report,
)
from sec_filings_mcp.parse.identifiers import folder_url
from sec_filings_mcp.parse.xml_text import parse_xml
from sec_filings_mcp.sec.client import DAYS_1, FOREVER, HOURS_6, SecClient

_LISTS = (
    "https://www.sec.gov/data-research/sec-markets-data/investment-company-series-class-information"
)
_BROWSE = "https://www.sec.gov/cgi-bin/browse-edgar"
_ATOM = "{http://www.w3.org/2005/Atom}"
_FORM = "NPORT-P"
_SERIES = re.compile(r"S\d{9}", re.I)
_CLASS = re.compile(r"C\d{9}", re.I)
_WORD = re.compile(r"[a-z0-9]+")
_FILLER = {"the", "fund", "funds", "etf", "trust", "portfolio", "inc", "of"}
_SUGGESTIONS = 12


@dataclass(frozen=True, slots=True)
class Fund:
    """A portfolio that reports on its own. Trusts with a single one have no series ID."""

    cik: str
    trust: str
    series_id: str
    name: str
    classes: tuple[FundClass, ...]


@dataclass(frozen=True, slots=True)
class FundFiling:
    """A Form N-PORT."""

    accession: str
    form: str
    filed: date


class Funds:
    """Finds funds by ticker, series or name, and reads their Forms N-PORT."""

    def __init__(self, client: SecClient, companies: Companies) -> None:
        self._client = client
        self._companies = companies
        self._classes: tuple[str, list[FundClass]] | None = None

    async def find(self, query: str) -> Fund:
        """Return the one fund a ticker, series ID, class ID, CIK or name stands for."""
        query = query.strip()
        classes = await self._all_classes()
        if _SERIES.fullmatch(query):
            return _fund(classes, query.upper())
        if _CLASS.fullmatch(query):
            wanted = query.upper()
            return _fund(classes, next((c.series_id for c in classes if c.class_id == wanted), ""))
        if listed := await self._companies.fund_share_class(query):
            return _fund(classes, listed.series_id, listed.cik)
        by_ticker = await self._companies.listed(query)
        if by_ticker is None and (series := _named(classes, query)):
            if len(series) == 1:
                return _fund(classes, next(iter(series)))
            raise NotFoundError(_which(query, series.values()))
        company = by_ticker or await self._companies.resolve(query)
        series = {c.series_id: c for c in classes if c.cik == company.cik}
        if len(series) > 1:
            raise NotFoundError(_which(company.name, series.values()))
        if series:
            return _fund(classes, next(iter(series)))
        return Fund(company.cik, company.name, "", company.name, ())

    async def filings(self, fund: Fund, until: date | None, enough: int) -> list[FundFiling]:
        """List a fund's portfolio reports, newest first."""
        if not fund.series_id:
            found, _ = await self._companies.matching(
                fund.cik,
                lambda f: is_form(f.form, (_FORM,)) and (until is None or f.filed <= until),
                enough=enough,
            )
            return [FundFiling(f.accession, f.form, f.filed) for f in found]
        query = {
            "action": "getcompany", "CIK": fund.series_id, "type": _FORM,
            "count": "10", "output": "atom",
        }  # fmt: skip
        if until:
            query["dateb"] = until.strftime("%Y%m%d")
        feed = parse_xml(await self._client.get(_BROWSE, query, ttl=HOURS_6))
        return [
            FundFiling(
                (entry.findtext(f"{_ATOM}accession-number") or "").strip(),
                (entry.findtext(f"{_ATOM}filing-type") or _FORM).strip(),
                date.fromisoformat((entry.findtext(f"{_ATOM}filing-date") or "").strip()),
            )
            for entry in feed.iter(f"{_ATOM}content")
        ]

    async def newest(
        self, fund: Fund, filings: Iterable[FundFiling], before: date | None = None
    ) -> tuple[FundFiling, FundReport] | None:
        """Read the last portfolio, or the last from before a day, as last amended.

        An amendment may come months after its period, on top of newer reports.
        """
        newest: tuple[FundFiling, FundReport] | None = None
        for filing in filings:
            report = await self._report(fund, filing)
            if before is None or report.day < before:
                if newest is None or report.day > newest[1].day:
                    newest = filing, report
                if not filing.form.endswith("/A"):
                    break
        return newest

    async def _report(self, fund: Fund, filing: FundFiling) -> FundReport:
        url = f"{folder_url(fund.cik, filing.accession)}/primary_doc.xml"
        body = await self._client.get(url, ttl=FOREVER)
        return await asyncio.to_thread(parse_fund_report, body)

    async def _all_classes(self) -> list[FundClass]:
        link = newest_fund_list(await self._client.get(_LISTS, ttl=DAYS_1))
        if link is None:
            return []
        if self._classes is None or self._classes[0] != link:
            body = await self._client.get(link, ttl=DAYS_1)
            self._classes = (link, await asyncio.to_thread(parse_fund_list, body))
        return self._classes[1]


def _fund(classes: Iterable[FundClass], series_id: str, cik: str = "") -> Fund:
    found = tuple(c for c in classes if c.series_id == series_id and series_id)
    if found:
        return Fund(found[0].cik, found[0].trust, series_id, found[0].series, found)
    if cik:  # Newer than the SEC's yearly list: the report itself will tell its name.
        return Fund(cik, "", series_id, "", ())
    raise NotFoundError(
        "No fund has that ID. Pass a ticker (VFIAX, VOO), a series ID (S000002839), or the "
        "fund's name."
    )


def _named(classes: Iterable[FundClass], query: str) -> dict[str, FundClass]:
    """Find funds whose name, or trust and name, hold every word of the query."""
    words = _words(query)
    if not words:
        return {}
    exact: dict[str, FundClass] = {}
    close: dict[str, FundClass] = {}
    for one in classes:
        name = _words(one.series)
        if name == words:
            exact[one.series_id] = one
        elif words <= name | _words(one.trust):
            close[one.series_id] = one
    return exact or close


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower().replace("&", ""))) - _FILLER


def _which(query: str, series: Iterable[FundClass]) -> str:
    funds = sorted(series, key=lambda c: (len(c.series), c.series))
    options = "; ".join(f"{c.series} ({c.series_id})" for c in funds[:_SUGGESTIONS])
    more = f"; and {len(funds) - _SUGGESTIONS} more" if len(funds) > _SUGGESTIONS else ""
    return f"{query!r} stands for {len(funds)} funds. Pass a ticker or series ID: {options}{more}."
