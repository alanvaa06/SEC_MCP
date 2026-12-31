"""What mutual funds and ETFs hold."""

import asyncio
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date
from typing import Annotated, Any, Literal

from fastmcp import Context
from pydantic import Field

from sec_filings_mcp.edgar.funds import Fund
from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.datasets import month_end
from sec_filings_mcp.parse.funds import FundHolding, FundReport
from sec_filings_mcp.parse.splits import (
    in_new_shares,
    may_be_split,
    split_name,
    split_of_position,
)
from sec_filings_mcp.parse.switches import Switch, carried_over
from sec_filings_mcp.tools.arguments import AsOfArg, OffsetArg
from sec_filings_mcp.tools.institutions import Recoded, unknown_ratios
from sec_filings_mcp.tools.output import Output, Page, Table, paginate, source_url, table
from sec_filings_mcp.tools.registry import Toolset, services

toolset = Toolset()

_EXPOSURES = 6
_NAME_CHARS = 60
_MUCH = 0.05
_ENOUGH = 10
"""Filings to look through: a few may be amendments."""


class FundRef(Output):
    """Which fund the result is about."""

    name: str
    series_id: str | None = Field(None, description="Absent for trusts that are a single fund.")
    trust: str
    cik: str
    classes: Table | None = None


class PortfolioReport(Output):
    """The Form N-PORT the figures come from."""

    accession: str
    form: str
    filed: date
    as_of: date
    url: str


class FundPortfolio(Output):
    """A fund's holdings at the end of a quarter. Money is in US dollars; weights and returns are
    percentages."""

    fund: FundRef
    report: PortfolioReport
    net_assets: int
    total_assets: int
    total_liabilities: int
    returns: Table | None = Field(None, description="Total return by month and share class, in %.")
    flows: Table | None = Field(None, description="Investors' money in and out, by month.")
    exposure: Table | None = Field(
        None,
        description="% of net assets by asset type and country, "
        "and by long or short if it sells short.",
    )
    compared_with: date | None = None
    holdings: Table = Field(
        description="`weight` is the % of net assets; `change` is adjusted for "
        "any stock `split` since the previous report."
    )
    page: Page
    warnings: list[str] = Field(default_factory=list)


@toolset.tool("Fund holdings")
async def get_fund_holdings(
    context: Context,
    fund: Annotated[
        str,
        Field(
            description="Ticker (VOO, VFIAX), series ID (S000002839) or name of a fund.",
            min_length=1,
            max_length=150,
        ),
    ],
    view: Annotated[
        Literal["holdings", "changes"],
        Field(description="changes: what was bought and sold since the previous report."),
    ] = "holdings",
    contains: Annotated[
        str | None,
        Field(
            description="Keep only holdings with this text in their name or type (NVIDIA, swap), "
            "or with this ticker, CUSIP or ISIN.",
            max_length=80,
        ),
    ] = None,
    as_of: AsOfArg = None,
    offset: OffsetArg = 0,
    limit: Annotated[int, Field(description="Holdings to return.", ge=1, le=200)] = 25,
) -> FundPortfolio:
    """Read a mutual fund's or ETF's portfolio from its latest Form N-PORT, largest first.

    The first page also gives net assets, monthly returns and flows, and exposure by asset type
    and country. Reports are quarterly and public about 60 days after the quarter ends. For hedge
    funds and other managers, use get_13f_portfolio; it also adds up all the funds of one manager.
    To find the funds that hold a security, use search_filings with its CUSIP and form NPORT-P.
    """
    found = services(context).funds
    named = await found.find(fund)
    filings = await found.filings(named, as_of, enough=_ENOUGH)
    newest = await found.newest(named, filings)
    if newest is None:
        history = await services(context).companies.history(named.cik)
        raise NotFoundError(_no_reports(named, as_of, {f.form for f in history.filings}))
    filing, report = newest
    before = None
    recoded: Recoded = {}
    if view == "changes":
        earlier = await found.newest(named, filings, before=report.day)
        if earlier is None:
            raise NotFoundError(
                f"{report.series or named.name} has no earlier N-PORT to compare with."
            )
        before = earlier[1]
    rows = _rows(report.holdings)
    if before:
        moved = _moved(report, before)
        bulk = services(context).bulk
        drops, switches = await asyncio.gather(
            bulk.price_drops(moved, before.day, report.day), bulk.switches(before.day, report.day)
        )
        recoded = _recoded(report, before, switches)
        rows = _changes(report, before, drops, recoded)
    if contains:
        rows = [row for row in rows if _mentions(row, contains)]
    shown, page = paginate(rows, offset, limit)
    is_first = offset == 0 and not contains
    return FundPortfolio(
        fund=_fund_ref(named, report),
        report=PortfolioReport(
            accession=filing.accession,
            form=filing.form,
            filed=filing.filed,
            as_of=report.day,
            url=source_url(named.cik, filing.accession),
        ),
        net_assets=round(report.net_assets),
        total_assets=round(report.total_assets),
        total_liabilities=round(report.total_liabilities),
        returns=_returns(named, report) if is_first else None,
        flows=_flows(report) if is_first else None,
        exposure=_exposure(report.holdings) if is_first else None,
        compared_with=before.day if before else None,
        holdings=table(
            (
                "name", "ticker", "cusip", "isin", "type", "country", "side", "amount", "unit",
                "currency", "value", "weight", "coupon", "maturity", "contract", "level",
                "change", "change_pct", "status", "split", "former_cusip",
            ),
            shown,
        ),
        page=page,
        warnings=[
            *_warnings(report, rows if contains else None),
            *unknown_ratios(recoded, {held.key: held.name for held in report.holdings}),
        ],
    )  # fmt: skip


def _no_reports(fund: Fund, as_of: date | None, forms: Collection[str]) -> str:
    until = f" filed by {as_of}" if as_of else ""
    if "10-K" in forms:
        return (
            f"{fund.name} files a 10-K and 10-Qs, as a company does, and no Form N-PORT{until}. "
            "So do trusts that hold metal, crypto or futures, and business development companies. "
            "What it holds is in the financial statements: "
            f"get_filing(filing='{int(fund.cik)} 10-Q')."
        )
    return (
        f"{fund.name or fund.series_id} has no Form N-PORT{until}. Funds have filed it since 2019. "
        "Money market funds file N-MFP instead, and earlier portfolios are in N-Q and N-CSR: "
        f"find them with list_filings(company='{fund.cik}')."
    )


def _fund_ref(fund: Fund, report: FundReport) -> FundRef:
    has_series = report.series not in {"", "N/A"}
    return FundRef(
        name=report.series if has_series else report.trust,
        series_id=fund.series_id or None,
        trust=report.trust,
        cik=fund.cik,
        classes=table(
            ("ticker", "class", "class_id"),
            [{"ticker": c.ticker, "class": c.name, "class_id": c.class_id} for c in fund.classes],
        )
        if len(fund.classes) > 1
        else None,
    )


def _months(day: date) -> list[str]:
    """Name the three months a report covers, first to last."""
    count = day.year * 12 + day.month - 1
    return [f"{month // 12}-{month % 12 + 1:02d}" for month in (count - 2, count - 1, count)]


def _returns(fund: Fund, report: FundReport) -> Table | None:
    months = _months(report.day)
    names = {c.class_id: c.ticker or c.name for c in fund.classes}
    rows = [
        {
            "class": names.get(class_id, class_id),
            **{
                month: None if rate is None else round(rate, 2)
                for month, rate in zip(months, rates, strict=True)
            },
        }
        for class_id, rates in report.returns.items()
    ]
    return table(("class", *months), rows) if rows else None


def _flows(report: FundReport) -> Table | None:
    if len(report.flows) != 3:
        return None
    return table(
        ("month", "sales", "reinvested", "redemptions", "net"),
        [
            {
                "month": month,
                "sales": round(flow.sales),
                "reinvested": round(flow.reinvested),
                "redemptions": round(flow.redemptions),
                "net": round(flow.sales + flow.reinvested - flow.redemptions),
            }
            for month, flow in zip(_months(report.day), report.flows, strict=True)
        ],
    )


def _exposure(holdings: Iterable[FundHolding]) -> Table:
    totals: dict[tuple[str, str], float] = defaultdict(float)
    for holding in holdings:
        totals["side", holding.side or "derivatives"] += holding.weight
        totals["asset type", holding.kind] += holding.weight
        totals["country", holding.country or "not given"] += holding.weight
    rows = []
    groupings = ("side", "asset type", "country")
    for by in groupings if ("side", "short") in totals else groupings[1:]:
        groups = sorted(
            ((name, weight) for (kind, name), weight in totals.items() if kind == by),
            key=lambda group: -abs(group[1]),
        )
        rows += [
            {"by": by, "group": name, "weight": round(weight, 2) + 0.0}
            for name, weight in groups[:_EXPOSURES]
        ]
    return table(("by", "group", "weight"), rows)


def _rows(holdings: Iterable[FundHolding]) -> list[dict[str, Any]]:
    ordered = sorted(holdings, key=lambda holding: -abs(holding.value))
    return [_row(holding) for holding in ordered]


def _row(holding: FundHolding) -> dict[str, Any]:
    return {
        "name": holding.name[:_NAME_CHARS],
        "ticker": holding.ticker,
        "cusip": holding.cusip,
        "isin": None if holding.cusip else holding.isin,
        "type": holding.kind,
        "country": holding.country,
        "side": holding.side if holding.side == "short" else None,
        "amount": _short(holding.amount),
        "unit": None if holding.unit == "shares" else holding.unit,
        "currency": None if holding.currency == "USD" else holding.currency,
        "value": round(holding.value),
        "weight": round(holding.weight, 3) + 0.0,
        "coupon": holding.coupon,
        "maturity": holding.maturity,
        "contract": holding.derivative,
        "level": 3 if holding.level == "3" else None,
    }


def _moved(report: FundReport, before: FundReport) -> list[str]:
    """List the CUSIPs whose price moved so much that they may have been split."""
    now, then = _by_key(report.holdings), _by_key(before.holdings)
    return [
        held.cusip
        for held in now.values()
        if held.unit == "shares" and held.cusip and (was := then.get(held.key))
        if may_be_split(held.value / (held.amount or 1), was.value / (was.amount or 1))
    ]


def _recoded(report: FundReport, before: FundReport, switches: Mapping[str, Switch]) -> Recoded:
    """Find the shares that the fund held under another CUSIP."""

    def amounts(holdings: Iterable[FundHolding]) -> dict[tuple[str, ...], float]:
        return {
            key: held.amount
            for key, held in _by_key(holdings).items()
            if held.unit == "shares" and held.cusip and not held.derivative
        }

    return carried_over(amounts(before.holdings), amounts(report.holdings), switches)


def _changes(
    report: FundReport, before: FundReport, drops: Mapping[str, float], recoded: Recoded
) -> list[dict[str, Any]]:
    """List what was traded, by size of the trade at the latest price."""
    now, then = _by_key(report.holdings), _by_key(before.holdings)
    same = {key: old for key, (old, ratio) in recoded.items() if ratio}
    rows = []
    for key in {**now, **then}:
        if key in same.values():
            continue
        held, was = now.get(key), then.get(same.get(key, key))
        line = held or was
        if line is None or line.derivative:
            continue  # Contracts roll over: comparing their amounts says nothing.
        amount, amount_before = held.amount if held else 0.0, was.amount if was else 0.0
        split: float = split_of_position(drops.get(line.cusip, 1), amount, amount_before)
        if key in same:
            split = recoded[key][1] or 1
        amount_before = in_new_shares(amount_before, split, amount)
        change = amount - amount_before
        if not change:
            continue
        price = line.value / line.amount if line.amount else 0.0
        status = "new" if was is None else "closed" if held is None else "added"
        if held and was and change < 0:
            status = "reduced"
        row = _row(line) | {
            "amount": _short(amount),
            "value": round(held.value) if held else 0,
            "weight": round(held.weight, 3) if held else 0,
            "change": _short(change),
            "change_pct": round(change / amount_before, 4) if amount_before else None,
            "status": status,
            "split": split_name(split),
            "former_cusip": same[key][0] if key in same else None,
        }
        rows.append((abs(change * price), row))
    return [row for _, row in sorted(rows, key=lambda pair: -pair[0])]


def _by_key(holdings: Iterable[FundHolding]) -> dict[tuple[str, ...], FundHolding]:
    """Index a portfolio, adding up the lines of one security: lots, or shares out on loan."""
    found: dict[tuple[str, ...], FundHolding] = {}
    for holding in holdings:
        known = found.get(holding.key)
        found[holding.key] = known.plus(holding) if known else holding
    return found


def _mentions(row: Mapping[str, Any], text: str) -> bool:
    wanted = text.strip().lower()
    codes = {str(row[name] or "").lower() for name in ("ticker", "cusip", "isin")}
    texts = " | ".join(str(row[name] or "") for name in ("name", "type", "contract"))
    return wanted in codes or wanted in texts.lower()


def _short(amount: float) -> int | float:
    return round(amount) if abs(amount - round(amount)) < 1e-6 else round(amount, 4)


def _warnings(report: FundReport, matched: Sequence[Mapping[str, Any]] | None) -> list[str]:
    warnings = []
    if matched:
        value = sum(row["value"] for row in matched)
        weight = sum(row["weight"] for row in matched)
        warnings.append(
            f"The holdings that match ({len(matched)}) add up to {value:,} dollars, "
            f"{weight:.2f}% of net assets."
        )
    elif matched is not None:
        warnings.append(
            f"None of the {len(report.holdings):,} holdings has those words in its name, ticker, "
            "CUSIP, ISIN, type or contract."
        )
    notional = sum(holding.notional or 0 for holding in report.holdings) / (report.net_assets or 1)
    unknown = sum(1 for holding in report.holdings if holding.notional is None)
    if notional > _MUCH or unknown:
        exposure = f"Futures and swaps in dollars track {notional:.0%} of net assets."
        count = f"{unknown} contracts give a number of shares instead of an amount."
        warnings.append(
            "Derivatives are valued at their gain or loss, not at what they track, which is in "
            f"`contract`. {count if unknown else exposure}"
        )
    if report.day != month_end(report.day.year, report.day.month):
        warnings.append(f"The report is as of {report.day}, not a month end.")
    if hidden := sum(1 for holding in report.holdings if holding.name == ""):
        warnings.append(f"{hidden} holdings have no name in the filing.")
    return warnings
