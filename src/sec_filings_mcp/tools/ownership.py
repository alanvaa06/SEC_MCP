"""Insiders and large owners."""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastmcp import Context
from pydantic import Field

from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.insiders import CODES, InsiderReport, Position
from sec_filings_mcp.parse.stakes import Stake
from sec_filings_mcp.parse.submissions import Filing
from sec_filings_mcp.tools.arguments import CompanyArg, FiledFromArg, FiledToArg, OffsetArg
from sec_filings_mcp.tools.output import CompanyRef, Output, Page, Table, paginate, table
from sec_filings_mcp.tools.registry import Toolset, services

toolset = Toolset()

_MARKET = ("P", "S")
_PURPOSE_CHARS = 300
_MUST_REPORT = 5.0

Reports = Sequence[tuple[Filing, InsiderReport]]


class InsiderActivity(Output):
    """What the forms read say. Shares are negative when disposed of."""

    subject: CompanyRef
    open_market: Table | None = Field(
        None, description="Totals of the open-market purchases and sales in the filings read."
    )
    insiders: Table | None = Field(None, description="Who the rows are about, and their role.")
    rows: Table | None = None
    filings: Page = Field(description="Filings that match; each may hold several rows.")
    warnings: list[str] = Field(default_factory=list)


class LargeOwners(Output):
    """Stakes above 5%, as reported on Schedules 13D and 13G."""

    subject: CompanyRef
    stakes: Table | None = Field(
        None,
        description="`percent` is of the class of shares, as computed by the filer. 13D means the "
        "owner may seek influence; 13G, that it is passive.",
    )
    purposes: dict[str, str] | None = Field(
        None, description="Start of Item 4, the purpose of the stake, by 13D accession number."
    )
    filings: Page
    warnings: list[str] = Field(default_factory=list)


@toolset.tool("Insider trades and holdings")
async def get_insider_activity(
    context: Context,
    company: Annotated[
        str,
        Field(
            description="Ticker, CIK or name of a company, or CIK or name of an insider: then, "
            "that person's reports on every company.",
            min_length=1,
            max_length=150,
        ),
    ],
    show: Annotated[
        Literal["trades", "all_transactions", "holdings", "planned_sales"],
        Field(
            description="trades: open-market purchases and sales only. all_transactions: also "
            "grants, exercises, tax withholding, gifts. holdings: shares each insider owns after "
            "their last report. planned_sales: Form 144 notices, filed before the sale."
        ),
    ] = "trades",
    filed_from: FiledFromArg = None,
    filed_to: FiledToArg = None,
    offset: OffsetArg = 0,
    limit: Annotated[int, Field(description="Filings to read, newest first.", ge=1, le=100)] = 40,
) -> InsiderActivity:
    """Read what directors, officers and 10% owners report: Forms 3, 4, 5 and 144.

    A price may be the weighted average of several trades: read_filing shows the footnotes. For
    institutions use get_13f_holders; for stakes above 5%, get_large_owners.
    """
    tools = services(context)
    subject = await tools.companies.resolve(company)
    forms = ["144"] if show == "planned_sales" else ["3", "4", "5"]
    filings, is_all = await tools.ownership.filed(
        subject.cik, forms, since=filed_from, until=filed_to, enough=offset + limit
    )
    if not filings:
        raise NotFoundError(
            f"{subject.name} has no {'/'.join(forms)} filings in that window. "
            "Insiders of foreign companies filed none before 2026. "
            "list_filings shows what there is."
        )
    shown, page = paginate(filings, offset, limit, is_complete=is_all)
    if show == "planned_sales":
        notices = await tools.ownership.sale_notices(subject.cik, shown)
        return InsiderActivity(
            subject=CompanyRef.of(subject),
            rows=table(
                (
                    "filed", "seller", "relationship", "issuer", "security", "shares", "value",
                    "sale_date", "acquired_by", "sold_past_3_months", "plan_adopted", "accession",
                ),
                [
                    {
                        "filed": filing.filed,
                        "seller": notice.seller,
                        "relationship": notice.relationship,
                        "issuer": notice.issuer if notice.issuer_cik != subject.cik else None,
                        "security": notice.security,
                        "shares": notice.shares,
                        "value": notice.value,
                        "sale_date": notice.sale_date,
                        "acquired_by": notice.acquired_by,
                        "sold_past_3_months": notice.sold_past_3_months,
                        "plan_adopted": notice.plan_adopted,
                        "accession": filing.accession,
                    }
                    for filing, notice in notices
                ],
            ),
            filings=page,
            warnings=_not_structured(shown, len(notices)),
        )  # fmt: skip
    reports = await tools.ownership.insider_reports(subject.cik, shown)
    by_person = all(any(i.cik == subject.cik for i in report.insiders) for _, report in reports)
    if show == "holdings":
        rows, totals = _holdings(reports), None
    else:
        rows = _transactions(reports, market_only=show == "trades", show_issuer=by_person)
        totals = _totals(reports)
    return InsiderActivity(
        subject=CompanyRef.of(subject),
        open_market=totals,
        insiders=None if by_person else _insiders(reports, rows),
        rows=rows if rows.rows else None,
        filings=page,
        warnings=[
            *_not_structured(shown, len(reports)),
            *_amendments(reports),
            *(
                []
                if rows.rows
                else [f"None of the {len(shown)} filings read has {_WHAT[show]}. {_NEXT[show]}"]
            ),
        ],
    )


_WHAT = {
    "trades": "an open-market trade",
    "all_transactions": "a transaction",
    "holdings": "a holding",
}
_NEXT = {
    "trades": "Use show='all_transactions' for grants, exercises and gifts.",
    "all_transactions": "Use show='holdings'.",
    "holdings": "Read older ones with `offset`.",
}


def _transactions(reports: Reports, *, market_only: bool, show_issuer: bool) -> Table:
    rows = []
    for filing, report in reports:
        for line in report.positions:
            if not line.code or (market_only and line.code not in _MARKET):
                continue
            rows.append(
                {
                    "date": line.date,
                    "insider": _names(report),
                    "issuer": report.issuer if show_issuer else None,
                    "action": CODES.get(line.code, line.code),
                    "security": line.security,
                    "shares": line.shares,
                    "price": line.price,
                    "value": _value(line),
                    "owned_after": line.owned_after,
                    "held": line.nature or None,
                    "exercise_price": line.exercise_price,
                    "expires": line.expires,
                    "planned": True if report.is_planned else None,
                    "form": filing.form if filing.form != "4" else None,
                    "accession": filing.accession,
                    "filed": filing.filed,
                }
            )
    return table(tuple(rows[0]) if rows else (), rows)


def _holdings(reports: Reports) -> Table:
    """Keep the newest figure of each insider, security and way of holding it."""
    newest: dict[tuple[str, str, str], dict[str, Any]] = {}
    for filing, report in reports:
        insider = _names(report)
        # Lines of a form run in order: the last one has the final balance.
        lines: dict[tuple[str, str, str], Position] = {
            (insider, line.security, line.nature): line for line in report.positions
        }
        for key, line in lines.items():
            shares = line.owned_after if line.owned_after is not None else line.underlying_shares
            if key not in newest and shares is not None:
                newest[key] = {
                    "insider": insider,
                    "security": line.security,
                    "shares": shares,
                    "held": line.nature or None,
                    "derivative": True if line.is_derivative else None,
                    "as_of": line.date or filing.period,
                    "accession": filing.accession,
                    "filed": filing.filed,
                }
    rows = sorted(newest.values(), key=lambda row: (row["insider"], -row["shares"]))
    return table(tuple(rows[0]) if rows else (), rows)


def _totals(reports: Reports) -> Table | None:
    seen: set[tuple[Any, ...]] = set()
    rows = {
        code: {"action": CODES[code], "trades": 0, "shares": 0.0, "value": 0.0} for code in "PS"
    }
    people: dict[str, set[str]] = {"P": set(), "S": set()}
    for _, report in reports:
        for line in report.positions:
            if line.code not in _MARKET or line.is_derivative or line.shares is None:
                continue
            # An amendment, or a second member of a group, repeats the same trade.
            trade = (report.issuer_cik, line.date, line.shares, line.price, line.owned_after)
            if trade in seen:
                continue
            seen.add(trade)
            row = rows[line.code]
            row["trades"] += 1  # type: ignore[operator]
            row["shares"] += abs(line.shares)  # type: ignore[operator]
            row["value"] += abs(_value(line) or 0)  # type: ignore[operator]
            people[line.code].add(report.insiders[0].cik if report.insiders else "")
    found = [
        {
            **row,
            "insiders": len(people[code]),
            "shares": _tidy(row["shares"]),
            "value": _tidy(row["value"]),
        }
        for code, row in rows.items()
        if row["trades"]
    ]
    return table(("action", "insiders", "trades", "shares", "value"), found) if found else None


def _insiders(reports: Reports, rows: Table) -> Table | None:
    if not rows.rows:
        return None
    named = {row[rows.columns.index("insider")] for row in rows.rows}
    people: dict[str, dict[str, Any]] = {}
    for _, report in reports:
        if (name := _names(report)) in named and name not in people:
            people[name] = {
                "insider": name,
                "role": " / ".join(dict.fromkeys(i.role for i in report.insiders if i.role)),
                "cik": report.insiders[0].cik if report.insiders else None,
            }
    return table(("insider", "role", "cik"), people.values())


def _names(report: InsiderReport) -> str:
    names = [insider.name for insider in report.insiders]
    return names[0] + (f" and {len(names) - 1} more" if len(names) > 1 else "") if names else ""


def _value(line: Position) -> float | None:
    if line.shares is None or not line.price:
        return None
    return _tidy(line.shares * line.price)


def _tidy(value: Any) -> float:
    return int(value) if value == int(value) else round(float(value), 2)


def _not_structured(filings: Sequence[Filing], read: int) -> list[str]:
    if missing := len(filings) - read:
        return [
            f"{missing} older filings have no structured data and are not included: find them with "
            "list_filings and open them with read_filing."
        ]
    return []


def _amendments(reports: Reports) -> list[str]:
    if any(filing.form.endswith("/A") for filing, _ in reports):
        return ["Rows whose form ends in /A amend an earlier report and may repeat its trades."]
    return []


@toolset.tool("Owners of more than 5%")
async def get_large_owners(
    context: Context,
    company: CompanyArg,
    view: Annotated[
        Literal["owners", "history", "stakes_held"],
        Field(
            description="owners: the last report of each owner of this company. history: every "
            "report, newest first. stakes_held: what this filer reports owning in others."
        ),
    ] = "owners",
    filed_from: FiledFromArg = None,
    filed_to: FiledToArg = None,
    offset: OffsetArg = 0,
    limit: Annotated[int, Field(description="Filings to read, newest first.", ge=1, le=60)] = 30,
) -> LargeOwners:
    """List who owns more than 5% of a company, from Schedules 13D and 13G, with percentages.

    For all institutional holders of any size use get_13f_holders; for directors and officers,
    get_insider_activity.
    """
    tools = services(context)
    subject = await tools.companies.resolve(company)
    filings, is_all = await tools.ownership.filed(
        subject.cik, ["13D", "13G"], since=filed_from, until=filed_to, enough=offset + limit
    )
    if not filings:
        raise NotFoundError(
            f"No Schedule 13D or 13G about or by {subject.name} in that window. "
            "The proxy statement also lists large owners: "
            "read_filing on its latest DEF 14A, or get_13f_holders for institutions."
        )
    shown, page = paginate(filings, offset, limit, is_complete=is_all)
    held = view == "stakes_held"
    read = [
        (filing, stake)
        for filing, stake in await tools.ownership.stakes(subject.cik, shown)
        if (stake.issuer_cik != subject.cik) == held
    ]
    if view != "history":
        read = _last_of_each(read, by_issuer=held)
    rows = [_stake_row(filing, stake, held=held) for filing, stake in read]
    return LargeOwners(
        subject=CompanyRef.of(subject),
        stakes=table(tuple(rows[0]), rows) if rows else None,
        purposes={
            filing.accession: _shorten(stake.purpose) for filing, stake in read if stake.purpose
        }
        or None,
        filings=page,
        warnings=[*_stake_warnings(read, view, page), *_nothing_found(rows, view)],
    )


@dataclass
class _Position:
    """An owner's stake in one security: its last report, and every name it reported under."""

    filing: Filing
    stake: Stake
    names: set[frozenset[str]]
    cusip: str

    def covers(self, stake: Stake, names: set[frozenset[str]], *, by_issuer: bool) -> bool:
        """Tell whether an older report is about this same position."""
        if self.cusip and stake.cusip and self.cusip != stake.cusip:
            return False
        if by_issuer:
            return self.stake.issuer_cik == stake.issuer_cik
        # Only the main owner counts: a member that left a group does not speak for the others.
        same_filer = bool(stake.filer_cik) and self.stake.filer_cik == stake.filer_cik
        return same_filer or bool(names & self.names)


def _last_of_each(
    stakes: Iterable[tuple[Filing, Stake]], *, by_issuer: bool
) -> list[tuple[Filing, Stake]]:
    """Keep the last report on each position. Reports come newest first."""
    positions: list[_Position] = []
    for filing, stake in stakes:
        main = {_words(stake.main.name)} if stake.main and stake.main.name else set()
        names = {_words(owner.name) for owner in stake.owners if owner.name}
        known = next((p for p in positions if p.covers(stake, main, by_issuer=by_issuer)), None)
        if known:
            known.names |= names
            known.cusip = known.cusip or stake.cusip
        else:
            positions.append(_Position(filing, stake, names, stake.cusip))
    positions.sort(key=lambda p: (p.stake.main.percent or 0) if p.stake.main else 0, reverse=True)
    return [(position.filing, position.stake) for position in positions]


def _words(name: str) -> frozenset[str]:
    """Compare names whatever the order: COHEN RYAN is Ryan Cohen."""
    return frozenset(re.findall(r"[A-Z0-9]+", name.upper()))


def _stake_row(filing: Filing, stake: Stake, *, held: bool) -> dict[str, Any]:
    main = stake.main
    others = [o.name for o in stake.owners if o is not main and o.name]
    return {
        "issuer": stake.issuer if held else None,
        "issuer_cik": stake.issuer_cik if held else None,
        "owner": main.name if main else None,
        "with": "; ".join(others[:3]) + (f" and {len(others) - 3} more" if len(others) > 3 else ""),
        "shares": main.shares if main else None,
        "percent": main.percent if main else None,
        "sole_voting": main.sole_voting if main else None,
        "security": stake.security or None,
        "cusip": stake.cusip or None,
        "event": stake.event,
        "form": filing.form.replace("SCHEDULE ", "").replace("SC ", ""),
        "filed": filing.filed,
        "accession": filing.accession,
    }


def _shorten(text: str) -> str:
    return text if len(text) <= _PURPOSE_CHARS else text[:_PURPOSE_CHARS].rsplit(" ", 1)[0] + "…"


def _stake_warnings(read: Sequence[tuple[Filing, Stake]], view: str, page: Page) -> list[str]:
    warnings = []
    if view == "owners" and any(
        s.main and s.main.percent is not None and s.main.percent < _MUST_REPORT for _, s in read
    ):
        warnings.append(
            "Owners shown below 5% reported having dropped under it and need not report again."
        )
    if any(s.main is None or s.main.percent is None for _, s in read):
        warnings.append(
            "Some older schedules are free text whose figures could not be read: they are left "
            "empty. Open those filings with read_filing."
        )
    if page.next_offset:
        warnings.append("Older filings were not read: an owner that last reported then is missing.")
    return warnings


def _nothing_found(rows: Sequence[object], view: str) -> list[str]:
    if rows:
        return []
    if view == "stakes_held":
        return ["The filings read are about this company, not by it: use view='owners'."]
    return ["The filings read are by this filer about others: use view='stakes_held'."]
