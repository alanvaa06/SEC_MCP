"""Bulk files the SEC publishes, looked up by the period they cover."""

import asyncio
import json
import re
from collections import defaultdict
from collections.abc import Callable, Collection
from datetime import date, timedelta
from pathlib import Path
from typing import Any, TypeVar

from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.datasets import Dataset, parse_dataset_list
from sec_filings_mcp.parse.fails import (
    Fail,
    PriceRange,
    plain_symbol,
    read_fails,
    read_price_ranges,
    read_symbols,
)
from sec_filings_mcp.parse.splits import largest_drop
from sec_filings_mcp.parse.switches import Switch, find_switches, read_spells
from sec_filings_mcp.sec.client import DAYS_1, FOREVER, SecClient

T = TypeVar("T")

_PAGES = "https://www.sec.gov/data-research/sec-markets-data"
THIRTEEN_F = f"{_PAGES}/form-13f-data-sets"
INSIDER_TRADES = f"{_PAGES}/insider-transactions-data-sets"
FAILS = f"{_PAGES}/fails-deliver-data"

_CUSIP = re.compile(r"(?=.*\d)[0-9A-Z]{9}")
_FILES_TO_TRY = 6
DUE = timedelta(days=45)
"""Managers report within 45 days after a quarter ends."""


class BulkData:
    """Downloads bulk files once and reads them off the event loop."""

    def __init__(self, client: SecClient) -> None:
        self._client = client

    async def datasets(self, page: str) -> list[Dataset]:
        """List the files of one kind, newest first."""
        return parse_dataset_list(await self._client.get(page, ttl=DAYS_1))

    async def covering(self, page: str, day: date) -> Dataset | None:
        """Return the file that covers a day, if it is out."""
        return next((d for d in await self.datasets(page) if d.first <= day <= d.last), None)

    async def read(self, dataset: Dataset, reader: Callable[[Path], T]) -> T:
        """Apply a function to the downloaded file, in a thread."""
        path = await self._client.download(dataset.url)
        return await asyncio.to_thread(reader, path)

    async def extract(self, key: str, dataset: Dataset, reader: Callable[[Path], Any]) -> Any:
        """Read part of a file, or take it from the cache if that was done before. The part must
        survive a trip through JSON."""
        key = f"{key}:{dataset.url}"
        stored = await asyncio.to_thread(self._client.cache.get, key)
        if stored is None:
            stored = json.dumps(await self.read(dataset, reader)).encode()
            await asyncio.to_thread(self._client.cache.put, key, stored, FOREVER)
        return json.loads(stored)

    async def price_ranges(self, first: date, last: date) -> dict[str, PriceRange]:
        """Return the prices of every listed security over some days, by plain symbol."""
        files = [d for d in await self.datasets(FAILS) if d.first <= last and d.last >= first]
        parts = await asyncio.gather(
            *(self.extract("price-ranges", dataset, read_price_ranges) for dataset in files)
        )
        ranges: dict[str, PriceRange] = {}
        for part in parts:
            for symbol, values in part.items():
                this = PriceRange(*values)
                ranges[symbol] = ranges.get(symbol, this).including(this)
        return ranges

    async def fails(self, cusips: Collection[str], first: date, last: date) -> list[Fail]:
        """Return the fails to deliver of some securities, oldest first. The SEC publishes the
        files of each half month two weeks or so after it ends."""
        files = [d for d in await self.datasets(FAILS) if d.first <= last and d.last >= first]
        parts = await asyncio.gather(
            *(self.read(dataset, lambda path: read_fails(path, cusips)) for dataset in files)
        )
        found = [fail for part in parts for fail in part if first <= fail.day <= last]
        return sorted(found, key=lambda fail: fail.day)

    async def price_drops(
        self, cusips: Collection[str], first: date, last: date
    ) -> dict[str, float]:
        """Return by how much each security's price was divided in its worst days: a split shows.

        No SEC file lists splits, but the ones on fails to deliver give nearly daily prices.
        """
        prices: dict[str, list[tuple[date, float]]] = defaultdict(list)
        for fail in await self.fails(frozenset(cusips), first, last) if cusips else ():
            if fail.price:
                prices[fail.cusip].append((fail.day, fail.price))
        return {cusip: largest_drop(days) for cusip, days in prices.items()}

    async def switches(self, first: date, last: date) -> dict[str, Switch]:
        """Return the CUSIPs that were replaced between two quarter ends, or shortly after: the
        managers file in the weeks that follow, some with the codes of the day they do it."""
        last += DUE
        files = [d for d in await self.datasets(FAILS) if d.first <= last and d.last >= first]
        parts = await asyncio.gather(
            *(self.extract("cusips", dataset, read_spells) for dataset in files)
        )
        return await asyncio.to_thread(find_switches, parts)

    async def cusip(self, security: str, around: date) -> str:
        """Return a CUSIP as it is, or a ticker's, which EDGAR does not list, as of a day.

        The fails-to-deliver files name both for every security with a failed trade, which in
        two weeks is nearly every listed one.
        """
        if _CUSIP.fullmatch(text := security.strip().upper()):
            return text
        files = await self.datasets(FAILS)
        nearby = sorted(files, key=lambda d: abs((d.last - around).days))[:_FILES_TO_TRY]
        symbol = plain_symbol(security)
        for dataset in nearby:
            symbols = await self.read(dataset, read_symbols)
            if cusip := symbols.get(symbol):
                return cusip
        raise NotFoundError(
            f"No trade in {security} failed around {around}, so the SEC's files do not tell its "
            "CUSIP. If it no longer trades, get_fails_to_deliver with a `settled_to` from when it "
            "did shows it. Otherwise it is on the cover page of any Schedule 13G about the "
            "company: see get_large_owners. Then pass the CUSIP itself."
        )


def quarter_end(day: date) -> date:
    """Return the last quarter end on or before a day."""
    first_of_quarter = date(day.year, (day.month - 1) // 3 * 3 + 1, 1)
    next_quarter = first_of_quarter + timedelta(days=93)
    end = date(next_quarter.year, next_quarter.month, 1) - timedelta(days=1)
    return end if end <= day else first_of_quarter - timedelta(days=1)
