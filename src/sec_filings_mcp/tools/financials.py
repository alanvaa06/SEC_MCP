"""Financial data from XBRL: metrics, concept histories, statements and breakdowns."""

import re
from collections.abc import Sequence
from datetime import date
from typing import Annotated, Any, Literal

from fastmcp import Context
from pydantic import Field

from sec_filings_mcp.edgar.financials import LoadedFacts
from sec_filings_mcp.errors import InvalidInputError, NotFoundError
from sec_filings_mcp.parse.facts import CompanyFacts, Concept, Fact, Period, Span
from sec_filings_mcp.parse.instance import InstanceFact, readable_name
from sec_filings_mcp.parse.metrics import (
    BY_NAME,
    METRICS,
    RATIOS,
    Column,
    Figure,
    Financials,
    Frequency,
    Kind,
    Metric,
    MetricSeries,
    ratios,
)
from sec_filings_mcp.parse.reports import Report, ReportEntry, StatementName, find_statement
from sec_filings_mcp.tools.arguments import AsOfArg, CompanyArg, FilingArg, OffsetArg
from sec_filings_mcp.tools.output import (
    CompanyRef,
    FilingSource,
    Output,
    Page,
    Table,
    paginate,
    table,
)
from sec_filings_mcp.tools.registry import Toolset, services

toolset = Toolset()

_GROUPS = ("key", "income", "balance", "cash_flow", "industry", "ratios", "all")
_STANDARD = frozenset({"us-gaap", "ifrs-full", "dei", "srt", "invest", "ecd", "ffd", "country"})
_STATEMENTS: dict[StatementName, tuple[set[str], ...]] = {
    "income": ({"income"}, {"operations"}, {"earnings"}, {"profit", "and", "loss"}),
    "balance": ({"balance"}, {"financial", "position"}),
    "cash_flow": ({"cash", "flow"}, {"cash", "flows"}),
    "comprehensive_income": ({"comprehensive", "income"},),
    "equity": ({"equity"}, {"shareholders", "equity"}, {"stockholders", "equity"}),
}
_FILLER = {"statement", "statements", "sheet", "sheets", "consolidated", "of", "the", "s"}


class FinancialsResult(Output):
    """Metrics by period."""

    company: CompanyRef
    currency: str
    periods: Table = Field(description="Each column's dates and the filing its values are from.")
    values: Table = Field(description="In units of the currency; ratios as fractions.")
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
        list[str],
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
    loaded = await tools.financials.company_facts(filer.cik)
    financials = Financials(loaded.facts, as_of, original=basis == "original")
    columns = financials.columns(frequency, periods)
    if not columns:
        raise NotFoundError(
            await _why_no_periods(context, filer.cik, frequency, as_of, loaded.facts)
        )
    series = [financials.series(metric, columns) for metric in chosen]
    # Leave out what this company never reports, unless it was asked for by name.
    shown = [s for s in series if any(s.figures) or s.metric.name in metrics]
    main = [_main_source(shown, number) for number in range(len(columns))]
    values = [[s.metric.name, *(_number(f.value) if f else None for f in s.figures)] for s in shown]
    concepts = {s.metric.name: _concepts_used(s, columns) for s in shown if any(s.figures)}
    if with_ratios:
        inputs = {m.name: financials.series(m, columns).figures for m in METRICS}
        for name, (formula, _) in RATIOS.items():
            row = [
                ratios({metric: figures[number] for metric, figures in inputs.items()}).get(name)
                for number in range(len(columns))
            ]
            if any(value is not None for value in row):
                values.append([name, *row])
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
        values=Table(columns=["metric", *(column.label for column in columns)], rows=values),
        concepts=concepts,
        differences=_differences(shown, columns, main),
        warnings=[
            *_scale_warnings(financials, columns),
            *_missing(shown, columns),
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
    series: Sequence[MetricSeries], columns: Sequence[Column], main: Sequence[Fact | None]
) -> Table | None:
    """List the values that are not simply what the period's own filing says."""
    restated: list[dict[str, Any]] = []
    others: dict[tuple[str, str, Any, Any], list[str]] = {}
    for one in series:
        for column, figure, source in zip(columns, one.figures, main, strict=True):
            if figure is None or source is None:
                continue
            newest = max((term.fact for term in figure.terms), key=lambda f: f.source.filed).source
            elsewhere = newest.accession != source.source.accession
            accession = newest.accession if elsewhere else None
            filed = newest.filed if elsewhere else None
            if figure.first:
                restated.append(
                    {
                        "metric": one.metric.name,
                        "period": column.label,
                        "why": "restated",
                        "accession": accession,
                        "filed": filed,
                        "first_reported": _number(figure.first.value),
                        "first_accession": figure.first.source.accession,
                    }
                )
            elif elsewhere or not figure.is_reported:
                why = (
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


def _how_computed(metric: Metric, column: Column, figure: Figure) -> str:
    restated = "; the part subtracted was restated later: check it" if figure.mixes_restated else ""
    if metric.kind is Kind.FLOW and column.span is Span.QUARTER and len(figure.terms) > 1:
        return f"computed: year to date minus the year to date a quarter earlier{restated}"
    if metric.kind is Kind.FLOW and column.is_trailing and len(figure.terms) > 1:
        return "computed: last fiscal year plus this year to date minus last year to date"
    return "computed: see concepts"


def _scale_warnings(financials: Financials, columns: Sequence[Column]) -> list[str]:
    """Catch filings that tag share counts or income in the wrong scale."""
    for column in columns:
        income = financials.figure(BY_NAME["net_income"], column)
        shares = financials.figure(BY_NAME["shares_diluted"], column)
        earnings = financials.figure(BY_NAME["eps_diluted"], column)
        if not (income and shares and earnings and shares.value and earnings.value):
            continue
        ratio = abs(income.value / shares.value / earnings.value)
        for power in (1e3, 1e6):
            if 0.5 < ratio / power < 2:
                return [
                    f"The company tagged its share counts divided by {power:,.0f}: net income per "
                    f"share only matches EPS after multiplying them. They are shown as filed."
                ]
    return []


def _missing(series: Sequence[MetricSeries], columns: Sequence[Column]) -> list[str]:
    absent = [s.metric.name for s in series if not any(s.figures)]
    notes = []
    if absent:
        notes.append(
            f"Not reported under a standard concept: {', '.join(absent)}. The company may use one "
            "of its own: see get_statement."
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


def _loading_notes(loaded: LoadedFacts) -> list[str]:
    if not loaded.added:
        return []
    names = ", ".join(f"{filing.form} {filing.accession}" for filing in loaded.added)
    return [f"The SEC's company facts lack these reports; they were read directly: {names}."]


async def _why_no_periods(
    context: Context, cik: str, frequency: Frequency, as_of: date | None, facts: CompanyFacts
) -> str:
    if as_of:
        return f"Nothing this company had filed in XBRL by {as_of} covers such a period."
    if frequency != "annual" and Financials(facts).columns("annual", 1):
        return (
            "This company has no quarterly XBRL data: foreign filers of 20-F and 40-F only tag "
            "annual reports. Use frequency='annual', or read its 6-K filings."
        )
    if frequency == "annual" and Financials(facts).columns("quarterly", 1):
        return (
            "This company has not filed an annual report with XBRL yet. Use frequency='quarterly'."
        )
    note = await services(context).companies.succession_note(cik)
    return note or "This company has XBRL data but no income or cash flow figures in it."


def _number(value: float) -> float | int:
    return int(value) if value == int(value) else round(value, 6)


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
        str | None, Field(description="Such as USD or USD/shares. Default: the most used.")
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
    loaded = await tools.financials.company_facts(filer.cik)
    facts = loaded.facts
    found = facts.concept(concept)
    if found is None:
        matches = facts.search(concept, 25)
        if not matches:
            raise NotFoundError(
                f"{filer.name} reports no concept like {concept!r}. Try fewer or other words, or "
                "see the names its statements use with get_statement."
            )
        return ConceptHistory(
            company=CompanyRef.of(filer),
            matches=table(
                ("concept", "label", "unit", "latest_end", "latest_value", "periods"),
                [_summary(match) for match in matches],
            ),
        )
    units = sorted(found.units, key=lambda name: len(found.units[name]), reverse=True)
    if unit and unit not in units:
        raise InvalidInputError(f"{found.qualified} is not in {unit}. It has: {', '.join(units)}.")
    chosen = unit or units[0]
    versions = found.versions(chosen, as_of)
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
        warnings=_loading_notes(loaded),
    )


def _summary(concept: Concept) -> dict[str, Any]:
    unit = max(concept.units, key=lambda name: len(concept.units[name]))
    versions = concept.versions(unit)
    if not versions:
        return {"concept": concept.qualified, "label": concept.label, "unit": unit}
    newest = max(versions)
    return {
        "concept": concept.qualified,
        "label": concept.label,
        "unit": unit,
        "latest_end": newest.end,
        "latest_value": _number(versions[newest][-1].value),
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
                    "value": _number(fact.value),
                    "version": number,
                    "accession": fact.source.accession,
                    "form": fact.source.form,
                    "filed": fact.source.filed,
                }
            )
    return rows


def _period_name(facts: CompanyFacts, period: Period) -> str | None:
    """Return the fiscal name of a period, when it is one the company closes its books on."""
    label = facts.label(period.end)
    if label is None or period.span is Span.OTHER:
        return None
    if period.span is Span.YEAR:
        return str(label) if label.quarter is None else f"12 months to {label}"
    if period.span is Span.QUARTER and label.quarter is None:
        return f"Q4 {label}"
    if period.span in {Span.HALF, Span.NINE_MONTHS}:
        return f"YTD {label}"
    return str(label)


class StatementResult(Output):
    """A statement or note table as filed."""

    filing: FilingSource
    title: str | None = None
    currency: str | None = None
    values: Table | None = Field(
        default=None,
        description="Line items in the filing's order; numbers in units, not thousands or "
        "millions. A row with only a line name is a heading.",
    )
    own_concepts: list[str] = Field(
        default_factory=list, description="Concepts this company invented: not comparable."
    )
    reports: Table | None = Field(default=None, description="Pass a number as `report`.")
    page: Page | None = None


@toolset.tool("Get statement")
async def get_statement(
    context: Context,
    filing: FilingArg,
    report: Annotated[
        str,
        Field(
            description="income, balance, cash_flow, comprehensive_income or equity; 'list' for "
            "everything the filing tags, notes included; or a number or title from that list.",
            max_length=200,
        ),
    ] = "income",
    offset: OffsetArg = 0,
    limit: Annotated[int, Field(ge=1, le=200)] = 70,
) -> StatementResult:
    """Get a financial statement or a table of the notes exactly as the company filed it.

    Every line item with its label, XBRL concept and value, custom concepts included: debt
    maturities, leases, tax, share-based pay, revenue by product. Works for 10-K, 10-Q, 20-F and
    some 8-K filings since 2009. For the same metrics over many periods, use get_financials.
    """
    tools = services(context)
    opened = await tools.filings.open(filing)
    entries = await tools.financials.reports(opened)
    if report.strip().lower() == "list":
        shown, page = paginate(entries, offset, limit)
        return StatementResult(
            filing=FilingSource.of(opened),
            reports=table(
                ("report", "kind", "title"),
                [{"report": e.number, "kind": e.category, "title": e.title} for e in shown],
            ),
            page=page,
        )
    entry = _choose_report(entries, report)
    content = await tools.financials.report(opened, entry)
    rows, page = paginate(content.rows, offset, limit)
    return StatementResult(
        filing=FilingSource.of(opened),
        title=content.title or entry.title,
        currency=content.currency,
        values=Table(
            columns=["line", "concept", *content.columns],
            rows=[
                [row.label] if row.is_heading else [row.label, _short(row.concept), *row.values]
                for row in rows
            ],
        ),
        own_concepts=_own_concepts(content),
        page=page if page.next_offset else None,
    )


def _short(concept: str) -> str:
    return concept.removeprefix("us-gaap:")


def _own_concepts(content: Report) -> list[str]:
    names = {
        row.concept
        for row in content.rows
        if ":" in row.concept
        and not row.is_heading
        and row.concept.partition(":")[0] not in _STANDARD
    }
    return sorted(names)


def _statement_name(text: str) -> StatementName | None:
    """Recognize a statement by the names people use, such as "balance sheet"."""
    words = set(re.findall(r"[a-z]+", text.lower())) - _FILLER
    return next((name for name, known in _STATEMENTS.items() if words in known), None)


def _choose_report(entries: Sequence[ReportEntry], wanted: str) -> ReportEntry:
    text = wanted.strip()
    if name := _statement_name(text):
        if found := find_statement(entries, name):
            return found
        statements = "; ".join(
            f"{e.number} {e.title}" for e in entries if e.category == "statement"
        )
        raise NotFoundError(
            f"This filing has no {name} statement under that name. Its statements are: "
            f"{statements or 'none'}. Pass a number, or report='list' for the notes too."
        )
    if text.isdigit():
        matches = [entry for entry in entries if entry.number == int(text)]
    else:
        words = text.lower().split()
        matches = [e for e in entries if all(word in e.title.lower() for word in words)]
    exact = [entry for entry in matches if entry.title.lower() == text.lower()]
    if len(exact or matches) == 1:
        return (exact or matches)[0]
    if matches:
        options = "; ".join(f"{e.number} {e.title}" for e in matches[:20])
        raise InvalidInputError(f"{wanted!r} fits several reports. Pass a number: {options}.")
    raise NotFoundError(f"No report {wanted!r} in this filing. See report='list'.")


class Breakdown(Output):
    """Values of a filing split by segment, region, product or any other dimension."""

    filing: FilingSource
    unit: str | None = None
    values: Table | None = Field(
        default=None, description="One row per member and one column per period; numbers in units."
    )
    axes: Table | None = Field(
        default=None, description="Ways this filing splits its figures: pass one as `axis`."
    )
    page: Page | None = None
    warnings: list[str] = Field(default_factory=list)


@toolset.tool("Get breakdown")
async def get_breakdown(
    context: Context,
    filing: FilingArg,
    axis: Annotated[
        str | None,
        Field(
            description="Dimension to split by, such as segments, geography, product, or a name "
            "from `axes`. Omit to list the filing's axes.",
            max_length=200,
        ),
    ] = None,
    concept: Annotated[
        str | None,
        Field(
            description="Only this concept or metric: revenue, operating_income, "
            "us-gaap:Goodwill. Default: every concept on the axis.",
            max_length=200,
        ),
    ] = None,
    offset: OffsetArg = 0,
    limit: Annotated[int, Field(ge=1, le=200)] = 60,
) -> Breakdown:
    """Get a filing's figures by business segment, region, product, customer or other dimension.

    Without `axis` it lists the axes the filing uses with their members. Only one filing is read,
    so earlier periods are those it repeats for comparison. For company totals, use
    get_financials.
    """
    tools = services(context)
    opened = await tools.filings.open(filing)
    facts = await tools.financials.instance(opened)
    labels = await tools.financials.labels(opened)
    source = FilingSource.of(opened)
    split = [
        fact for fact in facts if fact.dimensions and fact.unit and not isinstance(fact.value, str)
    ]
    if axis is None:
        shown, page = paginate(_axes(split, labels), offset, limit)
        return Breakdown(
            filing=source,
            axes=table(("axis", "facts", "members", "main_concepts"), shown),
            page=page,
        )
    name = _choose_axis(split, axis)
    chosen = _on_axis(split, name)
    if concept:
        wanted = _concept_names(concept)
        chosen = [f for f in chosen if f.concept.lower() in wanted] or [
            f for f in chosen if f.concept.rpartition(":")[2].lower() in wanted
        ]
        if not chosen:
            available = sorted({_short(f.concept) for f in _on_axis(split, name)})
            raise NotFoundError(
                f"{concept!r} is not split by {name}. These are: {', '.join(available[:40])}."
            )
    rows, columns = _breakdown_rows(chosen, name, labels, facts)
    shown, page = paginate(rows, offset, limit)
    units = {row["unit"] for row in rows}
    return Breakdown(
        filing=source,
        unit=units.pop() if len(units) == 1 else None,
        values=table(
            ("concept", *(["unit"] if units else []), "member", "also_by", *columns), shown
        ),
        page=page,
    )


_AXIS_NAMES = {
    "segment": ("us-gaap:StatementBusinessSegmentsAxis", "ifrs-full:SegmentsAxis"),
    "business": ("us-gaap:StatementBusinessSegmentsAxis", "ifrs-full:SegmentsAxis"),
    "geograph": ("srt:StatementGeographicalAxis", "ifrs-full:GeographicalAreasAxis"),
    "region": ("srt:StatementGeographicalAxis", "ifrs-full:GeographicalAreasAxis"),
    "countr": ("srt:StatementGeographicalAxis", "ifrs-full:GeographicalAreasAxis"),
    "product": ("srt:ProductOrServiceAxis", "ifrs-full:ProductsAndServicesAxis"),
    "service": ("srt:ProductOrServiceAxis", "ifrs-full:ProductsAndServicesAxis"),
    "customer": ("srt:MajorCustomersAxis", "ifrs-full:MajorCustomersAxis"),
}
_CONSOLIDATION = ("ConsolidationItemsAxis", "SegmentConsolidationItemsAxis")


def _choose_axis(facts: Sequence[InstanceFact], wanted: str) -> str:
    available = {axis for fact in facts for axis, _ in fact.dimensions}
    text = wanted.strip().lower()
    for axis in available:
        if text in {axis.lower(), axis.rpartition(":")[2].lower()}:
            return axis
    for word, names in _AXIS_NAMES.items():
        if word in text:
            for name in names:
                if name in available:
                    return name
    letters = text.replace(" ", "")
    matches = sorted(axis for axis in available if letters in axis.lower())
    if len(matches) == 1:
        return matches[0]
    raise NotFoundError(
        f"This filing has no single axis for {wanted!r}. It has: "
        f"{', '.join(matches or sorted(available)[:40]) or 'none'}."
    )


def _on_axis(facts: Sequence[InstanceFact], axis: str) -> list[InstanceFact]:
    return [fact for fact in facts if any(name == axis for name, _ in fact.dimensions)]


def _concept_names(wanted: str) -> set[str]:
    text = wanted.strip().lower()
    metric = BY_NAME.get(text.replace(" ", "_"))
    names = metric.concepts if metric else (text,)
    return {(name if ":" in name else f"us-gaap:{name}").lower() for name in names} | {
        name.rpartition(":")[2].lower() for name in names
    }


def _axes(facts: Sequence[InstanceFact], labels: dict[str, str]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    members: dict[str, dict[str, int]] = {}
    concepts: dict[str, dict[str, int]] = {}
    for fact in facts:
        for axis, member in fact.dimensions:
            counts[axis] = counts.get(axis, 0) + 1
            of_axis = members.setdefault(axis, {})
            of_axis[member] = of_axis.get(member, 0) + 1
            used = concepts.setdefault(axis, {})
            used[fact.concept] = used.get(fact.concept, 0) + 1
    rows = []
    for axis in sorted(counts, key=lambda name: counts[name], reverse=True):
        by_use = sorted(members[axis], key=lambda name: members[axis][name], reverse=True)
        names = [readable_name(member, labels) for member in by_use[:8]]
        more = f" and {len(by_use) - 8} more" if len(by_use) > 8 else ""
        common = sorted(concepts[axis], key=lambda name: concepts[axis][name], reverse=True)
        rows.append(
            {
                "axis": axis,
                "facts": counts[axis],
                "members": "; ".join(names) + more,
                "main_concepts": ", ".join(_short(name) for name in common[:4]),
            }
        )
    return rows


def _breakdown_rows(
    chosen: Sequence[InstanceFact],
    axis: str,
    labels: dict[str, str],
    facts: Sequence[InstanceFact],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Lay values out by concept and member, with the undivided total last."""
    concepts = dict.fromkeys(fact.concept for fact in chosen)
    totals = [f for f in facts if f.concept in concepts and not f.dimensions and f.unit]
    periods = sorted({fact.period for fact in chosen}, key=lambda p: (p.end, -p.days), reverse=True)
    names = {period: _span_name(period) for period in periods}
    order = {concept: number for number, concept in enumerate(concepts)}
    rows: dict[tuple[str, str, str], dict[str, Any]] = {}
    for fact in chosen:
        member = next(value for name, value in fact.dimensions if name == axis)
        others = "; ".join(
            readable_name(value, labels)
            for name, value in fact.dimensions
            if name != axis and not name.endswith(_CONSOLIDATION)
        )
        extra = "; ".join(
            readable_name(value, labels)
            for name, value in fact.dimensions
            if name.endswith(_CONSOLIDATION)
            and not value.endswith(("OperatingSegmentsMember", "ReportableSegmentsMember"))
        )
        also = "; ".join(part for part in (others, extra) if part)
        row = rows.setdefault(
            (fact.concept, member, also),
            {
                "concept": _short(fact.concept),
                "member": readable_name(member, labels),
                "also_by": also or None,
                "unit": fact.unit,
            },
        )
        row[names[fact.period]] = _number(float(fact.value))
    for fact in totals:
        if fact.period in names:
            row = rows.setdefault(
                (fact.concept, "\uffff", ""),
                {"concept": _short(fact.concept), "member": "(total)", "unit": fact.unit},
            )
            row.setdefault(names[fact.period], _number(float(fact.value)))
    ordered = sorted(rows, key=lambda key: (order[key[0]], key[2] != "", key[1] == "\uffff"))
    return [rows[key] for key in ordered], list(names.values())


def _span_name(period: Period) -> str:
    if period.start is None:
        return f"at {period.end}"
    months = round(period.days / 30.44)
    return f"{months}m to {period.end}"
