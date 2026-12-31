"""Whose ticker a symbol was, when no listed company has it today.

EDGAR's list of tickers forgets a company once it is acquired or delisted. Its full-text search
still counts the filings that name the symbol, by filer, and for many of them it shows the last
ticker beside the name.
"""

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass

from sec_filings_mcp.sec.client import SecClient
from sec_filings_mcp.sec.search import SearchPage, SearchQuery, search

_FILER = re.compile(r"(?P<name>.+?)\s+(?:\((?P<tickers>[^()]*)\)\s+)?\(CIK (?P<cik>\d{10})\)")
_FEWEST_FILINGS = 5
_FEWEST_SHARE = 1 / 3


@dataclass(frozen=True, slots=True)
class FormerHolder:
    """The company that had a ticker."""

    cik: str
    name: str
    is_certain: bool
    """EDGAR shows the ticker beside its name; otherwise its filings are the ones to name it."""


async def former_holder(client: SecClient, symbol: str) -> FormerHolder | None:
    """Return the company whose ticker this was, or nothing if the filings do not settle it."""
    phrase = f'"{symbol}"'
    pages = await asyncio.gather(
        search(client, SearchQuery(f'{phrase} "trading symbol"', forms=("10-K", "10-Q", "8-K"))),
        search(client, SearchQuery(phrase, forms=("10-K",))),
    )
    return _shown_beside_a_name(symbol, pages) or _named_mostly_by(symbol, pages)


def _shown_beside_a_name(symbol: str, pages: Sequence[SearchPage]) -> FormerHolder | None:
    for page in pages:
        for label in page.filers:
            filer = _FILER.fullmatch(label)
            if filer and symbol in (filer["tickers"] or "").split(", "):
                return FormerHolder(filer["cik"], filer["name"], is_certain=True)
    return None


def _named_mostly_by(symbol: str, pages: Sequence[SearchPage]) -> FormerHolder | None:
    """Take the filer that most of the filings are from, if the symbol abbreviates its name.

    The filings that name CELG are mostly those of Bristol-Myers, which bought Celgene.
    """
    for page in pages:
        for label, count in page.filers.items():
            filer = _FILER.fullmatch(label)
            if filer is None or not _abbreviates(symbol, filer["name"]):
                continue
            if count >= max(_FEWEST_FILINGS, page.total * _FEWEST_SHARE):
                return FormerHolder(filer["cik"], filer["name"], is_certain=False)
    return None


def _abbreviates(symbol: str, name: str) -> bool:
    """Tell whether the symbol's letters come in the name, in order: TWTR in TWITTER."""
    letters = iter(name.upper())
    return all(letter in letters for letter in symbol if letter.isalpha())
