"""One period's figures for every company, from the SEC's tables of a concept across all of them."""

import asyncio
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from itertools import chain
from typing import Any

from sec_filings_mcp.edgar.financials import FinancialData
from sec_filings_mcp.parse.facts import Period, Span
from sec_filings_mcp.parse.metrics import (
    BY_NAME,
    Kind,
    Metric,
    Unit,
    add_up,
    costs_left_out,
    describe,
)

QUARTER = re.compile(r"(\d{4})Q([1-4])")
LAST_IFRS_YEAR = 2020
"""The SEC has made no tables of IFRS concepts for later periods."""

_OUT_OF_USE = frozenset(
    f"us-gaap:{name}"
    for name in (
        "SalesRevenueNet", "SalesRevenueGoodsNet", "SalesRevenueServicesNet", "CostOfGoodsSold",
        "CostOfServices", "ElectricUtilityRevenue", "RealEstateRevenueNet", "OilAndGasRevenue",
        "HealthCareOrganizationRevenue",
    )
)  # fmt: skip
"""Concepts that the revenue standard of 2018 replaced: not worth a request for later years."""
_LAST_YEAR_OF_USE = 2019
_ONLY_OF_SUBSIDIARIES = frozenset(
    {"us-gaap:RegulatedOperatingRevenueElectricNonNuclear", "us-gaap:RegulatedOperatingRevenueGas"}
)
"""Whoever has them in the SEC's tables states a total too. A subsidiary, not there, may not."""
_LEEWAY = 7
"""Days between one quarter's end and the next one's start, where they do not touch."""
_FEW = 10
"""Too few companies report a concept by year to look up its quarters."""
_IN_PROXY_STATEMENTS = frozenset({"us-gaap:NetIncomeLoss", "us-gaap:ProfitLoss"})
_FAR, _CLOSE = 30, 0.05
_EPS = ("us-gaap:EarningsPerShareBasic", "/shares")
_SHARES = "us-gaap:WeightedAverageNumberOfSharesOutstandingBasic"
_CASH_FLOW = "us-gaap:NetCashProvidedByUsedInOperatingActivities"
_YEAR_ENDS = (_CASH_FLOW, "us-gaap:NetIncomeLoss", "us-gaap:ProfitLoss", "ifrs-full:ProfitLoss")

Row = Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Observation:
    """One company's value of a metric in the period."""

    value: float
    accession: str
    start: date | None
    end: date
    concept: str
    is_computed: bool = False
    """True for a value that no filing states: a quarter, when only the year to date is reported,
    or a sum of other lines."""
    is_provisional: bool = False
    """True for a balance that is not of the last day of the company's fiscal year."""


class Market:
    """Evaluates metrics for all companies in one calendar year, or quarter."""

    def __init__(self, financials: FinancialData, period: str, currency: str) -> None:
        self._financials = financials
        self._currency = currency
        self._period = period
        quarter = QUARTER.fullmatch(period)
        self._year = int(period[:4])
        self._quarter = int(quarter[2]) if quarter else None
        self._named: dict[str, tuple[str, str]] = {}

    @property
    def names(self) -> dict[str, str]:
        """The companies' names by CIK, as in the last of the reports seen."""
        return {cik: name for cik, (_, name) in self._named.items()}

    async def metric(self, name: str) -> dict[str, Observation]:
        """Return a metric, or a bare XBRL concept, by CIK."""
        if name in BY_NAME:
            return await self._evaluate(BY_NAME[name])
        for kind, unit in _KINDS_OF_CONCEPT:
            if found := await self._evaluate(Metric.of(name, kind, unit)):
                return found
        return {}

    async def _evaluate(self, metric: Metric) -> dict[str, Observation]:
        parts = await asyncio.gather(*(self._part(name, metric) for name in metric.mentions))
        tables = dict(zip(metric.mentions, parts, strict=True))
        found = await asyncio.to_thread(_evaluate, metric, tables)
        if metric.name == "gross_profit":
            await self._drop_wrong_gross_profits(found)
        return found

    async def _part(self, name: str, metric: Metric) -> dict[str, Observation]:
        if name in BY_NAME:
            return await self._evaluate(BY_NAME[name])
        concept = name if ":" in name else f"us-gaap:{name}"
        if not self._has_tables(concept):
            return {}
        unit = {
            "currency": self._currency,
            "currency/shares": f"{self._currency}/shares",
            "shares": "shares",
        }[metric.unit]
        ends: Mapping[int, str] | None = None
        if metric.kind is Kind.STOCK:
            # A company's balances at the end of its fiscal year are spread over five tables, by
            # quarter. The one of December ranks the companies well enough.
            rows = await self._table(
                concept, unit, f"{self._period}{'' if self._quarter else 'Q4'}I"
            )
            ends = None if self._quarter else await self._year_ends()
        else:
            rows = await self._table(concept, unit, self._period)
            # A year's earnings per share or average shares are not the sum of its quarters'.
            if self._quarter and metric.unit == "currency":
                rows = [*rows, *await self._fourth_quarters(concept, unit, rows)]
        found = {}
        for row in rows:
            cik = str(row["cik"]).zfill(10)
            named = (row["accn"][11:], " ".join(row["entityName"].split()))
            self._named[cik] = max(named, self._named.get(cik, named))
            found[cik] = Observation(
                row["val"],
                row["accn"],
                date.fromisoformat(row["start"]) if "start" in row else None,
                date.fromisoformat(row["end"]),
                concept,
                row.get("computed", False),
                ends is not None and ends.get(row["cik"]) != row["end"],
            )
        return found

    def _has_tables(self, concept: str) -> bool:
        if concept.startswith("ifrs"):
            return self._year <= LAST_IFRS_YEAR
        if concept in _ONLY_OF_SUBSIDIARIES:
            return False
        return self._year <= _LAST_YEAR_OF_USE or concept not in _OUT_OF_USE

    async def _drop_wrong_gross_profits(self, found: dict[str, Observation]) -> None:
        """Drop those that leave out costs, judged on a full year: depreciation has no quarters."""
        computed = [cik for cik, one in found.items() if one.is_computed]
        year = Market(self._financials, str(self._year - 1), self._currency)
        market = year if self._quarter else self
        names = (
            "revenue", "cost_of_revenue", "operating_income", "pretax_income",
            "selling_general_admin", "research_and_development", "depreciation_amortization",
        )  # fmt: skip
        tables = await asyncio.gather(*(market.metric(name) for name in names))
        for cik in computed:
            values = {
                name: table[cik].value
                for name, table in zip(names, tables, strict=True)
                if cik in table
            }
            if "revenue" in values and "cost_of_revenue" in values:
                gross = values["revenue"] - values["cost_of_revenue"]
                if costs_left_out(gross, values.get):
                    del found[cik]

    async def _table(self, concept: str, unit: str, period: str) -> list[dict[str, Any]]:
        rows = await self._financials.frame(concept, unit, f"CY{period}")
        if concept not in _IN_PROXY_STATEMENTS or QUARTER.fullmatch(period) or not rows:
            return rows
        others = await asyncio.gather(
            self._financials.frame(_EPS[0], unit + _EPS[1], f"CY{period}"),
            self._financials.frame(_SHARES, "shares", f"CY{period}"),
            self._financials.frame(_CASH_FLOW, unit, f"CY{period}"),
        )
        return _corrected(rows, *({row["cik"]: row for row in table} for table in others))

    async def _year_ends(self) -> dict[int, str]:
        tables = await asyncio.gather(
            *(
                self._financials.frame(concept, self._currency, f"CY{self._year}")
                for concept in _YEAR_ENDS
                if self._has_tables(concept)
            )
        )
        return {row["cik"]: row["end"] for table in reversed(tables) for row in table}

    async def _fourth_quarters(
        self, concept: str, unit: str, known: Iterable[Row]
    ) -> list[dict[str, Any]]:
        """Compute the quarter for companies whose fiscal year ends in it."""
        # The SEC files a period under the calendar year or quarter that holds its middle.
        number = self._quarter or 0
        years = {1: [self._year - 1], 2: [self._year - 1, self._year]}.get(number, [self._year])
        annual = await asyncio.gather(*(self._table(concept, unit, str(year)) for year in years))
        if max(map(len, annual)) < _FEW:
            return []
        before = [divmod(self._year * 4 + number - 1 - back, 4) for back in (3, 2, 1)]
        quarters = await asyncio.gather(
            *(self._table(concept, unit, f"{year}Q{quarter + 1}") for year, quarter in before)
        )
        reported = {row["cik"] for row in known}
        by_company = [{row["cik"]: row for row in rows} for rows in quarters]
        found = []
        for whole in (row for table in annual for row in table if row["cik"] not in reported):
            parts = [rows[whole["cik"]] for rows in by_company if whole["cik"] in rows]
            if len(parts) == len(before) and _lacks_one_quarter(whole, parts):
                value = whole["val"] - sum(part["val"] for part in parts)
                start = date.fromisoformat(parts[-1]["end"]) + timedelta(days=1)
                found.append({**whole, "val": value, "start": start.isoformat(), "computed": True})
        return found


_KINDS_OF_CONCEPT: tuple[tuple[Kind, Unit], ...] = (
    (Kind.FLOW, "currency"),
    (Kind.STOCK, "currency"),
    (Kind.STOCK, "shares"),
    (Kind.AVERAGE, "shares"),
    (Kind.AVERAGE, "currency/shares"),
)
"""What a bare concept may be: its name does not say."""


def kinds_of(concept: str) -> list[Metric]:
    """Return a bare concept as each kind of metric it may be."""
    return [Metric.of(concept, kind, unit) for kind, unit in _KINDS_OF_CONCEPT]


def _evaluate(
    metric: Metric, tables: Mapping[str, Mapping[str, Observation]]
) -> dict[str, Observation]:
    def amounts(cik: str) -> Callable[[str], Observation | None]:
        return lambda name: tables[name].get(cik)

    found = {}
    for cik in dict.fromkeys(chain.from_iterable(tables.values())):
        if terms := metric.find(amounts(cik)):
            first = terms[0][1]
            found[cik] = first if len(terms) == 1 and terms[0][0] > 0 else _total(terms)
    return found


def _total(terms: list[tuple[int, Observation]]) -> Observation:
    basis = describe((sign, one.concept) for sign, one in terms)
    is_provisional = any(one.is_provisional for _, one in terms)
    return replace(
        terms[0][1],
        value=add_up(terms),
        concept=basis,
        is_computed=True,
        is_provisional=is_provisional,
    )


def _corrected(
    rows: list[dict[str, Any]],
    earnings: Mapping[int, Row],
    shares: Mapping[int, Row],
    cash_flows: Mapping[int, Row],
) -> list[dict[str, Any]]:
    """Correct profits that a proxy statement tagged in the wrong scale, or with the wrong sign.

    The annual report's own figures show it: earnings per share times shares, and cash flow.
    """
    result = []
    for row in rows:
        cik, value, factor = row["cik"], row["val"], 1.0
        others = [table[cik] for table in (earnings, shares, cash_flows) if cik in table]
        if value and len(others) == 3 and all(other["accn"] != row["accn"] for other in others):
            per_share, count, cash = (other["val"] for other in others)
            factor = _factor(value, per_share * count, cash)
        result.append(row if factor == 1 else {**row, "val": value * factor, "computed": True})
    return result


def _factor(value: float, expected: float, cash: float) -> float:
    """Return what a profit must be multiplied by to match two estimates of it."""
    ratio = abs(expected / value)
    for scale in (1, 1e3, 1e6, 1e-3, 1e-6):
        is_far = abs(cash) > _FAR * abs(value) if scale > 1 else abs(value) > _FAR * abs(cash)
        if 0.5 < ratio / scale < 2 and (scale == 1 or is_far):
            has_wrong_sign = expected * value < 0 and abs(ratio / scale - 1) < _CLOSE
            return -scale if has_wrong_sign else scale
    return 1


def _lacks_one_quarter(year: Row, quarters: Sequence[Row]) -> bool:
    """Check that three quarters follow each other from the year's first day."""
    expected = date.fromisoformat(year["start"])
    for quarter in quarters:
        if abs((date.fromisoformat(quarter["start"]) - expected).days) > _LEEWAY:
            return False
        expected = date.fromisoformat(quarter["end"]) + timedelta(days=1)
    return Period(date.fromisoformat(year["end"]), expected).span is Span.QUARTER
