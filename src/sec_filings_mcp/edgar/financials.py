"""XBRL financial data: a company's facts, and the statements and breakdowns of one filing."""

import asyncio
import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sec_filings_mcp.edgar.companies import Companies
from sec_filings_mcp.edgar.filings import Filings, OpenFiling
from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.facts import CompanyFacts
from sec_filings_mcp.parse.filing_index import Document
from sec_filings_mcp.parse.identifiers import folder_url, index_url
from sec_filings_mcp.parse.instance import (
    Dimension,
    InstanceFact,
    as_company_facts,
    facts_of,
    parse_instance,
    parse_labels,
    registrants,
)
from sec_filings_mcp.parse.reports import (
    Report,
    ReportEntry,
    StatementName,
    columns_of,
    find_statements,
    name_in,
    parse_filing_summary,
    parse_report,
    rows_of,
)
from sec_filings_mcp.parse.submissions import Filing
from sec_filings_mcp.sec.client import DAYS_1, FOREVER, HOURS_6, SecClient

_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
_FRAMES = "https://data.sec.gov/api/xbrl/frames/{taxonomy}/{name}/{unit}/{period}.json"
_REPORTS_WITH_FACTS = frozenset({"10-K", "10-Q", "10-KT", "10-QT", "20-F", "40-F"})
_MAX_ADDED = 4
_MONTHS_18 = timedelta(days=550)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LoadedFacts:
    """A company's facts, and the reports that had to be read one by one."""

    facts: CompanyFacts
    added: tuple[Filing, ...]
    reports_with: str | None = None
    """The parent whose reports are also this company's."""
    untagged: tuple[Filing, ...] = ()
    """Recent reports that the company filed without XBRL."""


class FinancialData:
    """Loads XBRL data."""

    def __init__(self, client: SecClient, companies: Companies, filings: Filings) -> None:
        self._client = client
        self._companies = companies
        self._filings = filings

    async def company_facts(self, cik: str, as_of: date | None = None) -> LoadedFacts:
        """Return every fact of a company.

        The SEC's own collection misses some reports, at times for months, and of a joint report
        it files the main company's figures under any one of the companies. The newest ones that
        it misses, up to a date, are read from the filings themselves.
        """
        until = as_of or date.max
        try:
            data: Mapping[str, Any] = await self._client.get_json(
                _FACTS.format(cik=cik), ttl=HOURS_6
            )
        except NotFoundError:
            data = {"facts": {}}
        missing = await self._missing_reports(cik, data, until)
        parent = await self._reports_with(cik, missing[0]) if missing else None
        if parent:
            data = await self._without_joint_reports(cik, data)
            missing = await self._missing_reports(cik, data, until)
        added = []
        for filing in missing[:_MAX_ADDED]:
            opened = await self._filings.open(index_url(cik, filing.accession))
            if found := await self._own_facts(opened):
                extra = as_company_facts(found, filing.accession, filing.form, filing.filed)
                data = _merge(data, extra)
                added.append(filing)
        if not data["facts"]:
            company = await self._companies.resolve(cik)
            if parent:
                raise NotFoundError(not_told_apart(company.name, parent))
            raise NotFoundError(
                f"{company.name} has no XBRL financial data: companies tag their reports since "
                "2009-2011, and people and most funds never do. For older reports, read the text "
                "with read_filing."
            )
        reports = await self._reports(cik, until)
        untagged = tuple(
            filing for filing in reports
            if not filing.has_xbrl and filing.filed > reports[0].filed - _MONTHS_18
        )  # fmt: skip
        facts = await asyncio.to_thread(CompanyFacts, data)
        return LoadedFacts(facts, tuple(added), parent, untagged)

    async def _reports(self, cik: str, until: date) -> list[Filing]:
        filings = (await self._companies.history(cik)).filings
        return [f for f in filings if f.form in _REPORTS_WITH_FACTS and f.filed <= until]

    async def _missing_reports(
        self, cik: str, data: Mapping[str, Any], until: date
    ) -> list[Filing]:
        """Return the reports that the SEC's collection does not have, newest first."""
        reports = [filing for filing in await self._reports(cik, until) if filing.has_xbrl]
        if not reports:
            return []
        known = _filings_in(data)
        since = min([*known.values(), reports[0].filed - _MONTHS_18])
        return [f for f in reports if f.accession not in known and f.filed > since]

    async def _reports_with(self, cik: str, report: Filing) -> str | None:
        """Return whose report it mainly is, when that is another company."""
        opened = await self._filings.open(index_url(cik, report.accession))
        companies = await self._companies_in(opened)
        main = next((cik for cik, dimension in companies.items() if dimension is None), None)
        if main in {None, cik}:
            return None
        return next((p.name for p in opened.index.filers if p.cik == main), main)

    async def _companies_in(self, filing: OpenFiling) -> dict[str, Dimension | None]:
        """Map each company of a joint report to what sets its facts apart there."""
        if not filing.is_joint:
            return {}
        facts = await self._instance_or_none(filing) or []
        return registrants(facts, [party.cik for party in filing.index.filers])

    async def _without_joint_reports(self, cik: str, data: Mapping[str, Any]) -> Mapping[str, Any]:
        accessions = list(_filings_in(data))
        opened = await asyncio.gather(
            *(self._filings.open(index_url(cik, accession)) for accession in accessions)
        )
        joint = {filing.accession for filing in opened if filing.is_joint}
        return {**data, "facts": _without(data["facts"], joint)}

    async def _own_facts(self, filing: OpenFiling) -> list[InstanceFact] | None:
        """Return the facts of the company named, when others report in the same filing.

        None when they are not told apart, or nothing is tagged.
        """
        facts = await self._instance_or_none(filing)
        if facts is None or not (filing.is_joint and filing.is_named):
            return facts
        companies = registrants(facts, [party.cik for party in filing.index.filers])
        if filing.cik not in companies:
            return None
        company = companies[filing.cik]
        return facts_of(facts, company) or None if company else facts

    async def instance(self, filing: OpenFiling) -> list[InstanceFact]:
        """Return every fact tagged in a filing, dimensions included.

        Of a joint report, those of the company named, or of the main one.
        """
        if facts := await self._own_facts(filing):
            return facts
        if filing.is_joint and await self._instance_or_none(filing):
            others = "; ".join(p.name for p in filing.index.filers if p.cik != filing.cik)
            raise NotFoundError(not_told_apart(filing.filer, others))
        raise NotFoundError(_no_xbrl(filing))

    async def statement_of(self, filing: OpenFiling, name: StatementName) -> Report | None:
        """Return a financial statement, of the company named when several report jointly."""
        entries = await self.reports(filing)
        company = None
        if filing.is_joint and filing.is_named:
            companies = await self._companies_in(filing)
            if filing.cik not in companies:
                return None
            company = companies[filing.cik]
        found = [await self.report(filing, entry) for entry in find_statements(entries, name)]
        if company is None or not found:
            return next(iter(found), None)
        if name == "equity":  # Its columns are the parts of equity, so companies are there too.
            names = await self._names_in(filing, entries, company)
            parts = [columns_of(report, names) for report in found]
        else:
            parts = [rows_of(report, company) for report in found]
        shares = {
            len(part.rows) / len(report.rows): part
            for part, report in zip(parts, found, strict=True) if part
        }  # fmt: skip
        return shares[max(shares)] if shares else None

    async def _names_in(
        self, filing: OpenFiling, entries: Sequence[ReportEntry], company: Dimension
    ) -> set[str]:
        """Return what the statements of a joint report call one of its companies."""
        others = [*find_statements(entries, "balance"), *find_statements(entries, "income")]
        reports = await asyncio.gather(*(self.report(filing, entry) for entry in others))
        return {name_in(report, company) for report in reports} - {""}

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


def not_told_apart(name: str, others: str) -> str:
    """Explain why a company that reports jointly has no figures of its own."""
    return (
        f"{name} reports jointly with {others}, and the reports do not mark which figures are its "
        "own. Look for its name with get_statement (report='list') or search_in_filing, or ask "
        "for the other company."
    )


def _no_xbrl(filing: OpenFiling) -> str:
    return (
        f"{filing.index.form} {filing.accession}, filed {filing.index.filed}, has no XBRL "
        "financial data. Read its text with read_filing, or look for a table with "
        "search_in_filing."
    )


def _filings_in(data: Mapping[str, Any]) -> dict[str, date]:
    """Map the reports behind a company's facts to the day each was filed."""
    filed = {
        row["accn"]: row["filed"]
        for taxonomy, concepts in data["facts"].items()
        if taxonomy in {"us-gaap", "ifrs-full"}
        for concept in concepts.values()
        for rows in concept["units"].values()
        for row in rows
        if row["form"].removesuffix("/A") in _REPORTS_WITH_FACTS
    }
    return {accession: date.fromisoformat(day) for accession, day in filed.items()}


def _without(facts: Mapping[str, Any], filings: Collection[str]) -> dict[str, Any]:
    """Drop the facts of some filings."""
    left: dict[str, Any] = {}
    for taxonomy, concepts in facts.items():
        for name, concept in concepts.items():
            for unit, rows in concept["units"].items():
                if others := [row for row in rows if row["accn"] not in filings]:
                    kept = left.setdefault(taxonomy, {}).setdefault(name, {**concept, "units": {}})
                    kept["units"][unit] = others
    return left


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
