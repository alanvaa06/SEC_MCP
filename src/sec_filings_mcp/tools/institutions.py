"""Institutional managers' holdings, from Form 13F."""

import asyncio
import math
from collections.abc import Collection, Mapping, Sequence
from datetime import date, timedelta
from typing import Annotated, Any, Literal

from fastmcp import Context
from pydantic import Field

from sec_filings_mcp.edgar.bulk import quarter_end
from sec_filings_mcp.edgar.institutions import HeldBy, Holders, split_between
from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.holdings import (
    Holding,
    Report,
    positions,
)
from sec_filings_mcp.parse.splits import (
    in_new_shares,
    may_be_split,
    split_name,
    split_of_position,
)
from sec_filings_mcp.parse.submissions import Filing
from sec_filings_mcp.parse.switches import Switch, carried_over, same_security
from sec_filings_mcp.tools.arguments import (
    AsOfArg,
    OffsetArg,
    QuarterArg,
    quarter_ending,
)
from sec_filings_mcp.tools.output import CompanyRef, Output, Page, Table, paginate, table
from sec_filings_mcp.tools.registry import Toolset, services

toolset = Toolset()

_LIMITS = (
    "13F covers long positions in US-listed shares and options over them: no shorts, cash, bonds "
    "or foreign listings."
)

_CLOSED = (
    "A closed position cites the manager's filing for the quarter before, the last one to list it."
)

_DUE = timedelta(days=46)
_UNKNOWN = "no earlier report"
"""A holder without a full report for the quarter before: it may have held the security then."""

_NAMED = 5
"""How many securities a warning lists."""

Key = tuple[str, ...]
Recoded = Mapping[Key, tuple[Key, float | None]]
"""Positions whose security got a new CUSIP: see `carried_over`."""


class Portfolio(Output):
    """A manager's 13F positions at the end of a quarter."""

    manager: CompanyRef
    quarter_end: date
    filings: Table = Field(description="The filings that together make the report.")
    total_value: int = Field(description="Computed: the sum of all positions, in dollars.")
    positions: int
    compared_with: date | None = Field(None, description="The quarter `change` is measured from.")
    summary: dict[str, int] | None = Field(None, description="Positions by what changed.")
    holdings: Table = Field(
        description="`value` is in dollars at the quarter's end; `weight` is its share of the "
        "total; `change` is in shares since the previous quarter, adjusted for any `split`."
    )
    page: Page
    warnings: list[str] = Field(default_factory=list)


class SecurityHolders(Output):
    """The managers that reported a security for a quarter."""

    security: str
    cusip: str
    quarter_end: date
    totals: Table = Field(description="All 13F filers together, this quarter and the one before.")
    changes: dict[str, int] | None = Field(None, description="Managers by what they did.")
    holders: Table
    page: Page
    warnings: list[str] = Field(default_factory=list)


@toolset.tool("13F portfolio of a manager")
async def get_13f_portfolio(
    context: Context,
    manager: Annotated[
        str,
        Field(
            description="Name or CIK of the firm that files: Berkshire Hathaway, 0001067983. Some "
            "file under a legal name: Fidelity is FMR LLC.",
            min_length=1,
            max_length=150,
        ),
    ],
    quarter: QuarterArg = None,
    view: Annotated[
        Literal["holdings", "changes"],
        Field(
            description="holdings: by value. changes: only positions opened, added to, reduced or "
            "closed in the quarter, by dollars moved."
        ),
    ] = "holdings",
    as_of: AsOfArg = None,
    offset: OffsetArg = 0,
    limit: Annotated[int, Field(ge=1, le=200)] = 25,
) -> Portfolio:
    """Show what a fund manager or institution held at a quarter's end and what it changed.

    To go from a security to its holders use get_13f_holders. For a mutual fund or ETF, which
    reports every position, use get_fund_holdings.
    """
    tools = services(context)
    filer = await tools.institutions.manager(manager)
    quarters = await tools.institutions.quarters(filer.cik, as_of)
    if not quarters:
        raise NotFoundError(
            f"{filer.name} has no 13F filings{f' by {as_of}' if as_of else ''}. A group often "
            "files under one entity: find_company lists others with a similar name."
        )
    period = quarter_ending(quarter) if quarter else next(iter(quarters))
    if period not in quarters:
        raise NotFoundError(
            f"{filer.name} has no 13F for {quarter}. It has {_quarters_text(quarters)}."
        )
    before = quarter_end(period - timedelta(days=1))
    reports, earlier = await asyncio.gather(
        tools.institutions.reports(filer.cik, quarters[period]),
        _reports_or_none(tools.institutions.reports(filer.cik, quarters.get(before, []))),
    )
    if all(report.form.startswith("13F-NT") for report in reports):
        others = "; ".join(dict.fromkeys(n for r in reports for n in r.cover.reported_by))
        raise NotFoundError(
            f"{filer.name} filed a notice (13F-NT) for {period}: its positions are in the 13F of "
            f"{(others or 'another manager').rstrip('.')}. Ask for that manager."
        )
    held = positions(reports)
    is_comparable = earlier and any(report.form.startswith("13F-HR") for report in earlier)
    held_before = positions(earlier) if earlier and is_comparable and held else None
    total = sum(line.value for line in held.values())
    moved = [
        line.cusip
        for key, line in held.items()
        if (was := (held_before or {}).get(key))
        and may_be_split(line.value / (line.amount or 1), was.value / (was.amount or 1))
    ]
    drops = await tools.bulk.price_drops(moved, before, period)
    recoded = {}
    if held_before and held.keys() - held_before.keys() and held_before.keys() - held.keys():
        recoded = carried_over(
            {key: line.amount for key, line in held_before.items()},
            {key: line.amount for key, line in held.items()},
            await tools.bulk.switches(before, period),
        )
    rows = _portfolio_rows(held, held_before, total, drops, recoded)
    counts = _count(rows) if held_before is not None else None
    if view == "changes":
        if held_before is None:
            raise NotFoundError(
                f"{filer.name} has no structured 13F with positions for {before}, so there is "
                "nothing to compare with. Use view='holdings'."
            )
        rows = [row for row in rows if row["status"] != "unchanged"]
        rows.sort(key=lambda row: abs(row["moved"]), reverse=True)
    else:
        rows = [row for row in rows if row["status"] != "closed"]
    shown, page = paginate(rows, offset, limit)
    return Portfolio(
        manager=CompanyRef.of(filer),
        quarter_end=period,
        filings=table(
            ("accession", "form", "amendment", "filed"),
            [
                {
                    "accession": report.accession,
                    "form": report.form,
                    "amendment": report.cover.amendment,
                    "filed": report.filed,
                }
                for report in reports
            ],
        ),
        total_value=round(total),
        positions=len(held),
        compared_with=before if held_before is not None else None,
        summary=counts,
        holdings=table(
            (
                "issuer", "class", "cusip", "option", "unit", "shares", "value", "weight",
                "change", "change_pct", "status", "split", "former_cusip",
            ),
            shown,
        ),
        page=page,
        warnings=[
            *_portfolio_warnings(reports, held.values(), total),
            *unknown_ratios(recoded, {key: line.issuer for key, line in held.items()}),
            *(_is_old(period, as_of or date.today()) if quarter is None else ()),
        ],
    )  # fmt: skip


async def _reports_or_none(reading: Any) -> list[Report] | None:
    try:
        return await reading or None
    except NotFoundError:
        return None


def _quarters_text(quarters: Mapping[date, Sequence[Filing]]) -> str:
    ends = list(quarters)
    return f"{len(ends)} quarters from {ends[-1]} to {ends[0]}"


def _portfolio_rows(
    held: Mapping[Key, Holding],
    before: Mapping[Key, Holding] | None,
    total: float,
    drops: Mapping[str, float],
    recoded: Recoded,
) -> list[dict[str, Any]]:
    """Set the positions of two quarters side by side, also those that changed their CUSIP."""
    same = {key: old for key, (old, ratio) in recoded.items() if ratio}
    rows: list[dict[str, Any]] = []
    for key in {**held, **(before or {})}:
        if key in same.values():
            continue
        now, then = held.get(key), (before or {}).get(same.get(key, key))
        line = now or then
        if line is None:
            continue
        shares, was = now.amount if now else 0, then.amount if then else 0
        split: float = split_of_position(drops.get(line.cusip, 1), shares, was)
        if key in same:
            split = recoded[key][1] or 1
        was = in_new_shares(was, split, shares)
        change, status = shares - was, _status(shares, was)
        price = line.value / line.amount if line.amount else 0
        rows.append(
            {
                "issuer": line.issuer,
                "class": line.title,
                "cusip": line.cusip,
                "option": line.put_call or None,
                "unit": "principal" if line.unit == "PRN" else None,
                "shares": shares,
                "value": now.value if now else 0,
                "weight": round(now.value / total, 4) if now and total else None,
                "change": change if before is not None else None,
                "change_pct": round(change / was, 4) if was else None,
                "status": status if before is not None else None,
                "split": split_name(split),
                "former_cusip": same[key][0] if key in same else None,
                "moved": 0 if status == "unchanged" else change * price,
            }
        )
    rows.sort(key=lambda row: row["value"], reverse=True)
    return rows


def unknown_ratios(recoded: Recoded, names: Mapping[Key, str]) -> list[str]:
    """Warn of positions that got a new CUSIP and other counts, by a ratio that cannot be told."""
    unknown = dict.fromkeys(
        f"{names[key]} ({old[0]}, now {key[0]})"
        for key, (old, ratio) in recoded.items()
        if ratio is None
    )
    if not unknown:
        return []
    rest = f" and {len(unknown) - _NAMED} more" if len(unknown) > _NAMED else ""
    return [
        "Got a new CUSIP in a split, mostly a reverse one, whose ratio the figures do not tell, so "
        f"they show as closed and as new: {'; '.join([*unknown][:_NAMED])}{rest}."
    ]


def _status(now: float, then: float) -> str:
    if not then:
        return "new"
    if not now:
        return "closed"
    if now == then:
        return "unchanged"
    return "added" if now > then else "reduced"


def _count(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    names = ("new", "added", "reduced", "closed", "unchanged", _UNKNOWN)
    counts = {name: sum(row["status"] == name for row in rows) for name in names}
    return {name: count for name, count in counts.items() if count or name != _UNKNOWN}


def _is_old(period: date, day: date) -> list[str]:
    if period >= quarter_end(day - _DUE):
        return []
    return [
        f"This is the latest 13F there is, for {period}. The manager has filed none since, as "
        "happens when it closes, falls below $100 million or files under another name."
    ]


def _portfolio_warnings(
    reports: Sequence[Report], held: Collection[Holding], total: float
) -> list[str]:
    warnings = [_LIMITS]
    if options := sum(line.value for line in held if line.put_call):
        warnings.append(
            f"{options / (total or 1):.0%} of the total is options, which 13F values as the shares "
            "they are for, not at what the options cost."
        )
    if any(report.was_scaled for report in reports):
        warnings.append(
            "The filing gives values in thousands where the form asks for dollars: share prices "
            "would be cents. They have been multiplied by 1,000."
        )
    if any(report.cover.omits_confidential for report in reports):
        warnings.append(
            "The manager left out positions for which it asked confidential treatment: one that "
            "shows as closed may still be held."
        )
    for report in reports:
        stated, listed = report.cover.entries, len(report.holdings)
        if stated is not None and abs(stated - listed) > max(1, stated // 100):
            warnings.append(
                f"The cover page of {report.accession} states {stated:,} positions worth "
                f"{report.cover.value or 0:,} dollars, but its table lists {listed:,}."
            )
    others = dict.fromkeys(name for report in reports for name in report.cover.reported_by)
    if others:
        warnings.append(f"Other positions are in the 13F of {'; '.join(list(others)[:5])}.")
    return warnings


@toolset.tool("Institutions that hold a security")
async def get_13f_holders(
    context: Context,
    security: Annotated[
        str,
        Field(
            description="Ticker (GOOG and GOOGL are different securities) or 9-character CUSIP.",
            min_length=1,
            max_length=20,
        ),
    ],
    quarter: QuarterArg = None,
    sort_by: Annotated[
        Literal["position", "bought", "sold"],
        Field(description="position: largest holders. bought/sold: largest change in shares."),
    ] = "position",
    option: Annotated[
        Literal["none", "Call", "Put"],
        Field(description="Call or Put: positions in options over the shares instead."),
    ] = "none",
    offset: OffsetArg = 0,
    limit: Annotated[int, Field(ge=1, le=100)] = 25,
) -> SecurityHolders:
    """List the institutions holding a stock or ETF at a quarter's end, and who bought or sold.

    It reads the SEC's file of all 13F filings of the quarter, out about two months after it ends;
    the first call for a quarter downloads some 100 MB and may take half a minute. For owners of
    more than 5%, with percentages, use get_large_owners.
    """
    tools = services(context)
    period = quarter_ending(quarter) if quarter else await tools.institutions.latest_quarter()
    cusip = await tools.institutions.cusip(security, period)
    before = quarter_end(period - timedelta(days=1))
    position = "" if option == "none" else option
    switches = await tools.bulk.switches(before, period)
    codes = same_security(cusip, switches)
    now, then = await asyncio.gather(
        tools.institutions.holders(codes, period, position),
        _holders_or_none(tools.institutions.holders(codes, before, position)),
    )
    if not now.held:
        raise NotFoundError(
            f"No 13F for {period} lists CUSIP {cusip}{f' {position}s' if position else ''}. "
            "The CUSIP may have changed, or the security may not be on the SEC's 13F list."
        )
    replaced = [switches[code] for code in codes[:-1]]
    split: float | None = 1
    if then:
        changes_of_price = [switch.change for switch in replaced if switch.day <= period]
        change = math.prod(changes_of_price) if changes_of_price else None
        split = split_between(then, now, change)
        then = then if split else None
    rows = _holder_rows(now, then, split or 1)
    changes = _count(rows) if then else None
    if sort_by == "position":
        rows = [row for row in rows if row["status"] != "closed"]
        rows.sort(key=lambda row: row["shares"], reverse=True)
    else:
        sign = 1 if sort_by == "bought" else -1
        rows = [row for row in rows if (row["change"] or 0) * sign > 0]
        rows.sort(key=lambda row: abs(row["change"]), reverse=True)
    shown, page = paginate(rows, offset, limit)
    return SecurityHolders(
        security=now.title,
        cusip=cusip,
        quarter_end=period,
        totals=table(
            ("quarter_end", "holders", "shares", "value", "price"),
            [_totals(quarter) for quarter in (now, then) if quarter and quarter.held],
        ),
        changes=changes,
        holders=table(
            (
                "manager", "cik", "shares", "value", "change", "change_pct", "status", "note",
                "accession", "filed",
            ),
            shown,
        ),
        page=page,
        warnings=[
            *_holder_warnings(now, then, split or 1),
            *([_CLOSED] if any(row["status"] == "closed" for row in shown) else []),
            *_code_warnings(codes, replaced, is_split_known=split is not None),
        ],
    )  # fmt: skip


async def _holders_or_none(reading: Any) -> Holders | None:
    try:
        found: Holders = await reading
    except NotFoundError:
        return None
    return found if found.held else None


def _code_warnings(
    codes: Sequence[str], replaced: Sequence[Switch], *, is_split_known: bool
) -> list[str]:
    if not replaced:
        return []
    steps = "; ".join(
        f"{old} became {switch.cusip} around {switch.day}"
        for old, switch in zip(codes, replaced, strict=False)
    )
    joined = "Positions under all of these codes are put together"
    if is_split_known:
        return [f"The security got a new CUSIP: {steps}. {joined}."]
    return [
        f"The security got a new CUSIP in a split whose ratio the figures do not tell: {steps}. "
        f"{joined}, and the quarter before is left out."
    ]


def _holder_rows(now: Holders, then: Holders | None, split: float) -> list[dict[str, Any]]:
    rows = []
    for cik in {**now.held, **(then.held if then else {})}:
        held, was = now.held.get(cik), then.held.get(cik) if then else None
        shares = held.shares if held else 0
        shares_before = in_new_shares(was.shares, split, shares) if was else 0
        line: HeldBy | None = held or was
        if line is None:
            continue
        change: float | None = shares - shares_before
        if held is None and cik not in now.filers:
            continue  # Without a full report for this quarter, nothing says that it sold.
        status = _status(shares, shares_before)
        if then and was is None and cik not in then.filers:
            status, change = _UNKNOWN, None
        rows.append(
            {
                "manager": line.manager,
                "cik": cik,
                "shares": shares,
                "value": held.value if held else 0,
                "change": change if then else None,
                "change_pct": round(change / shares_before, 4)
                if shares_before and change
                else None,
                "status": status if then else None,
                "note": line.note or None,
                "accession": line.accession,
                "filed": line.filed,
            }
        )
    return rows


def _totals(quarter: Holders) -> dict[str, Any]:
    sound = [h for h in quarter.held.values() if not h.note.startswith("check")]
    return {
        "quarter_end": quarter.period,
        "holders": len(quarter.held),
        "shares": round(sum(holder.shares for holder in sound), 2),
        "value": round(sum(holder.value for holder in sound)),
        "price": round(quarter.price, 2) or None,
    }


def _holder_warnings(now: Holders, then: Holders | None, split: float) -> list[str]:
    warnings = [
        "Managers of one group may each report the same shares, so totals can exceed the shares "
        "outstanding. `price` is computed: the median of value / shares."
    ]
    if then and (silent := [c for c in then.held if c not in now.filers and c not in now.held]):
        shares = sum(then.held[cik].shares for cik in silent)
        largest = max((then.held[cik] for cik in silent), key=lambda holder: holder.shares)
        warnings.append(
            f"Missing: managers that held {shares:,.0f} shares the quarter before, {len(silent)} "
            "in all. The file has no full report of theirs for this one (late, confidential or "
            "made by another manager), so they may still hold them. The largest is "
            f"{largest.manager} (CIK {int(largest.cik)}). See get_13f_portfolio for one manager."
        )
    if split != 1:
        warnings.append(
            f"Shares were split {split_name(split)} in between: changes are adjusted for it."
        )
    if now.suspect:
        warnings.append(
            f"{now.suspect} positions do not fit the market price and are left out of the totals; "
            "their `note` starts with 'check'."
        )
    return warnings
