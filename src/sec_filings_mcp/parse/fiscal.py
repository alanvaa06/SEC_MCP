"""A company's fiscal calendar: the days that close its years, and the names of its periods."""

from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

_YEAR = 365.25
_QUARTER = _YEAR / 4
_LONGEST_YEAR = 380
_NEAR = 6
"""Years of 52 or 53 weeks end a few days apart from each other."""
_OFF_THE_GRID = 26
"""Quarters of 12 or 16 weeks end up to 22 days from a quarter of the year; other months, 30."""


@dataclass(frozen=True, slots=True)
class FiscalLabel:
    """A company's own name for a period: fiscal year, and quarter unless it is a full year."""

    year: int
    quarter: int | None = None

    def __str__(self) -> str:
        return f"Q{self.quarter} FY{self.year}" if self.quarter else f"FY{self.year}"


@dataclass(frozen=True)
class FiscalCalendar:
    """Names the periods of a company."""

    year_ends: Sequence[date]
    """Last days of its fiscal years, oldest first."""
    offset: int = 0
    """Difference between a fiscal year's name and the calendar year it ends in."""
    transitions: Mapping[date, date] = field(default_factory=dict)
    """First day by last day of the short periods between two different fiscal years."""

    def label(self, end: date) -> FiscalLabel | None:
        """Name the fiscal year or quarter that ends on a date.

        None if it is neither, or part of a transition period: those belong to no fiscal year.
        """
        closings = sorted({*self.year_ends, *self.transitions})
        if not closings or any(
            start <= end <= close + timedelta(days=_NEAR)
            for close, start in self.transitions.items()
        ):
            return None
        position = bisect_left(closings, end - timedelta(days=_NEAR))
        following = closings[position] if position < len(closings) else None
        if following and abs((following - end).days) <= _NEAR:
            return FiscalLabel(self._name(following))
        if position:
            before = closings[position - 1]
        else:
            years = int((closings[0] - end).days / _YEAR) + 1
            before = closings[0] - timedelta(days=round(years * _YEAR))
        elapsed, days = divmod((end - before).days, _YEAR)
        quarter = round(days / _QUARTER)
        if abs(days - quarter * _QUARTER) > _OFF_THE_GRID:
            return None
        close = before + timedelta(days=round((elapsed + 1) * _YEAR))
        if following and (following - before).days <= _LONGEST_YEAR:
            close = following
        if quarter == 0:
            return FiscalLabel(self._name(close) - 1)
        return FiscalLabel(self._name(close), None if quarter == 4 else quarter)

    def _name(self, year_end: date) -> int:
        return calendar_year(year_end) + self.offset


def calendar_year(end: date) -> int:
    """Return the year a period mostly falls in: one that ends in early January, the year before."""
    return (end - timedelta(days=10)).year


def year_end_after(quarter_end: date, quarter: int) -> date:
    """Return the last day, more or less, of the fiscal year that a quarter belongs to."""
    return quarter_end + timedelta(days=round((4 - quarter) * _QUARTER))
