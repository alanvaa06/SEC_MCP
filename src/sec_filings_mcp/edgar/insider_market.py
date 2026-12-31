"""Where insiders bought or sold most, across the whole market."""

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from sec_filings_mcp.edgar.bulk import INSIDER_TRADES, BulkData
from sec_filings_mcp.edgar.companies import Companies
from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.fails import PriceRange, plain_symbol
from sec_filings_mcp.parse.insider_market import MarketTrade, read_market_trades
from sec_filings_mcp.parse.insiders import DEPOSITARY

_AROUND = timedelta(days=15)
_CREDIBLE = 2.0
"""How many times over or under the market's prices a reported one may be."""


@dataclass(frozen=True, slots=True)
class CompanyTrades:
    """All the insider trades of one kind in one company's shares."""

    cik: str
    name: str
    ticker: str
    trades: Sequence[MarketTrade]

    @property
    def insiders(self) -> int:
        """How many people or groups traded."""
        return len({trade.insider_cik for trade in self.trades})

    @property
    def at_one_price(self) -> int:
        """The most people who traded at the same price on the same day."""
        together: dict[tuple[date, float], set[str]] = defaultdict(set)
        for trade in self.trades:
            together[trade.day, trade.price].add(trade.insider_cik)
        return max(map(len, together.values()))

    @property
    def shares(self) -> float:
        """Shares traded."""
        return sum(trade.shares for trade in self.trades)

    @property
    def value(self) -> float:
        """Dollars traded."""
        return sum(trade.value for trade in self.trades)

    @property
    def planned(self) -> float:
        """Share of the value that was traded under a plan set up in advance, from 0 to 1."""
        return sum(trade.value for trade in self.trades if trade.is_planned) / self.value


@dataclass(frozen=True, slots=True)
class MarketView:
    """The trades of the reports filed in a quarter, by company."""

    first: date
    last: date
    companies: Sequence[CompanyTrades]
    unlike_listed: Mapping[str, int]
    """How many trades did not match the listed security, by ticker."""
    off_market: Mapping[str, Sequence[MarketTrade]]
    """Trades not made on the exchange, according to their footnotes, by ticker."""


class InsiderMarket:
    """Reads the SEC's quarterly file of insider reports."""

    def __init__(self, companies: Companies, bulk: BulkData) -> None:
        self._companies = companies
        self._bulk = bulk

    async def trades(self, code: str, quarter: date | None, *, everyone: bool) -> MarketView:
        """Collect a quarter's trades in listed shares, with prices checked against the market.

        Filers type in prices by hand, and some enter the total instead: unchecked, a purchase of
        $40 million becomes one of a quadrillion and heads every ranking. Others trade ordinary
        shares abroad, or preferred stock.
        """
        datasets = await self._bulk.datasets(INSIDER_TRADES)
        dataset = next((d for d in datasets if quarter in (None, d.last)), None)
        if dataset is None:
            raise NotFoundError(
                "The SEC has no insider file for that quarter: they go from "
                f"{datasets[-1].last} to {datasets[0].last}. For one company use "
                "get_insider_activity, which is live."
            )
        found = await self._bulk.read(dataset, lambda path: read_market_trades(path, code))
        prices = await self._bulk.price_ranges(dataset.first - _AROUND, dataset.last)
        listed = await self._companies.listed_ciks()
        by_company: dict[str, list[MarketTrade]] = defaultdict(list)
        unlike_listed: Counter[str] = Counter()
        off_market: dict[str, list[MarketTrade]] = defaultdict(list)
        for trade in found:
            company = listed.get(trade.issuer_cik)
            if company is None or not (everyone or trade.is_officer_or_director):
                continue
            if trade.way:
                off_market[company.tickers[0]].append(trade)
                continue
            ranges = [
                prices[symbol] for t in company.tickers if (symbol := plain_symbol(t)) in prices
            ]
            if any(_matches(trade, listed_as) for listed_as in ranges):
                by_company[trade.issuer_cik].append(trade)
            elif ranges:
                unlike_listed[company.tickers[0]] += 1
        return MarketView(
            dataset.first,
            dataset.last,
            [
                CompanyTrades(cik, listed[cik].name, listed[cik].tickers[0], trades)
                for cik, trades in by_company.items()
            ],
            unlike_listed,
            off_market,
        )


def _matches(trade: MarketTrade, listed: PriceRange) -> bool:
    if listed.is_depositary and not DEPOSITARY.search(trade.security):
        return False
    return listed.low / _CREDIBLE <= trade.price <= listed.high * _CREDIBLE
