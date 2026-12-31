"""XBRL facts of one company: every value it ever reported, by concept, period and filing.

EDGAR's `fy` and `fp` describe the filing a value came in, not the value, so a 10-K labels its
three years of revenue with one fiscal year. Periods are therefore identified by their dates, and
fiscal labels are worked out from the company's own year ends.
"""

import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import date, timedelta
from difflib import SequenceMatcher
from enum import StrEnum
from functools import cached_property
from itertools import pairwise, starmap
from typing import Any

from sec_filings_mcp.parse.concept_names import (
    concepts_called,
    count_matches,
    words_of,
    words_of_name,
)
from sec_filings_mcp.parse.fiscal import FiscalCalendar, calendar_year, year_end_after

PROXY_FORMS = ("DEF", "PRE")
"""Proxy statements repeat net income in the pay-versus-performance table, often unscaled."""
_ANNUAL_FORMS = frozenset({"10-K", "10-KT", "20-F", "40-F", "10-K405"})
_QUARTER_NAMES = {"Q1": 1, "Q2": 2, "Q3": 3}
_SHORTEST_YEAR = 340
_JUNE = 6
_LEEWAY = 8
"""Days between one period's end and the next one's start, where they do not touch."""
_ENOUGH = 5
"""A period that this many figures share is not a stray one."""
_THOUSAND = 1_000
_ROUNDED_TO = (_THOUSAND, 100_000, 1_000_000)
_PAID_OR_OWED = re.compile(
    "^(Payments|Repayments|Purchase|Proceeds|InterestExpense|CostOf|Depreciation|Amortization)"
    "|^(ShareBasedComp|ResearchAndDev|SellingGeneral|Selling|(GeneralAnd)?Administrative)"
    "|^(Dividends(Paid|Declared)|LongTermDebt|DebtCurrent|ShortTermBorrowings|Deposits)"
)
_NEARLY_ALL = 3
"""Filings with one sign for each with the opposite one."""
_COVERED_BY_A_QUARTERLY_REPORT = timedelta(days=460)
"""From the end of last year's quarter to the day of the report."""


class Span(StrEnum):
    """How long a period is. Ranges allow for 52/53-week years and 12- or 16-week quarters."""

    INSTANT = "instant"
    QUARTER = "quarter"
    HALF = "half"
    NINE_MONTHS = "nine_months"
    YEAR = "year"
    OTHER = "other"


_SPAN_DAYS = (
    (75, 119, Span.QUARTER),  # 17 weeks; four months take at least 120 days.
    (160, 205, Span.HALF),
    (248, 290, Span.NINE_MONTHS),
    (_SHORTEST_YEAR, 385, Span.YEAR),
)


@dataclass(frozen=True, slots=True)
class Period:
    """A stretch of time, or a moment when `start` is None.

    Some companies tag a concept with both, so order periods by `end` and `days`.
    """

    end: date
    start: date | None = None

    @property
    def days(self) -> int:
        """Length in days, both ends included."""
        return (self.end - self.start).days + 1 if self.start else 0

    @property
    def span(self) -> Span:
        """Which reporting span the length corresponds to."""
        if self.start is None:
            return Span.INSTANT
        return next(
            (span for low, high, span in _SPAN_DAYS if low <= self.days <= high), Span.OTHER
        )


@dataclass(frozen=True, slots=True)
class Source:
    """The filing a value was reported in."""

    accession: str
    form: str
    filed: date


@dataclass(frozen=True, slots=True)
class Fact:
    """One value as one filing reported it."""

    period: Period
    value: float
    source: Source


@dataclass(frozen=True, slots=True)
class Concept:
    """A tag of an XBRL taxonomy, as this company uses it."""

    taxonomy: str
    name: str
    label: str
    description: str
    units: Mapping[str, list[Mapping[str, Any]]]

    @property
    def qualified(self) -> str:
        """Name with its taxonomy: `us-gaap:Revenues`."""
        return f"{self.taxonomy}:{self.name}"

    def facts(self, unit: str) -> list[Fact]:
        """Return the values reported in a unit, oldest filing first."""
        facts = [
            _fact(row)
            for row in self.units.get(unit, ())
            if self.taxonomy == "ecd" or not row["form"].startswith(PROXY_FORMS)
        ]
        return sorted(facts, key=lambda fact: (fact.source.filed, fact.source.accession))

    def versions(self, unit: str) -> dict[Period, list[Fact]]:
        """Group values by period: the first report, then each filing that changed the value.

        One that only rounds the value does not change it.
        """
        return {
            period: without_rounded(facts) for period, facts in self.every_version(unit).items()
        }

    def every_version(self, unit: str) -> dict[Period, list[Fact]]:
        """Group values by period, and give those that later filings round too.

        They compare better with the other values in those filings.

        Two kinds of change are slips, not restatements. The same amount with the opposite sign:
        see `_has_wrong_sign`. And most values that quarterly reports, which have no column for
        it, give for a whole year: they are mentions in the notes, or have the wrong dates.
        """
        facts = self.facts(unit)
        periods: dict[float, set[Period]] = {}
        for fact in facts:
            periods.setdefault(fact.value, set()).add(fact.period)
        times = Counter((fact.period, fact.value) for fact in facts)
        versions: dict[Period, list[Fact]] = {}
        for fact in facts:
            if self._has_wrong_sign(fact, times):
                continue
            known = versions.setdefault(fact.period, [])
            if known and known[-1].value == fact.value:
                continue
            if known and fact.period.span is Span.YEAR and fact.source.form.startswith("10-Q"):
                is_mention = any(_repeats(fact.value, one.value) for one in known)
                if is_mention or _is_misdated(fact, periods):
                    continue
            known.append(fact)
        return versions

    def _has_wrong_sign(self, fact: Fact, times: Mapping[tuple[Period, float], int]) -> bool:
        """Tell whether other filings give the amount with the opposite sign, and are right.

        They are if the concept is an amount spent or owed and theirs is positive, or if they are
        nearly all.
        """
        others = times.get((fact.period, -fact.value), 0)
        if others and _PAID_OR_OWED.search(self.name):
            return fact.value < 0
        return others >= _NEARLY_ALL * times[fact.period, fact.value]


class CompanyFacts:
    """Everything data.sec.gov/api/xbrl/companyfacts has on a company."""

    def __init__(self, data: Mapping[str, Any], since: date = date.min) -> None:
        self.name: str = data.get("entityName") or ""
        self.since = since
        """The first day of its own reports. Those from before are of the filer it replaced."""
        self.concepts: dict[str, Concept] = {}
        for taxonomy, concepts in data.get("facts", {}).items():
            for name, body in concepts.items():
                concept = Concept(
                    taxonomy, name, body.get("label") or "", body.get("description") or "",
                    body["units"],
                )  # fmt: skip
                self.concepts[concept.qualified] = concept

    def until(self, day: date) -> "CompanyFacts":
        """Return only what the filings up to a day say."""
        last = day.isoformat()
        known = CompanyFacts({"entityName": self.name}, self.since)
        for name, concept in self.concepts.items():
            units = {
                unit: rows
                for unit, every in concept.units.items()
                if (rows := [row for row in every if row["filed"] <= last])
            }
            if units:
                known.concepts[name] = replace(concept, units=units)
        return known

    def amounts(self, end: date, unit: str) -> Iterator[tuple[Concept, Fact]]:
        """Return what is reported for a day, or for a period up to it, under any concept."""
        for concept, row in self._by_end.get((end.isoformat(), unit), ()):
            yield concept, _fact(row)

    @cached_property
    def _by_end(self) -> dict[tuple[str, str], list[tuple[Concept, Mapping[str, Any]]]]:
        found: dict[tuple[str, str], list[tuple[Concept, Mapping[str, Any]]]] = {}
        for concept in self.concepts.values():
            if concept.taxonomy not in {"dei", "ecd", "ffd"}:
                for unit, rows in concept.units.items():
                    for row in rows:
                        found.setdefault((row["end"], unit), []).append((concept, row))
        return found

    def concept(self, name: str) -> Concept | None:
        """Find a concept by name, with or without its taxonomy, in any case.

        A plain word that is also the name of a concept no longer in use is a word.
        """
        wanted = name.strip().replace("_", ":", 1) if ":" not in name else name.strip()
        if wanted in self.concepts:
            return self.concepts[wanted]
        taxonomy, _, short = wanted.rpartition(":")
        for concept in self.concepts.values():
            if concept.name.lower() == short.lower() and (
                taxonomy or concept.name == short or self.is_in_use(concept)
            ):
                return concept
        return None

    def is_in_use(self, concept: Concept) -> bool:
        """Tell whether the company's reports of the last year and a half have the concept."""
        return any(rows[-1]["end"] >= self._recently for rows in concept.units.values())

    def search(self, words: str, limit: int) -> list[Concept]:
        """Find concepts by a common name or by the words of their name or label.

        Those in use come first, and then the ones that the common name stands for.
        """
        named = [
            self.concepts[name]
            for one in concepts_called(words)
            if (name := one if ":" in one else f"us-gaap:{one}") in self.concepts
        ]
        found = [*named, *(one for one in self._with_words(words_of(words)) if one not in named)]
        return sorted(found, key=lambda one: not self.is_in_use(one))[:limit]

    def _with_words(self, wanted: list[str]) -> list[Concept]:
        scored: list[tuple[int, float, int, str]] = []
        for concept in self.concepts.values():
            name = words_of_name(concept.name)
            matched = count_matches(wanted, {*name, *words_of(concept.label)})
            if matched and matched >= max(len(wanted) - 1, len(wanted) * 0.7):
                closeness = SequenceMatcher(None, " ".join(wanted), " ".join(name)).ratio()
                used = sum(len(rows) for rows in concept.units.values())
                scored.append((matched, round(closeness, 1), used, concept.qualified))
        scored.sort(reverse=True)
        best = scored[0][0] if scored else 0
        return [self.concepts[name] for matched, *_, name in scored if matched == best]

    @cached_property
    def _recently(self) -> str:
        latest = max((source.filed for source in self._sources), default=date.min)
        return (latest - timedelta(days=min(550, latest.toordinal() - 1))).isoformat()

    @cached_property
    def currency(self) -> str:
        """The currency most of the recent monetary values are reported in."""
        counts: Counter[str] = Counter()
        for concept in self.concepts.values():
            for unit, rows in concept.units.items():
                if len(unit) == 3 and unit.isupper():
                    counts[unit] += sum(row["filed"] >= self._recently for row in rows)
        return counts.most_common(1)[0][0] if counts else "USD"

    @cached_property
    def former_currency(self) -> tuple[str, date] | None:
        """The currency of its older reports, if another one, and when it filed the last."""
        by_filing: dict[str, Counter[str]] = {}
        for concept in self.concepts.values():
            for unit, rows in concept.units.items():
                if len(unit) == 3 and unit.isupper():
                    for row in rows:
                        by_filing.setdefault(row["filed"], Counter())[unit] += 1
        for filed in sorted(by_filing, reverse=True):
            unit = by_filing[filed].most_common(1)[0][0]
            if unit != self.currency:
                return unit, date.fromisoformat(filed)
        return None

    @cached_property
    def _sources(self) -> dict[Source, tuple[int | None, str | None, date]]:
        """Each filing's own fiscal year and quarter, and the last date it reports on."""
        found: dict[Source, tuple[int | None, str | None, date]] = {}
        for concept in self.concepts.values():
            if concept.taxonomy in {"dei", "ecd", "ffd"}:
                continue
            for rows in concept.units.values():
                for row in rows:
                    if row["form"].startswith(PROXY_FORMS):
                        continue
                    filed = date.fromisoformat(row["filed"])
                    source = Source(row["accn"], row["form"], filed)
                    end = date.fromisoformat(row["end"])
                    known = found.get(source)
                    if end <= filed and "start" in row and (known is None or end > known[2]):
                        found[source] = (row.get("fy"), row.get("fp"), end)
        return found

    @cached_property
    def calendar(self) -> FiscalCalendar:
        """The fiscal years this company has reported on."""
        counts: Counter[Period] = Counter()
        for row in self._annual_rows():
            counts[Period(date.fromisoformat(row["end"]), date.fromisoformat(row["start"]))] += 1
        own = {end for source, (_, _, end) in self._sources.items() if _is_annual(source.form)}
        years: list[Period] = []
        for period in sorted(counts, key=lambda period: (period.end, -period.days)):
            # Stray periods (a rolling 12 months in a note) are few; true years are many.
            is_likely = period.end in own or counts[period] >= _ENOUGH
            if period.span is not Span.YEAR or not is_likely:
                continue
            if years and (period.end - years[-1].end).days < _SHORTEST_YEAR:
                known = years[-1]
                if (period.end in own, counts[period]) > (known.end in own, counts[known]):
                    years[-1] = period
                continue
            years.append(period)
        if not years:
            return self._calendar_before_an_annual_report()
        transitions = dict(filter(None, starmap(_between_years, pairwise(years))))
        for period, count in counts.items():
            # The report on a transition comes months before that on the first new year.
            is_short = _LEEWAY < period.days < _SHORTEST_YEAR
            is_reported = period.end in own and count >= _ENOUGH
            if period.start is None or not (is_short and is_reported):
                continue
            if 0 < (period.start - years[-1].end).days <= _LEEWAY:
                transitions[period.end] = period.start
        ends = [year.end for year in years]
        return FiscalCalendar(ends, self._year_offset(ends[-1]), transitions)

    def _annual_rows(self) -> Iterator[Mapping[str, Any]]:
        for concept in self.concepts.values():
            for rows in concept.units.values():
                for row in rows:
                    if "start" in row and _is_annual(row["form"]):
                        yield row

    def _calendar_before_an_annual_report(self) -> FiscalCalendar:
        newest_first = sorted(self._sources.items(), key=lambda item: item[0].filed, reverse=True)
        for _, (year, name, end) in newest_first:
            if year and name in _QUARTER_NAMES:
                year_end = year_end_after(end, _QUARTER_NAMES[name])
                return FiscalCalendar([year_end], year - calendar_year(year_end))
        return FiscalCalendar([])

    def _year_offset(self, year_end: date) -> int:
        """Return the difference between a fiscal year's name and the calendar year it ends in.

        A year that ends by June may have the name of the one before. Of any other year, a filing
        that says so is mistaken.
        """
        possible = {-1, 0} if (year_end - timedelta(days=10)).month <= _JUNE else {0, 1}
        offsets = Counter(
            year - calendar_year(end)
            for source, (year, quarter, end) in self._sources.items()
            if year and quarter == "FY" and _is_annual(source.form)
        )
        return next((offset for offset, _ in offsets.most_common() if offset in possible), 0)

    def is_reported_end(self, end: date) -> bool:
        """Check that a filing of the company is about the period up to a date."""
        return any(end == own for _, _, own in self._sources.values())


def _fact(row: Mapping[str, Any]) -> Fact:
    start = date.fromisoformat(row["start"]) if "start" in row else None
    source = Source(row["accn"], row["form"], date.fromisoformat(row["filed"]))
    return Fact(Period(date.fromisoformat(row["end"]), start), row["val"], source)


def without_rounded(versions: Iterable[Fact]) -> list[Fact]:
    """Leave out the versions that only give the amount before them in thousands or millions."""
    kept: list[Fact] = []
    for fact in versions:
        if not kept or not is_rounded(fact.value, kept[-1].value):
            kept.append(fact)
    return kept


def is_rounded(value: float, exact: float) -> bool:
    """Tell whether a value is an exact one, or that one in thousands or millions."""
    return value == exact or any(
        value % unit == 0 and abs(value - exact) <= unit / 2 and abs(value) >= 100 * unit
        for unit in _ROUNDED_TO
    )


def _repeats(amount: float, known: float) -> bool:
    """Tell whether an amount is a known one as a text would put it: rounded, or without sign."""
    amount, known = abs(amount), abs(known)
    digits = f"{amount:.0f}"
    unit = 10 ** (len(digits) - len(digits.rstrip("0")))
    is_rounded = unit >= _THOUSAND and known % unit != 0
    return amount == known or (is_rounded and abs(amount - known) < min(unit, 0.05 * known))


def _is_misdated(fact: Fact, periods: Mapping[float, set[Period]]) -> bool:
    """Tell whether a quarterly report gives one of its own periods the dates of a whole year."""
    since = fact.source.filed - _COVERED_BY_A_QUARTERLY_REPORT
    return any(
        period.start and period.span is not Span.YEAR and since < period.end < fact.source.filed
        for period in periods[fact.value]
    )


def _between_years(before: Period, after: Period) -> tuple[date, date] | None:
    """Find the short period between two fiscal years: its last and its first day."""
    first = before.end + timedelta(days=1)
    last = (after.start or after.end) - timedelta(days=1)
    return (last, first) if _LEEWAY < (last - first).days < _SHORTEST_YEAR else None


def _is_annual(form: str) -> bool:
    return form.removesuffix("/A") in _ANNUAL_FORMS
