"""Comparing one period's figures across every company that tags them."""

import asyncio
import re
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sec_filings_mcp.edgar.financials import FinancialData
from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.facts import CompanyFacts, Period, Span
from sec_filings_mcp.parse.figures import Financials, Frequency
from sec_filings_mcp.parse.metrics import BY_NAME, RATIOS, Kind, Metric
from sec_filings_mcp.parse.xml_text import parse_xml
from sec_filings_mcp.sec.client import DAYS_1, SecClient

_BY_INDUSTRY = "https://www.sec.gov/cgi-bin/browse-edgar"
_PAGE = 100
_MAX_PAGES = 60
_PAGES_AT_ONCE = 10
_ATOM = "{http://www.w3.org/2005/Atom}"
_QUARTER = re.compile(r"(\d{4})Q([1-4])")
_LEEWAY = 7
"""Days between one quarter's end and the next one's start, where they do not touch."""
_ALL_PERIODS = 100
_COMPANIES_AT_ONCE = 4
"""All the facts of a large company take some 25 MB of memory."""


@dataclass(frozen=True, slots=True)
class Observation:
    """One company's value of a metric in the period."""

    value: float
    accession: str
    start: date | None
    end: date
    concept: str
    is_computed: bool = False
    """True for a quarter that no filing states by itself: only the year to date is reported."""


class Screener:
    """Looks a metric up for all companies at once."""

    def __init__(self, client: SecClient, financials: FinancialData) -> None:
        self._client = client
        self._financials = financials

    async def values(
        self, names: Sequence[str], period: str, currency: str
    ) -> tuple[dict[str, dict[str, Observation]], dict[str, str]]:
        """Return `{metric: {cik: observation}}` and the companies' names."""
        needed: dict[str, None] = {}
        for name in names:
            for part in ingredients(name):
                needed.setdefault(part)
        companies: dict[str, str] = {}
        loaded = await asyncio.gather(
            *(self._metric(name, period, currency, companies) for name in needed)
        )
        found = dict(zip(needed, loaded, strict=True))
        for name in names:
            if name in RATIOS:
                found[name] = _ratio(name, found)
        return found, companies

    async def values_of(
        self, ciks: Iterable[str], names: Sequence[str], period: str, currency: str
    ) -> dict[str, dict[str, Observation]]:
        """Return `{metric: {cik: observation}}` for a few companies, from all of their facts.

        That finds more than the SEC's market-wide tables: cash flows by quarter, for one, are
        only reported from the start of the year.
        """
        needed = list(dict.fromkeys(part for name in names for part in ingredients(name)))
        found: dict[str, dict[str, Observation]] = {name: {} for name in needed}
        turns = asyncio.Semaphore(_COMPANIES_AT_ONCE)

        async def read(cik: str) -> None:
            async with turns:
                with suppress(NotFoundError):
                    facts = (await self._financials.company_facts(cik)).facts
                    for name, value in _in_period(facts, needed, period, currency).items():
                        found[name][cik] = value

        await asyncio.gather(*(read(cik) for cik in ciks))
        for name in names:
            if name in RATIOS:
                found[name] = _ratio(name, found)
        return found

    async def _metric(
        self, name: str, period: str, currency: str, companies: dict[str, str]
    ) -> dict[str, Observation]:
        metric = BY_NAME.get(name)
        if metric is None:
            for metric in _either_kind(name):
                if found := await self._concepts(metric, period, currency, companies):
                    return found
            return {}
        found = await self._concepts(metric, period, currency, companies)
        for formula in metric.formulas:
            parts = [part.strip("-?") for part in formula]
            loaded = await asyncio.gather(
                *(
                    self._metric(part, period, currency, companies)
                    if part in BY_NAME
                    else self._concepts(
                        Metric(part, metric.group, (part,), metric.kind, metric.unit),
                        period, currency, companies,
                    )
                    for part in parts
                )
            )  # fmt: skip
            required = [
                values
                for part, values in zip(formula, loaded, strict=True)
                if not part.endswith("?")
            ]
            for cik in set.intersection(*(set(values) for values in required)) - set(found):
                terms = [
                    (-1 if part.startswith("-") else 1, values[cik])
                    for part, values in zip(formula, loaded, strict=True)
                    if cik in values
                ]
                first = terms[0][1]
                found[cik] = Observation(
                    sum(sign * term.value for sign, term in terms),
                    first.accession,
                    first.start,
                    first.end,
                    " ".join(formula),
                    any(term.is_computed for _, term in terms),
                )
        return found

    async def _concepts(
        self, metric: Metric, period: str, currency: str, companies: dict[str, str]
    ) -> dict[str, Observation]:
        unit = {
            "currency": currency,
            "currency/shares": f"{currency}/shares",
            "shares": "shares",
        }[metric.unit]
        concepts = [name if ":" in name else f"us-gaap:{name}" for name in metric.concepts]
        tables = await asyncio.gather(
            *(self._rows(concept, unit, period, metric) for concept in concepts)
        )
        found: dict[str, Observation] = {}
        for rank, (concept, rows) in enumerate(zip(concepts, tables, strict=True)):
            for row in rows:
                cik = str(row["cik"]).zfill(10)
                companies.setdefault(cik, " ".join(row["entityName"].split()))
                if cik not in found or (rank < metric.rivals and row["val"] > found[cik].value):
                    found[cik] = Observation(
                        row["val"],
                        row["accn"],
                        date.fromisoformat(row["start"]) if "start" in row else None,
                        date.fromisoformat(row["end"]),
                        concept,
                        row.get("computed", False),
                    )
        return found

    async def _rows(
        self, concept: str, unit: str, period: str, metric: Metric
    ) -> list[dict[str, Any]]:
        if metric.kind is Kind.STOCK:
            instant = f"CY{period}I" if _QUARTER.fullmatch(period) else f"CY{period}Q4I"
            return await self._financials.frame(concept, unit, instant)
        rows = await self._financials.frame(concept, unit, f"CY{period}")
        # A year's earnings per share or average shares are not the sum of its quarters'.
        if metric.unit == "currency" and (quarter := _QUARTER.fullmatch(period)):
            year, number = int(quarter[1]), int(quarter[2])
            reported = {row["cik"] for row in rows}
            rows = rows + [
                row
                for row in await self._fourth_quarters(concept, unit, year, number)
                if row["cik"] not in reported
            ]
        return rows

    async def _fourth_quarters(
        self, concept: str, unit: str, year: int, number: int
    ) -> list[dict[str, Any]]:
        """Compute the quarter for companies whose fiscal year ends in it."""
        # The SEC files a period under the calendar year or quarter that holds its middle.
        years = {1: [year - 1], 2: [year - 1, year]}.get(number, [year])
        before = [divmod(year * 4 + number - 1 - back, 4) for back in (3, 2, 1)]
        *quarters, annual, more = await asyncio.gather(
            *(self._financials.frame(concept, unit, f"CY{y}Q{q + 1}") for y, q in before),
            *(self._financials.frame(concept, unit, f"CY{y}") for y in years),
            *([_no_rows()] if len(years) == 1 else []),
        )
        by_company = [{row["cik"]: row for row in rows} for rows in quarters]
        found = []
        for whole in [*annual, *more]:
            parts = [rows[whole["cik"]] for rows in by_company if whole["cik"] in rows]
            if len(parts) == len(before) and _lacks_one_quarter(whole, parts):
                value = whole["val"] - sum(part["val"] for part in parts)
                start = date.fromisoformat(parts[-1]["end"]) + timedelta(days=1)
                found.append({**whole, "val": value, "start": start.isoformat(), "computed": True})
        return found

    async def in_industry(self, sic: str) -> set[str]:
        """Return the CIKs of the companies EDGAR files under an industry code."""
        ciks: set[str] = set()
        for first in range(0, _MAX_PAGES, _PAGES_AT_ONCE):
            pages = await asyncio.gather(
                *(
                    self._industry_page(sic, page * _PAGE)
                    for page in range(first, first + _PAGES_AT_ONCE)
                )
            )
            ciks.update(*pages)
            if any(len(page) < _PAGE for page in pages):
                break
        return ciks

    async def _industry_page(self, sic: str, start: int) -> set[str]:
        body = await self._client.get(
            _BY_INDUSTRY,
            {
                "action": "getcompany", "SIC": sic, "type": "10-K", "start": str(start),
                "count": str(_PAGE), "output": "atom",
            },
            ttl=7 * DAYS_1,
        )  # fmt: skip
        return {(node.text or "").strip().zfill(10) for node in parse_xml(body).iter(f"{_ATOM}cik")}


def ingredients(name: str) -> list[str]:
    """Return the metrics a ratio is made of, or the name itself."""
    if name not in RATIOS:
        return [name]
    formula = RATIOS[name][0]
    return [word for word in re.findall(r"[a-z_]+", formula) if word in BY_NAME]


def _ratio(name: str, found: Mapping[str, dict[str, Observation]]) -> dict[str, Observation]:
    formula, compute = RATIOS[name]
    parts = ingredients(name)
    values = {}
    for cik in set.intersection(*(set(found[part]) for part in parts)):
        first = found[parts[0]][cik]
        try:
            value = compute({part: found[part][cik].value for part in parts})
        except ZeroDivisionError:
            continue
        values[cik] = Observation(
            round(value, 4),
            first.accession,
            first.start,
            first.end,
            formula,
            any(found[part][cik].is_computed for part in parts),
        )
    return values


async def _no_rows() -> list[dict[str, Any]]:
    return []


def _lacks_one_quarter(year: Mapping[str, Any], quarters: Sequence[Mapping[str, Any]]) -> bool:
    """Check that three quarters follow each other from the year's first day."""
    expected = date.fromisoformat(year["start"])
    for quarter in quarters:
        if abs((date.fromisoformat(quarter["start"]) - expected).days) > _LEEWAY:
            return False
        expected = date.fromisoformat(quarter["end"]) + timedelta(days=1)
    return Period(date.fromisoformat(year["end"]), expected).span is Span.QUARTER


def _either_kind(concept: str) -> list[Metric]:
    """Treat a bare XBRL concept as a flow and as a balance: its name does not say which."""
    return [Metric(concept, "income", (concept,), kind) for kind in (Kind.FLOW, Kind.STOCK)]


def _in_period(
    facts: CompanyFacts, names: Iterable[str], period: str, currency: str
) -> dict[str, Observation]:
    """Read a company's metrics for the period of its own whose middle falls in the calendar's."""
    financials = Financials(facts)
    if financials.currency != currency:
        return {}
    frequency: Frequency = "quarterly" if _QUARTER.fullmatch(period) else "annual"
    half = timedelta(days=45 if frequency == "quarterly" else 182)
    column = next(
        (
            column
            for column in financials.columns(frequency, _ALL_PERIODS)
            if _calendar(column.end - half, frequency) == period
        ),
        None,
    )
    if column is None:
        return {}
    found = {}
    for name in names:
        metrics = [BY_NAME[name]] if name in BY_NAME else _either_kind(name)
        figure = next(filter(None, (financials.figure(metric, column) for metric in metrics)), None)
        if figure:
            fact = figure.terms[0].fact
            found[name] = Observation(
                figure.value,
                fact.source.accession,
                column.start,
                column.end,
                figure.basis,
                any(term.sign < 0 for term in figure.terms),
            )
    return found


def _calendar(day: date, frequency: Frequency) -> str:
    return str(day.year) if frequency == "annual" else f"{day.year}Q{(day.month + 2) // 3}"
