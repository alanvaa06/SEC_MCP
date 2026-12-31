"""What a company pays the people who run it."""

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from fastmcp import Context
from pydantic import Field

from sec_filings_mcp.edgar.companies import Company
from sec_filings_mcp.edgar.pay import PayReport
from sec_filings_mcp.parse.pay import PARTS, CeoPay, PayRow, PayVersusPerformance
from sec_filings_mcp.tools.arguments import AsOfArg, CompanyArg
from sec_filings_mcp.tools.output import CompanyRef, FilingSource, Output, Table, table
from sec_filings_mcp.tools.registry import Toolset, services

toolset = Toolset()

_FULL_TOTALS_SINCE = 2006
_LEAST_LIKELY_TOTAL = 20_000
_A_RATE = re.compile(r"margin|\bEPS\b|per share|return on|percent|%", re.I)
_HIGHEST_RATE = 10_000


class PayRatio(Output):
    """How the CEO's pay compares with the median employee's."""

    ceo_to_median: float
    statement: str


class PayPerformance(Output):
    """Pay against results, by fiscal year. `ceo_paid` and `others_paid` are "compensation
    actually paid": the total with stock awards at their later value. `tsr` is what $100 invested
    at the start of the first year became. `ceo` is null where the filing tags no name."""

    chosen_measure: str = Field("", description="What `measure` is, in the company's own unit.")
    years: Table


class ExecutivePayReport(Output):
    """Pay of the top executives, in US dollars unless a warning says otherwise."""

    company: CompanyRef
    source: FilingSource
    summary: Table = Field(
        description="Stock and option awards are at their grant-date fair value."
    )
    ceo_pay_ratio: PayRatio | None = None
    pay_versus_performance: PayPerformance | None = None
    warnings: list[str] = Field(default_factory=list)


@toolset.tool("Executive pay")
async def get_executive_pay(
    context: Context, company: CompanyArg, as_of: AsOfArg = None
) -> ExecutivePayReport:
    """Read what a company pays its top executives: the summary compensation table of its latest
    proxy statement (up to three years), the CEO pay ratio, and pay versus performance (up to
    five years).

    For older years pass an earlier `as_of`. For bonus targets, severance or director pay, use
    search_in_filing on the `source` filing.
    """
    tools = services(context)
    subject = await tools.companies.resolve(company)
    report = await tools.pay.latest(subject, as_of or datetime.now(UTC).date())
    return ExecutivePayReport(
        company=CompanyRef.of(subject),
        source=FilingSource.of(report.filing),
        summary=_summary(report.rows),
        ceo_pay_ratio=PayRatio(ceo_to_median=report.ratio[0], statement=report.ratio[1])
        if report.ratio
        else None,
        pay_versus_performance=_performance(report.performance) if report.performance else None,
        warnings=[
            *_source_warnings(report, subject),
            *_warnings(report.rows),
            *_performance_warnings(report),
        ],
    )


def _summary(rows: Sequence[PayRow]) -> Table:
    titled: set[str] = set()
    shown: list[dict[str, Any]] = []
    for row in rows:
        shown.append(
            {
                "name": row.name,
                "title": row.title if row.name not in titled else None,
                "year": row.year,
                **row.parts,
                "total": row.total,
            }
        )
        titled.add(row.name)
    return table(("name", "title", "year", *PARTS, "total"), shown)


def _performance(performance: PayVersusPerformance) -> PayPerformance:
    rows = []
    for year in performance.years:
        # A year with two CEOs takes two rows; the figures of the year go on the first.
        for index, ceo in enumerate(year.ceos or (CeoPay(None, None, None),)):
            values = year.values if index == 0 else {}
            rows.append(
                {
                    "year_end": year.end,
                    "ceo": ceo.name,
                    "ceo_total": ceo.total,
                    "ceo_paid": ceo.paid,
                    **values,
                }
            )
    columns = (
        "year_end", "ceo", "ceo_total", "ceo_paid", "others_total", "others_paid", "tsr",
        "peer_tsr", "measure",
    )  # fmt: skip
    return PayPerformance(chosen_measure=performance.measure, years=table(columns, rows))


def _source_warnings(report: PayReport, subject: Company) -> list[str]:
    warnings = []
    if report.filing.cik != subject.cik:
        warnings.append(
            f"From a report of {report.filing.filer} (CIK {int(report.filing.cik)}), the filer "
            f"that {subject.name} replaced."
        )
    if newer := report.passed_over:
        warnings.append(
            f"Not the latest: the proxy statement filed on {newer.index.filed} has a table this "
            f"tool cannot read. Use search_in_filing with filing='{newer.accession}' and query "
            "'summary compensation table'."
        )
    if report.currency:
        warnings.append(f"Not in US dollars. The filing says: {report.currency}.")
    if report.is_from_text:
        warnings.append(
            "The filing has the table as running text: the amounts were told apart by the usual "
            "order of the columns. Check a part that matters with search_in_filing."
        )
    return warnings


def _performance_warnings(report: PayReport) -> list[str]:
    performance = report.performance
    if report.has_untagged_performance:
        problem = "The filing does not tag the figures of its pay-versus-performance table"
    elif performance and performance.has_misdated_returns:
        problem = "The filing tags its shareholder returns for the wrong years: they are left out"
    elif performance and _is_misscaled(performance):
        problem = f"The filing tags its {performance.measure} on a scale that cannot be right"
    elif performance and any(ceo.name is None for year in performance.years for ceo in year.ceos):
        problem = "The filing does not tag the name of the CEO of every year"
    else:
        return []
    return [f"{problem}. Read them with search_in_filing, query 'pay versus performance'."]


def _is_misscaled(performance: PayVersusPerformance) -> bool:
    return bool(_A_RATE.search(performance.measure)) and any(
        abs(year.values.get("measure", 0)) > _HIGHEST_RATE for year in performance.years
    )


def _warnings(rows: Sequence[PayRow]) -> list[str]:
    off = [f"{row.name} {row.year}" for row in rows if row.total is not None and not row.adds_up]
    blank = [f"{row.name} {row.year}" for row in rows if row.is_blank]
    untotaled = [f"{row.name} {row.year}" for row in rows if row.total is None and row.parts]
    warnings = []
    if rows[0].year < _FULL_TOTALS_SINCE:
        warnings.append(
            "Before fiscal 2006 a total, where given, may leave out stock and options, and options "
            "were reported in shares, not dollars. Check the table with search_in_filing."
        )
    if max(row.total or 0 for row in rows) < _LEAST_LIKELY_TOTAL:
        warnings.append(
            "These totals are too small for dollars: the filing probably shows thousands without "
            "saying so."
        )
    if off:
        warnings.append(
            f"The parts do not sum to the total for {', '.join(off)}. The filing may have an "
            "error of its own, or the table was misread: check it with search_in_filing."
        )
    if blank:
        warnings.append(
            f"The filing shows only dashes for {', '.join(blank)}: usually years in which someone "
            "was not one of the executives it had to report."
        )
    if untotaled:
        warnings.append(f"The filing gives no total for {', '.join(untotaled)}.")
    return warnings
