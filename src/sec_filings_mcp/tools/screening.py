"""Ranking and comparing companies on their XBRL figures."""

import asyncio
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastmcp import Context
from pydantic import Field

from sec_filings_mcp.edgar.market import LAST_IFRS_YEAR, Observation
from sec_filings_mcp.edgar.screening import Peers, ingredients
from sec_filings_mcp.edgar.services import Services
from sec_filings_mcp.errors import InvalidInputError, NotFoundError
from sec_filings_mcp.parse.concept_names import metrics_called
from sec_filings_mcp.parse.facts import PROXY_FORMS
from sec_filings_mcp.parse.metrics import BY_NAME, METRICS, RATIOS
from sec_filings_mcp.parse.submissions import Filing
from sec_filings_mcp.tools.arguments import ManyArg, OffsetArg
from sec_filings_mcp.tools.output import Output, Page, Table, paginate, table
from sec_filings_mcp.tools.registry import Toolset, services

toolset = Toolset()

_CONCEPT = re.compile(r"(?:[a-z-]+:)?[A-Z][A-Za-z0-9]+")
_ANNUAL_REPORTS_ARE_IN = 4
"""By April most companies have filed their report for the year before."""

_COMPUTED = (
    "`computed` names figures that no filing states: sums of other lines, given in `concepts`, and "
    "quarters worked out as the year to date less what came before, which a restatement in between "
    "can distort. Per-share figures cannot be derived like that and stay null."
)
_BY_DECEMBER = (
    "Companies whose fiscal year ends at another time of the year are ranked and filtered by their "
    "balance of around December 31, and shown with that of the end of their fiscal year."
)
_NO_IFRS = (
    "Most foreign companies are missing: the SEC's tables of all companies have left out those "
    "that report under IFRS since 2021. Name them in `companies` to include them."
)
_FROM_THE_START_OF_THE_YEAR = {
    name
    for metric in METRICS
    if "cash_flow" in metric.groups
    for name in (metric.name, *(f"us-gaap:{concept}" for concept in metric.mentions))
}

Values = Mapping[str, Mapping[str, Observation]]


class Condition(Output):
    """A limit on one metric."""

    metric: str = Field(max_length=150)
    min: float | None = None
    max: float | None = None


class ScreenResult(Output):
    """Companies side by side for one calendar period."""

    period: str
    currency: str
    companies: Table = Field(
        description="`end` is the last day of the company's own period; `accession` and `filed` "
        "are of the filing the first metric comes from, `other_sources` of the rest."
    )
    concepts: dict[str, str] = Field(description="How often each XBRL concept was the source.")
    page: Page
    warnings: list[str] = Field(default_factory=list)


@toolset.tool("Screen companies")
async def screen_companies(
    context: Context,
    metrics: Annotated[
        ManyArg,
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
            description="Calendar year (2025) or quarter (2025Q3) that holds most of the "
            "companies' own: 2025 takes fiscal years ended from June 30, 2025 to June 29, 2026. "
            "Default: the last year most have reported.",
            pattern=r"^\d{4}(Q[1-4])?$",
        ),
    ] = None,
    companies: Annotated[
        ManyArg, Field(description="Compare only these: tickers or CIKs.", max_length=40)
    ] = [],  # noqa: B006
    sic: Annotated[
        str | None,
        Field(
            description="Only this SIC industry code; find_company shows them.", pattern=r"^\d{4}$"
        ),
    ] = None,
    sort_by: Annotated[
        str | None, Field(description="Default: the first metric.", max_length=150)
    ] = None,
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
    for name, low, high in limits:
        if low is not None and high is not None and low > high:
            raise InvalidInputError(f"The filter on {name} has its `min` above its `max`.")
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
        found = await tools.screener.values_of(entity_names, every, period, currency)
        values = found.values
    else:
        values, entity_names = await tools.screener.values(every, period, currency)
        found = Peers(values)
    others = {cik: own for cik, own in found.currencies.items() if own != currency}
    if not any(values[name] for name in every):
        raise NotFoundError(
            f"No company reports {', '.join(every)} in {currency} for {period}. Check the period; "
            "quarters exist only for metrics that companies report by quarter, not year to date. "
            f"{_in_other_currencies(others, entity_names)}"
        )
    has_other_balances = any(one.is_provisional for t in values.values() for one in t.values())
    candidates = {peer.cik for peer in peers} or set(values[key])
    if industry is not None:
        candidates &= industry
    owners: dict[str, str] = {}
    while True:
        chosen = [
            cik for cik in sorted(candidates)
            if (peers or cik in values[key]) and _passes(cik, limits, values)
        ]  # fmt: skip
        chosen.sort(key=lambda cik: _rank(cik, values[key], order))
        shown, page = paginate(chosen, offset, limit)
        filings = await _filings(tools, shown)
        if peers:
            break
        misplaced = await _owners(tools, set(shown) - owners.keys(), values, entity_names)
        wrong = [cik for cik in shown if cik in misplaced or _is_dubious(cik, values, filings[cik])]
        if not wrong:
            break
        better = await tools.screener.values_of(wrong, every, period, currency)
        values = {
            name: _replaced(_shared(known, misplaced), better.values[name], wrong)
            for name, known in values.items()
        }
        for cik, owner in misplaced.items():
            entity_names.setdefault(owner, entity_names[cik])
            entity_names[cik] = (await tools.companies.history(cik)).profile["name"]
        candidates |= {cik for cik in misplaced.values() if industry is None or cik in industry}
        owners |= misplaced
    rows = await asyncio.gather(
        *(_row(tools, cik, every, values, entity_names, filings[cik]) for cik in shown)
    )
    without = [
        c for c in chosen
        if peers and c not in others and not found.gaps.get(c)
        and all(c not in values[n] for n in names)
    ]  # fmt: skip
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
                "other_sources",
            ),
            rows,
        ),
        concepts={name: _sources(values[name]) for name in every},
        page=page,
        warnings=[
            "Figures are as tagged by each company, mistakes included: check an outlier in its "
            "filing.",
            *([_BY_DECEMBER] if has_other_balances and not peers else []),
            *([_only_first_quarters(partial, values)] if partial else []),
            *([_COMPUTED] if any(row.get("computed") for row in rows) else []),
            *([f"No data for {period}: {', '.join(absent)}."] if absent else []),
            *([] if chosen else [_why_none(candidates, key, limits, values, sic)]),
            *filter(None, [_in_other_currencies(others, entity_names)]),
            *(
                f"Not computed: {metric} of {entity_names[cik]}. Reason: {reason}."
                for cik in shown
                for metric, reason in found.gaps.get(cik, {}).items()
            ),
            *([] if peers or int(period[:4]) <= LAST_IFRS_YEAR else [_NO_IFRS]),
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
    text, meant = name.strip(), metrics_called(name)
    if len(meant) == 1:
        return meant[0]
    if meant:
        raise InvalidInputError(f"{name!r} is not a metric. Take its parts: {', '.join(meant)}.")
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


def _why_none(
    candidates: Collection[str],
    key: str,
    limits: Sequence[tuple[str, float | None, float | None]],
    values: Values,
    sic: str | None,
) -> str:
    if not limits or not candidates:
        asked = f"with SIC {sic} (find_company shows a company's code)" if sic else "asked for"
        return f"None of the companies {asked} reports {key} for this period."
    alone = (
        f"{name} {sum(_passes(cik, [(name, low, high)], values) for cik in candidates)}"
        for name, low, high in limits
    )
    return (
        f"No company passes every filter. Of {len(candidates)} candidates, each filter alone "
        f"lets through: {', '.join(alone)}."
    )


def _rank(cik: str, values: Mapping[str, Observation], order: str) -> tuple[bool, float]:
    found = values.get(cik)
    if found is None:
        return True, 0.0
    return False, -found.value if order == "highest" else found.value


async def _filings(tools: Services, ciks: Sequence[str]) -> dict[str, dict[str, Filing]]:
    histories = await asyncio.gather(*(tools.companies.history(cik) for cik in ciks))
    return {
        cik: {filing.accession: filing for filing in history.filings}
        for cik, history in zip(ciks, histories, strict=True)
    }


async def _owners(
    tools: Services, ciks: Iterable[str], values: Values, names: Mapping[str, str]
) -> dict[str, str]:
    """Map the companies that have another's figures to that one.

    When several companies report jointly, the SEC's tables hold the main one's figures, but under
    the CIK of any of them. Mostly its name shows it, else who sent the report.
    """
    listed = await tools.companies.listed_ciks()

    async def owner(cik: str) -> tuple[str, str] | None:
        cited = {metric[cik].accession for metric in values.values() if cik in metric}
        company = await tools.companies.listed_as(names[cik])
        if company is None and cik not in listed:
            company = next((listed[one[:10]] for one in cited if one[:10] in listed), None)
        if company is None or company.cik == cik:
            return None
        filings = (await tools.companies.history(company.cik)).filings
        return None if cited.isdisjoint(one.accession for one in filings) else (cik, company.cik)

    return dict(filter(None, await asyncio.gather(*(owner(cik) for cik in ciks))))


def _shared(
    table: Mapping[str, Observation], owners: Mapping[str, str]
) -> Mapping[str, Observation]:
    """Give each owner the value that stands under another company, unless it has its own."""
    return {owner: table[cik] for cik, owner in owners.items() if cik in table} | dict(table)


def _is_dubious(cik: str, values: Values, filings: Mapping[str, Filing]) -> bool:
    """Recognize figures of another day, or repeated, often rounded, in a proxy statement."""
    for found in (metric[cik] for metric in values.values() if cik in metric):
        filing = filings.get(found.accession)
        if found.is_provisional or (filing and filing.form.startswith(PROXY_FORMS)):
            return True
    return False


def _replaced(
    table: Mapping[str, Observation], better: Mapping[str, Observation], ciks: Sequence[str]
) -> dict[str, Observation]:
    return {cik: one for cik, one in table.items() if cik not in ciks} | dict(better)


async def _row(
    tools: Services,
    cik: str,
    names: Sequence[str],
    values: Values,
    entity_names: Mapping[str, str],
    filings: Mapping[str, Filing],
) -> dict[str, Any]:
    found = {name: values[name][cik] for name in names if cik in values[name]}
    profile = (await tools.companies.history(cik)).profile
    row: dict[str, Any] = {
        "company": entity_names.get(cik),
        "ticker": next(iter(profile.get("tickers") or []), None),
        "cik": cik,
        **{name: one.value for name, one in found.items()},
        "computed": ", ".join(name for name, one in found.items() if one.is_computed),
        "industry": profile.get("sicDescription"),
    }
    if not found:
        return row
    by_filing: dict[str, list[str]] = {}
    for name, one in found.items():
        by_filing.setdefault(one.accession, []).append(name)
    (main, _), *others = by_filing.items()
    row["end"], row["accession"] = next(iter(found.values())).end, main
    if main in filings:
        row["filed"] = filings[main].filed
    else:
        with suppress(NotFoundError):
            row["filed"] = (await tools.filings.open(main)).index.filed
    row["other_sources"] = "; ".join(f"{', '.join(of)}: {filing}" for filing, of in others)
    return row


def _in_other_currencies(currencies: Mapping[str, str], names: Mapping[str, str]) -> str:
    if not currencies:
        return ""
    listed = ", ".join(f"{names[cik]} in {currency}" for cik, currency in currencies.items())
    return f"Reported in another currency: {listed}. Pass it as `currency` to see them."


def _sources(values: Mapping[str, Observation]) -> str:
    counts: dict[str, int] = {}
    for found in values.values():
        concept = found.concept.replace("us-gaap:", "")
        counts[concept] = counts.get(concept, 0) + 1
    common = sorted(counts, key=lambda name: counts[name], reverse=True)
    if len(common) == 1:
        return common[0]
    return ", ".join(f"{name} ({counts[name]})" for name in common[:4])
