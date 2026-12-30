"""Comparing one period's figures across every company that tags them."""

import asyncio
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from sec_filings_mcp.edgar.financials import FinancialData
from sec_filings_mcp.parse.metrics import BY_NAME, RATIOS, Kind, Metric
from sec_filings_mcp.parse.xml_text import parse_xml
from sec_filings_mcp.sec.client import DAYS_1, SecClient

_BY_INDUSTRY = "https://www.sec.gov/cgi-bin/browse-edgar"
_PAGE = 100
_MAX_PAGES = 60
_PAGES_AT_ONCE = 10
_ATOM = "{http://www.w3.org/2005/Atom}"
_QUARTER = re.compile(r"(\d{4})Q([1-4])")


@dataclass(frozen=True, slots=True)
class Observation:
    """One company's value of a metric in the period."""

    value: float
    accession: str
    start: date | None
    end: date
    concept: str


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
            for part in _ingredients(name):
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

    async def _metric(
        self, name: str, period: str, currency: str, companies: dict[str, str]
    ) -> dict[str, Observation]:
        metric = BY_NAME.get(name)
        if metric is None:  # A bare XBRL concept: it may be a flow or a balance.
            for kind in (Kind.FLOW, Kind.STOCK):
                metric = Metric(name, "income", (name,), kind)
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
        frame = _frame(period, instant=metric.kind is Kind.STOCK)
        concepts = [name if ":" in name else f"us-gaap:{name}" for name in metric.concepts]
        tables = await asyncio.gather(
            *(self._financials.frame(concept, unit, frame) for concept in concepts)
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
                    )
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


def _ingredients(name: str) -> list[str]:
    if name not in RATIOS:
        return [name]
    formula = RATIOS[name][0]
    return [word for word in re.findall(r"[a-z_]+", formula) if word in BY_NAME]


def _ratio(name: str, found: Mapping[str, dict[str, Observation]]) -> dict[str, Observation]:
    formula, compute = RATIOS[name]
    parts = _ingredients(name)
    values = {}
    for cik in set.intersection(*(set(found[part]) for part in parts)):
        first = found[parts[0]][cik]
        try:
            value = compute({part: found[part][cik].value for part in parts})
        except ZeroDivisionError:
            continue
        values[cik] = Observation(round(value, 4), first.accession, first.start, first.end, formula)
    return values


def _frame(period: str, *, instant: bool) -> str:
    """Turn `2025` or `2025Q3` into the name of an SEC frame."""
    if not instant:
        return f"CY{period}"
    return f"CY{period}I" if _QUARTER.fullmatch(period) else f"CY{period}Q4I"
