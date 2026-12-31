"""Fails to deliver: shares sold and not handed over on the day the trade had to settle."""

import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import NamedTuple

from sec_filings_mcp.parse.datasets import read_table
from sec_filings_mcp.parse.numbers import number

# Names are cut at 30 characters: SAVERONE 2014 LTD SPONSORED AD, TAIWAN SEMICON MFG LTD(5COMSH).
_DEPOSITARY = re.compile(r"\bSPON|\bAD[RS]\b|DEPO|\(\d+ ?(?:COM|ORD)")

# EDGAR's lists write preferred shares, warrants, units and rights in another way.
_SUFFIX = re.compile(r"[-./ ](P|WT|UN|RI)([A-Z]?)$")
_SUFFIXES = {"P": "PR", "WT": "WS", "UN": "U", "RI": "RT"}


class PriceRange(NamedTuple):
    """The lowest and highest price of a security, and whether it is a depositary share: one of
    those may stand for several ordinary shares, or for part of one."""

    low: float
    high: float
    is_depositary: bool

    def including(self, other: "PriceRange") -> "PriceRange":
        """Widen the range by another."""
        return PriceRange(min(self.low, other.low), max(self.high, other.high), self.is_depositary)


@dataclass(frozen=True, slots=True)
class Fail:
    """All the shares of a security still owed on a day: a balance, not that day's new fails."""

    day: date
    cusip: str
    symbol: str
    name: str
    shares: int
    price: float | None
    """Closing price of the day before."""


def read_fails(archive: Path, cusips: Collection[str]) -> list[Fail]:
    """Find some securities in one of the SEC's files."""
    return [
        Fail(
            day=datetime.strptime(row["SETTLEMENT DATE"], "%Y%m%d").date(),
            cusip=row["CUSIP"],
            symbol=row["SYMBOL"],
            name=row["DESCRIPTION"].strip(),
            shares=int(row["QUANTITY (FAILS)"]),
            price=number(row["PRICE"]),
        )
        for row in read_table(archive, "", "|")
        if row.get("CUSIP") in cusips
    ]


def read_symbols(archive: Path) -> dict[str, str]:
    """Map each symbol, written without punctuation, to its CUSIP."""
    return {
        plain_symbol(row["SYMBOL"]): row["CUSIP"]
        for row in read_table(archive, "", "|")
        if row.get("SYMBOL") and row.get("CUSIP")
    }


def read_price_ranges(archive: Path) -> dict[str, PriceRange]:
    """Map each plain symbol to the prices it had in the file."""
    ranges: dict[str, PriceRange] = {}
    for row in read_table(archive, "", "|"):
        if price := number(row.get("PRICE")):
            symbol = plain_symbol(row["SYMBOL"])
            this = PriceRange(price, price, bool(_DEPOSITARY.search(row["DESCRIPTION"])))
            ranges[symbol] = ranges.get(symbol, this).including(this)
    return ranges


def plain_symbol(symbol: str) -> str:
    """Write a symbol the way these files do: BRK-B and BRK.B are BRKB, and JPM-PC is JPMPRC."""
    written = _SUFFIX.sub(lambda part: _SUFFIXES[part[1]] + part[2], symbol.strip().upper())
    return "".join(letter for letter in written if letter.isalnum())
