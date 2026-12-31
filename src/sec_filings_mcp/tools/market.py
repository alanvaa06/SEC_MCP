"""Data about the whole market, from the SEC's bulk files."""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Mapping, Sequence
from datetime import date, timedelta
from itertools import pairwise
from statistics import median
from typing import Annotated, Any, Literal

from fastmcp import Context
from pydantic import Field

from sec_filings_mcp.edgar.bulk import FAILS
from sec_filings_mcp.edgar.insider_market import CompanyTrades
from sec_filings_mcp.errors import InvalidInputError, NotFoundError
from sec_filings_mcp.parse.fails import Fail
from sec_filings_mcp.parse.insider_market import PURCHASE, SALE, MarketTrade
from sec_filings_mcp.parse.splits import split_in_price
from sec_filings_mcp.tools.arguments import OffsetArg, QuarterArg, SecurityArg, quarter_ending
from sec_filings_mcp.tools.output import Output, Page, Table, paginate, table
from sec_filings_mcp.tools.registry import Toolset, services

toolset = Toolset()

_USUAL_WINDOW = timedelta(days=60)
_HALF_MONTH = timedelta(days=14)
"""What a file on fails to deliver covers."""
_LONGEST_WINDOW = timedelta(days=366)
_FAR_BELOW = 20
_TOGETHER = 3


class InsiderRanking(Output):
    """Companies by what their insiders bought or sold on the exchange."""

    filed_from: date
    filed_to: date
    companies: Table = Field(
        description="`insiders` counts people, a group filing together as one. `at_one_price`: how "
        "many of them traded at the same price on the same day, which points to a stock offering "
        "or a purchase plan rather than to separate decisions. `value` is in US dollars. "
        "`planned_pct` is the part of it under Rule 10b5-1 plans, decided in advance."
    )
    page: Page
    warnings: list[str] = Field(default_factory=list)


class FailsToDeliver(Output):
    """Shares not delivered by the settlement date."""

    security: str
    cusip: str
    symbol: str
    days: Table = Field(
        description="`shares` is the balance still owed that day, old and new, not the day's new "
        "fails; `value` is at `price`, the previous close. A day without a row had none."
    )
    peak: Table
    published_through: date
    page: Page
    warnings: list[str] = Field(default_factory=list)


@toolset.tool("Insider buying and selling across the market")
async def rank_insider_trades(
    context: Context,
    action: Annotated[
        Literal["purchases", "sales"], Field(description="Open-market trades to rank.")
    ] = "purchases",
    sort_by: Annotated[
        Literal["insiders", "value"],
        Field(description="insiders: most people trading, a cluster. value: most dollars."),
    ] = "insiders",
    who: Annotated[
        Literal["officers_directors", "all"],
        Field(description="all: also owners of over 10% who are neither, often funds."),
    ] = "officers_directors",
    quarter: QuarterArg = None,
    offset: OffsetArg = 0,
    limit: Annotated[int, Field(ge=1, le=100)] = 25,
) -> InsiderRanking:
    """Find the companies whose insiders bought or sold most, from all Forms 4 filed in a quarter.

    Covers companies listed today: past quarters lack those delisted or acquired since. The SEC
    publishes the file after the quarter ends. For the trades behind a row, or anything newer, use
    get_insider_activity on that company.
    """
    tools = services(context)
    view = await tools.insider_market.trades(
        PURCHASE if action == "purchases" else SALE,
        quarter_ending(quarter) if quarter else None,
        everyone=who == "all",
    )

    def rank(company: CompanyTrades) -> tuple[float, float]:
        by_value = (company.value, float(company.insiders))
        return by_value if sort_by == "value" else by_value[::-1]

    shown, page = paginate(sorted(view.companies, key=rank, reverse=True), offset, limit)
    return InsiderRanking(
        filed_from=view.first,
        filed_to=view.last,
        companies=table(
            (
                "ticker", "company", "cik", "insiders", "at_one_price", "trades", "shares",
                "average_price", "value", "planned_pct", "last_trade",
            ),
            [_company_row(company) for company in shown],
        ),
        page=page,
        warnings=[*_off_market(view.off_market), *_unlike_listed(view.unlike_listed)],
    )  # fmt: skip


def _off_market(trades: Mapping[str, Sequence[MarketTrade]]) -> list[str]:
    if not trades:
        return []
    ways = Counter(trade.way for found in trades.values() for trade in found)
    values = {ticker: sum(trade.value for trade in found) for ticker, found in trades.items()}
    most = sorted(values.items(), key=lambda item: item[1], reverse=True)[:5]
    return [
        "Left out trades that, by their footnotes, were not made on the exchange: "
        f"{', '.join(f'{count} by {way}' for way, count in ways.most_common())}. The largest are "
        f"in {', '.join(f'{ticker} (${value / 1e6:,.1f}M)' for ticker, value in most)}. Others "
        "may be among those counted, if their footnotes do not say so."
    ]


def _unlike_listed(trades: Mapping[str, int]) -> list[str]:
    if not trades:
        return []
    most = sorted(trades.items(), key=lambda item: item[1], reverse=True)[:5]
    return [
        f"Left out {sum(trades.values())} trades that do not match the listed security: ordinary "
        "shares of companies that trade here as ADSs, preferred stock, and prices mistyped in the "
        f"form. Most are in {', '.join(f'{ticker} ({count})' for ticker, count in most)}."
    ]


def _company_row(company: CompanyTrades) -> dict[str, Any]:
    return {
        "ticker": company.ticker,
        "company": company.name,
        "cik": company.cik,
        "insiders": company.insiders,
        "at_one_price": together if (together := company.at_one_price) >= _TOGETHER else None,
        "trades": len(company.trades),
        "shares": round(company.shares),
        "average_price": round(company.value / company.shares, 2),
        "value": round(company.value),
        "planned_pct": round(company.planned * 100),
        "last_trade": max(trade.day for trade in company.trades),
    }


@toolset.tool("Fails to deliver")
async def get_fails_to_deliver(
    context: Context,
    security: SecurityArg,
    settled_from: Annotated[
        date | None, Field(description="First settlement date. Default: the last two months out.")
    ] = None,
    settled_to: Annotated[date | None, Field(description="Last settlement date.")] = None,
    offset: OffsetArg = 0,
    limit: Annotated[int, Field(description="Days to list, newest first.", ge=1, le=260)] = 45,
) -> FailsToDeliver:
    """Show how many shares of a security sellers owed and had not delivered, day by day.

    Published twice a month, two to four weeks late; from 2004 on. Fails come from long as well as
    short sales, so alone they do not prove short selling. Windows of up to a year.
    """
    tools = services(context)
    files = await tools.bulk.datasets(FAILS)
    oldest, newest = files[-1].first, files[0].last
    last = min(settled_to or newest, newest)
    first = max(settled_from or last - _USUAL_WINDOW, oldest)
    if first > last:
        raise InvalidInputError(
            f"Nothing to show for those dates: the SEC has published from {oldest} to {newest}."
        )
    if last - first > _LONGEST_WINDOW:
        raise InvalidInputError("Ask for a year at most: move `settled_from` or `settled_to`.")
    cusip, cusip_before = await asyncio.gather(
        tools.bulk.cusip(security, last),
        _cusip_or_none(tools.bulk.cusip(security, min(first + _HALF_MONTH, last))),
    )
    fails = await tools.bulk.fails({cusip}, first, last)
    if not fails:
        raise NotFoundError(
            f"No fails to deliver of {security} (CUSIP {cusip}) from {first} to {last}: either all "
            "trades settled on time, or it had another CUSIP then, which you can pass."
        )
    shown, page = paginate(fails[::-1], offset, limit)
    columns = ("date", "shares", "price", "value")
    return FailsToDeliver(
        security=fails[-1].name,
        cusip=cusip,
        symbol=fails[-1].symbol,
        days=table(columns, map(_fail_row, shown)),
        peak=table(columns, [_fail_row(max(fails, key=lambda fail: fail.shares))]),
        published_through=newest,
        page=page,
        warnings=[
            *_odd_prices(fails),
            *_splits(fails),
            *(
                [
                    f"By {first} {security} had another CUSIP, {cusip_before}: pass it to see the "
                    "days before the change."
                ]
                if cusip_before not in {cusip, None}
                else []
            ),
        ],
    )


def _odd_prices(fails: Sequence[Fail]) -> list[str]:
    priced = [(fail.day, fail.price) for fail in fails if fail.price]
    odd = [
        f"{day} ({price})"
        for number, (day, price) in enumerate(priced)
        if price * _FAR_BELOW < median(near for _, near in priced[max(0, number - 2) : number + 3])
    ]
    if not odd:
        return []
    return [f"The SEC's file has a wrong price, and so a wrong value, on {', '.join(odd)}."]


def _splits(fails: Sequence[Fail]) -> list[str]:
    """Say where the price fell as after a split, which leaves the CUSIP as it was."""
    priced = [(fail.day, fail.price) for fail in fails if fail.price]
    warnings = []
    for number, ((day_before, before), (day, after)) in enumerate(pairwise(priced), 1):
        lasting = before / median(price for _, price in priced[number : number + 3])
        ratio = split_in_price(before / after)
        if ratio and split_in_price(lasting) == ratio:
            warnings.append(
                f"The price went from {before} on {day_before} to {after} on {day}. If that was a "
                f"{ratio}-for-1 split, do not compare the shares before with those after."
            )
    return warnings


async def _cusip_or_none(finding: Awaitable[str]) -> str | None:
    try:
        return await finding
    except NotFoundError:
        return None


def _fail_row(fail: Fail) -> dict[str, Any]:
    return {
        "date": fail.day,
        "shares": fail.shares,
        "price": fail.price,
        "value": round(fail.shares * fail.price) if fail.price else None,
    }
