"""Stock splits, recognized from how share counts and prices moved."""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import pairwise

_RATIOS = (2, 3, 4, 5, 6, 7, 8, 10, 12, 15, 20, 25, 30, 40, 50, 100)
"""Holdings only show splits that multiply the shares: a reverse split gives the security a new
CUSIP, so the old position closes and another one opens."""
_COMPANY_RATIOS = (1.5, *_RATIOS, 35, 60, 70, 75, 80, 125, 150, 200, 250, 300)
_ROUNDING = 0.006
_FEW_DAYS = 7
_PRICE_COUNTS = 1.5
"""Next to a holder's shares, which trades change too, the price is the better evidence."""


def split_among_holders(shares: float, price: float) -> int:
    """Return how many shares each old one became, from what the typical holder's were multiplied
    by; the price over the same months only has to be consistent. 1 means no split."""
    for ratio in _RATIOS:
        if abs(shares / ratio - 1) < 0.1 and 0.4 < price * ratio < 1.6:
            return ratio
    return 1


def largest_drop(prices: Iterable[tuple[date, float]]) -> float:
    """Return by how much the price was divided in its worst few days."""
    return max(
        (
            price / next_price
            for (day, price), (next_day, next_price) in pairwise(sorted(prices))
            if next_price and (next_day - day).days <= _FEW_DAYS
        ),
        default=1.0,
    )


def split_of_position(drop: float, amount: float, amount_before: float) -> int:
    """Return the split that a sudden drop in price and one holder's shares agree on, or 1.

    A bad day can also halve a price: unless the shares went up with it, that is what it was.
    """
    if not (amount and amount_before):
        return 1
    shares = math.log(amount / amount_before)
    fitting = {
        ratio: _PRICE_COUNTS * abs(math.log(drop / ratio)) + abs(shares - math.log(ratio))
        for ratio in _RATIOS
        if abs(drop / ratio - 1) < (0.15 if ratio <= 3 else 0.25)
    }
    best = min(fitting, key=fitting.__getitem__, default=1)
    return best if abs(shares - math.log(best)) < abs(shares) else 1


def may_be_split(price: float, price_before: float) -> bool:
    """Tell which price changes over a quarter are worth looking into."""
    return bool(price and price_before) and price / price_before < 0.8


def split_name(ratio: int) -> str | None:
    """Write a split the way companies announce it."""
    return f"{ratio}-for-1" if ratio > 1 else None


@dataclass(frozen=True, slots=True)
class Split:
    """A split of a company's shares, dated by the filings around it."""

    ratio: float
    """How many shares each old one became: less than 1 in a reverse split."""
    last_before: date
    first_after: date

    @property
    def name(self) -> str:
        """Write it the way companies announce it."""
        return f"{self.ratio:g}-for-1" if self.ratio > 1 else f"1-for-{1 / self.ratio:g}"


def splits_in(histories: Iterable[Sequence[tuple[date, float]]]) -> list[Split]:
    """Find the splits after which a company restated its share counts, oldest first.

    Each history has the counts given for one period, by the date of the filing that gave them.
    """
    found: dict[float, list[Split]] = {}
    for history in histories:
        for (filed, count), (next_filed, next_count) in pairwise(history):
            if filed < next_filed and count and (ratio := _company_ratio(next_count / count)):
                found.setdefault(ratio, []).append(Split(ratio, filed, next_filed))
    splits = []
    for ratio, seen in found.items():
        left = sorted(seen, key=lambda split: split.first_after)
        while left:
            first = left[0].first_after
            same = [split for split in left if split.last_before < first]
            if len(same) > 1:  # A single count may have been corrected by chance to half or twice.
                splits.append(Split(ratio, max(split.last_before for split in same), first))
            left = [split for split in left if split not in same]
    return sorted(splits, key=lambda split: split.first_after)


def _company_ratio(change: float) -> float | None:
    for ratio in _COMPANY_RATIOS:
        for candidate in (float(ratio), 1 / ratio):
            if abs(change / candidate - 1) < _ROUNDING:
                return candidate
    return None
