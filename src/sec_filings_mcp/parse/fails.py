"""Fails to deliver: shares sold and not handed over on the day the trade had to settle."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from sec_filings_mcp.parse.datasets import read_table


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
            price=_price(row["PRICE"]),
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


def plain_symbol(symbol: str) -> str:
    """Write a symbol the way these files do: BRK-B and BRK.B are BRKB."""
    return "".join(letter for letter in symbol.upper() if letter.isalnum())


def _price(text: str | None) -> float | None:
    try:
        return float(text or "")
    except ValueError:
        return None
