"""Ranking and comparing companies on their XBRL figures."""

import asyncio
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastmcp import Context
from pydantic import Field

from sec_filings_mcp.edgar.screening import Observation, ingredients
from sec_filings_mcp.edgar.services import Services
from sec_filings_mcp.errors import InvalidInputError, NotFoundError
from sec_filings_mcp.parse.metrics import BY_NAME, METRICS, RATIOS
from sec_filings_mcp.tools.arguments import OffsetArg
from sec_filings_mcp.tools.output import Output, Page, Table, paginate, table
from sec_filings_mcp.tools.registry import Toolset, services

toolset = Toolset()

_CONCEPT = re.compile(r"(?:[a-z-]+:)?[A-Z][A-Za-z0-9]+")
_ANNUAL_REPORTS_ARE_IN = 4
"""By April most companies have filed their report for the year before."""

_COMPUTED = (
    "`computed` names figures that no filing states for the quarter alone: they are the year to "
    "date less what came before it. A restatement in between can distort them. Per-share figures "
    "cannot be derived like that and stay null."
)
_FROM_THE_START_OF_THE_YEAR = {
    name
    for metric in METRICS
    if metric.group == "cash_flow"
    for name in (metric.name, *(f"us-gaap:{concept}" for concept in metric.concepts))
}

Values = Mapping[str, Mapping[str, Observation]]


class Condition(Output):
    """A limit on one metric."""

    metric: str
    min: float | None = None
    max: float | None = None


class ScreenResult(Output):
    """Companies side by side for one calendar period."""

    period: str
    currency: str
    companies: Table = Field(
        description="`end` is the last day of the company's own period; `accession` and `filed` "
        "are of the filing the first metric comes from."
    )
    concepts: dict[str, str] = Field(description="How often each XBRL concept was the source.")
    page: Page
    warnings: list[str] = Field(default_factory=list)


@toolset.tool("Screen companies")
async def screen_companies(
    context: Context,
    metrics: Annotated[
        list[str],
        Field(
            description="Columns: metric names from get_financials (revenue, net_margin, "
            "total_assets), or XBRL concepts (us-gaap:Goodwill).",
            min_length=1,
            max_length=8,
        ),
    ],
    filters: Annotated[
        list[Condition],
        Field(description='Such as [{"metric": "revenue", "min": 1e9}].', max_length=8),
    ] = [],  # noqa: B006
    period: Annotated[
        str | None,
        Field(
            description="Calendar year (2025) or quarter (2025Q3) that the companies' own periods "
            "fall in. Default: the last year most have reported.",
            pattern=r"^\d{4}(Q[1-4])?$",
        ),
    ] = None,
    companies: Annotated[
        list[str], Field(description="Compare only these: tickers or CIKs.", max_length=40)
    ] = [],  # noqa: B006
    sic: Annotated[
        str | None,
        Field(
            description="Only this SIC industry code; find_company shows them.", pattern=r"^\d{4}$"
        ),
    ] = None,
    sort_by: Annotated[str | None, Field(description="Default: the first metric.")] = None,
    order: Literal["highest", "lowest"] = "highest",
    currency: Annotated[
        str, Field(description="Only companies that report in it.", pattern=r"^[A-Z]{3}$")
    ] = "USD",
    offset: OffsetArg = 0,
    limit: Annotated[int, Field(ge=1, le=50)] = 15,
) -> ScreenResult:
    """Rank all companies on financial metrics for one period, or compare a list of peers.

    Covers every company that files XBRL, some 6,000. It uses each company's latest version of the
    period, so it is not a point-in-time view: for that, or for one company over time, use
    get_financials.
    """
    tools = services(context)
    names = list(dict.fromkeys(_known(name) for name in metrics))
    limits = [(_known(item.metric), item.min, item.max) for item in filters]
    key = _known(sort_by) if sort_by else names[0]
    every = list(dict.fromkeys([*names, *(name for name, _, _ in limits), key]))
    period = period or _last_reported_year()
    partial = [] if companies else _partly_reported(every, period)
    if not period.endswith("Q1") and {key, *(name for name, _, _ in limits)} & set(partial):
        raise InvalidInputError(
            f"Companies report {', '.join(partial)} from the start of their fiscal year, so few "
            f"state {period} by itself and a ranking of all of them would mislead. Pass a year, "
            "or name up to 40 `companies`: for those the quarter is computed."
        )
    peers, industry = await asyncio.gather(
        asyncio.gather(*(tools.companies.resolve(company) for company in companies)),
        tools.screener.in_industry(sic) if sic else _nothing(),
    )
    if peers:
        entity_names = {peer.cik: peer.name for peer in peers}
        values = await tools.screener.values_of(entity_names, every, period, currency)
    else:
        values, entity_names = await tools.screener.values(every, period, currency)
    if not any(values[name] for name in every):
        raise NotFoundError(
            f"No company reports {', '.join(every)} in {currency} for {period}. Check the period; "
            "quarters exist only for metrics that companies report by quarter, not year to date."
        )
    candidates = {peer.cik for peer in peers} or set(values[key])
    if industry is not None:
        candidates &= industry
    chosen = [cik for cik in candidates if _passes(cik, limits, values)]
    chosen.sort(key=lambda cik: _rank(cik, values[key], order))
    shown, page = paginate(chosen, offset, limit)
    rows = await asyncio.gather(
        *(_row(tools, cik, every, values, entity_names, names[0]) for cik in shown)
    )
    without = [c for c in chosen if peers and all(c not in values[n] for n in names)]
    absent = [entity_names[cik] for cik in without]
    notes = await asyncio.gather(*(tools.companies.succession_note(cik) for cik in without[:3]))
    return ScreenResult(
        period=period,
        currency=currency,
        companies=table(
            (
                "company",
                "ticker",
                "cik",
                *every,
                "end",
                "computed",
                "industry",
                "accession",
                "filed",
            ),
            rows,
        ),
        concepts={name: _sources(values[name]) for name in every},
        page=page,
        warnings=[
            "Figures are as tagged by each company, mistakes included: check an outlier in its "
            "filing.",
            *([_only_first_quarters(partial, values)] if partial else []),
            *([_COMPUTED] if any(row.get("computed") for row in rows) else []),
            *([f"No data for {period}: {', '.join(absent)}."] if absent else []),
            *filter(None, notes),
        ],
    )


def _partly_reported(names: Sequence[str], period: str) -> list[str]:
    """Return the metrics that few companies give for the quarter alone."""
    if "Q" not in period:
        return []
    return [name for name in names if _FROM_THE_START_OF_THE_YEAR.intersection(ingredients(name))]


def _only_first_quarters(names: Sequence[str], values: Values) -> str:
    counts = ", ".join(f"{name} ({len(values[name]):,} companies)" for name in names)
    return (
        f"Incomplete: {counts}. Companies report cash flows from the start of their fiscal year, "
        "so most state a quarter alone only if it is their first. Name `companies` to compute it."
    )


async def _nothing() -> None:
    return None


def _known(name: str) -> str:
    text = name.strip()
    plain = text.lower().replace(" ", "_")
    if plain in BY_NAME or plain in RATIOS:
        return plain
    if _CONCEPT.fullmatch(text):
        return text if ":" in text else f"us-gaap:{text}"
    raise InvalidInputError(
        f"No metric {name!r}. Metrics: {', '.join(BY_NAME)}. Ratios: {', '.join(RATIOS)}. "
        "Or pass an XBRL concept such as us-gaap:Goodwill."
    )


def _last_reported_year() -> str:
    today = datetime.now(UTC).date()
    return str(today.year - (1 if today.month >= _ANNUAL_REPORTS_ARE_IN else 2))


def _passes(
    cik: str, limits: Sequence[tuple[str, float | None, float | None]], values: Values
) -> bool:
    for name, low, high in limits:
        found = values[name].get(cik)
        if (
            found is None
            or (low is not None and found.value < low)
            or (high is not None and found.value > high)
        ):
            return False
    return True


def _rank(cik: str, values: Mapping[str, Observation], order: str) -> tuple[bool, float]:
    found = values.get(cik)
    if found is None:
        return True, 0.0
    return False, -found.value if order == "highest" else found.value


async def _row(
    tools: Services,
    cik: str,
    names: Sequence[str],
    values: Values,
    entity_names: Mapping[str, str],
    main: str,
) -> dict[str, Any]:
    found = values[main].get(cik) or next(
        (values[name][cik] for name in names if cik in values[name]), None
    )
    row: dict[str, Any] = {"company": entity_names.get(cik), "cik": cik}
    for name in names:
        if cik in values[name]:
            value = values[name][cik].value
            row[name] = int(value) if value == int(value) else value
    row["computed"] = ", ".join(n for n in names if cik in values[n] and values[n][cik].is_computed)
    history = await tools.companies.history(cik)
    tickers = history.profile.get("tickers") or []
    row["ticker"] = tickers[0] if tickers else None
    row["industry"] = history.profile.get("sicDescription")
    if found:
        row["end"], row["accession"] = found.end, found.accession
        row["filed"] = next(
            (f.filed for f in history.filings if f.accession == found.accession), None
        )
    return row


def _sources(values: Mapping[str, Observation]) -> str:
    counts: dict[str, int] = {}
    for found in values.values():
        concept = found.concept.replace("us-gaap:", "")
        counts[concept] = counts.get(concept, 0) + 1
    common = sorted(counts, key=lambda name: counts[name], reverse=True)
    if len(common) == 1:
        return common[0]
    return ", ".join(f"{name} ({counts[name]})" for name in common[:4])
