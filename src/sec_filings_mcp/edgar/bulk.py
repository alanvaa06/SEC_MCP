"""Bulk files the SEC publishes, looked up by the period they cover."""

import asyncio
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import TypeVar

from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.datasets import Dataset, parse_dataset_list, read_table
from sec_filings_mcp.sec.client import DAYS_1, SecClient

T = TypeVar("T")

_PAGES = "https://www.sec.gov/data-research/sec-markets-data"
THIRTEEN_F = f"{_PAGES}/form-13f-data-sets"
INSIDER_TRADES = f"{_PAGES}/insider-transactions-data-sets"
FAILS = f"{_PAGES}/fails-deliver-data"

_FILES_TO_TRY = 6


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

    async def cusip(self, ticker: str, around: date) -> str:
        """Find a ticker's CUSIP, which EDGAR does not list, as of a day.

        The fails-to-deliver files name both for every security with a failed trade, which in
        two weeks is nearly every listed one.
        """
        files = await self.datasets(FAILS)
        nearby = sorted(files, key=lambda d: abs((d.last - around).days))[:_FILES_TO_TRY]
        symbol = ticker.replace("-", "").upper()
        for dataset in nearby:
            symbols = await self.read(dataset, _cusips)
            if cusip := symbols.get(symbol):
                return cusip
        raise NotFoundError(
            f"Could not find the CUSIP of {ticker}. Pass the CUSIP itself: get_large_owners shows "
            "it, and so does the cover page of any Schedule 13G about the company."
        )


def _cusips(path: Path) -> dict[str, str]:
    return {
        row["SYMBOL"].replace(".", "").replace("/", ""): row["CUSIP"]
        for row in read_table(path, "cnsfails", "|")
        if row.get("SYMBOL") and row.get("CUSIP")
    }


def quarter_end(day: date) -> date:
    """Return the last quarter end on or before a day."""
    first_of_quarter = date(day.year, (day.month - 1) // 3 * 3 + 1, 1)
    next_quarter = first_of_quarter + timedelta(days=93)
    end = date(next_quarter.year, next_quarter.month, 1) - timedelta(days=1)
    return end if end <= day else first_of_quarter - timedelta(days=1)
