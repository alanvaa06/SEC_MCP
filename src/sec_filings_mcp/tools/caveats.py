"""What to know before relying on figures that are shown as filed."""

from collections.abc import Callable, Collection, Sequence
from itertools import pairwise

from sec_filings_mcp.parse.facts import Span
from sec_filings_mcp.parse.figures import Column, Figure, Financials, MetricSeries
from sec_filings_mcp.parse.metrics import BY_NAME, Kind, Metric
from sec_filings_mcp.parse.splits import Split

COSTS = frozenset(
    {
        "cost_of_revenue", "research_and_development", "selling_general_admin",
        "interest_expense", "depreciation_amortization", "capital_expenditure", "share_buybacks",
        "dividends_paid", "debt_repaid",
    }
)  # fmt: skip
"""Metrics that are positive, though statements often show them in parentheses."""
_SUMS = frozenset({"cost_of_revenue", "selling_general_admin", "depreciation_amortization"})
"""Metrics that are only whole with all of their parts."""
_POWERS = (1e3, 1e6, 1e-3, 1e-6)
_ROUNDING = 0.0005
_LARGE_REVERSE_SPLIT = 0.1
_MOST_CLAIMS = 0.2
_SMALL = 0.03
_YEARS_TO_COMPARE = 3
_LONGEST_QUARTER, _TWO_QUARTERS = 100, 170


def caveats(
    financials: Financials, shown: Sequence[MetricSeries], columns: Sequence[Column]
) -> list[str]:
    """List what makes figures doubtful, or not comparable with one another."""
    return [
        *scale_warnings(financials, shown, columns),
        *_rescaled(shown, columns),
        *_negative_costs(shown, columns),
        *_incomplete_sums(financials, shown, columns),
        *_claims_left_out(financials, shown, columns),
        *_before_splits(financials, shown, columns),
        *_changed_years(columns),
    ]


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
            power = next((p for p in _POWERS if 0.5 < ratio / p < 2), None)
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


def scale_slip(figure: Figure) -> float | None:
    """Return 1,000 or the like if that is all by which a figure differs from the first report."""
    if figure.first is None or not figure.first.value:
        return None
    ratio = figure.value / figure.first.value
    return next((power for power in _POWERS if abs(ratio / power - 1) < _ROUNDING), None)


def _rescaled(shown: Sequence[MetricSeries], columns: Sequence[Column]) -> list[str]:
    """Catch filings that repeat earlier figures a thousand times larger or smaller."""
    found: dict[tuple[str, float], list[str]] = {}
    for series in shown:
        for column, figure in zip(columns, series.figures, strict=True):
            if figure and (power := scale_slip(figure)):
                key = (f"{figure.newest.form} {figure.newest.accession}", power)
                found.setdefault(key, []).append(f"{series.metric.name} {column.label}")
    return [
        f"{', '.join(names)}: {filing} gives exactly {max(power, 1 / power):,.0f} times "
        f"{'more' if power > 1 else 'less'} than first reported. That is a wrong scale in one of "
        "the filings, not a restatement: read the amounts in its text."
        for (filing, power), names in found.items()
    ]


def _negative_costs(shown: Sequence[MetricSeries], columns: Sequence[Column]) -> list[str]:
    negative = [
        f"{series.metric.name} for {', '.join(periods)}"
        for series in shown
        if series.metric.name in COSTS
        and (periods := _where(series, columns, lambda figure: figure.value < 0))
    ]
    if not negative:
        return []
    return [
        f"Negative, though costs and payments are tagged as positive amounts: "
        f"{'; '.join(negative)}. Either the filing has the sign wrong or the amount is net of "
        "income. Shown as filed."
    ]


def _where(
    series: MetricSeries, columns: Sequence[Column], is_so: Callable[[Figure], bool]
) -> list[str]:
    pairs = zip(columns, series.figures, strict=True)
    return [column.label for column, figure in pairs if figure and is_so(figure)]


def _incomplete_sums(
    financials: Financials, shown: Sequence[MetricSeries], columns: Sequence[Column]
) -> list[str]:
    """Catch a cost of which some reports only tag a part, such as depreciation alone."""
    notes = []
    for series in shown:
        if series.metric.name not in _SUMS:
            continue
        years = financials.columns("annual", _YEARS_TO_COMPARE)
        known = {
            _parts(figure)
            for figure in (*series.figures, *financials.series(series.metric, years).figures)
            if figure
        }
        left_out: dict[tuple[str, ...], list[str]] = {}
        for column, figure in zip(columns, series.figures, strict=True):
            if figure:
                whole = max((k for k in known if k > _parts(figure)), key=len, default=None)
                if whole:
                    missing = tuple(sorted(whole - _parts(figure)))
                    left_out.setdefault(missing, []).append(column.label)
        notes += [
            f"{series.metric.name} for {', '.join(periods)} may leave a part out: the reports for "
            f"it have no {' or '.join(parts)}, which is in the figure for other periods."
            for parts, periods in left_out.items()
        ]
    return notes


def _parts(figure: Figure) -> frozenset[str]:
    return frozenset(term.concept.removeprefix("us-gaap:") for term in figure.terms)


def _claims_left_out(
    financials: Financials, shown: Sequence[MetricSeries], columns: Sequence[Column]
) -> list[str]:
    """Say that an insurer's main cost is not in what it tags as cost of goods or services."""
    cost = next((series for series in shown if series.metric.name == "cost_of_revenue"), None)
    if cost is None:
        return []
    claims = financials.series(BY_NAME["claims_incurred"], columns)
    if not any(
        one and other and other.value > _MOST_CLAIMS * one.value
        for one, other in zip(cost.figures, claims.figures, strict=True)
    ):
        return []
    return [
        "cost_of_revenue is only what the company tags as cost of goods or services. It leaves out "
        "the claims it pays as an insurer: claims_incurred has them."
    ]


def is_doubtful_profit(financials: Financials, profit: Figure, column: Column) -> bool:
    """Tell if an operating income may leave costs out, from what is left before taxes."""

    def value(name: str) -> float:
        figure = financials.figure(BY_NAME[name], column)
        return figure.value if figure else 0

    if value("claims_incurred"):  # The statements of insurers have no such line.
        return True
    interest = abs(value("interest_expense") or value("net_interest_income"))
    left = value("pretax_income")
    return bool(left) and profit.value - left - interest > _SMALL * abs(profit.value)


def missing(
    financials: Financials,
    chosen: Sequence[Metric],
    asked: Collection[str],
    columns: Sequence[Column],
) -> list[str]:
    """Explain why figures are missing: metrics asked for by name, or key ones."""
    without = {
        metric.name: metric
        for metric in chosen
        if not all(financials.series(metric, columns).figures)
    }
    averages = {}
    if columns[0].span is Span.QUARTER or columns[0].is_trailing:
        year = financials.columns("annual", 1)
        averages = {
            name: metric for name, metric in without.items()
            if metric.kind is Kind.AVERAGE and any(financials.series(metric, year).figures)
        }  # fmt: skip
    absent = [
        name for name, metric in without.items()
        if (metric.key or name in asked) and name not in averages
        and not any(financials.series(metric, columns).figures)
        and not any((name, column.label) in financials.gaps for column in columns)
    ]  # fmt: skip
    notes = []
    if absent:
        notes.append(
            f"Not found under a standard concept for the whole company: {', '.join(absent)}. See "
            "get_statement: it may use a concept of its own, report it by class of share, or not "
            "have it."
        )
    net = financials.series(BY_NAME["net_interest_income"], columns)
    if "interest_expense" in absent and any(net.figures):
        notes.append(
            "The company reports its interest expense net of interest income: net_interest_income "
            "has it."
        )
    if averages and columns[0].is_trailing:
        notes.append(
            f"{', '.join(averages)} only where the twelve months are a fiscal year: averages, and "
            "figures per share, of several quarters cannot be added up. Ask for them with "
            "frequency='quarterly' or 'annual'."
        )
    elif averages:
        notes.append(
            f"No fourth quarter for {', '.join(averages)}: companies report the full year only, "
            "and per-share figures and averages cannot be subtracted."
        )
    return [*notes, *_not_computed(financials, chosen)]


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


def blank_lately(
    financials: Financials, series: Sequence[MetricSeries], newest: Column
) -> list[str]:
    """Warn of figures that the newest report does not have but earlier ones do."""
    blank = [
        s.metric.name for s in series
        if s.figures[0] is None and (s.metric.name, newest.label) not in financials.gaps
        and not (s.metric.kind is Kind.AVERAGE and newest.span is not Span.YEAR)
        and not (s.metric.kind is Kind.AVERAGE and newest.is_trailing)
    ]  # fmt: skip
    if not blank:
        return []
    return [
        f"Blank for {newest.label} but not before: {', '.join(blank)}. The company had none, or "
        "used a concept of its own, or its report covers other months: get_statement shows which."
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
    notes = [
        f"The company changed the end of its fiscal year: {', '.join(odd)} belong to a transition "
        "period, not to a fiscal year."
    ]
    if columns[0].span is Span.QUARTER:
        notes += [
            f"The weeks between {before.end} and the three months to {after.end} are in none of "
            "the columns, and its cash flow statement may cover them too: see get_statement."
            for after, before in pairwise(columns)
            if _LONGEST_QUARTER < (after.end - before.end).days < _TWO_QUARTERS
        ]
    return notes
