"""Whose ticker a symbol was, when no listed company has it today.

EDGAR's list of tickers forgets a company once it is acquired or delisted. Its full-text search
still counts the filings that name the symbol, by filer, and for many of them it shows the last
ticker beside the name. Most press releases end with it too, as in (NYSE: BSC).
"""

import asyncio
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from sec_filings_mcp.parse.names import plain_name
from sec_filings_mcp.sec.client import SecClient
from sec_filings_mcp.sec.search import SearchPage, SearchQuery, search

_FILER = re.compile(r"(?P<name>.+?)\s+(?:\((?P<tickers>[^()]*)\)\s+)?\(CIK (?P<cik>\d{10})\)")
_BANKRUPT = "Q"
"""Added to the ticker of a company in bankruptcy: SIVB became SIVBQ."""
_EXCHANGES = ("NYSE", "NASDAQ")
_LEAD = 1.75
_CLEAR_LEAD = 3
_ENOUGH_QUOTES = 15
"""With this many, whoever is not among those that quote a symbol did not have it."""
_FEWEST_BY_NAME = 5
_FEWEST_BY_SHARE = 20


@dataclass(frozen=True, slots=True)
class FormerHolder:
    """The company that had a ticker."""

    cik: str
    name: str
    is_certain: bool
    """EDGAR shows the ticker beside its name; otherwise its filings are the ones to name it."""
    before: "FormerHolder | None" = None
    """Who probably had it earlier: HCP was HCP Inc. before it was HashiCorp."""


@dataclass(slots=True)
class _Filer:
    """A filer with its share of the filings that name the symbol."""

    cik: str
    names: list[str]
    tickers: set[str]
    filings: int


async def former_holder(client: SecClient, symbol: str) -> FormerHolder | None:
    """Return the company whose ticker this was, or nothing if the filings do not settle it."""
    phrase = f'"{symbol}"'
    queries = (
        SearchQuery(f'{phrase} "trading symbol"', forms=("10-K", "10-Q", "8-K")),
        SearchQuery(phrase, forms=("10-K",)),
        *(SearchQuery(f'"{exchange} {symbol}"') for exchange in _EXCHANGES),
    )
    pages = await asyncio.gather(*(search(client, query) for query in queries))
    return choose_holder(symbol, pages[:2], pages[2:])


def choose_holder(
    symbol: str, naming: Iterable[SearchPage], quoting: Iterable[SearchPage] = ()
) -> FormerHolder | None:
    """Read who had a symbol from the counts of filings that name it, or quote it after the name
    of an exchange."""
    counted = [(page.total, _by_filer(page.filers)) for page in naming]
    quotes = sorted(
        (filer for page in quoting for filer in _by_filer(page.filers)),
        key=lambda filer: -filer.filings,
    )
    for filers in (*(filers for _, filers in counted), quotes):
        for filer in filers:
            if not filer.tickers.isdisjoint({symbol, symbol + _BANKRUPT}):
                before = _by_quotes(symbol, [other for other in quotes if other.cik != filer.cik])
                return FormerHolder(filer.cik, filer.names[0], is_certain=True, before=before)
    if quoted := _by_quotes(symbol, quotes):
        return quoted
    named = _by_mentions(symbol, counted)
    if named and quotes and quotes[0].filings >= _ENOUGH_QUOTES:
        likely = {f.cik for f in quotes if f.filings * _CLEAR_LEAD >= quotes[0].filings}
        return named if named.cik in likely else None
    return named


def _by_quotes(symbol: str, quotes: list[_Filer]) -> FormerHolder | None:
    """Choose who quotes it most, unless that is a customer or a rival: NASDAQ: RIMM."""
    if not quotes:
        return None
    most = quotes[0].filings
    for letters in (symbol, symbol.replace("X", "")):  # TWX was Time Warner.
        for filer in quotes:
            if (
                len(letters) > 1
                and filer.filings >= max(_FEWEST_BY_NAME, most / _CLEAR_LEAD)
                and any(_abbreviates(letters, name) for name in filer.names)
            ):
                return FormerHolder(filer.cik, filer.names[0], is_certain=False)
    others = next((f.filings for f in quotes if f.cik != quotes[0].cik), 0)
    if most >= max(_FEWEST_BY_SHARE, _CLEAR_LEAD * others):
        return FormerHolder(quotes[0].cik, quotes[0].names[0], is_certain=False)
    return None


def _by_mentions(symbol: str, counted: list[tuple[int, list[_Filer]]]) -> FormerHolder | None:
    # By name first: most filings that name CELG are from Bristol-Myers, which bought Celgene.
    for _, filers in counted:
        first, second = [*filers, None, None][:2]
        others = second.filings if second else 0
        if (
            first
            and first.filings >= max(_FEWEST_BY_NAME, _LEAD * others)
            and any(_abbreviates(symbol, name) for name in first.names)
        ):
            return FormerHolder(first.cik, first.names[0], is_certain=False)
    for total, filers in counted:
        if filers and filers[0].filings >= max(_FEWEST_BY_SHARE, total / 2):
            return FormerHolder(filers[0].cik, filers[0].names[0], is_certain=False)
    return None


def _by_filer(counts: Mapping[str, int]) -> list[_Filer]:
    """Add up what a filer has under each of its names, and put the one with most first."""
    filers: dict[str, _Filer] = {}
    for label, count in counts.items():
        if parts := _FILER.fullmatch(label):
            filer = filers.setdefault(parts["cik"], _Filer(parts["cik"], [], set(), 0))
            filer.names.append(parts["name"])
            filer.tickers.update((parts["tickers"] or "").split(", "))
            filer.filings += count
    return sorted(filers.values(), key=lambda filer: -filer.filings)


def _abbreviates(symbol: str, name: str) -> bool:
    """Tell whether the symbol's letters come in the name, in order: TWTR in TWITTER.

    Those of INC and the like count only if the name begins as the symbol does: FRC is not
    Cheesecake FactoRy InC.
    """
    text = name.upper()
    letters = iter(text if text[0] == symbol[0] else plain_name(name))
    return all(letter in letters for letter in symbol if letter.isalpha())
