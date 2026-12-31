"""Stock splits, recognized from how share counts and prices moved."""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import pairwise

_RATIOS = (2, 3, 4, 5, 6, 7, 8, 10, 12, 15, 20, 25, 30, 40, 50, 100)
"""Only splits that multiply the shares: a reverse split gives the security a new CUSIP."""
_COMPANY_RATIOS = (1.5, *_RATIOS, 35, 60, 70, 75, 80, 125, 150, 200, 250, 300)
_ROUNDING = 0.006
_FEW_DAYS = 7
_CALM, _EXACT, _CLOSE = 1.6, 0.003, 0.05
"""By how much a price may move around a new CUSIP without a split, how near a holder's shares must
be to a whole ratio, and how near the price."""
_TYPICAL = 0.03
"""How near to the ratio the typical holder stays, with what it bought or sold."""
_DAILY_MOVE = 0.12
_DECLARED = 0.25
_PRICE_COUNTS = 1.5
"""Next to a holder's shares, which trades change too, the price is the better evidence."""


def split_among_holders(shares: float, price: float) -> int:
    """Return how many shares each old one became, from what the typical holder's were multiplied
    by; the price over the same months only has to be consistent. 1 means no split."""
    for ratio in _RATIOS:
        if abs(shares / ratio - 1) < 0.1 and 0.4 < price * ratio < 1.6:
            return ratio
    return 1


def split_at_switch_among_holders(change: float, shares: float) -> float | None:
    """Like `split_at_switch`, from what the typical holder's shares were multiplied by."""
    if 1 / _CALM < change < _CALM:
        return 1.0
    is_reverse = change > 1
    times = 1 / shares if is_reverse else shares
    usual = min(_RATIOS, key=lambda one: abs(times / one - 1))
    ratio = usual if abs(times / usual - 1) < _TYPICAL else round(times)
    if ratio < 2 or not 1 / _CALM < change * shares < _CALM:
        return None
    return 1 / ratio if is_reverse else float(ratio)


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


def split_at_switch(change: float, amount: float, amount_before: float) -> float | None:
    """Return how many shares each old one became when a security got a new CUSIP.

    A holder that did not trade gives the exact ratio, which the price only has to be near to.
    Otherwise the price tells, but not after a reverse split: those are of stocks worth cents, whose
    price jumps on such a day. None means that nothing tells the ratio.
    """
    if 1 / _CALM < change < _CALM:
        return 1.0
    is_reverse = change > 1
    times = change if is_reverse else 1 / change
    if amount and amount_before:
        held = amount_before / amount if is_reverse else amount / amount_before
        whole = round(held)
        if whole > 1 and abs(held / whole - 1) < _EXACT and 1 / _CALM < whole / times < _CALM:
            return 1 / whole if is_reverse else float(whole)
    ratio = min(_RATIOS, key=lambda one: abs(times / one - 1))
    return float(ratio) if not is_reverse and abs(times / ratio - 1) < _CLOSE else None


def split_in_price(fall: float) -> int | None:
    """Return the split that a price divided by `fall` from one day to the next looks like."""
    ratio = min(_RATIOS, key=lambda one: abs(fall / one - 1))
    return ratio if abs(fall / ratio - 1) < _DAILY_MOVE else None


def may_be_split(price: float, price_before: float) -> bool:
    """Tell which price changes over a quarter are worth looking into."""
    return bool(price and price_before) and price / price_before < 0.8


def in_new_shares(before: float, split: float, now: float) -> float:
    """Return what a position from before a split amounts to after it.

    A reverse split leaves no fractions, and brokers round them up or down: a difference of less
    than one share is none.
    """
    after = before * split
    if split >= 1:
        return after
    return now if abs(now - after) < 1 else float(round(after))


def split_name(ratio: float) -> str | None:
    """Write a split the way companies announce it."""
    if ratio == 1:
        return None
    return f"{ratio:g}-for-1" if ratio > 1 else f"1-for-{1 / ratio:g}"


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
        return split_name(self.ratio) or ""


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


def declared_splits(
    ratios: Iterable[tuple[date, float]], counts: Sequence[tuple[date, float]], known: list[Split]
) -> list[Split]:
    """Find the splits a company tagged and `splits_in` missed, as when no count was restated.

    `counts` has the newest share count of each filing, by its date. Companies write the ratio of
    a 5-for-1 split as 5 or as 0.2, so the change in the counts tells which way it went.
    """
    found: dict[tuple[date, date], Split] = {}
    for day, ratio in ratios:
        before = max((one for one in counts if one[0] < day), default=None)
        after = min((one for one in counts if one[0] >= day), default=None)
        if not (ratio > 0 and before and after and before[1] and after[1]):
            continue
        if any(split.last_before < after[0] and day <= split.first_after for split in known):
            continue
        change = math.log(after[1] / before[1])
        times = max(ratio, 1 / ratio)
        whole = round(times)  # A 1-for-14 split is tagged as 0.071.
        times = whole if abs(times / whole - 1) < _TYPICAL / 2 else times
        size = times if change > 0 else 1 / times
        if abs(change - math.log(size)) < min(_DECLARED, abs(change)) and split_name(size):
            found[before[0], after[0]] = Split(size, before[0], after[0])
    return list(found.values())


def dated_by_earnings(split: Split, histories: Iterable[Sequence[tuple[date, float]]]) -> Split:
    """Narrow down when a split was first reflected, by the earnings per share restated for it.

    A company with several classes of shares may give no count for years around one.
    """
    changes = [
        (filed, next_filed)
        for history in histories
        for (filed, amount), (next_filed, next_amount) in pairwise(history)
        if amount
        and next_amount
        and split.last_before <= filed < next_filed <= split.first_after
        and abs(amount / next_amount / split.ratio - 1) < _TYPICAL
    ]
    if len(changes) < 2:  # As for counts, a single one may be chance.
        return split
    first = min(next_filed for _, next_filed in changes)
    return Split(split.ratio, max(filed for filed, _ in changes if filed < first), first)


def _company_ratio(change: float) -> float | None:
    for ratio in _COMPANY_RATIOS:
        for candidate in (float(ratio), 1 / ratio):
            if abs(change / candidate - 1) < _ROUNDING:
                return candidate
    return None
