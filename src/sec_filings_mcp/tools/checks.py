"""Checking figures that a user already has against those reported.

They are private: nothing here logs or keeps them.
"""

import asyncio
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from itertools import islice
from typing import Annotated, Any, Literal, get_args

from fastmcp import Context
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    WithJsonSchema,
)

from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.concept_names import metrics_called
from sec_filings_mcp.parse.facts import CompanyFacts, Source, Span, is_rounded
from sec_filings_mcp.parse.figures import (
    Column,
    Figure,
    Financials,
    Frequency,
    MetricSeries,
    Term,
    ratios,
)
from sec_filings_mcp.parse.metrics import BY_NAME, RATIOS, Kind
from sec_filings_mcp.parse.numbers import whole
from sec_filings_mcp.parse.written import (
    POWERS,
    Scale,
    UnreadableFigureError,
    Written,
    agreement,
    read_written,
    significant_digits,
)
from sec_filings_mcp.tools.arguments import AsOfArg, CompanyArg, listed
from sec_filings_mcp.tools.caveats import COSTS, caveats, scale_slip
from sec_filings_mcp.tools.output import CompanyRef, Output, Table, table
from sec_filings_mcp.tools.provenance import (
    concepts_used,
    from_predecessor,
    how_computed,
    inputs_of,
    loading_notes,
    not_on_statement,
    other_currency,
    restated_for_split,
    untagged,
    why_no_periods,
)
from sec_filings_mcp.tools.registry import Toolset, services

toolset = Toolset()

Verdict = Literal["match", "rounded", "restated", "mismatch", "no_data"]


class GivenFigure(BaseModel):
    """One figure to check."""

    model_config = ConfigDict(extra="forbid")

    metric: str = Field(
        description="Metric or ratio of get_financials: revenue, eps_diluted, gross_margin.",
        max_length=50,
    )
    period: str = Field(
        description="FY2025, Q3 FY2025, TTM Q3 FY2025, or the day it ended, YYYY-MM-DD.",
        max_length=30,
    )
    value: str = Field(
        description="As written, with all its digits: '416.2', '1,234', '(3.5)', '46.9%'.",
        max_length=25,
    )
    scale: Scale | None = Field(default=None, description="If not the general one.")
    ref: str | None = Field(
        default=None,
        description="Its cell or label, returned as is.",
        max_length=30,
        coerce_numbers_to_str=True,
    )


def _row_schema() -> dict[str, Any]:
    """Describe a row to the model. Each is read by itself, so that a bad one spoils no other."""
    schema = GivenFigure.model_json_schema()
    fields = {}
    for name, field in schema["properties"].items():
        kinds = field.get("anyOf", [field])  # What may be left out may also be null.
        fields[name] = {
            key: value
            for key, value in {"description": field["description"], **kinds[0]}.items()
            if key != "title"
        }
    return {"type": "object", "properties": fields, "required": schema["required"]}


class FigureChecks(Output):
    """A verdict for each figure."""

    company: CompanyRef
    currency: str
    counts: dict[str, int] = Field(description="Figures by verdict.")
    checks: Table = Field(
        description="In the order given. `given` is as written; `reported` is in whole units, and "
        "ratios are fractions. `accession` is the filing `reported` is from."
    )
    filings: Table | None = Field(default=None, description="Every filing cited.")
    concepts: dict[str, str] = Field(
        default_factory=dict, description="The XBRL concept or sum behind each metric."
    )
    warnings: list[str] = Field(default_factory=list)


@toolset.tool("Check figures")
async def check_figures(
    context: Context,
    company: CompanyArg,
    figures: Annotated[
        list[Annotated[Any, WithJsonSchema(_row_schema())]],
        BeforeValidator(listed),
        Field(description="All of one company.", min_length=1, max_length=50),
    ],
    scale: Annotated[
        Scale,
        Field(description="What the values are in. Ratios and per-share figures have no scale."),
    ] = "units",
    as_of: AsOfArg = None,
) -> FigureChecks:
    """Check figures the user already has, from a spreadsheet or document, against those filed.

    Gives a verdict for each, in the order given: match; rounded, to its last digit; restated: as
    first reported, but changed since; mismatch, with the difference and a likely cause; no_data,
    with what to do. Read the file yourself. To look figures up, use get_financials. Adjusted
    (non-GAAP) figures are not checked: read the earnings release. Nor are segments
    (get_breakdown) or other concepts (get_concept_history).
    """
    tools = services(context)
    filer = await tools.companies.resolve(company)
    loaded = await tools.financials.company_facts(filer.cik, as_of)
    checker = _Checker(loaded.facts, scale)
    if not checker.periods.any:
        why = await why_no_periods(context, filer, "annual", as_of, loaded)
        raise NotFoundError(" ".join([why, *untagged(loaded)]))
    rows = await asyncio.to_thread(lambda: [checker.check(row) for row in figures])
    groups = list(checker.series())
    warnings = [
        *([_names()] if checker.has_unknown_metric else []),
        *(note for columns, series in groups for note in caveats(checker.now, series, columns)),
        *[
            note for columns, series in groups
            for note in await not_on_statement(
                context, filer.cik, loaded, checker.now, series, columns
            )
        ],
        *(other_currency(loaded.facts) if checker.has_unknown_period else ()),
        *loading_notes(loaded),
        *from_predecessor(loaded, [source.filed for source in checker.cited.values()]),
        *(
            filter(None, [await tools.companies.succession_note(filer.cik)])
            if checker.has_unknown_period and not loaded.predecessor
            else ()
        ),
    ]  # fmt: skip
    return FigureChecks(
        company=CompanyRef.of(filer),
        currency=checker.now.currency,
        counts={name: sum(row["verdict"] == name for row in rows) for name in get_args(Verdict)},
        checks=table(
            (
                "ref", "metric", "period", "given", "reported", "unit", "verdict", "accession",
                "note",
            ),
            rows,
        ),
        filings=table(
            ("accession", "form", "filed"),
            [
                {"accession": source.accession, "form": source.form, "filed": source.filed}
                for source in checker.cited.values()
            ],
        )
        if checker.cited
        else None,
        concepts=checker.concepts(),
        warnings=list(dict.fromkeys(warnings)),
    )  # fmt: skip


_ADJUSTED = re.compile(
    r"adjusted|ajustad|non.?gaap|underlying|subyacente|normali[sz]|pro.?forma|organic|recurr"
    r"|constant.curr|\b(?:adj|core|comparable)\b"
    # Statements also leave out things: the current portion of debt, depreciation from costs.
    r"|\b(?:ex|excl|excluding)\b(?!\W+(?:the\W+)?(?:current|depreciation|amortization))",
    re.IGNORECASE,
)


def is_adjusted(name: str) -> bool:
    """Tell whether a name is of a figure that leaves something out, which no concept reports."""
    return bool(_ADJUSTED.search(name.replace("_", " ")))


def _names() -> str:
    return f"Metrics: {', '.join(BY_NAME)}. Ratios: {', '.join(RATIOS)}."


class _NoDataError(Exception):
    """Why a figure cannot be checked, and what to do."""


_EVERY = 400
_YEARS_NEAR, _QUARTERS_NEAR = 20, 8
_FIRST_REPORTS = 3
"""Reports to look at for what was first reported: the very first may lack an input of a ratio."""
_FEW_DIGITS, _ENOUGH_DIGITS = 3, 4
"""Fewer digits agree with some other amount by chance, and the few only tell among the nearest."""
_NEAR = timedelta(days=380)
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_LABEL = re.compile(r"(TTM)?(Q[1-4])?FY\d{4}")


class _Periods:
    """The periods a company has figures for."""

    def __init__(self, financials: Financials) -> None:
        self._financials = financials
        self._columns: dict[Frequency, list[Column]] = {}

    @property
    def any(self) -> bool:
        """False for a company without income or cash flow figures."""
        return bool(self.all("annual") or self.all("quarterly"))

    def all(self, frequency: Frequency) -> list[Column]:
        """Return every period of a kind, newest first."""
        if frequency not in self._columns:
            self._columns[frequency] = self._financials.columns(frequency, _EVERY)
        return self._columns[frequency]

    def find(self, text: str) -> Column:
        """Return the period with a label, or that ends on a day: a fiscal year if one does."""
        name = "".join(text.split()).upper()
        if _DAY.fullmatch(name):
            return self._ending(name)
        for frequency in get_args(Frequency):
            for column in self.all(frequency):
                if "".join(column.label.split()).upper() == name:
                    return column
        label = _LABEL.fullmatch(name)
        if label is None or (label[1] and not label[2]):
            raise _NoDataError(
                "not a period: write FY2025, Q3 FY2025, TTM Q3 FY2025, or the day it ended"
            )
        known = self.all("ttm" if label[1] else "quarterly" if label[2] else "annual")
        if known:
            raise _NoDataError(
                f"the company's XBRL data has {known[-1].label} to {known[0].label}: for other "
                "periods, see read_filing"
            )
        raise _NoDataError(self._none_of(is_trailing=bool(label[1]), is_quarter=bool(label[2])))

    def _ending(self, day: str) -> Column:
        try:
            end = date.fromisoformat(day)
        except ValueError:
            raise _NoDataError("not a day of the calendar") from None
        known = [*self.all("annual"), *self.all("quarterly")]
        nearest = min(known, key=lambda column: abs((column.end - end).days))
        if nearest.end == end:
            return nearest
        only = "" if self.all("quarterly") else f"; {self._none_of(is_quarter=True)}"
        raise _NoDataError(
            f"no period ends that day: the nearest, {nearest.label}, ends {nearest.end}{only}"
        )

    def _none_of(self, *, is_quarter: bool, is_trailing: bool = False) -> str:
        if is_quarter and not self.all("quarterly"):
            return "it only tags whole years, as filers of 20-F and 40-F do: see its 6-K filings"
        if is_trailing:
            return "it has too few reports for twelve months: check its quarters"
        return "it has no annual report with XBRL: check its quarters"

    def near(self, column: Column) -> Iterator[Column]:
        """Return the periods that one is easily mistaken for, the likeliest first."""
        every: tuple[Frequency, ...] = get_args(Frequency)
        yield from (one for kind in every for one in self.all(kind) if one.end == column.end)
        for span, name, days in ((Span.HALF, "six", 181), (Span.NINE_MONTHS, "nine", 272)):
            start = column.end - timedelta(days=days)
            yield Column(f"the {name} months to {column.end}", column.end, start, span)

        def apart(other: Column) -> int:
            return abs((other.end - column.end).days)

        if column.is_trailing:
            yield from sorted(self.all("ttm"), key=apart)[:_QUARTERS_NEAR]
            return
        if column.span is not Span.QUARTER:
            yield from sorted(self.all("annual"), key=apart)[:_YEARS_NEAR]
        yield from sorted(self.all("quarterly"), key=apart)[:_QUARTERS_NEAR]


@dataclass(frozen=True, slots=True)
class _Reading:
    """What the filings say of a metric or ratio in one period."""

    value: Decimal
    unit: str
    terms: tuple[Term, ...]
    figure: Figure | None = None
    """None for a ratio."""

    @property
    def is_reported(self) -> bool:
        """True when the value stands in a filing as it is here."""
        return self.figure is not None and self.figure.is_reported

    @property
    def newest(self) -> Source:
        """The latest of the filings it comes from."""
        return max((term.fact.source for term in self.terms), key=lambda source: source.filed)

    @property
    def shown(self) -> float:
        """The value as get_financials gives it."""
        return whole(round(float(self.value), 6))

    def was_changed(self, before: "_Reading") -> bool:
        """Tell whether a later filing changed what was first reported.

        Without one, the two are only different readings of the same reports.
        """
        known = {(term.concept, term.fact.period): term.fact for term in before.terms}
        for term in self.terms:
            old = known.get((term.concept, term.fact.period))
            since = old.source.filed if old else before.newest.filed
            if term.fact.source.filed > since and not (old and old.value == term.fact.value):
                return True
        return False


class _Checker:
    """Compares figures with those of one company, and remembers which it looked up."""

    def __init__(self, facts: CompanyFacts, scale: Scale) -> None:
        self.now = Financials(facts)
        self._facts = facts
        self._until: dict[date, Financials] = {}
        self.periods = _Periods(self.now)
        self.cited: dict[str, Source] = {}
        self.has_unknown_metric = False
        self.has_unknown_period = False
        self._scale = scale
        self._asked: dict[str, dict[str, Column]] = {}

    def check(self, row: Any) -> dict[str, Any]:
        """Return a row of the answer. One that cannot be checked says why."""
        cells = _echo(row)
        try:
            figure = _read_row(row)
            name = cells["metric"] = self._metric(figure.metric)
            column = self._period(figure.period)
            cells["period"] = column.label
            scale = figure.scale or self._scale
            written = read_written(figure.value)
            given = self._amount(written, name, scale)
            now = self._read(self.now, name, column)
            if now is None:
                raise _NoDataError(self._why_not(name, column))
        except (_NoDataError, UnreadableFigureError) as problem:
            return cells | {"verdict": "no_data", "note": str(problem)}
        for one in (name, *(inputs_of([name]) if name in RATIOS else ())):
            self._asked.setdefault(one, {})[column.label] = column
        verdict, notes = self._compare(name, column, given, now)
        if verdict == "mismatch" and given:  # Zero is zero in any scale, and rounds nothing.
            notes += islice(self._hints(name, column, given, now, written, scale), 1)
        self._cite(now.newest)
        return cells | {
            "reported": now.shown,
            "unit": now.unit,
            "verdict": verdict,
            "accession": now.newest.accession,
            "note": "; ".join([*notes, *self._how(name, column, now)]) or None,
        }

    def _metric(self, text: str) -> str:
        if is_adjusted(text):
            raise _NoDataError(
                "an adjusted (non-GAAP) figure is not in XBRL: see the earnings release "
                "(list_filings with items ['2.02'])"
            )
        names = metrics_called(text)
        if not names:
            self.has_unknown_metric = True
            raise _NoDataError(
                "not a metric: the warnings list them, and get_concept_history has other concepts"
            )
        if len(names) > 1:
            raise _NoDataError(f"not one metric: see {', '.join(names)}")
        return names[0]

    def _period(self, text: str) -> Column:
        try:
            return self.periods.find(text)
        except _NoDataError:
            self.has_unknown_period = True
            raise

    def _amount(self, written: Written, name: str, scale: Scale) -> Decimal:
        """Return a figure in whole units, if it can be one of a metric."""
        unit = "ratio" if name in RATIOS else BY_NAME[name].unit
        if written.mark and unit != "ratio":
            what = "a percentage" if written.mark == "%" else "a multiple"
            raise _NoDataError(f"{name} is not {what}")
        if written.currency:
            if unit in {"ratio", "shares"}:
                raise _NoDataError(f"{name} is not an amount of money")
            if self.now.currency not in written.currency.codes:
                raise _NoDataError(
                    f"given in {written.currency.text}, but reported in {self.now.currency}: "
                    "amounts are not converted"
                )
        scales = unit in {"currency", "shares"}
        return written.amount.scaleb(POWERS[scale]) if scales else written.amount

    @staticmethod
    def _read(financials: Financials, name: str, column: Column) -> _Reading | None:
        if name in RATIOS:
            figures = {one: financials.figure(BY_NAME[one], column) for one in inputs_of([name])}
            ratio = ratios(figures, digits=None).get(name)
            if ratio is None:
                return None
            terms = tuple(term for figure in figures.values() if figure for term in figure.terms)
            return _Reading(Decimal(str(ratio)), "ratio", terms)
        series = financials.series(BY_NAME[name], [column])
        figure = series.figures[0]
        if figure is None:
            return None
        # Sums of floats have more digits than their terms; what was reported is left as it is.
        value = figure.value if figure.is_reported else round(figure.value, 6)
        return _Reading(Decimal(str(value)), series.unit, figure.terms, figure)

    def _why_not(self, name: str, column: Column) -> str:
        needed = inputs_of([name]) if name in RATIOS else [name]
        lacking = [one for one in needed if not self.now.figure(BY_NAME[one], column)]
        for one in lacking:
            if reason := self.now.gaps.get((one, column.label)):
                return f"{one} not computed: {reason}"
        if name in RATIOS:
            what = f"{', '.join(lacking)} not found" if lacking else "it would divide by 0"
            return f"cannot be computed for this period, {what}: see get_statement"
        if BY_NAME[name].kind is Kind.AVERAGE and (column.is_trailing or column.start is None):
            for other in self.periods.near(column):
                if other.end == column.end and self._read(self.now, name, other):
                    return (
                        "averages and per-share figures cannot be added up or subtracted: check "
                        f"{other.label}"
                    )
        return "not found under a standard concept for this period: see get_statement"

    def _compare(
        self, name: str, column: Column, given: Decimal, now: _Reading
    ) -> tuple[Verdict, list[str]]:
        if found := agreement(given, now.value):
            return found, []
        then = self._first_reported(name, column)
        if (
            then
            and then.unit == now.unit
            and agreement(given, then.value)
            and now.was_changed(then)
        ):
            self._cite(then.newest)
            what = "first reported" if then.is_reported else "first came to"
            first = f"{what} {_written(then.shown)} in {then.newest.accession}"
            return "restated", [first, self._why_restated(name, now, then)]
        return "mismatch", [_apart(given, now.value)]

    def _first_reported(self, name: str, column: Column) -> _Reading | None:
        """Return what the first report on a period said, under the concepts that it had."""
        metrics = [BY_NAME[one] for one in (inputs_of([name]) if name in RATIOS else [name])]
        for day in self.now.first_reports(metrics, column)[:_FIRST_REPORTS]:
            if day not in self._until:
                self._until[day] = Financials(self._facts.until(day))
            if reading := self._read(self._until[day], name, column):
                return reading
        return None

    def _why_restated(self, name: str, now: _Reading, then: _Reading) -> str:
        if is_rounded(float(now.value), float(then.value)):
            return "a later filing rounds it"
        if now.figure and then.figure:
            first = then.terms[0].fact if then.figure.is_reported else now.figure.first
            figure = replace(now.figure, first=first)
            if split := restated_for_split(self.now, BY_NAME[name], figure):
                return split
            if scale_slip(figure):
                return "one of the two filings has the wrong scale"
            if now.value == -then.value:
                return "one of the two filings has the wrong sign"
        return "restated since"

    def _hints(
        self,
        name: str,
        column: Column,
        given: Decimal,
        now: _Reading,
        written: Written,
        scale: Scale,
    ) -> Iterator[str]:
        """Say what would explain a difference, the likeliest first. It changes no verdict."""
        if name in RATIOS:
            yield from self._ratio_hints(name, column, given, now, written, scale)
        else:
            if is_rounded(float(now.value), float(given)):
                yield "the reported value is rounded, and agrees with yours"
            yield from self._split_hint(name, given, now)
        if now.value:
            yield from _slips(name, given, now, scale)
        if name not in RATIOS:
            yield from self._concept_hint(column, given, now)
        digits = significant_digits(given)
        for other in self.periods.near(column) if digits >= _FEW_DIGITS else ():
            is_near = abs(other.end - column.end) <= _NEAR and other.span is column.span
            if digits >= _ENOUGH_DIGITS or is_near or other.end == column.end:
                reading = self._read(self.now, name, other)
                if reading and agreement(given, reading.value):
                    yield f"agrees with {other.label}"
        if name in RATIOS:
            yield "companies may define it otherwise: see concepts"
        if name == "free_cash_flow":
            yield "companies may define it otherwise"

    def _ratio_hints(
        self,
        name: str,
        column: Column,
        given: Decimal,
        now: _Reading,
        written: Written,
        scale: Scale,
    ) -> Iterator[str]:
        if written.mark == "%" and agreement(given, now.value.scaleb(-2)):
            yield "agrees without the % sign"
        if not written.mark:
            if agreement(given, now.value.scaleb(2)):
                yield f"agrees as a percentage: {given:f}%"
            for one in inputs_of([name]):
                reading = self._read(self.now, one, column)
                if reading and agreement(given.scaleb(POWERS[scale]), reading.value):
                    yield f"agrees with {one}: {name} is a ratio"

    def _concept_hint(self, column: Column, given: Decimal, now: _Reading) -> Iterator[str]:
        """Say under which other concept, or in which other filing, the amount is reported."""
        # There are few amounts per share, so that they take fewer digits to tell apart.
        least = _FEW_DIGITS if now.unit.endswith("/shares") else _ENOUGH_DIGITS
        if significant_digits(given) < least:
            return
        used = {term.concept for term in now.terms}
        found = [
            (concept, fact)
            for concept, fact in self._facts.amounts(column.end, now.unit)
            if (fact.period.start is None or column.matches(fact.period))
            and agreement(given, Decimal(str(fact.value)))
        ]
        for concept, fact in found:
            if concept.qualified in used and now.is_reported:
                self._cite(fact.source)
                yield f"agrees with {fact.source.accession}, which later filings changed"
        if found:
            uses = Counter(concept.name for concept, _ in found)
            yield f"agrees with another concept: {uses.most_common(1)[0][0]}"

    def _split_hint(self, name: str, given: Decimal, now: _Reading) -> Iterator[str]:
        unit = BY_NAME[name].unit
        splits = [] if unit == "currency" else self.now.splits_since(now.terms[0].fact)
        value = now.value
        for split in splits:
            ratio = Decimal(str(split.ratio))
            value = value * ratio if unit == "shares" else value / ratio
        if splits and agreement(given, value):
            yield f"agrees once adjusted for the {' and '.join(s.name for s in splits)} split"

    def _how(self, name: str, column: Column, now: _Reading) -> Iterator[str]:
        """Say how a value that no filing has as it is was computed, and from which others."""
        others = {term.fact.source.accession: term.fact.source for term in now.terms}
        others.pop(now.newest.accession)
        for source in others.values():
            self._cite(source)
        also = f"also from {', '.join(others)}" if others else ""
        if now.figure and not now.figure.is_reported:
            how = how_computed(BY_NAME[name], column, now.figure)
            yield f"{how}, {also}" if also else how
        elif also:
            yield also

    def _cite(self, source: Source) -> None:
        self.cited.setdefault(source.accession, source)

    def series(self) -> Iterator[tuple[list[Column], list[MetricSeries]]]:
        """Return the figures looked up, with years, quarters and trailing years apart."""
        groups: dict[tuple[bool, bool], dict[str, Column]] = {}
        for columns in self._asked.values():
            for column in columns.values():
                kind = (column.is_trailing, column.span is Span.QUARTER)
                groups.setdefault(kind, {})[column.label] = column
        for group in groups.values():
            yield self._series_of(group)

    def _series_of(self, columns: Mapping[str, Column]) -> tuple[list[Column], list[MetricSeries]]:
        ordered = sorted(columns.values(), key=lambda column: column.end, reverse=True)
        found = []
        for name, asked in self._asked.items():
            if name in BY_NAME:
                series = self.now.series(BY_NAME[name], ())
                series.figures = [
                    self.now.figure(series.metric, column) if column.label in asked else None
                    for column in ordered
                ]
                found.append(series)
        return ordered, found

    def concepts(self) -> dict[str, str]:
        """Name the concept behind each metric looked up, and the formula of each ratio."""
        columns = {label: one for asked in self._asked.values() for label, one in asked.items()}
        ordered, series = self._series_of(columns)
        used = {one.metric.name: concepts_used(one, ordered) for one in series}
        return {name: RATIOS[name][0] if name in RATIOS else used[name] for name in self._asked}


def _slips(name: str, given: Decimal, now: _Reading, scale: Scale) -> Iterator[str]:
    """Recognize an amount in the wrong scale, or with the wrong sign, or both."""
    scales = {power: one for one, power in POWERS.items()}
    has_scale = now.unit != "ratio" and not now.unit.endswith("/shares")
    for sign in (1, -1):
        for shift in (0, -3, 3, -6, 6, -9, 9) if now.unit != "ratio" else (0,):
            if not agreement(given * sign, now.value.scaleb(shift)):
                continue
            times = f"{10 ** abs(shift):,} times too {'small' if shift < 0 else 'large'}"
            right = scales.get(POWERS[scale] - shift) if has_scale else None
            if sign > 0:
                yield f"{times}: agrees in {right}" if right else times
            elif shift:
                yield f"agrees with the opposite sign and {f'in {right}' if right else times}"
            else:
                positive = name in COSTS and now.value > 0
                note = ": costs and payments are positive here" if positive else ""
                yield f"agrees with the opposite sign{note}"


_MOST = 1_000_000


def _apart(given: Decimal, reported: Decimal) -> str:
    """Say how far a figure is from the reported one, in percent of it."""
    if not reported:
        return "reported as 0"
    percent = abs((given - reported) / reported) * 100
    direction = "above" if given > reported else "below"
    if percent < Decimal("0.01"):
        size = "under 0.01"
    elif Decimal("99.99") < percent < 100:
        size = "over 99.99"
    elif percent > _MOST:
        size = f"over {_MOST:,}"
    else:
        size = f"{percent:,.2f}".rstrip("0").rstrip(".")
    return f"{size}% {direction}"


def _written(value: float) -> str:
    return f"{Decimal(str(value)):,f}"


_CELLS = {"ref": 30, "metric": 50, "period": 30, "given": 25}
"""The columns that repeat what was given, and how much of it."""


def _echo(row: Any) -> dict[str, Any]:
    given = row if isinstance(row, dict) else {}
    cells = {name: given.get("value" if name == "given" else name) for name in _CELLS}
    return {
        name: text
        if len(text := _printable(cell)) <= _CELLS[name]
        else f"{text[: _CELLS[name] - 1]}…"
        for name, cell in cells.items()
        if cell is not None
    }


def _printable(cell: Any) -> str:
    """Replace what no JSON can hold, as half of an emoji that was cut in two."""
    return str(cell).encode(errors="replace").decode()


def _read_row(row: Any) -> GivenFigure:
    if not isinstance(row, dict):
        raise _NoDataError("not a figure: give its metric, period and value")
    try:
        return GivenFigure.model_validate(row)
    except ValidationError as error:
        problems = error.errors(include_url=False, include_input=False, include_context=False)
    raise _NoDataError("; ".join(_problems(problems)))


def _problems(problems: Iterable[Any]) -> Iterator[str]:
    """Say what is wrong with a row, without repeating it."""
    for problem in problems:
        name = _printable(problem["loc"][0])[:30]
        match problem["type"]:
            case "missing":
                yield f"`{name}` is missing"
            case "extra_forbidden":
                yield f"there is no field `{name}`"
            case "string_too_long":
                yield f"`{name}` is over {GivenFigure.model_fields[name].metadata[0].max_length}"
            case "literal_error":
                yield f"`{name}` is one of {', '.join(POWERS)}"
            case _:
                yield f"`{name}` must be text, as written"
