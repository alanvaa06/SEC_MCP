"""XBRL financial data: a company's facts, and the statements and breakdowns of one filing."""

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from sec_filings_mcp.edgar.companies import Companies
from sec_filings_mcp.edgar.filings import Filings, OpenFiling
from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.facts import CompanyFacts
from sec_filings_mcp.parse.filing_index import Document
from sec_filings_mcp.parse.identifiers import folder_url
from sec_filings_mcp.parse.instance import (
    InstanceFact,
    as_company_facts,
    parse_instance,
    parse_labels,
)
from sec_filings_mcp.parse.reports import Report, ReportEntry, parse_filing_summary, parse_report
from sec_filings_mcp.parse.submissions import Filing
from sec_filings_mcp.sec.client import DAYS_1, FOREVER, HOURS_6, SecClient

_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
_FRAMES = "https://data.sec.gov/api/xbrl/frames/{taxonomy}/{name}/{unit}/{period}.json"
_REPORTS_WITH_FACTS = frozenset({"10-K", "10-Q", "10-KT", "10-QT", "20-F", "40-F"})
_MAX_ADDED = 4
_MONTHS_18 = 550

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LoadedFacts:
    """A company's facts, and the reports that had to be read one by one."""

    facts: CompanyFacts
    added: tuple[Filing, ...]


class FinancialData:
    """Loads XBRL data."""

    def __init__(self, client: SecClient, companies: Companies, filings: Filings) -> None:
        self._client = client
        self._companies = companies
        self._filings = filings

    async def company_facts(self, cik: str) -> LoadedFacts:
        """Return every fact of a company.

        The SEC's own collection misses some reports, at times for months. Those newer than
        the last one it has are read from the filings themselves.
        """
        try:
            data: Mapping[str, Any] = await self._client.get_json(
                _FACTS.format(cik=cik), ttl=HOURS_6
            )
        except NotFoundError:
            data = {"facts": {}}
        newest = _newest_filed(data)
        added = []
        for filing in await self._reports_after(cik, newest):
            opened = await self._filings.open(filing.accession)
            if found := await self._instance_or_none(opened):
                extra = as_company_facts(found, filing.accession, filing.form, filing.filed)
                data = _merge(data, extra)
                added.append(filing)
        if not data["facts"]:
            company = await self._companies.resolve(cik)
            raise NotFoundError(
                f"{company.name} has no XBRL financial data: companies tag their reports since "
                "2009-2011, and people and most funds never do. For older reports, read the text "
                "with read_filing."
            )
        return LoadedFacts(await asyncio.to_thread(CompanyFacts, data), tuple(added))

    async def _reports_after(self, cik: str, newest: date | None) -> list[Filing]:
        history = await self._companies.history(cik)
        reports = [filing for filing in history.filings if filing.form in _REPORTS_WITH_FACTS]
        if not reports:
            return []
        since = newest or date.fromordinal(reports[0].filed.toordinal() - _MONTHS_18)
        return [filing for filing in reports if filing.filed > since][:_MAX_ADDED]

    async def instance(self, filing: OpenFiling) -> list[InstanceFact]:
        """Return every fact tagged in a filing, dimensions included."""
        facts = await self._instance_or_none(filing)
        if facts is None:
            raise NotFoundError(_no_xbrl(filing))
        return facts

    async def _instance_or_none(self, filing: OpenFiling) -> list[InstanceFact] | None:
        document = _instance_document(filing)
        if document is None:
            return None
        body = await self._filings.body(filing, document)
        return await asyncio.to_thread(parse_instance, body)

    async def labels(self, filing: OpenFiling) -> dict[str, str]:
        """Return the filer's own labels for its concepts and members."""
        for document in filing.index.documents:
            if document.type.endswith(".LAB"):
                body = await self._filings.body(filing, document)
                return await asyncio.to_thread(parse_labels, body)
        return {}

    async def reports(self, filing: OpenFiling) -> list[ReportEntry]:
        """List the statements and notes the SEC rendered from a filing's XBRL."""
        url = f"{folder_url(filing.cik, filing.accession)}/FilingSummary.xml"
        try:
            return parse_filing_summary(await self._client.get(url, ttl=FOREVER))
        except NotFoundError:
            raise NotFoundError(_no_xbrl(filing)) from None

    async def report(self, filing: OpenFiling, entry: ReportEntry) -> Report:
        """Return one rendered statement or note."""
        url = f"{folder_url(filing.cik, filing.accession)}/{entry.file}"
        body = await self._client.get(url, ttl=FOREVER)
        return await asyncio.to_thread(parse_report, body, entry.file)

    async def frame(self, concept: str, unit: str, period: str) -> list[dict[str, Any]]:
        """Return one concept across all companies for a calendar period, such as `CY2025Q3I`."""
        taxonomy, _, name = concept.rpartition(":")
        url = _FRAMES.format(
            taxonomy=taxonomy or "us-gaap",
            name=name,
            unit=unit.replace("/", "-per-"),
            period=period,
        )
        try:
            rows: list[dict[str, Any]] = (await self._client.get_json(url, ttl=DAYS_1))["data"]
        except NotFoundError:
            # Many concepts have no frame for a period: remember it, or each screen asks again.
            self._client.cache.put(url, b'{"data": []}', DAYS_1)
            return []
        return rows


def _instance_document(filing: OpenFiling) -> Document | None:
    documents = filing.index.documents
    for document in documents:
        if document.name.endswith("_htm.xml"):
            return document
    return next((d for d in documents if d.type.endswith(".INS")), None)


def _no_xbrl(filing: OpenFiling) -> str:
    return (
        f"{filing.index.form} {filing.accession}, filed {filing.index.filed}, has no XBRL "
        "financial data. Read its text with read_filing, or look for a table with "
        "search_in_filing."
    )


def _newest_filed(data: Mapping[str, Any]) -> date | None:
    dates = {
        row["filed"]
        for taxonomy, concepts in data["facts"].items()
        if taxonomy in {"us-gaap", "ifrs-full"}
        for concept in concepts.values()
        for rows in concept["units"].values()
        for row in rows
        if row["form"].removesuffix("/A") in _REPORTS_WITH_FACTS
    }
    return date.fromisoformat(max(dates)) if dates else None


def _merge(data: Mapping[str, Any], extra: Mapping[str, Any]) -> Mapping[str, Any]:
    """Add a filing's facts without touching the original, which the cache may share."""
    facts = {taxonomy: dict(concepts) for taxonomy, concepts in data["facts"].items()}
    for taxonomy, concepts in extra.items():
        known = facts.setdefault(taxonomy, {})
        for name, units in concepts.items():
            concept = known.get(name, {"label": None, "description": None, "units": {}})
            merged = {
                unit: [*concept["units"].get(unit, []), *units.get(unit, [])]
                for unit in {*concept["units"], *units}
            }
            known[name] = {**concept, "units": merged}
    return {**data, "facts": facts}
