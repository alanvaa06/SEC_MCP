"""Securities that were given a new CUSIP, as in a merger, a move abroad or a reverse split.

A holder's position under the old code then looks closed, and the one under the new code opened. No
SEC file lists these changes, but the ones on fails to deliver give the ticker, the CUSIP and the
price of nearly every security on nearly every day.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import pairwise
from pathlib import Path
from typing import TypeVar

from sec_filings_mcp.parse.datasets import read_table
from sec_filings_mcp.parse.fails import plain_symbol
from sec_filings_mcp.parse.numbers import number
from sec_filings_mcp.parse.splits import split_at_switch

Held = TypeVar("Held")

_LONGEST_GAP = timedelta(days=30)
"""After more days without either code, the ticker may be another company's."""

Spell = tuple[str, str, str, float, float]
"""A CUSIP, the first and last day a ticker stood for it, and the prices on them (0 if unknown)."""


@dataclass(frozen=True, slots=True)
class Switch:
    """The code that took another one's place."""

    cusip: str
    day: date
    """The first day it was seen."""
    change: float
    """By how much the price was multiplied from the last day of the old code to the first of the
    new one: about 1, unless the shares were also split or merged."""


def read_spells(archive: Path) -> dict[str, list[Spell]]:
    """List the CUSIPs of each plain symbol in one file on fails to deliver."""
    found: dict[str, dict[str, list[tuple[str, float]]]] = defaultdict(lambda: defaultdict(list))
    for row in read_table(archive, "", "|"):
        if row.get("SYMBOL") and row.get("CUSIP"):
            seen = (row["SETTLEMENT DATE"], number(row.get("PRICE")) or 0.0)
            found[plain_symbol(row["SYMBOL"])][row["CUSIP"]].append(seen)
    return {
        symbol: [
            (cusip, min(seen)[0], max(seen)[0], min(seen)[1], max(seen)[1])
            for cusip, seen in codes.items()
        ]
        for symbol, codes in found.items()
    }


def find_switches(files: Iterable[Mapping[str, Iterable[Spell]]]) -> dict[str, Switch]:
    """Find the codes that were replaced, from the files of consecutive half months."""
    spells: dict[str, dict[str, Spell]] = defaultdict(dict)
    for file in files:
        for symbol, codes in file.items():
            for cusip, first, last, opened, closed in codes:
                known = spells[symbol].get(cusip, (cusip, first, last, opened, closed))
                start, end = min(known[1::2], (first, opened)), max(known[2::2], (last, closed))
                spells[symbol][cusip] = (cusip, start[0], end[0], start[1], end[1])
    switches = {}
    for by_code in spells.values():
        for old, new in pairwise(sorted(by_code.values(), key=lambda spell: spell[1])):
            ended, began = _day(old[2]), _day(new[1])
            if ended <= began <= ended + _LONGEST_GAP and old[4] and new[3]:
                switches[old[0]] = Switch(new[0], began, new[3] / old[4])
    return switches


def carried_over(
    before: Mapping[tuple[str, ...], float],
    now: Mapping[tuple[str, ...], float],
    switches: Mapping[str, Switch],
) -> dict[tuple[str, ...], tuple[tuple[str, ...], float | None]]:
    """Match positions whose security changed its code in between.

    Both take the amounts held by key, which starts with the CUSIP. Returns the old key and how
    many shares each old one became, by the new key: None where that cannot be told.
    """
    matched: dict[tuple[str, ...], tuple[tuple[str, ...], float | None]] = {}
    for key, amount in before.items():
        code, change = key[0], 1.0
        passed = {code}
        while key not in now and (switch := switches.get(code)) and switch.cusip not in passed:
            code, change = switch.cusip, change * switch.change
            passed.add(code)
            if (new := (code, *key[1:])) in now:
                if new not in before:
                    matched[new] = (key, split_at_switch(change, now[new], amount))
                break
    return matched


def same_security(cusip: str, switches: Mapping[str, Switch]) -> list[str]:
    """List the codes a security has had, oldest first."""
    codes = [cusip]
    while (switch := switches.get(codes[-1])) and switch.cusip not in codes:
        codes.append(switch.cusip)
    while old := next((o for o, s in switches.items() if s.cusip == codes[0]), None):
        if old in codes:
            break
        codes.insert(0, old)
    return codes


def _day(text: str) -> date:
    return date(int(text[:4]), int(text[4:6]), int(text[6:]))
