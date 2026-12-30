"""Finding insider trades that were reported more than once.

A corrected report states its lines again, and each member of a group of owners reports the
group's trades. Added up as filed, both count twice.
"""

import re
from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date

_MARKET = ("P", "S")
_SAME_VALUE = 1e-3


@dataclass(frozen=True, slots=True)
class ReportedTrade:
    """One line of a Form 4 or 5, with what matters to recognize it in another report."""

    accession: str
    issuer_cik: str
    insiders: frozenset[str]
    filed: date
    amends: date | None
    """For an amendment, the day the filer says the original was filed."""
    has_large_owner: bool
    code: str
    day: date | None
    security: str
    shares: float
    price: float
    owned_after: float


Report = tuple[ReportedTrade, ...]


def replaced(trades: Iterable[ReportedTrade]) -> set[ReportedTrade]:
    """Find the lines that a later amendment by the same insider states again.

    An amendment gives, whole, the lines it corrects or adds (Form 4, General Instruction 9).
    """
    found: set[ReportedTrade] = set()
    for reports in _by_issuer(trades).values():
        for amendment in reports:
            this = amendment[0]
            if this.amends is None:
                continue
            earlier = [
                (report[0], lines)
                for report in reports
                if (report[0].filed, report[0].accession) < (this.filed, this.accession)
                and report[0].insiders & this.insiders
                and (lines := [old for old in report if _is_corrected(old, amendment)])
            ]
            named = [
                (first, lines)
                for first, lines in earlier
                if this.amends in {first.filed, first.amends}
            ]
            for _, lines in named or earlier:
                found.update(lines)
    return found


def shared(trades: Iterable[ReportedTrade]) -> set[ReportedTrade]:
    """Find the market trades that another member of a group reports too, leaving one of each.

    Two insiders may well sell the same number of shares on a day, but not end up owning the same
    number too.
    """
    found: set[ReportedTrade] = set()
    for reports in _by_issuer(t for t in trades if t.code in _MARKET).values():
        days: dict[tuple[object, ...], list[Report]] = defaultdict(list)
        for report in reports:
            lines: dict[tuple[object, ...], list[ReportedTrade]] = defaultdict(list)
            for trade in report:
                lines[trade.day, trade.code, _plain(trade.security)].append(trade)
            for key, some in lines.items():
                days[key].append(tuple(some))
        for alike in days.values():
            kept: list[Report] = []
            for report in alike:
                if any(_is_same_trade(report, other) for other in kept):
                    found.update(report)
                else:
                    kept.append(report)
    return found


def _by_issuer(trades: Iterable[ReportedTrade]) -> dict[str, list[Report]]:
    reports: dict[tuple[str, str], list[ReportedTrade]] = defaultdict(list)
    for trade in trades:
        reports[trade.issuer_cik, trade.accession].append(trade)
    issuers: dict[str, list[Report]] = defaultdict(list)
    for (issuer, _), lines in reports.items():
        issuers[issuer].append(tuple(lines))
    return issuers


def _is_corrected(old: ReportedTrade, amendment: Collection[ReportedTrade]) -> bool:
    return any(
        _plain(old.security) == _plain(new.security)
        and (
            (old.day, old.code) == (new.day, new.code)
            or (old.shares, old.price) == (new.shares, new.price)
        )
        for new in amendment
    )


def _is_same_trade(one: Report, other: Report) -> bool:
    shares, others = (sum(trade.shares for trade in report) for report in (one, other))
    value, its_value = (sum(t.shares * t.price for t in report) for report in (one, other))
    if round(shares - others, 2) or abs(value - its_value) > abs(value) * _SAME_VALUE:
        return False
    if one[0].insiders & other[0].insiders:
        return _balances(one) & _balances(other) != set()
    # Two directors who sell all of the same grant both end with nothing.
    proof = _balances(one) & _balances(other)
    if one[0].has_large_owner or other[0].has_large_owner:
        return bool(proof)
    return bool(proof - {0.0})


def _balances(report: Sequence[ReportedTrade]) -> set[float]:
    """Return what the owners may have left: lines are successive sales, or different accounts."""
    return {round(sum(t.owned_after for t in report), 2), round(report[-1].owned_after, 2)}


def _plain(security: str) -> str:
    return re.split(r"[,(]", security.lower())[0].strip()
