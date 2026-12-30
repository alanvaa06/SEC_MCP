"""XBRL facts of one company: every value it ever reported, by concept, period and filing.

EDGAR's `fy` and `fp` describe the filing a value came in, not the value, so a 10-K labels its
three years of revenue with one fiscal year. Periods are therefore identified by their dates, and
fiscal labels are worked out from the company's own year ends.
"""

import re
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from difflib import SequenceMatcher
from enum import StrEnum
from functools import cached_property
from typing import Any

_WORDS_IN_NAME = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z]+|\d+")
_PAY_FORMS = ("DEF", "PRE")
"""Proxy statements repeat net income in the pay-versus-performance table, often unscaled."""
_ANNUAL_FORMS = frozenset({"10-K", "10-KT", "20-F", "40-F", "10-K405"})
_YEAR = 365.25
_SYNONYMS = {
    "deferred revenue": "contract with customer liability",
    "unearned revenue": "contract with customer liability",
    "contract liabilit": "contract with customer liability",
    "backlog": "revenue remaining performance obligation",
    "capex": "payments to acquire property plant equipment",
    "buyback": "payments for repurchase of common stock",
    "stock based compensation": "share based compensation",
    "stock-based compensation": "share based compensation",
    "sbc": "share based compensation",
    "effective tax rate": "effective income tax rate continuing operations",
    "right of use": "operating lease right of use asset",
}


class Span(StrEnum):
    """How long a period is. Ranges allow for 52/53-week years and 12- or 16-week quarters."""

    INSTANT = "instant"
    QUARTER = "quarter"
    HALF = "half"
    NINE_MONTHS = "nine_months"
    YEAR = "year"
    OTHER = "other"


_SPAN_DAYS = (
    (75, 125, Span.QUARTER),
    (160, 215, Span.HALF),
    (230, 300, Span.NINE_MONTHS),
    (340, 385, Span.YEAR),
)


@dataclass(frozen=True, slots=True, order=True)
class Period:
    """A stretch of time, or a moment when `start` is None."""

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

    def facts(self, unit: str, as_of: date | None = None) -> list[Fact]:
        """Return the values reported in a unit, oldest filing first."""
        facts = [
            Fact(
                Period(
                    date.fromisoformat(row["end"]),
                    date.fromisoformat(row["start"]) if "start" in row else None,
                ),
                row["val"],
                Source(row["accn"], row["form"], date.fromisoformat(row["filed"])),
            )
            for row in self.units.get(unit, ())
            if self.taxonomy == "ecd" or not row["form"].startswith(_PAY_FORMS)
        ]
        known = [fact for fact in facts if as_of is None or fact.source.filed <= as_of]
        return sorted(known, key=lambda fact: (fact.source.filed, fact.source.accession))

    def versions(self, unit: str, as_of: date | None = None) -> dict[Period, list[Fact]]:
        """Group values by period: the first report, then each filing that changed the value."""
        versions: dict[Period, list[Fact]] = {}
        for fact in self.facts(unit, as_of):
            known = versions.setdefault(fact.period, [])
            if not known or known[-1].value != fact.value:
                known.append(fact)
        return versions


@dataclass(frozen=True, slots=True)
class FiscalLabel:
    """A company's own name for a period: fiscal year, and quarter unless it is a full year."""

    year: int
    quarter: int | None = None

    def __str__(self) -> str:
        return f"Q{self.quarter} FY{self.year}" if self.quarter else f"FY{self.year}"


class CompanyFacts:
    """Everything data.sec.gov/api/xbrl/companyfacts has on a company."""

    def __init__(self, data: Mapping[str, Any]) -> None:
        self.name: str = data.get("entityName") or ""
        self.concepts: dict[str, Concept] = {}
        for taxonomy, concepts in data.get("facts", {}).items():
            for name, body in concepts.items():
                concept = Concept(
                    taxonomy, name, body.get("label") or "", body.get("description") or "",
                    body["units"],
                )  # fmt: skip
                self.concepts[concept.qualified] = concept

    def concept(self, name: str) -> Concept | None:
        """Find a concept by name, with or without its taxonomy, in any case."""
        wanted = name.strip().replace("_", ":", 1) if ":" not in name else name.strip()
        if wanted in self.concepts:
            return self.concepts[wanted]
        short = wanted.rpartition(":")[2].lower()
        for concept in self.concepts.values():
            if concept.name.lower() == short:
                return concept
        return None

    def search(self, words: str, limit: int) -> list[Concept]:
        """Find concepts by the words of their name or label: those in use first."""
        phrase = words.lower()
        for everyday, taxonomy_term in _SYNONYMS.items():
            if everyday in phrase and (found := self._search(taxonomy_term, limit)):
                others = [c for c in self._search(phrase, limit) if c not in found]
                return [*found, *others][:limit]
        return self._search(phrase, limit)

    def _search(self, phrase: str, limit: int) -> list[Concept]:
        wanted = re.findall(r"\w+", phrase)
        scored: list[tuple[int, bool, float, int, str]] = []
        for concept in self.concepts.values():
            name = " ".join(_WORDS_IN_NAME.findall(concept.name)).lower()
            text = f"{name} {concept.label.lower()}"
            matched = sum(word.rstrip("s") in text for word in wanted)
            if matched and matched >= max(len(wanted) - 1, len(wanted) * 0.7):
                in_use = any(rows[-1]["end"] >= self._recently for rows in concept.units.values())
                closeness = SequenceMatcher(None, " ".join(wanted), name).ratio()
                used = sum(len(rows) for rows in concept.units.values())
                scored.append((matched, in_use, round(closeness, 1), used, concept.qualified))
        scored.sort(reverse=True)
        best = scored[0][0] if scored else 0
        return [self.concepts[name] for matched, *_, name in scored if matched == best][:limit]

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
    def _sources(self) -> dict[Source, tuple[int | None, str | None, date]]:
        """Each filing's own fiscal year and quarter, and the last date it reports on."""
        found: dict[Source, tuple[int | None, str | None, date]] = {}
        for concept in self.concepts.values():
            if concept.taxonomy in {"dei", "ecd", "ffd"}:
                continue
            for rows in concept.units.values():
                for row in rows:
                    if row["form"].startswith(_PAY_FORMS):
                        continue
                    filed = date.fromisoformat(row["filed"])
                    source = Source(row["accn"], row["form"], filed)
                    end = date.fromisoformat(row["end"])
                    known = found.get(source)
                    if end <= filed and "start" in row and (known is None or end > known[2]):
                        found[source] = (row.get("fy"), row.get("fp"), end)
        return found

    @cached_property
    def year_ends(self) -> list[date]:
        """Last days of the fiscal years this company has reported on."""
        ends: Counter[date] = Counter()
        for concept in self.concepts.values():
            for rows in concept.units.values():
                for row in rows:
                    if "start" in row and row["form"].removesuffix("/A") in _ANNUAL_FORMS:
                        period = Period(
                            date.fromisoformat(row["end"]), date.fromisoformat(row["start"])
                        )
                        if period.span is Span.YEAR:
                            ends[period.end] += 1
        own = {end for source, (_, _, end) in self._sources.items()
               if source.form.removesuffix("/A") in _ANNUAL_FORMS}  # fmt: skip
        kept: list[date] = []
        for end in sorted(ends):
            # Stray periods (a rolling 12 months in a note) are few; true year ends are many.
            if end in own or ends[end] >= 5:
                if kept and (end - kept[-1]).days < 330:
                    if ends[end] > ends[kept[-1]]:
                        kept[-1] = end
                    continue
                kept.append(end)
        return kept

    @cached_property
    def _year_offset(self) -> int:
        """Difference between a fiscal year's name and the calendar year it ends in."""
        offsets = Counter(
            year - _calendar_year(end)
            for source, (year, quarter, end) in self._sources.items()
            if year and quarter == "FY" and source.form in _ANNUAL_FORMS
        )
        likely = [offset for offset, _ in offsets.most_common() if offset in {-1, 0, 1}]
        return likely[0] if likely else 0

    def label(self, end: date) -> FiscalLabel | None:
        """Name the fiscal year or quarter that ends on a date, or None between quarter ends."""
        if not self.year_ends:
            return None
        position = bisect_left(self.year_ends, end - timedelta(days=6))
        if position < len(self.year_ends) and abs((self.year_ends[position] - end).days) <= 6:
            return FiscalLabel(_calendar_year(self.year_ends[position]) + self._year_offset)
        before = self.year_ends[position - 1] if position else None
        if before is None:
            following = self.year_ends[0]
            years = int((following - end).days / _YEAR) + 1
            before = following - timedelta(days=round(years * _YEAR))
        elapsed, days = divmod((end - before).days, _YEAR)
        quarter = round(days / (_YEAR / 4))
        year = _calendar_year(before) + int(elapsed) + self._year_offset
        if quarter == 0:
            return FiscalLabel(year)
        if quarter == 4:
            return FiscalLabel(year + 1)
        return FiscalLabel(year + 1, quarter)


def _calendar_year(end: date) -> int:
    """A year that ends in the first days of January belongs to the one before."""
    return (end - timedelta(days=10)).year


def latest(versions: Mapping[Period, list[Fact]], periods: Iterable[Period]) -> dict[Period, Fact]:
    """Pick the newest version of each period that has one."""
    return {period: versions[period][-1] for period in periods if period in versions}
