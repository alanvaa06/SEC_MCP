"""A company's figures over time, from XBRL: metrics and concept histories."""

from collections.abc import Collection, Mapping, Sequence
from typing import Annotated, Any, Literal

from fastmcp import Context
from pydantic import Field

from sec_filings_mcp.errors import InvalidInputError, NotFoundError
from sec_filings_mcp.parse.concept_names import metrics_called
from sec_filings_mcp.parse.facts import CompanyFacts, Concept, Fact, Period, Span
from sec_filings_mcp.parse.figures import (
    Column,
    Financials,
    Frequency,
    MetricSeries,
    ratios,
)
from sec_filings_mcp.parse.metrics import BY_NAME, METRICS, RATIOS, Metric
from sec_filings_mcp.tools.arguments import AsOfArg, CompanyArg, ManyArg, OffsetArg
from sec_filings_mcp.tools.caveats import (
    blank_lately,
    caveats,
    missing,
    scale_slip,
)
from sec_filings_mcp.tools.output import (
    CompanyRef,
    Output,
    Page,
    Table,
    paginate,
    table,
)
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
    names, together = _read_names(metrics)
    chosen, wanted_ratios = _choose_metrics(names)
    loaded = await tools.financials.company_facts(filer.cik, as_of)
    financials = Financials(loaded.facts, original=basis == "original")
    columns = financials.columns(frequency, periods)
    if not columns:
        why = await why_no_periods(context, filer, frequency, as_of, loaded)
        raise NotFoundError(" ".join([why, *untagged(loaded)]))
    series = [financials.series(metric, columns) for metric in chosen]
    shown = [s for s in series if any(s.figures)]
    behind = [financials.series(BY_NAME[name], columns) for name in inputs_of(wanted_ratios)]
    main = [_main_source(shown or behind, number) for number in range(len(columns))]
    values = [
        [s.metric.name, s.unit, *(round(f.value, 6) if f else None for f in s.figures)]
        for s in shown
    ]
    concepts = {s.metric.name: concepts_used(s, columns) for s in shown if any(s.figures)}
    figures = {one.metric.name: one.figures for one in behind}
    without: list[str] = []
    for name in wanted_ratios:
        row = [
            ratios({metric: of[number] for metric, of in figures.items()}).get(name)
            for number in range(len(columns))
        ]
        if any(value is not None for value in row):
            values.append([name, "ratio", *row])
            concepts[name] = RATIOS[name][0]
        else:
            lacking = [metric for metric in inputs_of([name]) if not any(figures[metric])]
            without.append(f"{name} ({', '.join(lacking) or 'inputs of the same period'})")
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
            *caveats(financials, shown, columns),
            *await not_on_statement(context, filer.cik, loaded, financials, shown, columns),
            *together,
            *missing(financials, chosen, names, columns),
            *([f"Ratios without what they need: {', '.join(without)}."] if without else []),
            *([] if loaded.untagged else blank_lately(financials, shown, columns[0])),
            *(other_currency(loaded.facts) if len(columns) < periods else ()),
            *loading_notes(loaded),
            *from_predecessor(loaded, [fact.source.filed for fact in main if fact]),
            *(
                filter(None, [await tools.companies.succession_note(filer.cik)])
                if len(columns) < periods and not loaded.predecessor
                else ()
            ),
        ],
    )


def _read_names(asked: Sequence[str]) -> tuple[list[str], list[str]]:
    """Return the groups and metrics that the names mean, and what to say of those it has not."""
    names: list[str] = []
    together, unknown = [], []
    for name in asked or ["key"]:
        group = name.strip().lower().replace(" ", "_")
        meant = (group,) if group in _GROUPS else metrics_called(name)
        names.extend(meant)
        if not meant:
            unknown.append(repr(name))
        elif len(meant) > 1:
            together.append(f"{name!r} is not a metric: see {', '.join(meant)}.")
    if unknown:
        raise InvalidInputError(
            f"No metric {', '.join(unknown)}. Groups: {', '.join(_GROUPS)}. "
            f"Metrics: {', '.join(BY_NAME)}. Ratios: {', '.join(RATIOS)}. For any other XBRL "
            "concept, use get_concept_history."
        )
    return names, together


def _choose_metrics(wanted: Collection[str]) -> tuple[list[Metric], list[str]]:
    chosen = [
        metric
        for metric in METRICS
        if metric.name in wanted
        or {*metric.groups} & {*wanted}
        or "all" in wanted
        or (metric.key and "key" in wanted)
    ]
    every = {"ratios", "all"} & {*wanted}
    return chosen, [name for name in RATIOS if every or name in wanted]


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
            split = restated_for_split(financials, one.metric, figure)
            if figure.first and not split:
                restated.append(
                    {
                        "metric": one.metric.name,
                        "period": column.label,
                        "why": "wrong scale" if scale_slip(figure) else "restated",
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
                    else how_computed(one.metric, column, figure)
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


_NO_VERSIONS = "The company reports this concept, but nothing fits span, restated_only and as_of."
_NO_LONGER_USED = (
    "The company no longer reports this concept. Pass words, such as 'revenue', to find the one it "
    "uses now."
)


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
                [newest_value(match) for match in matches],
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
            *([] if facts.is_in_use(found) else [_NO_LONGER_USED]),
            *_split_notes(facts, chosen, shown),
            *from_predecessor(loaded, [row["filed"] for row in shown]),
            *loading_notes(loaded),
        ],
    )


def newest_value(concept: Concept) -> dict[str, Any]:
    """Describe a concept by the last value the company gave for it, in its most used unit."""
    unit = max(concept.units, key=lambda name: len(concept.units[name]))
    versions = concept.versions(unit)
    if not versions:
        return {"concept": concept.qualified, "label": concept.label, "unit": unit}
    newest = max(versions, key=lambda period: (period.end, period.days))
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
