"""XBRL financial data: a company's facts, and the statements and breakdowns of one filing."""

import asyncio
import logging
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Any

from sec_filings_mcp.edgar.accounts import filings_of_others, first_with_assets, total_assets
from sec_filings_mcp.edgar.companies import Companies, Predecessor
from sec_filings_mcp.edgar.filings import Filings, OpenFiling
from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.facts import CompanyFacts, Source
from sec_filings_mcp.parse.filing_index import Document
from sec_filings_mcp.parse.identifiers import (
    company_facts_url,
    folder_url,
    frame_url,
    index_url,
)
from sec_filings_mcp.parse.instance import (
    Dimension,
    InstanceFact,
    as_company_facts,
    facts_of,
    mark_of_main,
    parse_instance,
    parse_labels,
    registrants,
)
from sec_filings_mcp.parse.reports import (
    Report,
    ReportEntry,
    StatementName,
    agree,
    find_statements,
    name_in,
    parse_filing_summary,
    parse_report,
    part_of,
    part_without,
)
from sec_filings_mcp.parse.submissions import Filing, own_reports
from sec_filings_mcp.sec.client import DAYS_1, FOREVER, HOURS_6, SecClient

_REPORTS_WITH_FACTS = frozenset({"10-K", "10-Q", "10-KT", "10-QT", "20-F", "40-F"})
_MAX_ADDED = 4
_CLOSE = 0.1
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
    predecessor: Predecessor | None = None
    """Whose reports the facts from before the company replaced it are from."""

    def filer_of(self, source: Source, cik: str) -> str:
        """Return the CIK under which a report that some fact is from was filed."""
        earlier = self.predecessor
        return earlier.company.cik if earlier and source.filed < earlier.until else cik


class FinancialData:
    """Loads XBRL data."""

    def __init__(self, client: SecClient, companies: Companies, filings: Filings) -> None:
        self._client = client
        self._companies = companies
        self._filings = filings

    async def company_facts(self, cik: str, as_of: date | None = None) -> LoadedFacts:
        """Return every fact of a company, or those that were public on a date.

        After a holding-company reorganization, those of the filer that it replaced come first.
        """
        until = as_of or date.max
        data, added, parent = await self._gathered(cik, until)
        known = _filings_in(data)
        reports = await self._reports(cik, until)
        predecessor, data = await self._continued(cik, data, until)
        if predecessor:
            last_day = min(until, predecessor.until - timedelta(days=1))
            reports += await self._reports(predecessor.company.cik, last_day)
        if as_of:
            day = as_of.isoformat()
            data = {**data, "facts": _only(data["facts"], lambda row: row["filed"] <= day)}
        if not data["facts"]:
            company = await self._companies.resolve(cik)
            if parent:
                raise NotFoundError(not_told_apart(company.name, parent))
            if as_of and known:
                raise NotFoundError(
                    f"{company.name} had filed nothing with XBRL by {as_of}: its first such report "
                    f"is from {min(known.values())}. If the business is older, it may have filed "
                    "under another CIK: find_company lists companies with a similar name."
                )
            raise NotFoundError(
                f"{company.name} has no XBRL financial data: companies tag their reports since "
                "2009-2011, and people and most funds never do. For older reports, read the text "
                "with read_filing."
            )
        untagged = tuple(
            filing for filing in reports
            if not filing.has_xbrl and filing.filed > reports[0].filed - _MONTHS_18
        )  # fmt: skip
        since = predecessor.until if predecessor else date.min
        facts = await asyncio.to_thread(CompanyFacts, data, since)
        return LoadedFacts(facts, added, parent, untagged, predecessor)

    async def _continued(
        self, cik: str, data: Mapping[str, Any], until: date
    ) -> tuple[Predecessor | None, Mapping[str, Any]]:
        """Return the filer whose accounts a company carries on, and the facts of both.

        It must have published total assets that the company states for the same day. Baker Hughes
        Co. replaced Baker Hughes Inc., but goes on with the accounts of a unit of General Electric.
        The company's own facts count from its first report with those accounts, which may come
        before the notice. Until then it was a shell with nothing.
        """
        if _filings_in(data):
            predecessor = await self._companies.continued(cik)
        else:
            predecessor = await self._companies.predecessor(cik)
        if predecessor is None:
            return None, data
        last_day = predecessor.until - timedelta(days=1)
        older, _, _ = await self._gathered(predecessor.company.cik, min(until, last_day))
        if _filings_in(data):
            began = first_with_assets(data, total_assets(older, predecessor.until))
            if began is None:
                return None, data
            predecessor = replace(predecessor, until=min(began, predecessor.until))
        change = predecessor.until.isoformat()
        facts = _only(older["facts"], lambda row: row["filed"] < change)
        own = {**data, "facts": _only(data["facts"], lambda row: row["filed"] >= change)}
        return (predecessor, _merge(own, facts)) if facts else (None, data)

    async def _gathered(
        self, cik: str, until: date
    ) -> tuple[Mapping[str, Any], tuple[Filing, ...], str | None]:
        """Return a filer's facts, the reports read one by one for them, and who else's these are.

        The SEC's own collection misses some reports, at times for months, and of a joint report
        it files the main company's figures under any one of the companies. The newest ones that
        it misses, up to a date, are read from the filings themselves.
        """
        try:
            data: Mapping[str, Any] = await self._client.get_json(
                company_facts_url(cik), ttl=HOURS_6
            )
        except NotFoundError:
            data = {"facts": {}}
        if of_others := filings_of_others(data):
            data = {**data, "facts": _only(data["facts"], lambda row: row["accn"] not in of_others)}
        missing = await self._missing_reports(cik, data, until)
        parent = await self._reports_with(cik, missing[0]) if missing else None
        if parent:
            data = await self._without_joint_reports(cik, data)
            missing = await self._missing_reports(cik, data, until)
        known = _filings_in(data)
        added = []
        for filing in missing[:_MAX_ADDED]:
            opened = await self._filings.open(index_url(cik, filing.accession))
            if filing.accession in known and not opened.is_joint:
                continue
            if found := await self._own_facts(opened):
                extra = as_company_facts(found, filing.accession, filing.form, filing.filed)
                data = _merge(data, extra)
                added.append(filing)
        return data, tuple(added), parent

    async def _reports(self, cik: str, until: date) -> list[Filing]:
        filings = own_reports((await self._companies.history(cik)).filings)
        return [f for f in filings if f.form in _REPORTS_WITH_FACTS and f.filed <= until]

    async def _missing_reports(
        self, cik: str, data: Mapping[str, Any], until: date
    ) -> list[Filing]:
        """Return the reports that the SEC's collection does not have, newest first.

        And the recent ones that it has without a balance sheet: a joint report may mark even the
        main company's facts, which the SEC then leaves out.
        """
        reports = [filing for filing in await self._reports(cik, until) if filing.has_xbrl]
        if not reports:
            return []
        known = _filings_in(data)
        whole = _filings_in(data, {"Assets"})
        recent = reports[0].filed - _MONTHS_18
        since = min([*known.values(), recent])
        return [
            f for f in reports
            if (f.accession not in known and f.filed > since)
            or (f.accession not in whole and f.filed > recent)
        ]  # fmt: skip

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
        return {**data, "facts": _only(data["facts"], lambda row: row["accn"] not in joint)}

    async def _own_facts(self, filing: OpenFiling) -> list[InstanceFact] | None:
        """Return the facts of the company named, or of the main one, in a joint report.

        None when they are not told apart, or nothing is tagged.
        """
        facts = await self._instance_or_none(filing)
        if facts is None or not filing.is_joint:
            return facts
        companies = registrants(facts, [party.cik for party in filing.index.filers])
        if filing.is_named and filing.cik not in companies:
            return None
        if filing.is_named and (company := companies[filing.cik]):
            return facts_of(facts, company) or None
        mark = mark_of_main(facts, [other for other in companies.values() if other])
        return [*facts_of(facts, mark), *facts] if mark else facts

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
        kinds: list[StatementName] = [name]
        if name == "income":  # Some companies only have one of comprehensive income.
            kinds.append("comprehensive_income")
        companies = await self._companies_in(filing)
        if not companies or (filing.is_named and filing.cik not in companies):
            chosen = [] if filing.is_joint and filing.is_named else find_statements(entries, name)
            return await self.report(filing, chosen[0]) if chosen else None
        company = companies[filing.cik] if filing.is_named else None
        called = await self._names_in(filing, entries, filter(None, companies.values()))
        for kind in kinds:
            chosen = find_statements(entries, kind)
            found = await asyncio.gather(*(self.report(filing, entry) for entry in chosen))
            if company is None:
                others = {one for names in called.values() for one in names}
                parts = (part_without(report, others) for report in found)
                part = next(filter(None, parts), None)
            else:
                part = _most_complete(found, called[company])
            if part:
                return part
        return None

    async def _names_in(
        self, filing: OpenFiling, entries: Sequence[ReportEntry], companies: Iterable[Dimension]
    ) -> dict[Dimension, set[str]]:
        """Return what the statements of a joint report call each of its companies."""
        chosen = [*find_statements(entries, "balance"), *find_statements(entries, "income")]
        reports = await asyncio.gather(*(self.report(filing, entry) for entry in chosen))
        return {
            company: {name_in(report, company) for report in reports} - {""}
            for company in companies
        }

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
        """Return one rendered statement or note.

        In a few filings the heading of a statement says "in Thousands" of whole amounts: another
        statement that shares one with it tells. And where two currencies have the same sign, the
        facts of the filing tell which scale is whose.
        """
        report = await self._rendered(filing, entry)
        if report.has_unclear_scales and (facts := await self._instance_or_none(filing)):
            return await self._rendered(filing, entry, tagged=_by_unit(facts))
        if not report.may_be_whole or entry.category != "statement":
            return report
        whole = await self._rendered(filing, entry, is_whole=True)
        entries = await self.reports(filing)
        kinds: list[StatementName] = ["cash_flow", "balance", "income"]
        for one in (one for kind in kinds for one in find_statements(entries, kind)[:1]):
            if one != entry:
                other = await self._rendered(filing, one)
                for version in (report, whole):
                    if agree(version, other):
                        return version
        return report

    async def _rendered(
        self,
        filing: OpenFiling,
        entry: ReportEntry,
        *,
        is_whole: bool = False,
        tagged: Mapping[str, set[float]] | None = None,
    ) -> Report:
        url = f"{folder_url(filing.cik, filing.accession)}/{entry.file}"
        body = await self._client.get(url, ttl=FOREVER)
        return await asyncio.to_thread(
            parse_report, body, entry.file, is_whole=is_whole, tagged=tagged
        )

    async def frame(self, concept: str, unit: str, period: str) -> list[dict[str, Any]]:
        """Return one concept across all companies for a calendar period, such as `CY2025Q3I`."""
        url = frame_url(concept, unit, period)
        try:
            rows: list[dict[str, Any]] = (await self._client.get_json(url, ttl=DAYS_1))["data"]
        except NotFoundError:
            # Many concepts have no frame for a period: remember it, or each screen asks again.
            self._client.cache.put(url, b'{"data": []}', DAYS_1)
            return []
        return rows


def _by_unit(facts: Iterable[InstanceFact]) -> dict[str, set[float]]:
    """Collect the amounts that a filing tags, without their sign."""
    amounts: dict[str, set[float]] = {}
    for fact in facts:
        if fact.unit and not isinstance(fact.value, str):
            amounts.setdefault(fact.unit, set()).add(abs(fact.value))
    return amounts


def _instance_document(filing: OpenFiling) -> Document | None:
    documents = filing.index.documents
    for document in documents:
        if document.name.endswith("_htm.xml"):
            return document
    return next((d for d in documents if d.type.endswith(".INS")), None)


def _most_complete(reports: Sequence[Report], names: Collection[str]) -> Report | None:
    """Return the part about one company of the statement that is mostly about it.

    The likeliest statement comes first. Still, the parent's own may have a few rows about it.
    """
    parts = [part_of(report, names) for report in reports]
    shares = [
        len(part.rows) / len(report.rows) if part else 0
        for part, report in zip(parts, reports, strict=True)
    ]
    most = max(shares, default=0)
    return next(
        (part for part, share in zip(parts, shares, strict=True) if share > most - _CLOSE), None
    )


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


def _filings_in(data: Mapping[str, Any], names: Collection[str] = ()) -> dict[str, date]:
    """Map the reports behind a company's facts, or some of them, to the day each was filed."""
    filed = {
        row["accn"]: row["filed"]
        for taxonomy, concepts in data["facts"].items()
        if taxonomy in {"us-gaap", "ifrs-full"}
        for name, concept in concepts.items()
        if not names or name in names
        for rows in concept["units"].values()
        for row in rows
        if row["form"].removesuffix("/A") in _REPORTS_WITH_FACTS
    }
    return {accession: date.fromisoformat(day) for accession, day in filed.items()}


def _only(facts: Mapping[str, Any], wanted: Callable[[Mapping[str, Any]], bool]) -> dict[str, Any]:
    """Keep the facts whose row passes a test."""
    left: dict[str, Any] = {}
    for taxonomy, concepts in facts.items():
        for name, concept in concepts.items():
            for unit, rows in concept["units"].items():
                if chosen := [row for row in rows if wanted(row)]:
                    kept = left.setdefault(taxonomy, {}).setdefault(name, {**concept, "units": {}})
                    kept["units"][unit] = chosen
    return left


def _merge(data: Mapping[str, Any], extra: Mapping[str, Any]) -> Mapping[str, Any]:
    """Add more facts without touching the original, which the cache may share."""
    facts = {taxonomy: dict(concepts) for taxonomy, concepts in data["facts"].items()}
    for taxonomy, concepts in extra.items():
        known = facts.setdefault(taxonomy, {})
        for name, more in concepts.items():
            units = more["units"]
            concept = known.get(name, {"label": None, "description": None, **more, "units": {}})
            merged = {
                unit: [*concept["units"].get(unit, []), *units.get(unit, [])]
                for unit in {*concept["units"], *units}
            }
            known[name] = {**concept, "units": merged}
    return {**data, "facts": facts}
