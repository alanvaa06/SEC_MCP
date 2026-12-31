"""A company's figures for its own periods: as reported, or computed from what is reported."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import cached_property
from typing import Literal

from sec_filings_mcp.parse.facts import (
    CompanyFacts,
    Concept,
    Fact,
    Period,
    Source,
    Span,
    is_rounded,
    without_rounded,
)
from sec_filings_mcp.parse.fiscal import FiscalLabel
from sec_filings_mcp.parse.metrics import (
    BY_NAME,
    RATIOS,
    Kind,
    Metric,
    UnknownAmountError,
    add_up,
    costs_left_out,
    describe,
)
from sec_filings_mcp.parse.splits import Split, dated_by_earnings, declared_splits, splits_in


@dataclass(frozen=True, slots=True)
class Term:
    """One reported value that went into a figure, with its sign."""

    concept: str
    fact: Fact
    sign: int = 1


@dataclass(frozen=True, slots=True)
class Figure:
    """A metric's value for one period and the reported values it rests on."""

    value: float
    terms: tuple[Term, ...]
    """The first one is from the report on the period itself."""
    first: Fact | None = None
    """What was first reported, when a later filing changed it."""

    @property
    def is_reported(self) -> bool:
        """True when the value stands in a filing as it is here."""
        return len(self.terms) == 1 and self.terms[0].sign == 1

    @property
    def newest(self) -> Source:
        """The latest of the filings it comes from."""
        return max((term.fact.source for term in self.terms), key=lambda source: source.filed)

    @property
    def basis(self) -> str:
        """The concept, or the sum of concepts, behind the value."""
        return describe((term.sign, term.concept) for term in self.terms)


@dataclass(frozen=True, slots=True)
class Column:
    """A period of the result."""

    label: str
    end: date
    start: date | None
    span: Span
    fiscal: FiscalLabel | None = None
    """None for a period that belongs to no fiscal year, as when the company changed its year."""
    is_trailing: bool = False
    """True for the twelve months up to a quarter end."""

    def matches(self, period: Period) -> bool:
        """Check that a period is as long as the column."""
        if self.span is Span.OTHER and self.start:
            return abs(period.days - Period(self.end, self.start).days) <= _LEEWAY
        return period.span is self.span


@dataclass
class MetricSeries:
    """A metric over the columns asked for; None where nothing was reported."""

    metric: Metric
    unit: str
    figures: list[Figure | None] = field(default_factory=list)


Frequency = Literal["annual", "quarterly", "ttm"]


class Financials:
    """Computes metrics for a company from its facts."""

    def __init__(self, facts: CompanyFacts, *, original: bool = False) -> None:
        self._facts = facts
        self._original = original
        self._versions: dict[tuple[str, str], dict[Period, list[Fact]]] = {}
        self._by_end: dict[tuple[str, str], dict[date, list[Period]]] = {}
        self._last_stated: dict[tuple[str, str], dict[tuple[Period, float], date]] = {}
        self._reports: dict[tuple[str, str], dict[Period, dict[str, Source]]] = {}
        self._with_columns: dict[tuple[date | None, date, bool], set[Source]] = {}
        self.currency = facts.currency
        self.gaps: dict[tuple[str, str], str] = {}
        """Why figures that could be computed were not, by metric and column."""

    @cached_property
    def splits(self) -> list[Split]:
        """Splits of the stock that share counts show, oldest first."""
        histories: list[list[tuple[date, float]]] = []
        newest: dict[date, tuple[date, float]] = {}
        for name in _SHARE_COUNTS:
            of_metric: dict[date, tuple[date, float]] = {}
            for concept in self._concepts(BY_NAME[name].concepts):
                by_period: dict[Period, list[tuple[date, float]]] = {}
                for fact in concept.facts("shares"):
                    filed, count = fact.source.filed, (fact.period.end, fact.value)
                    by_period.setdefault(fact.period, []).append((filed, fact.value))
                    of_metric[filed] = max(count, of_metric.get(filed, count))
                histories += by_period.values()
            newest = of_metric or newest  # The basic count, if any: it moves less.
        found = splits_in(histories)
        ratios = [
            (fact.period.end, fact.value)
            for concept in self._concepts(_SPLIT_RATIOS)
            for unit in concept.units
            for fact in concept.facts(unit)
        ]
        counts = [(filed, count) for filed, (_, count) in newest.items()]
        per_share = [
            [(fact.source.filed, fact.value) for fact in versions]
            for name in _EARNINGS_PER_SHARE
            for concept in self._concepts(BY_NAME[name].concepts)
            if (unit := self._unit(BY_NAME[name], concept))
            for versions in self._every_version(concept, unit).values()
        ]
        found += [
            dated_by_earnings(split, per_share) for split in declared_splits(ratios, counts, found)
        ]
        return sorted(found, key=lambda split: split.first_after)

    def splits_since(self, fact: Fact) -> list[Split]:
        """Return the splits that a figure reported per share, or in shares, does not reflect."""
        return [split for split in self.splits if fact.source.filed < split.first_after]

    def columns(self, frequency: Frequency, count: int) -> list[Column]:
        """Return the newest periods the company reported on, newest first."""
        starts = self._reported_periods(annual=frequency == "annual")
        ends = sorted({*starts, *(self._facts.calendar.transitions if starts else ())})
        columns: list[Column] = []
        for end in reversed(ends):
            column = (
                self._annual(end, starts.get(end))
                if frequency == "annual"
                else self._quarterly(end, ends, frequency)
            )
            if column is None or (columns and _is_repeated(column, columns[-1])):
                continue
            if column.is_trailing and not self._has_figures(column):
                continue
            columns.append(column)
            if len(columns) == count:
                break
        return columns

    def _has_figures(self, column: Column) -> bool:
        return any(self.figure(BY_NAME[name], column) for name in _MAIN_METRICS)

    def _reported_periods(self, *, annual: bool) -> dict[date, date]:
        """Return the periods the main figures are given for: first day by last day."""
        wanted = {Span.YEAR} if annual else {Span.QUARTER, Span.YEAR}
        starts: dict[date, date] = {}
        spans: set[Span] = set()
        for name in _MAIN_METRICS:
            metric = BY_NAME[name]
            for concept in self._concepts(metric.concepts):
                unit = self._unit(metric, concept)
                for period in self._history(concept, unit) if unit else ():
                    if period.span in wanted and period.start:
                        spans.add(period.span)
                        starts[period.end] = min(starts.get(period.end, period.start), period.start)
        # Filers of 20-F only tag whole years.
        return starts if annual or Span.QUARTER in spans else {}

    def _annual(self, end: date, start: date | None) -> Column | None:
        if first := self._facts.calendar.transitions.get(end):
            period = Period(end, first)
            months = round(period.days / _DAYS_IN_MONTH)
            return Column(f"{months}M to {end}", end, first, period.span)
        label = self._facts.calendar.label(end)
        if label is None or label.quarter or start is None:
            return None
        return Column(str(label), end, start, Span.YEAR, label)

    def _quarterly(self, end: date, ends: Sequence[date], frequency: Frequency) -> Column | None:
        label = self._facts.calendar.label(end)
        if label is None and not self._facts.is_reported_end(end):
            return None
        quarter = FiscalLabel(label.year, label.quarter or 4) if label else None
        if frequency == "quarterly":
            return Column(str(quarter or f"3M to {end}"), end, None, Span.QUARTER, quarter)
        a_year_ago = [e for e in ends if _SHORTEST_YEAR <= (end - e).days <= _LONGEST_YEAR]
        last = a_year_ago[-1] if a_year_ago else end - timedelta(days=365)
        name = f"TTM {quarter}" if quarter else f"TTM to {end}"
        start = last + timedelta(days=1)
        return Column(name, end, start, Span.YEAR, quarter, is_trailing=True)

    def series(self, metric: Metric, columns: Sequence[Column]) -> MetricSeries:
        """Compute a metric for each column."""
        unit = {
            "currency": self.currency,
            "currency/shares": f"{self.currency}/shares",
            "shares": "shares",
        }[metric.unit]
        return MetricSeries(metric, unit, [self.figure(metric, column) for column in columns])

    def first_reports(self, metrics: Iterable[Metric], column: Column) -> list[date]:
        """Return when amounts for the end of a period were filed, the first time first."""
        filed: set[date] = set()
        for metric in metrics:
            for name in metric.parts:
                if name in BY_NAME:
                    filed.update(self.first_reports([BY_NAME[name]], column))
            for concept in self._concepts(name for name in metric.parts if name not in BY_NAME):
                if unit := self._unit(metric, concept):
                    reports = self._reports_on(concept, unit)
                    filed.update(
                        source.filed
                        for period in _near(self._ends(concept, unit), column.end)
                        for source in reports[period].values()
                    )
        return sorted(filed)

    def figure(self, metric: Metric, column: Column) -> Figure | None:
        """Return a metric for one period: as reported if possible, else computed."""
        try:
            return self._figure(metric, column)
        except UnknownAmountError as problem:
            self.gaps[metric.name, column.label] = str(problem)
            return None

    def _figure(self, metric: Metric, column: Column) -> Figure | None:
        figure = self._looked_up(metric, column)
        if figure is None or self._original:
            return figure
        if figure.newest.filed < self._facts.since:
            return self._as_last_reported(metric, column, figure, since=self._facts.since) or figure
        if metric.name in _SAME_UNDER_ANY_CONCEPT | _ITEMIZED:
            now = self._as_last_reported(metric, column, figure)
            if now and _is_restated(metric, column, figure, now):
                return now
        return figure

    def _as_last_reported(
        self, metric: Metric, column: Column, figure: Figure, since: date = date.min
    ) -> Figure | None:
        """Return what the last report on the period says, if it no longer has these concepts.

        A company that restates a year may tag it with other concepts at the same time.
        """
        stated: dict[Source, set[str]] = {}
        for concept in self._concepts(metric.parts):
            for source in self._sources(metric, concept, column):
                stated.setdefault(source, set()).add(concept.qualified)
        with_a_column = self._with_a_column(column, metric.kind)
        last = max(
            (source for source in stated if source in with_a_column and source.filed >= since),
            key=lambda source: source.filed,
            default=None,
        )
        if last is None or stated[last] & {term.concept for term in figure.terms}:
            return None
        with suppress(UnknownAmountError):
            if now := self._looked_up(metric, column, last):
                first = figure.first or (figure.terms[0].fact if figure.is_reported else None)
                is_newer = first and all(
                    t.fact.source.filed > first.source.filed for t in now.terms
                )
                return Figure(now.value, now.terms, first if is_newer else None)
        return None

    def _with_a_column(self, column: Column, kind: Kind) -> set[Source]:
        """Return the reports with statements for a period, which others only mention in a note."""
        is_stock = kind is Kind.STOCK
        key = (None if is_stock else column.start, column.end, is_stock)
        if key not in self._with_columns:
            names = ("total_assets",) if is_stock else ("net_income", "operating_cash_flow")
            self._with_columns[key] = {
                source
                for metric in (BY_NAME[name] for name in names)
                for concept in self._concepts(metric.concepts)
                for source in self._sources(metric, concept, column)
            }
        return self._with_columns[key]

    def _sources(self, metric: Metric, concept: Concept, column: Column) -> Iterable[Source]:
        """Return the reports with an amount for a period. Of a year, no quarterly one counts."""
        unit = self._unit(metric, concept)
        if unit is None:
            return
        for period in self._periods(metric, concept, unit, column):
            for source in self._reports_on(concept, unit)[period].values():
                if period.span is not Span.YEAR or not source.form.startswith("10-Q"):
                    yield source

    def _periods(self, metric: Metric, concept: Concept, unit: str, column: Column) -> list[Period]:
        """Return the periods of a concept that are the one of a column, or its last day."""
        ends = self._ends(concept, unit)
        if metric.kind is Kind.STOCK:
            return [p for p in ends.get(column.end, ()) if p.span is Span.INSTANT]
        return [period for period in _near(ends, column.end) if column.matches(period)]

    def _reports_on(self, concept: Concept, unit: str) -> dict[Period, dict[str, Source]]:
        key = (concept.qualified, unit)
        if key not in self._reports:
            reports: dict[Period, dict[str, Source]] = {}
            for fact in concept.facts(unit):
                reports.setdefault(fact.period, {})[fact.source.accession] = fact.source
            self._reports[key] = reports
        return self._reports[key]

    def _looked_up(
        self, metric: Metric, column: Column, report: Source | None = None
    ) -> Figure | None:
        """Look a metric up under each of its concepts, in one report only if one is given."""

        def amount(name: str) -> Figure | None:
            if name in BY_NAME:
                part = BY_NAME[name]
                return (
                    self._looked_up(part, column, report) if report else self._figure(part, column)
                )
            concepts = self._concepts((name,))
            return self._from_concept(metric, concepts[0], column, report) if concepts else None

        terms = metric.find(amount)
        if terms:
            figure = _added_up(terms)
            if metric.name == "gross_profit":
                figure = self._checked_gross_profit(figure, metric, amount)
            return figure
        if column.is_trailing and metric.kind is Kind.FLOW:
            return self._sum_of_quarters(metric, column)
        return None

    @staticmethod
    def _checked_gross_profit(
        figure: Figure, metric: Metric, amount: Callable[[str], Figure | None]
    ) -> Figure:
        def value(name: str) -> float | None:
            with suppress(UnknownAmountError):
                found = amount(name)
                return found.value if found else None
            return None

        computed = figure
        if figure.is_reported:
            # Its parts may have been restated since, and it not: it is optional on statements.
            with suppress(UnknownAmountError):
                if terms := metric.sources[-1].terms(amount):
                    computed = _added_up(terms)
            is_newer = all(t.fact.source.filed > figure.newest.filed for t in computed.terms)
            if not is_newer or abs(_change(figure.value, computed.value)) <= _MATERIAL:
                return figure
        if share := costs_left_out(computed.value, value):
            raise UnknownAmountError(
                f"costs equal to {share:.0%} of revenue stand outside the cost of revenue that the "
                "company tags, so what is left of revenue is not its gross profit; see "
                "get_statement"
            )
        return computed

    def _sum_of_quarters(self, metric: Metric, column: Column) -> Figure | None:
        """Add up four quarters when no single concept spans the trailing year."""
        quarters = [c for c in self._quarters if c.end <= column.end][:_QUARTERS_IN_YEAR]
        if len(quarters) < _QUARTERS_IN_YEAR or not (
            _SHORTEST_THREE_QUARTERS <= (quarters[0].end - quarters[-1].end).days <= _LONGEST
        ):
            return None
        figures = [self._figure(metric, quarter) for quarter in quarters]
        found = [figure for figure in figures if figure]
        if len(found) < _QUARTERS_IN_YEAR:
            return None
        terms = tuple(term for figure in found for term in figure.terms)
        self._check_splits(metric, terms)
        return Figure(sum(figure.value for figure in found), terms)

    @cached_property
    def _quarters(self) -> list[Column]:
        return self.columns("quarterly", 40)

    def _from_concept(
        self, metric: Metric, concept: Concept, column: Column, report: Source | None = None
    ) -> Figure | None:
        unit = self._unit(metric, concept)
        if unit is None:
            return None
        history = self._history(concept, unit)
        ends = self._ends(concept, unit)
        periods = self._periods(metric, concept, unit, column)
        if report:
            of_report = self._reports_on(concept, unit)
            history = {
                period: [_as_known(history[period], report.filed)]
                for period in periods
                if report.accession in of_report[period]
            }
            return self._single(concept, history, history)
        direct = self._single(concept, history, periods)
        if direct or metric.kind is not Kind.FLOW:
            return direct
        if column.span is Span.QUARTER:
            terms = self._quarter_from_totals(metric, concept, unit, history, ends, column)
        elif column.is_trailing:
            terms = self._trailing_year(metric, concept, unit, history, ends, column)
        else:
            terms = ()
        if not terms:
            return None
        value = sum(term.sign * term.fact.value for term in terms)
        if len(terms) == _TOTAL_AND_PART and is_rounded(terms[0].fact.value, terms[1].fact.value):
            value = 0
        if value < 0 and metric.name in _NEVER_NEGATIVE and all(t.fact.value >= 0 for t in terms):
            raise _DifferentBasesError(None)
        self._check_splits(metric, terms)
        return Figure(value, terms)

    @staticmethod
    def _single(
        concept: Concept,
        history: Mapping[Period, list[Fact]],
        periods: Iterable[Period],
    ) -> Figure | None:
        found = [history[period] for period in periods]
        if not found:
            return None
        versions = without_rounded(max(found, key=lambda facts: facts[-1].source.filed))
        now, first = versions[-1], versions[0]
        return Figure(
            now.value, (Term(concept.qualified, now),), first if first is not now else None
        )

    def _check_splits(self, metric: Metric, terms: Iterable[Term]) -> None:
        """Refuse to put together counts of shares, or amounts per share, around a split."""
        if metric.unit != "currency":
            missed = {tuple(self.splits_since(term.fact)) for term in terms}
            if len(missed) > 1:
                raise _DifferentBasesError(max(missed, key=len)[-1])

    def _quarter_from_totals(
        self,
        metric: Metric,
        concept: Concept,
        unit: str,
        history: Mapping[Period, list[Fact]],
        ends: Mapping[date, list[Period]],
        column: Column,
    ) -> tuple[Term, ...]:
        """Subtract consecutive year-to-date totals: cash flows are only reported that way."""
        every = self._every_version(concept, unit)
        stated = self._stated_until(concept, unit)
        for whole in _near(ends, column.end):
            if whole.start is None or whole.span is Span.QUARTER:
                continue
            for part, versions in history.items():
                rest = Period(whole.end, part.end)
                if part.start == whole.start and rest.span is Span.QUARTER:
                    total, before = _of_the_same_time(history[whole], versions, stated)
                    if metric.unit == "currency" and _was_restated_since(
                        before, part, total, whole, every, self._facts.since
                    ):
                        raise _DifferentBasesError(total.source)
                    return Term(concept.qualified, total), Term(concept.qualified, before, -1)
        return ()

    def _trailing_year(
        self,
        metric: Metric,
        concept: Concept,
        unit: str,
        history: Mapping[Period, list[Fact]],
        ends: Mapping[date, list[Period]],
        column: Column,
    ) -> tuple[Term, ...]:
        """Last fiscal year, plus this year to date, minus the same stretch of last year."""
        stated = self._stated_until(concept, unit)
        for current in _near(ends, column.end):
            if current.start is None or current.span is Span.YEAR:
                continue
            year = next(
                (
                    period
                    for period in history
                    if period.span is Span.YEAR
                    and abs((current.start - period.end).days) <= _LEEWAY
                ),
                None,
            )
            prior = _a_year_before(history, current)
            if year is None or prior is None:
                continue
            now, whole, part = (history[period][-1] for period in (current, year, prior))
            if metric.unit == "currency":
                # What is subtracted must be on the basis of both others, and they on its own.
                for one, other in ((part, whole), (whole, part), (now, part)):
                    day = stated[other.period, other.value]
                    then = _as_known(history[one.period], day)
                    if (
                        abs(_change(then.value, one.value)) > _MATERIAL
                        and _as_known(history[other.period], then.source.filed).value == other.value
                        # A slip in between, as a quarter tagged as the year, restates nothing.
                        and not any(
                            fact.value == one.value and fact.source.filed <= day
                            for fact in history[one.period]
                        )
                    ):
                        raise _DifferentBasesError(one.source)
            name = concept.qualified
            return Term(name, now), Term(name, whole), Term(name, part, -1)
        return ()

    def _stated_until(self, concept: Concept, unit: str) -> dict[tuple[Period, float], date]:
        """Map each value of a period to when a filing last gave it, not only the first time."""
        key = (concept.qualified, unit)
        if key not in self._last_stated:
            self._last_stated[key] = {
                (fact.period, fact.value): fact.source.filed for fact in concept.facts(unit)
            }
        return self._last_stated[key]

    def _concepts(self, names: Iterable[str]) -> list[Concept]:
        found = (self._facts.concepts.get(n if ":" in n else f"us-gaap:{n}") for n in names)
        return [concept for concept in found if concept is not None]

    def _unit(self, metric: Metric, concept: Concept) -> str | None:
        wanted = {
            "currency": self.currency,
            "currency/shares": f"{self.currency}/shares",
            "shares": "shares",
        }[metric.unit]
        return wanted if wanted in concept.units else None

    def _every_version(self, concept: Concept, unit: str) -> dict[Period, list[Fact]]:
        key = (concept.qualified, unit)
        if key not in self._versions:
            self._versions[key] = concept.every_version(unit)
        return self._versions[key]

    def _history(self, concept: Concept, unit: str) -> dict[Period, list[Fact]]:
        versions = self._every_version(concept, unit)
        if self._original:
            return {period: facts[:1] for period, facts in versions.items()}
        return versions

    def _ends(self, concept: Concept, unit: str) -> dict[date, list[Period]]:
        key = (concept.qualified, unit)
        if key not in self._by_end:
            by_end: dict[date, list[Period]] = {}
            for period in self._history(concept, unit):
                by_end.setdefault(period.end, []).append(period)
            self._by_end[key] = by_end
        return self._by_end[key]


_QUARTERS_IN_YEAR = 4
_TOTAL_AND_PART = 2
_SHORTEST_THREE_QUARTERS, _LONGEST = 250, 300
_SHORTEST_YEAR, _LONGEST_YEAR = 350, 380
_SHORTEST_GAP = 60
_LEEWAY = 8
"""Days by which stretches of 52 and 53-week years can differ."""
_DAYS_IN_MONTH, _DAYS_IN_YEAR = 30.4, 365
_MATERIAL = 0.05
_NEVER_NEGATIVE = frozenset(
    {
        "revenue", "cost_of_revenue", "research_and_development", "selling_general_admin",
        "dividends_per_share", "depreciation_amortization", "stock_compensation",
        "capital_expenditure", "share_buybacks", "dividends_paid", "debt_issued", "debt_repaid",
    }
)  # fmt: skip
_SAME_UNDER_ANY_CONCEPT = frozenset(
    {
        "revenue", "cost_of_revenue", "research_and_development", "selling_general_admin",
        "pretax_income",
    }
)  # fmt: skip
"""Of other metrics, some concepts leave a part out: the cash flows of discontinued operations."""
_LEAST_LEFT = 0.1
"""Below this share of what it was, an amount is not restated: it is a part, or in thousands."""
_ITEMIZED = frozenset({"capital_expenditure", "debt_issued", "debt_repaid"})
"""Not all their lines may have a concept that counts, so of two reports the larger sum is right."""
_ROUNDING, _LOOSELY = 0.0005, 0.02
"""How much a year may change by rounding, and a quarter by what an annual report says of it."""
_SHARE_COUNTS = ("shares_diluted", "shares_basic")
_EARNINGS_PER_SHARE = ("eps_diluted", "eps_basic")
_SPLIT_RATIOS = (
    "StockholdersEquityNoteStockSplitConversionRatio1",
    "StockholdersEquityNoteStockSplitConversionRatio",
)
_MAIN_METRICS = ("net_income", "revenue", "operating_cash_flow", "eps_diluted", "pretax_income")


class _DifferentBasesError(UnknownAmountError):
    """Totals that should be subtracted come from before and after a restatement or a split."""

    def __init__(self, change: Source | Split | None) -> None:
        elsewhere = "get_financials with basis='original' may have it"
        if change is None:
            reason = "the year to date came out lower than a quarter earlier, so it was restated"
        elif isinstance(change, Split):
            reason = f"the {change.name} split came between the reports to compute it from"
            elsewhere = "get_concept_history has the amounts before and after"
        else:
            reason = (
                f"{change.form} {change.accession}, filed {change.filed}, restated earlier "
                "periods, but not all of those to compute it from"
            )
        super().__init__(f"{reason}. {elsewhere}")


def _added_up(terms: list[tuple[int, Figure]]) -> Figure:
    if len(terms) == 1 and terms[0][0] == 1:
        return terms[0][1]
    parts = (Term(t.concept, t.fact, sign * t.sign) for sign, one in terms for t in one.terms)
    return Figure(add_up(terms), tuple(parts))


def _as_known(versions: Sequence[Fact], filed: date) -> Fact:
    """Return the value as it stood on a day, or the first one if it came later."""
    known = [fact for fact in versions if fact.source.filed <= filed]
    return known[-1] if known else versions[0]


def _of_the_same_time(
    wholes: Sequence[Fact], parts: Sequence[Fact], stated: Mapping[tuple[Period, float], date]
) -> tuple[Fact, Fact]:
    """Return the newest values of a total and of its first part that compare like with like.

    A later report often restates a whole year, but not the quarters it is made of. Then the total
    is the one that was reported next to the part. The other way round, a total that a later report
    repeats holds for the parts that were restated until then.
    """
    total = wholes[-1]
    part = _as_known(parts, total.source.filed)
    later = _as_known(parts, stated[total.period, total.value])
    part = part if is_rounded(later.value, part.value) else later
    then = next((one for one in wholes if one.source.filed >= part.source.filed), total)
    return (then if abs(_change(then.value, total.value)) > _MATERIAL else total), part


def _a_year_before(history: Iterable[Period], period: Period) -> Period | None:
    for other in history:
        if other.start is None or period.start is None:
            continue
        apart = (period.start - other.start).days - _DAYS_IN_YEAR
        if abs(apart) <= _LEEWAY and abs(other.days - period.days) <= _LEEWAY:
            return other
    return None


def _was_restated_since(
    part: Fact, part_period: Period, total: Fact, period: Period,
    history: Mapping[Period, list[Fact]], new_filer: date,
) -> bool:  # fmt: skip
    """Tell whether the report with a total is on another basis than the one with its first part.

    A company that sells a business also restates the year before, so that both compare: it is
    there that the change shows. If the first part's report made the same change, all is well. A
    new filer may arrange accounts in its own way from its first report on: a change since those of
    the filer that it replaced says nothing about two reports of its own.
    """
    oldest = new_filer if part.source.filed >= new_filer else date.min
    before = _a_year_before(history, period)
    before_part = _a_year_before(history, part_period)
    if before is None or part.source == total.source:
        return False
    if part.source.filed > total.source.filed:
        then, now = (_as_known(history[before], one.source.filed).value for one in (total, part))
        return abs(_change(then, now)) > _MATERIAL
    known = [f.value for f in history[before] if oldest <= f.source.filed < total.source.filed]
    now = _as_known(history[before], total.source.filed).value
    change = _change(known[-1], now) if known else 0
    if abs(change) <= _MATERIAL or before_part is None:
        return abs(change) > _MATERIAL
    versions = history[before_part]
    earlier = _change(versions[0].value, _as_known(versions, part.source.filed).value)
    return abs(change - earlier) > 2 * _MATERIAL


def _is_restated(metric: Metric, column: Column, before: Figure, now: Figure) -> bool:
    """Tell whether an amount under another concept is the same line, and not just a part of it."""
    if metric.name in _ITEMIZED and now.value < before.value:
        return False
    if metric.name in _NEVER_NEGATIVE and now.value < _LEAST_LEFT * before.value:
        return False
    least = _ROUNDING if column.span is Span.YEAR else _LOOSELY
    return abs(_change(before.value, now.value)) > least


def _change(before: float, now: float) -> float:
    return (now - before) / abs(before) if before else float(now != 0)


def _is_repeated(column: Column, newer: Column) -> bool:
    """Check that a period is the one after it under a slightly different date."""
    both_fiscal = column.fiscal is not None and newer.fiscal is not None
    return both_fiscal and (newer.end - column.end).days < _SHORTEST_GAP


def _near(ends: Mapping[date, list[Period]], end: date) -> list[Period]:
    """Return the periods that end on a date, or within three days of it."""
    if end in ends:
        return ends[end]
    for days in (1, -1, 2, -2, 3, -3):
        if periods := ends.get(end + timedelta(days=days)):
            return periods
    return []


def ratios(figures: Mapping[str, Figure | None], digits: int | None = 4) -> dict[str, float]:
    """Compute the ratios whose inputs are all there. `digits=None` leaves them unrounded."""
    values = {name: figure.value for name, figure in figures.items() if figure}
    computed = {}
    for name, (_, formula) in RATIOS.items():
        try:
            value = formula(values)
        except (KeyError, ZeroDivisionError):
            continue
        computed[name] = value if digits is None else round(value, digits)
    return computed
