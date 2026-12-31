"""A company's figures over time, from XBRL: metrics and concept histories."""

import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Annotated, Any, Literal

from fastmcp import Context
from pydantic import Field

from sec_filings_mcp.edgar.companies import Company
from sec_filings_mcp.edgar.financials import LoadedFacts, not_told_apart
from sec_filings_mcp.errors import InvalidInputError, NotFoundError
from sec_filings_mcp.parse.facts import CompanyFacts, Concept, Fact, Period, Span
from sec_filings_mcp.parse.figures import (
    Column,
    Figure,
    Financials,
    Frequency,
    MetricSeries,
    ratios,
)
from sec_filings_mcp.parse.metrics import BY_NAME, METRICS, RATIOS, Kind, Metric
from sec_filings_mcp.parse.splits import Split
from sec_filings_mcp.parse.submissions import Filing
from sec_filings_mcp.tools.arguments import AsOfArg, CompanyArg, ManyArg, OffsetArg
from sec_filings_mcp.tools.output import (
    CompanyRef,
    Output,
    Page,
    Table,
    paginate,
    table,
)
from sec_filings_mcp.tools.registry import Toolset, services

toolset = Toolset()

_GROUPS = ("key", "income", "balance", "cash_flow", "industry", "ratios", "all")


class FinancialsResult(Output):
    """Metrics by period."""

    company: CompanyRef
    currency: str
    periods: Table = Field(description="Each column's dates and the filing its values are from.")
    values: Table = Field(description="Whole units, not thousands; ratios as fractions.")
    concepts: dict[str, str] = Field(description="The XBRL concept or sum behind each metric.")
    differences: Table | None = Field(
        default=None,
        description="Values not taken as they stand from the period's own filing: restated, "
        "computed, or from another filing.",
    )
    warnings: list[str] = Field(default_factory=list)


@toolset.tool("Get financials")
async def get_financials(
    context: Context,
    company: CompanyArg,
    metrics: Annotated[
        ManyArg,
        Field(
            description="Groups: key, income, balance, cash_flow, industry (banks, insurers), "
            "ratios, all. Or single metrics, such as revenue, eps_diluted, free_cash_flow, "
            "long_term_debt.",
            max_length=60,
        ),
    ] = ["key"],  # noqa: B006
    frequency: Annotated[
        Frequency, Field(description="ttm: the twelve months up to each quarter end.")
    ] = "annual",
    periods: Annotated[int, Field(description="How many, newest first.", ge=1, le=20)] = 4,
    basis: Annotated[
        Literal["latest", "original"],
        Field(
            description="latest: as last restated. original: as first reported in the period's "
            "own filing."
        ),
    ] = "latest",
    as_of: AsOfArg = None,
) -> FinancialsResult:
    """Get a company's revenue, earnings, cash flow, balance sheet and ratios over time.

    About 60 metrics with the same meaning across companies, each with the XBRL concept behind it.
    For figures as the company presents them, use get_statement. For segments or regions, use
    get_breakdown. For any other concept or its restatements, use get_concept_history. To compare
    companies, use screen_companies.
    """
    tools = services(context)
    filer = await tools.companies.resolve(company)
    chosen, with_ratios = _choose_metrics(metrics)
    loaded = await tools.financials.company_facts(filer.cik, as_of)
    financials = Financials(loaded.facts, original=basis == "original")
    columns = financials.columns(frequency, periods)
    if not columns:
        why = await _why_no_periods(context, filer, frequency, as_of, loaded)
        raise NotFoundError(" ".join([why, *_untagged(loaded)]))
    series = [financials.series(metric, columns) for metric in chosen]
    shown = [s for s in series if any(s.figures)]
    absent = [
        s.metric.name for s in series
        if (s.metric.key or s.metric.name in metrics)
        and not any(s.figures)
        and not any((s.metric.name, column.label) in financials.gaps for column in columns)
    ]  # fmt: skip
    main = [_main_source(shown, number) for number in range(len(columns))]
    values = [
        [s.metric.name, s.unit, *(round(f.value, 6) if f else None for f in s.figures)]
        for s in shown
    ]
    concepts = {s.metric.name: _concepts_used(s, columns) for s in shown if any(s.figures)}
    if with_ratios:
        inputs = {m.name: financials.series(m, columns).figures for m in METRICS}
        for name, (formula, _) in RATIOS.items():
            row = [
                ratios({metric: figures[number] for metric, figures in inputs.items()}).get(name)
                for number in range(len(columns))
            ]
            if any(value is not None for value in row):
                values.append([name, "ratio", *row])
                concepts[name] = formula
    return FinancialsResult(
        company=CompanyRef.of(filer),
        currency=financials.currency,
        periods=table(
            ("period", "start", "end", "accession", "form", "filed"),
            [
                {
                    "period": column.label,
                    "start": column.start,
                    "end": column.end,
                    "accession": fact.source.accession if fact else None,
                    "form": fact.source.form if fact else None,
                    "filed": fact.source.filed if fact else None,
                }
                for column, fact in zip(columns, main, strict=True)
            ],
        ),
        values=Table(
            columns=["metric", "unit", *(column.label for column in columns)], rows=values
        ),
        concepts=concepts,
        differences=_differences(financials, shown, columns, main),
        warnings=[
            *scale_warnings(financials, shown, columns),
            *_missing(shown, absent, columns),
            *_not_computed(financials, chosen),
            *([] if loaded.untagged else _blank_lately(financials, shown, columns[0])),
            *_before_splits(financials, shown, columns),
            *_changed_years(columns),
            *(_other_currency(loaded.facts) if len(columns) < periods else ()),
            *_loading_notes(loaded),
            *filter(None, [await tools.companies.succession_note(filer.cik)]),
        ],
    )


def _choose_metrics(names: Sequence[str]) -> tuple[list[Metric], bool]:
    wanted = [name.strip().lower().replace(" ", "_") for name in names] or ["key"]
    unknown = [
        name
        for name in wanted
        if name not in BY_NAME and name not in RATIOS and name not in _GROUPS
    ]
    if unknown:
        raise InvalidInputError(
            f"No metric {', '.join(unknown)}. Groups: {', '.join(_GROUPS)}. "
            f"Metrics: {', '.join(BY_NAME)}. Ratios: {', '.join(RATIOS)}. For any other XBRL "
            "concept, use get_concept_history."
        )
    chosen = [
        metric
        for metric in METRICS
        if metric.name in wanted
        or metric.group in wanted
        or "all" in wanted
        or (metric.key and "key" in wanted)
    ]
    return chosen, bool({"ratios", "all", *RATIOS} & set(wanted))


def _main_source(series: Sequence[MetricSeries], number: int) -> Fact | None:
    """Return a fact from the filing that most values of a column come from."""
    counts: dict[str, int] = {}
    facts: dict[str, Fact] = {}
    for one in series:
        if figure := one.figures[number]:
            fact = figure.terms[0].fact
            counts[fact.source.accession] = counts.get(fact.source.accession, 0) + 1
            facts[fact.source.accession] = fact
    return facts[max(counts, key=lambda accession: counts[accession])] if counts else None


def _concepts_used(series: MetricSeries, columns: Sequence[Column]) -> str:
    """Name the concept behind a metric, period by period where it changed."""
    spans: list[tuple[str, str]] = []
    for column, figure in zip(columns, series.figures, strict=True):
        if figure and (not spans or spans[-1][0] != figure.basis):
            spans.append((figure.basis, column.label))
    if len(spans) == 1:
        return spans[0][0]
    return "; ".join(f"from {label} back: {basis}" for basis, label in spans)


def _differences(
    financials: Financials,
    series: Sequence[MetricSeries],
    columns: Sequence[Column],
    main: Sequence[Fact | None],
) -> Table | None:
    """List the values that are not simply what the period's own filing says."""
    restated: list[dict[str, Any]] = []
    others: dict[tuple[str, str, Any, Any], list[str]] = {}
    for one in series:
        for column, figure, source in zip(columns, one.figures, main, strict=True):
            if figure is None or source is None:
                continue
            newest = figure.newest
            elsewhere = newest.accession != source.source.accession
            accession = newest.accession if elsewhere else None
            filed = newest.filed if elsewhere else None
            split = _restated_for_split(financials, one.metric, figure)
            if figure.first and not split:
                restated.append(
                    {
                        "metric": one.metric.name,
                        "period": column.label,
                        "why": "restated",
                        "accession": accession,
                        "filed": filed,
                        "first_reported": round(figure.first.value, 6),
                        "first_accession": figure.first.source.accession,
                    }
                )
            elif split or elsewhere or not figure.is_reported:
                why = split or (
                    "from another filing"
                    if figure.is_reported
                    else _how_computed(one.metric, column, figure)
                )
                key = (one.metric.name, why, accession, filed)
                others.setdefault(key, []).append(column.label)
    grouped: dict[tuple[str, str, Any, Any], list[str]] = {}
    for (metric, why, accession, filed), periods in others.items():
        grouped.setdefault((", ".join(periods), why, accession, filed), []).append(metric)
    rows = restated + [
        {
            "metric": ", ".join(metrics),
            "period": periods,
            "why": why,
            "accession": accession,
            "filed": filed,
        }
        for (periods, why, accession, filed), metrics in grouped.items()
    ]
    names = ("metric", "period", "why", "accession", "filed", "first_reported", "first_accession")
    return table(names, rows) if rows else None


def _restated_for_split(financials: Financials, metric: Metric, figure: Figure) -> str | None:
    """Recognize the changes that a stock split alone explains."""
    if figure.first is None or metric.unit == "currency":
        return None
    since, by_now = figure.first, figure.terms[0].fact
    splits = [s for s in financials.splits_since(since) if s.first_after <= by_now.source.filed]
    ratio = math.prod(split.ratio for split in splits)
    expected = since.value * ratio if metric.unit == "shares" else since.value / ratio
    if not splits or abs(figure.value - expected) > max(0.011, 0.01 * abs(expected)):
        return None
    return f"restated for the {' and '.join(split.name for split in splits)} split"


def _how_computed(metric: Metric, column: Column, figure: Figure) -> str:
    repeats = len({term.concept for term in figure.terms}) < len(figure.terms)
    if metric.kind is Kind.FLOW and column.span is Span.QUARTER and repeats:
        return "computed: year to date minus the year to date a quarter earlier"
    if metric.kind is Kind.FLOW and column.is_trailing and repeats:
        return "computed: last fiscal year plus this year to date minus last year to date"
    return "computed: see concepts"


_LARGE_REVERSE_SPLIT = 0.1


def scale_warnings(
    financials: Financials, shown: Sequence[MetricSeries], columns: Sequence[Column]
) -> list[str]:
    """Catch filings that tag share counts, or figures per share, in the wrong scale."""
    slips: dict[tuple[float, str], list[str]] = {}
    for series in shown:
        if series.unit != "shares":
            continue
        for column, shares in zip(columns, series.figures, strict=True):
            income = financials.figure(BY_NAME["net_income"], column)
            earnings = financials.figure(BY_NAME["eps_diluted"], column)
            if not (income and shares and earnings and shares.value and earnings.value):
                continue
            ratio = abs(income.value / earnings.value / shares.value)
            power = next((p for p in (1e3, 1e6, 1e-3, 1e-6) if 0.5 < ratio / p < 2), None)
            later = financials.splits_since(shares.terms[0].fact)
            # A company may restate the EPS of a year after a reverse split, and not the count.
            if power and all(split.ratio > _LARGE_REVERSE_SPLIT for split in later):
                slips.setdefault((power, series.metric.name), []).append(column.label)
    alike: dict[tuple[float, tuple[str, ...]], list[str]] = {}
    for (power, name), periods in slips.items():
        alike.setdefault((power, tuple(periods)), []).append(name)
    return [
        f"{', '.join(names)} for {', '.join(periods)}: net income divided by EPS gives a count "
        f"{max(power, 1 / power):,.0f} times {'larger' if power > 1 else 'smaller'}, so the filing "
        "tagged one of them in the wrong scale, most likely the count. All are shown as filed."
        for (power, periods), names in alike.items()
    ]


def _missing(
    series: Sequence[MetricSeries], absent: Sequence[str], columns: Sequence[Column]
) -> list[str]:
    notes = []
    if absent:
        notes.append(
            f"Not found under a standard concept for the whole company: {', '.join(absent)}. See "
            "get_statement: it may use a concept of its own, report it by class of share, or not "
            "have it."
        )
    per_share = [
        s.metric.name for s in series if s.metric.kind is Kind.AVERAGE and any(s.figures)
        and not all(s.figures)
    ]  # fmt: skip
    if per_share and columns[0].span is Span.QUARTER:
        notes.append(
            f"No fourth quarter for {', '.join(per_share)}: companies report the full year only, "
            "and per-share figures and averages cannot be subtracted."
        )
    return notes


def _not_computed(financials: Financials, metrics: Sequence[Metric]) -> list[str]:
    names = {metric.name for metric in metrics}
    by_reason: dict[str, dict[str, list[str]]] = {}
    for (metric, period), reason in financials.gaps.items():
        if metric in names:
            by_reason.setdefault(reason, {}).setdefault(period, []).append(metric)
    notes = []
    for reason, by_period in by_reason.items():
        what = "; ".join(f"{', '.join(of)} for {period}" for period, of in by_period.items())
        notes.append(f"Not computed: {what}. Reason: {reason}.")
    return notes


def _blank_lately(
    financials: Financials, series: Sequence[MetricSeries], newest: Column
) -> list[str]:
    """Warn of figures that the newest report does not have but earlier ones do."""
    blank = [
        s.metric.name for s in series
        if s.figures[0] is None and (s.metric.name, newest.label) not in financials.gaps
        and not (s.metric.kind is Kind.AVERAGE and newest.span is Span.QUARTER)
    ]  # fmt: skip
    if not blank:
        return []
    return [
        f"Blank for {newest.label} but not before: {', '.join(blank)}. The company had none, or "
        "used a concept of its own: get_statement shows which."
    ]


def _split_notes(facts: CompanyFacts, unit: str, rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """Say which of the versions count shares as they were before a split."""
    if "shares" not in unit:
        return []
    return [
        f"The company split its stock {split.name}: reports filed before {split.first_after} do "
        "not reflect it."
        for split in Financials(facts).splits
        if any(row["filed"] < split.first_after for row in rows)
    ]


def _before_splits(
    financials: Financials, series: Sequence[MetricSeries], columns: Sequence[Column]
) -> list[str]:
    """Say which figures per share were never restated for a later split."""
    periods: dict[Split, list[str]] = {}
    for number, column in enumerate(columns):
        figures = [one.figures[number] for one in series if one.metric.unit != "currency"]
        missed = [
            split
            for figure in figures
            if figure
            for split in financials.splits_since(figure.terms[0].fact)
        ]
        for split in dict.fromkeys(missed):
            periods.setdefault(split, []).append(column.label)
    return [
        f"{', '.join(labels)}: share counts and figures per share are from before the "
        f"{split.name} split, first reflected in reports from {split.first_after}. To compare, "
        f"multiply those counts by {split.ratio:g} and divide those figures per share by it."
        for split, labels in periods.items()
    ]


def _changed_years(columns: Sequence[Column]) -> list[str]:
    odd = [column.label for column in columns if column.fiscal is None]
    if not odd:
        return []
    return [
        f"The company changed the end of its fiscal year: {', '.join(odd)} belong to a transition "
        "period, not to a fiscal year."
    ]


def _other_currency(facts: CompanyFacts) -> list[str]:
    if facts.former_currency is None:
        return []
    currency, last = facts.former_currency
    return [
        f"The company reported in {currency} before: pass as_of='{last}' for the years up to then."
    ]


def _loading_notes(loaded: LoadedFacts) -> list[str]:
    if not loaded.added:
        return _untagged(loaded)
    names = _named(loaded.added)
    if loaded.reports_with:
        note = (
            f"This company reports jointly with {loaded.reports_with}. These are its own figures, "
            f"from the joint reports {names}. For earlier ones, pass `as_of`."
        )
    else:
        note = f"The SEC's company facts lack these reports; they were read directly: {names}."
    return [note, *_untagged(loaded)]


def _untagged(loaded: LoadedFacts) -> list[str]:
    if not loaded.untagged:
        return []
    return [
        f"Filed without XBRL, so nothing here is from it: {_named(loaded.untagged)}. Read its "
        "statements with read_filing."
    ]


def _named(filings: Iterable[Filing]) -> str:
    return ", ".join(f"{filing.form} {filing.accession}" for filing in filings)


async def _why_no_periods(
    context: Context,
    filer: Company,
    frequency: Frequency,
    as_of: date | None,
    loaded: LoadedFacts,
) -> str:
    facts = loaded.facts
    if loaded.reports_with:
        return not_told_apart(filer.name, loaded.reports_with)
    if frequency != "annual" and Financials(facts).columns("annual", 1):
        return (
            "This company has no quarterly XBRL data: foreign filers of 20-F and 40-F only tag "
            "annual reports. Use frequency='annual', or read its 6-K filings."
        )
    if as_of:
        return f"Nothing this company had filed in XBRL by {as_of} covers such a period."
    note = await services(context).companies.succession_note(filer.cik)
    if frequency != "quarterly" and Financials(facts).columns("quarterly", 1):
        return (
            "This company has not filed enough reports with XBRL to cover twelve months. Use "
            f"frequency='quarterly'. {note or ''}".rstrip()
        )
    return note or (
        "This company has XBRL data but no income or cash flow figures in it. If it is a fund, "
        "get_fund_holdings has its holdings and net assets."
    )


_NO_VERSIONS = "The company reports this concept, but nothing fits span, restated_only and as_of."


class ConceptHistory(Output):
    """Values of one concept, or the concepts that match the words given."""

    company: CompanyRef
    concept: str | None = None
    label: str | None = None
    definition: str | None = None
    unit: str | None = None
    other_units: list[str] = Field(default_factory=list)
    values: Table | None = Field(
        default=None,
        description="`version` 1 is the first report; each later one is a changed value.",
    )
    matches: Table | None = Field(default=None, description="Pass one of these as `concept`.")
    page: Page | None = None
    warnings: list[str] = Field(default_factory=list)


@toolset.tool("Get concept history")
async def get_concept_history(
    context: Context,
    company: CompanyArg,
    concept: Annotated[
        str,
        Field(
            description="XBRL concept (us-gaap:DeferredRevenue), or words to find one "
            "('deferred revenue').",
            min_length=2,
            max_length=200,
        ),
    ],
    span: Annotated[
        Span | None,
        Field(description="Only periods of this length. Default: all the concept has."),
    ] = None,
    unit: Annotated[
        str | None,
        Field(description="Such as USD or USD/shares. Default: the most used.", max_length=150),
    ] = None,
    restated_only: Annotated[
        bool, Field(description="Only periods whose value changed after the first report.")
    ] = False,
    as_of: AsOfArg = None,
    offset: OffsetArg = 0,
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
) -> ConceptHistory:
    """Get every value a company ever reported for one XBRL concept, restatements included.

    Given words instead of a concept, it lists the company's concepts that match. Each value has
    its period, filing and filing date. Use it for items get_financials does not cover, and to see
    what changed between filings. Concepts a company invented are only in get_statement.
    """
    tools = services(context)
    filer = await tools.companies.resolve(company)
    loaded = await tools.financials.company_facts(filer.cik, as_of)
    facts = loaded.facts
    found = facts.concept(concept)
    if found is None:
        matches = facts.search(concept, 25)
        if not matches:
            raise NotFoundError(
                f"{filer.name} reports no concept like {concept!r} for the whole company. Try "
                "fewer or other words. get_statement shows the names its statements use, and "
                "get_breakdown the amounts by segment, product or region."
            )
        return ConceptHistory(
            company=CompanyRef.of(filer),
            matches=table(
                (
                    "concept", "label", "unit", "latest_end", "latest_value", "accession",
                    "filed", "periods",
                ),
                [_summary(match) for match in matches],
            ),
        )  # fmt: skip
    units = sorted(found.units, key=lambda name: len(found.units[name]), reverse=True)
    if unit and unit not in units:
        raise InvalidInputError(f"{found.qualified} is not in {unit}. It has: {', '.join(units)}.")
    chosen = unit or units[0]
    versions = found.versions(chosen)
    rows = _version_rows(facts, versions, span, restated_only=restated_only)
    shown, page = paginate(rows, offset, limit)
    return ConceptHistory(
        company=CompanyRef.of(filer),
        concept=found.qualified,
        label=found.label,
        definition=found.description[:300],
        unit=chosen,
        other_units=[name for name in units if name != chosen],
        values=table(
            ("period", "start", "end", "span", "value", "version", "accession", "form", "filed"),
            shown,
        ),
        page=page,
        warnings=[
            *([] if rows else [_NO_VERSIONS]),
            *_split_notes(facts, chosen, shown),
            *_loading_notes(loaded),
        ],
    )


def _summary(concept: Concept) -> dict[str, Any]:
    unit = max(concept.units, key=lambda name: len(concept.units[name]))
    versions = concept.versions(unit)
    if not versions:
        return {"concept": concept.qualified, "label": concept.label, "unit": unit}
    newest = max(versions)
    latest = versions[newest][-1]
    return {
        "concept": concept.qualified,
        "label": concept.label,
        "unit": unit,
        "latest_end": newest.end,
        "latest_value": latest.value,
        "accession": latest.source.accession,
        "filed": latest.source.filed,
        "periods": len(versions),
    }


def _version_rows(
    facts: CompanyFacts,
    versions: dict[Period, list[Fact]],
    span: Span | None,
    *,
    restated_only: bool,
) -> list[dict[str, Any]]:
    rows = []
    for period in sorted(versions, key=lambda p: (p.end, p.days), reverse=True):
        history = versions[period]
        if (span and period.span is not span) or (restated_only and len(history) == 1):
            continue
        name = _period_name(facts, period)
        for number, fact in reversed(list(enumerate(history, 1))):
            rows.append(
                {
                    "period": name,
                    "start": period.start,
                    "end": period.end,
                    "span": period.span,
                    "value": fact.value,
                    "version": number,
                    "accession": fact.source.accession,
                    "form": fact.source.form,
                    "filed": fact.source.filed,
                }
            )
    return rows


def _period_name(facts: CompanyFacts, period: Period) -> str | None:
    """Return the fiscal name of a period, when it is one the company closes its books on."""
    label = facts.calendar.label(period.end)
    if label is None or period.span is Span.OTHER:
        return None
    if period.span is Span.YEAR:
        return str(label) if label.quarter is None else f"12 months to {label}"
    if period.span is Span.QUARTER and label.quarter is None:
        return f"Q4 {label}"
    if period.span in {Span.HALF, Span.NINE_MONTHS}:
        return f"YTD {label}"
    return str(label)
