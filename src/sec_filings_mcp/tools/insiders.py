"""What insiders trade and own."""

from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import date, timedelta
from statistics import median
from typing import Annotated, Any, Literal

from fastmcp import Context
from pydantic import Field

from sec_filings_mcp.edgar.companies import Company
from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.insiders import CODES, DEPOSITARY, InsiderReport, Position, balances
from sec_filings_mcp.parse.repeats import ReportedTrade, replaced, shared
from sec_filings_mcp.parse.submissions import Filing
from sec_filings_mcp.tools.arguments import (
    FiledFromArg,
    FiledToArg,
    OffsetArg,
    check_window,
)
from sec_filings_mcp.tools.output import CompanyRef, Output, Page, Table, paginate, table
from sec_filings_mcp.tools.pointers import older_filings
from sec_filings_mcp.tools.registry import Toolset, services

toolset = Toolset()

_MARKET = ("P", "S")
_FAR = 3
_NEAR = timedelta(days=21)
_ENOUGH = 2
_ODD_SHOWN = 5
_REPEATS_SHOWN = 5
_TOGETHER = 3

Reports = Sequence[tuple[Filing, InsiderReport]]


class InsiderActivity(Output):
    """What the forms read say. Shares are negative when disposed of."""

    subject: CompanyRef
    totals: Table | None = Field(
        None,
        description="Purchases and sales in the filings read, each counted once. Those with `how` "
        "were not made on the exchange. `ads`: depositary shares, apart from ordinary ones.",
    )
    insiders: Table | None = Field(None, description="The company's insiders and their role.")
    rows: Table | None = Field(
        None,
        description="`issuer` is given when the shares are not the subject's own. `how`: private "
        "deal, public offering, tender offer or purchase plan, when a footnote says so; the form "
        "has no code for it. `accounts`: how many balances of that kind add up to `shares`.",
    )
    filings: Page = Field(description="Filings that match; each may hold several rows.")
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
            description="trades: purchases and sales only, those of a day merged into "
            "one row at their average price. all_transactions: every line, also grants, "
            "exercises, tax withholding and gifts. holdings: shares each insider owns after "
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
    check_window(filed_from, filed_to)
    tools = services(context)
    subject = await tools.companies.resolve(company)
    forms = ["144"] if show == "planned_sales" else ["3", "4", "5"]
    filings, is_all = await tools.ownership.filed(
        subject.cik, forms, since=filed_from, until=filed_to, enough=offset + limit
    )
    if not filings:
        raise NotFoundError(
            f"{subject.name} has no {'/'.join(forms)} filings in that window. {_NO_FILINGS[show]}"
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
            warnings=[
                *_not_structured(shown, len(notices)),
                *_odd_prices(
                    (
                        notice.issuer_cik,
                        filing.accession,
                        filing.filed,
                        notice.value / notice.shares,
                    )
                    for filing, notice in notices
                    if notice.value and notice.shares
                ),
                *await older_filings(tools.companies, subject.cik, page, filed_from),
            ],
        )  # fmt: skip
    reports: Reports = await tools.ownership.insider_reports(subject.cik, shown)
    totals = None
    repeats: list[str] = []
    if show == "holdings":
        rows = _holdings(reports, subject.cik)
    else:
        reports, repeats = _each_trade_once(reports)
        rows = _transactions(reports, subject.cik, market_only=show == "trades")
        totals = _totals(reports, subject.cik)
    return InsiderActivity(
        subject=CompanyRef.of(subject),
        totals=totals,
        insiders=_insiders(reports, rows, subject.cik),
        rows=rows if rows.rows else None,
        filings=page,
        warnings=[
            *_not_structured(shown, len(reports)),
            *repeats,
            *_trades_elsewhere(reports, subject),
            *(_other_grants(rows) if show == "holdings" else _at_one_price(reports)),
            *_odd_prices(
                (f"{report.issuer_cik} {line.security}", filing.accession, line.date, line.price)
                for filing, report in reports
                for line in report.positions
                if line.price and line.date and line.code in _MARKET and not line.is_derivative
            ),
            *(
                []
                if rows.rows
                else [f"None of the {len(shown)} filings read has {_WHAT[show]}. {_NEXT[show]}"]
            ),
            *await older_filings(tools.companies, subject.cik, page, filed_from),
        ],
    )


_FOREIGN = "Insiders of foreign companies filed none before 2026: try show='planned_sales'."
_NO_FILINGS = {
    "trades": _FOREIGN,
    "all_transactions": _FOREIGN,
    "holdings": _FOREIGN,
    "planned_sales": "Few were on EDGAR before April 2023. list_filings shows what there is.",
}
_WHAT = {
    "trades": "a purchase or sale",
    "all_transactions": "a transaction",
    "holdings": "a holding",
}
_NEXT = {
    "trades": "Use show='all_transactions' for grants, exercises and gifts.",
    "all_transactions": "Use show='holdings'.",
    "holdings": "Read older ones with `offset`.",
}


def _each_trade_once(reports: Reports) -> tuple[Reports, list[str]]:
    """Leave out the lines that another report states again, and say which reports had them."""
    trades = [
        (filing.accession, line, _as_reported(filing, report, line))
        for filing, report in reports
        for line in report.positions
        if line.code
    ]
    corrected = replaced(trade for *_, trade in trades)
    repeated = shared(trade for *_, trade in trades if trade not in corrected)
    out = {id(line) for _, line, trade in trades if trade in corrected or trade in repeated}
    kept = [
        (
            filing,
            replace(report, positions=tuple(p for p in report.positions if id(p) not in out)),
        )
        for filing, report in reports
    ]
    return kept, [
        f"Left out {what}: {', '.join(list(accessions)[:_REPEATS_SHOWN])}"
        + (f" and {len(accessions) - _REPEATS_SHOWN} more." if accessions[_REPEATS_SHOWN:] else ".")
        for what, found in (
            ("lines that a later amendment corrects, of", corrected),
            ("trades reported again by another member of a group, in", repeated),
        )
        if (accessions := list(dict.fromkeys(a for a, _, trade in trades if trade in found)))
    ]


def _as_reported(filing: Filing, report: InsiderReport, line: Position) -> ReportedTrade:
    is_amendment = filing.form.endswith("/A")
    return ReportedTrade(
        accession=filing.accession,
        issuer_cik=report.issuer_cik,
        insiders=frozenset(insider.cik for insider in report.insiders),
        filed=filing.filed,
        amends=(report.amends or filing.filed) if is_amendment else None,
        has_large_owner=any("10% owner" in insider.role for insider in report.insiders),
        code=line.code,
        day=line.date,
        security=line.security,
        shares=line.shares or 0,
        price=line.price or 0,
        owned_after=line.owned_after or 0,
    )


def _transactions(reports: Reports, subject_cik: str, *, market_only: bool) -> Table:
    rows = []
    for filing, report in reports:
        lines = [line for line in report.positions if line.code]
        for line, trades in by_day(lines) if market_only else ((line, 1) for line in lines):
            rows.append(
                {
                    "date": line.date,
                    "insider": _names(report),
                    "issuer": report.issuer if report.issuer_cik != subject_cik else None,
                    "action": CODES.get(line.code, line.code),
                    "how": line.way or None,
                    "security": line.security,
                    "shares": line.shares,
                    "price": round(line.price, 4) if trades > 1 and line.price else line.price,
                    "value": _value(line),
                    "trades": trades if trades > 1 else None,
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


def by_day(lines: Iterable[Position]) -> list[tuple[Position, int]]:
    """Merge an insider's trades of one day: a sale is often reported in a dozen parts."""
    days: dict[tuple[Any, ...], list[Position]] = {}
    for line in lines:
        if line.code in _MARKET:
            whole = line.shares is not None and line.price is not None and not line.is_derivative
            alike = (line.date, line.code, line.security, line.nature, line.way)
            days.setdefault((*alike, None if whole else id(line)), []).append(line)
    return [(_merged(parts), len(parts)) for parts in days.values()]


def _merged(parts: Sequence[Position]) -> Position:
    if len(parts) == 1:
        return parts[0]
    shares = sum(part.shares or 0 for part in parts)
    value = sum((part.shares or 0) * (part.price or 0) for part in parts)
    left = balances(parts, one_account=not parts[0].nature)
    return replace(
        parts[-1],
        shares=shares,
        price=value / shares if shares else 0,
        owned_after=left[0] if len(left) == 1 else None,
    )


def _other_grants(holdings: Table) -> list[str]:
    if "derivative" not in holdings.columns:
        return []
    return [
        "Stock units and options are counted grant by grant, and a report lists only the grants it "
        "is about: an insider may hold others, also where the row says 0."
    ]


def _holdings(reports: Reports, subject_cik: str) -> Table:
    """Keep the newest figure of each insider, security and way of holding it."""
    newest: dict[tuple[Any, ...], dict[str, Any]] = {}
    for filing, report in reports:
        insider = _names(report)
        alike: dict[tuple[Any, ...], list[Position]] = {}
        for line in report.positions:
            key = (
                insider, report.issuer_cik, line.security.casefold(), line.nature.casefold(),
                line.is_derivative, line.exercise_price, line.expires,
            )  # fmt: skip
            alike.setdefault(key, []).append(line)
        for key, lines in alike.items():
            last = lines[-1]
            is_direct = not last.nature and not last.is_derivative
            accounts = balances(lines, one_account=is_direct and len(report.insiders) == 1)
            if accounts and key not in newest:
                newest[key] = {
                    "insider": insider,
                    "issuer": report.issuer if report.issuer_cik != subject_cik else None,
                    "security": last.security,
                    "shares": round(sum(accounts), 4),
                    "accounts": len(accounts) if len(accounts) > 1 else None,
                    "held": last.nature or None,
                    "derivative": True if last.is_derivative else None,
                    "exercise_price": last.exercise_price or None,
                    "expires": last.expires,
                    "as_of": last.date or filing.period,
                    "accession": filing.accession,
                    "filed": filing.filed,
                }
    rows = sorted(newest.values(), key=lambda row: (row["insider"], -row["shares"]))
    return table(tuple(rows[0]) if rows else (), rows)


def _totals(reports: Reports, subject_cik: str) -> Table | None:
    trades: dict[tuple[str, str, str, bool], list[tuple[Position, str]]] = {}
    issuers: dict[str, str] = {}
    for _, report in reports:
        insider = report.insiders[0].cik if report.insiders else ""
        issuers.setdefault(report.issuer_cik, report.issuer)
        for line in report.positions:
            if line.code in _MARKET and not line.is_derivative and line.shares is not None:
                is_ads = bool(DEPOSITARY.search(line.security))
                kind = (report.issuer_cik, line.code, line.way, is_ads)
                trades.setdefault(kind, []).append((line, insider))
    rows = [
        {
            "issuer": issuers[issuer] if issuer != subject_cik else None,
            "action": CODES[code],
            "how": way or None,
            "ads": True if is_ads else None,
            "insiders": len({insider for _, insider in found}),
            "trades": len(found),
            "shares": round(sum(abs(line.shares or 0) for line, _ in found), 4),
            "value": round(sum(abs(_value(line) or 0) for line, _ in found), 2),
        }
        for (issuer, code, way, is_ads), found in trades.items()
    ]
    return table(tuple(rows[0]), rows) if rows else None


def _insiders(reports: Reports, rows: Table, subject_cik: str) -> Table | None:
    if not rows.rows:
        return None
    named = {row[rows.columns.index("insider")] for row in rows.rows}
    people: dict[str, dict[str, Any]] = {}
    for _, report in reports:
        if report.issuer_cik != subject_cik:
            continue
        if (name := _names(report)) in named and name not in people:
            people[name] = {
                "insider": name,
                "role": " / ".join(dict.fromkeys(i.role for i in report.insiders if i.role)),
                "cik": report.insiders[0].cik if report.insiders else None,
            }
    return table(("insider", "role", "cik"), people.values()) if people else None


def _names(report: InsiderReport) -> str:
    names = [insider.name for insider in report.insiders]
    return names[0] + (f" and {len(names) - 1} more" if len(names) > 1 else "") if names else ""


def _value(line: Position) -> float | None:
    if line.shares is None or not line.price:
        return None
    return round(line.shares * line.price, 2)


def _not_structured(filings: Sequence[Filing], read: int) -> list[str]:
    if missing := len(filings) - read:
        return [
            f"{missing} older filings have no structured data and are not included: find them with "
            "list_filings and open them with read_filing."
        ]
    return []


def _odd_prices(prices: Iterable[tuple[str, str, date, float]]) -> list[str]:
    """Point out prices, by security and filing, far from those of other trades of those days."""
    by_security: dict[str, list[tuple[str, date, float]]] = {}
    for security, accession, day, price in prices:
        by_security.setdefault(security, []).append((accession, day, price))
    odd = {}
    for trades in by_security.values():
        for accession, day, price in trades:
            near = [
                other
                for its_filing, its_day, other in trades
                if its_filing != accession and abs(its_day - day) <= _NEAR
            ]
            if len(near) < _ENOUGH:
                continue
            usual = median(near)
            if not usual / _FAR < price < usual * _FAR:
                odd[accession] = f"{accession} gives {price:,.2f} a share; others, {usual:,.2f}"
    if not odd:
        return []
    return [
        "Copied as filed, but unlike other trades of those weeks, by the filer's mistake or a "
        f"stock split: {'; '.join(list(odd.values())[:_ODD_SHOWN])}."
    ]


def _at_one_price(reports: Reports) -> list[str]:
    """Point out what looks like an offering or a plan, but has no footnote that says so."""
    together: dict[tuple[Any, ...], set[str]] = {}
    for _, report in reports:
        for line in report.positions:
            if line.code in _MARKET and line.price and not (line.way or line.is_derivative):
                key = (report.issuer_cik, line.code, line.date, line.price)
                together.setdefault(key, set()).add(_names(report))
    return [
        f"{len(insiders)} insiders report a {CODES[code]} at {price:,} on {day}: the same price on "
        "the same day points to a stock offering or a purchase plan, not to separate decisions."
        for (_, code, day, price), insiders in list(together.items())
        if len(insiders) >= _TOGETHER
    ][:_ODD_SHOWN]


def _trades_elsewhere(reports: Reports, subject: Company) -> list[str]:
    """Say so when a company is both the one traded and the one that trades."""
    own = sum(report.issuer_cik == subject.cik for _, report in reports)
    if not 0 < own < len(reports):
        return []
    return [
        f"{len(reports) - own} of the filings read are by {subject.name} itself about other "
        "companies, named in `issuer`: they are not trades in its own shares."
    ]
