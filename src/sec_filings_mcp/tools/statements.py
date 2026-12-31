"""One filing's figures as its company presents them: statements and breakdowns."""

import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from typing import Annotated, Any, NamedTuple

from fastmcp import Context
from pydantic import Field

from sec_filings_mcp.edgar.filings import OpenFiling
from sec_filings_mcp.errors import InvalidInputError, NotFoundError
from sec_filings_mcp.parse.concept_names import (
    concepts_called,
    count_matches,
    words_of,
    words_of_name,
)
from sec_filings_mcp.parse.facts import Period
from sec_filings_mcp.parse.instance import InstanceFact, readable_name
from sec_filings_mcp.parse.metrics import (
    BY_NAME,
)
from sec_filings_mcp.parse.reports import Report, ReportEntry, StatementName, find_statements
from sec_filings_mcp.tools.arguments import FilingArg, OffsetArg
from sec_filings_mcp.tools.output import (
    FilingSource,
    Output,
    Page,
    Table,
    joint_notes,
    paginate,
    table,
)
from sec_filings_mcp.tools.registry import Toolset, services

toolset = Toolset()

_STANDARD = frozenset({"us-gaap", "ifrs-full", "dei", "srt", "invest", "ecd", "ffd", "country"})
_STATEMENTS: dict[StatementName, tuple[set[str], ...]] = {
    "income": ({"income"}, {"operations"}, {"earnings"}, {"profit", "and", "loss"}),
    "balance": ({"balance"}, {"financial", "position"}),
    "cash_flow": ({"cash", "flow"}, {"cash", "flows"}),
    "comprehensive_income": ({"comprehensive", "income"},),
    "equity": ({"equity"}, {"shareholders", "equity"}, {"stockholders", "equity"}),
}
_FILLER = {"statement", "statements", "sheet", "sheets", "consolidated", "of", "the", "s"}


_SEVERAL_COMPANIES = (
    "Several companies file this report jointly. Rows under a company's name are its own; those "
    "before the first name are the main company's."
)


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
    warnings: list[str] = Field(default_factory=list)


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
    if name := _statement_name(report):
        content = await tools.financials.statement_of(opened, name)
        if content is None:
            raise NotFoundError(_no_statement(opened, name, entries))
        warnings = joint_notes(opened)
    else:
        content = await tools.financials.report(opened, _choose_report(entries, report))
        warnings = [_SEVERAL_COMPANIES] if opened.is_joint else []
    rows, page = paginate(content.rows, offset, limit)
    return StatementResult(
        filing=FilingSource.of(opened),
        title=content.title,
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
        warnings=warnings,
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


def _no_statement(filing: OpenFiling, name: StatementName, entries: Sequence[ReportEntry]) -> str:
    others = [entry for entry in entries if entry.category == "statement"]
    if joint := find_statements(entries, name):
        others = joint
        problem = f"This joint filing does not mark which {name} statement is {filing.filer}'s."
    else:
        problem = f"This filing has no {name} statement under that name."
    listed = "; ".join(f"{entry.number} {entry.title}" for entry in others)
    return (
        f"{problem} It has: {listed or 'none'}. Pass a number, or report='list' for the notes too."
    )


def _choose_report(entries: Sequence[ReportEntry], wanted: str) -> ReportEntry:
    text = wanted.strip()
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
    if not split:
        whose = f" of {opened.filer}'s own" if joint_notes(opened) else ""
        raise NotFoundError(
            f"This filing splits no figure{whose} by any dimension. Its notes may have the table: "
            "get_statement with report='list' names them."
        )
    if axis is None:
        if concept and not (wanted := _concepts_like(concept, split, labels)):
            raise NotFoundError(
                f"This filing splits no figure like {concept!r}. Omit `concept` to see all."
            )
        about = [fact for fact in split if fact.concept in wanted] if concept else split
        shown, page = paginate(_axes(about, labels), offset, limit)
        return Breakdown(
            filing=source,
            axes=table(("axis", "facts", "members", "main_concepts"), shown),
            page=page,
            warnings=joint_notes(opened),
        )
    name = choose_axis(split, axis)
    chosen = _on_axis(split, name)
    if concept:
        wanted = _concepts_like(concept, chosen, labels)
        if not wanted:
            available = sorted({_short(f.concept) for f in chosen})
            others = _axes_of(split, _concepts_like(concept, split, labels))
            elsewhere = f" It is by {' and '.join(others)}." if others else ""
            raise NotFoundError(
                f"{concept!r} is not split by {name}.{elsewhere} On this axis there are: "
                f"{', '.join(available[:40])}."
            )
        chosen = [fact for fact in chosen if fact.concept in wanted]
    warnings = joint_notes(opened)
    revenue = _axes_of(split, _concepts_named(BY_NAME["revenue"].concepts, split))
    if not concept and revenue and name not in revenue:
        warnings.append(f"Revenue is not split by {name}, but by {' and '.join(revenue)}.")
    rows, columns = breakdown_rows(chosen, name, labels, facts)
    shown, page = paginate(rows, offset, limit)
    units = {row["unit"] for row in rows}
    return Breakdown(
        filing=source,
        unit=units.pop() if len(units) == 1 else None,
        values=table(
            ("concept", *(["unit"] if units else []), "member", "also_by", *columns), shown
        ),
        page=page,
        warnings=warnings,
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
_LEVELS = ("ConsolidationItemsAxis", "SegmentConsolidationItemsAxis")
_SEGMENTS = ("OperatingSegmentsMember", "ReportableSegmentsMember")
_TOTAL = "\uffff"


class _RowKey(NamedTuple):
    """What a row of a breakdown is about."""

    concept: str
    unit: str
    member: str
    also: str
    """The members of other axes that narrow it."""
    level: str
    """Set if it is tagged as the figure of an operating or reportable segment."""


def choose_axis(facts: Sequence[InstanceFact], wanted: str) -> str:
    """Return the axis that a word such as geography stands for in these facts."""
    available = Counter(axis for fact in facts for axis, _ in fact.dimensions)
    text = wanted.strip().lower()
    for axis in available:
        if text in {axis.lower(), axis.rpartition(":")[2].lower()}:
            return axis
    for word, names in _AXIS_NAMES.items():
        # A foreign company may have a stray figure on an axis of the U.S. taxonomy.
        if word in text and (used := max(names, key=available.__getitem__)) in available:
            return used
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


def _axes_of(facts: Sequence[InstanceFact], concepts: Collection[str]) -> list[str]:
    """Return the axes that split any of these concepts the most, at most three."""
    counts = Counter(
        axis
        for fact in facts
        if fact.concept in concepts
        for axis, _ in fact.dimensions
        if not axis.endswith(_LEVELS)
    )
    return [axis for axis, _ in counts.most_common(3)]


def _concepts_like(
    wanted: str, facts: Sequence[InstanceFact], labels: Mapping[str, str]
) -> set[str]:
    """Return the concepts of these facts that a concept, metric, common name or words mean."""
    text = wanted.strip()
    is_metric = text.lower().replace(" ", "_") in BY_NAME
    if found := (not is_metric and _concepts_named([text], facts)) or _concepts_named(
        concepts_called(text), facts
    ):
        return found
    words = words_of(text)
    return {
        concept
        for concept in {fact.concept for fact in facts}
        if words
        and count_matches(
            words, {*words_of_name(_short(concept)), *words_of(labels.get(concept, ""))}
        )
        == len(words)
    }


def _concepts_named(names: Collection[str], facts: Sequence[InstanceFact]) -> set[str]:
    """Return the concepts of these facts with one of these names, of that taxonomy if possible."""
    concepts = {fact.concept for fact in facts}
    qualified = {(name if ":" in name else f"us-gaap:{name}").lower() for name in names}
    short = {name.rpartition(":")[2].lower() for name in names}
    return {one for one in concepts if one.lower() in qualified} or {
        one for one in concepts if one.rpartition(":")[2].lower() in short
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


def breakdown_rows(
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
    rows: dict[_RowKey, dict[str, Any]] = {}
    for fact in chosen:
        member = next(value for name, value in fact.dimensions if name == axis)
        others = [
            readable_name(value, labels)
            for name, value in sorted(fact.dimensions, key=lambda one: one[0].endswith(_LEVELS))
            if name != axis and not value.endswith(_SEGMENTS)
        ]
        level = next((value for _, value in fact.dimensions if value.endswith(_SEGMENTS)), "")
        key = _RowKey(fact.concept, fact.unit or "", member, "; ".join(others), level)
        rows.setdefault(key, {})[names[fact.period]] = fact.value
    for fact in totals:
        if fact.period in names:
            key = _RowKey(fact.concept, fact.unit or "", _TOTAL, "", "")
            rows.setdefault(key, {}).setdefault(names[fact.period], fact.value)
    ordered = sorted(
        _merged_levels(rows, labels).items(),
        key=lambda item: (order[item[0].concept], item[0].also != "", item[0].member == _TOTAL),
    )
    return [
        {
            "concept": _short(key.concept),
            "unit": key.unit,
            "member": "(total)" if key.member == _TOTAL else readable_name(key.member, labels),
            "also_by": key.also or None,
            **values,
        }
        for key, values in ordered
    ], list(names.values())


def _merged_levels(
    rows: Mapping[_RowKey, dict[str, Any]], labels: dict[str, str]
) -> dict[_RowKey, dict[str, Any]]:
    """Leave out that a segment's figure is of an operating segment, unless it tells two apart.

    Some companies tag sales to customers without it, and those that include sales between
    segments with it.
    """
    groups: dict[_RowKey, dict[str, dict[str, Any]]] = {}
    for key, values in rows.items():
        groups.setdefault(key._replace(level=""), {})[key.level] = values
    merged: dict[_RowKey, dict[str, Any]] = {}
    for key, levels in groups.items():
        together: dict[str, Any] = {}
        cells = [cell for values in levels.values() for cell in values.items()]
        if all(together.setdefault(period, value) == value for period, value in cells):
            merged[key] = together
            continue
        for level, values in levels.items():
            also = [key.also, readable_name(level, labels) if level else ""]
            merged[key._replace(also="; ".join(filter(None, also)))] = values
    return merged


def _span_name(period: Period) -> str:
    if period.start is None:
        return f"at {period.end}"
    months = round(period.days / 30.44)
    return f"{months}m to {period.end}"
