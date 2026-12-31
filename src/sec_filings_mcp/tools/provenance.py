"""Where figures come from: the concepts, filings and computations behind them, in words."""

import math
import re
from collections.abc import Iterable, Sequence
from contextlib import suppress
from datetime import date

from fastmcp import Context

from sec_filings_mcp.edgar.companies import Company
from sec_filings_mcp.edgar.financials import LoadedFacts, not_told_apart
from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.facts import CompanyFacts, Span
from sec_filings_mcp.parse.figures import Column, Figure, Financials, Frequency, MetricSeries
from sec_filings_mcp.parse.identifiers import index_url
from sec_filings_mcp.parse.metrics import BY_NAME, RATIOS, Kind, Metric
from sec_filings_mcp.parse.submissions import Filing
from sec_filings_mcp.tools.caveats import is_doubtful_profit
from sec_filings_mcp.tools.registry import services


def inputs_of(names: Iterable[str]) -> list[str]:
    """Return the metrics that ratios are computed from."""
    words = [word for name in names for word in re.findall(r"\w+", RATIOS[name][0])]
    return [word for word in dict.fromkeys(words) if word in BY_NAME]


def concepts_used(series: MetricSeries, columns: Sequence[Column]) -> str:
    """Name the concept behind a metric, period by period where it changed."""
    spans: list[tuple[str, str]] = []
    for column, figure in zip(columns, series.figures, strict=True):
        if figure and (not spans or spans[-1][0] != figure.basis):
            spans.append((figure.basis, column.label))
    if len(spans) == 1:
        return spans[0][0]
    return "; ".join(f"from {label} back: {basis}" for basis, label in spans)


def restated_for_split(financials: Financials, metric: Metric, figure: Figure) -> str | None:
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


def how_computed(metric: Metric, column: Column, figure: Figure) -> str:
    """Say how a value that stands in no filing was put together."""
    repeats = len({term.concept for term in figure.terms}) < len(figure.terms)
    if metric.kind is Kind.FLOW and column.span is Span.QUARTER and repeats:
        return "computed: year to date minus the year to date a quarter earlier"
    if metric.kind is Kind.FLOW and column.is_trailing and repeats:
        return "computed: last fiscal year plus this year to date minus last year to date"
    return "computed: see concepts"


def other_currency(facts: CompanyFacts) -> list[str]:
    """Say how to get the years that a company reported in another currency."""
    if facts.former_currency is None:
        return []
    currency, last = facts.former_currency
    return [
        f"The company reported in {currency} before: pass as_of='{last}' for the years up to then."
    ]


def from_predecessor(loaded: LoadedFacts, filed: Iterable[date]) -> list[str]:
    """Say whose reports the figures from before a reorganization are from."""
    earlier = loaded.predecessor
    if earlier is None or all(day >= earlier.until for day in filed):
        return []
    return [
        f"Figures filed before {earlier.until} are from the reports of {earlier.company.name} "
        f"(CIK {int(earlier.company.cik)}), whose accounts this company carries on."
    ]


def loading_notes(loaded: LoadedFacts) -> list[str]:
    """Name the reports that the SEC's company facts lack, read directly or not at all."""
    if not loaded.added:
        return untagged(loaded)
    names = _named(loaded.added)
    if loaded.reports_with:
        note = (
            f"This company reports jointly with {loaded.reports_with}. These are its own figures, "
            f"from the joint reports {names}. For earlier ones, pass `as_of`."
        )
    else:
        note = f"The SEC's company facts lack these reports; they were read directly: {names}."
    return [note, *untagged(loaded)]


def untagged(loaded: LoadedFacts) -> list[str]:
    """Name the reports without XBRL, which no figure is from."""
    if not loaded.untagged:
        return []
    return [
        f"Filed without XBRL, so nothing here is from it: {_named(loaded.untagged)}. Read its "
        "statements with read_filing."
    ]


def _named(filings: Iterable[Filing]) -> str:
    return ", ".join(f"{filing.form} {filing.accession}" for filing in filings)


async def why_no_periods(
    context: Context,
    filer: Company,
    frequency: Frequency,
    as_of: date | None,
    loaded: LoadedFacts,
) -> str:
    """Explain why a company has no period of a kind, and what to ask for instead."""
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


async def not_on_statement(
    context: Context,
    cik: str,
    loaded: LoadedFacts,
    financials: Financials,
    shown: Sequence[MetricSeries],
    columns: Sequence[Column],
) -> list[str]:
    """Say if operating income is no line of the income statement, but a total of the notes.

    Reading the statement takes time, so only where the amount makes one doubt.
    """
    series = next((one for one in shown if one.metric.name == "operating_income"), None)
    for column, figure in zip(columns, series.figures if series else (), strict=bool(series)):
        if figure is None or not is_doubtful_profit(financials, figure, column):
            continue
        tools, term = services(context), figure.terms[0]
        accession = term.fact.source.accession
        with suppress(NotFoundError):
            owner = loaded.filer_of(term.fact.source, cik)
            filing = await tools.filings.open(index_url(owner, accession))
            statement = await tools.financials.statement_of(filing, "income")
            if statement and term.concept not in {row.concept for row in statement.rows}:
                return [
                    "operating_income is not a line of the company's income statement, as "
                    f"{term.fact.source.form} {accession} shows for {column.label}. It is tagged "
                    "in the notes: often the total of the segments, before costs that are not "
                    "allocated to them. Do not compare it with that of other companies."
                ]
        return []
    return []
