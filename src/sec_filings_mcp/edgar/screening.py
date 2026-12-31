"""Comparing one period's figures across every company that tags them."""

import asyncio
import re
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, timedelta

from sec_filings_mcp.edgar.financials import FinancialData
from sec_filings_mcp.edgar.market import QUARTER, Market, Observation, kinds_of
from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.facts import CompanyFacts, Span
from sec_filings_mcp.parse.figures import Financials, Frequency
from sec_filings_mcp.parse.metrics import BY_NAME, RATIOS
from sec_filings_mcp.parse.xml_text import parse_xml
from sec_filings_mcp.sec.client import DAYS_1, SecClient

_BY_INDUSTRY = "https://www.sec.gov/cgi-bin/browse-edgar"
_PAGE = 100
_MAX_PAGES = 60
_PAGES_AT_ONCE = 10
_ATOM = "{http://www.w3.org/2005/Atom}"
_ALL_PERIODS = 100
_WHOLE = {Span.QUARTER, Span.YEAR}
"""When a company changes its year, the months in between are not one to compare."""
_COMPANIES_AT_ONCE = 4
"""All the facts of a large company take some 25 MB of memory."""


@dataclass
class Peers:
    """What a few companies' own facts say of one period."""

    values: dict[str, dict[str, Observation]]
    """By metric, then by CIK."""
    currencies: dict[str, str] = field(default_factory=dict)
    """What each company reports in."""
    gaps: dict[str, dict[str, str]] = field(default_factory=dict)
    """Why a figure was not computed, by CIK, then by metric."""


class Screener:
    """Looks a metric up for all companies at once."""

    def __init__(self, client: SecClient, financials: FinancialData) -> None:
        self._client = client
        self._financials = financials

    async def values(
        self, names: Sequence[str], period: str, currency: str
    ) -> tuple[dict[str, dict[str, Observation]], dict[str, str]]:
        """Return `{metric: {cik: observation}}` and the companies' names."""
        needed = list(dict.fromkeys(part for name in names for part in ingredients(name)))
        market = Market(self._financials, period, currency)
        loaded = await asyncio.gather(*(market.metric(name) for name in needed))
        found = dict(zip(needed, loaded, strict=True))
        for name in names:
            if name in RATIOS:
                found[name] = _ratio(name, found)
        return found, market.names

    async def values_of(
        self, ciks: Iterable[str], names: Sequence[str], period: str, currency: str
    ) -> Peers:
        """Return the metrics of a few companies, from all of their facts.

        That finds more than the SEC's market-wide tables: cash flows by quarter, for one, are
        only reported from the start of the year.
        """
        needed = list(dict.fromkeys(part for name in names for part in ingredients(name)))
        peers = Peers({name: {} for name in needed})
        turns = asyncio.Semaphore(_COMPANIES_AT_ONCE)

        async def read(cik: str) -> None:
            async with turns:
                with suppress(NotFoundError):
                    facts = (await self._financials.company_facts(cik)).facts
                    peers.currencies[cik] = facts.currency
                    if facts.currency == currency:
                        _add(peers, cik, facts, period)

        await asyncio.gather(*(read(cik) for cik in ciks))
        for name in names:
            if name in RATIOS:
                peers.values[name] = _ratio(name, peers.values)
        return peers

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
    for cik, first in found[parts[0]].items():
        if any(cik not in found[part] for part in parts):
            continue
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
            any(found[part][cik].is_provisional for part in parts),
        )
    return values


def _add(peers: Peers, cik: str, facts: CompanyFacts, period: str) -> None:
    """Add a company's metrics for the period of its own whose middle falls in the calendar's."""
    financials = Financials(facts)
    frequency: Frequency = "quarterly" if QUARTER.fullmatch(period) else "annual"
    half = timedelta(days=45 if frequency == "quarterly" else 180)
    column = next(
        (
            column
            for column in financials.columns(frequency, _ALL_PERIODS)
            if _calendar(column.end - half, frequency) == period and column.span in _WHOLE
        ),
        None,
    )
    if column is None:
        return
    for name, found in peers.values.items():
        metrics = [BY_NAME[name]] if name in BY_NAME else kinds_of(name)
        figure = next(filter(None, (financials.figure(metric, column) for metric in metrics)), None)
        if figure:
            found[cik] = Observation(
                figure.value,
                figure.terms[0].fact.source.accession,
                column.start,
                column.end,
                figure.basis,
                not figure.is_reported,
            )
    peers.gaps[cik] = {metric: reason for (metric, _), reason in financials.gaps.items()}


def _calendar(day: date, frequency: Frequency) -> str:
    return str(day.year) if frequency == "annual" else f"{day.year}Q{(day.month + 2) // 3}"
