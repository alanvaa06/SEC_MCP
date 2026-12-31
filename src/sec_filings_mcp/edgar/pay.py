"""Finding what a company says it pays its executives."""

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta

from sec_filings_mcp.edgar.companies import Companies, Company
from sec_filings_mcp.edgar.filings import Filings, OpenFiling
from sec_filings_mcp.edgar.financials import FinancialData
from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.identifiers import index_url
from sec_filings_mcp.parse.pay import (
    PayRow,
    PayVersusPerformance,
    parse_summary_compensation,
    pay_ratio,
    read_pay_versus_performance,
    stated_currency,
)
from sec_filings_mcp.parse.pay_text import read_pay_as_text
from sec_filings_mcp.parse.submissions import Filing

# An annual report has the table only when there is no proxy, and its amendment when that is late.
_FORMS = ("DEF 14A", "DEF 14C", "DEFC14A", "10-K/A", "10-K")
_HEADING = re.compile(r"^(?:.{0,30}\s)?summary\s+compensation\s+table\W*(?:\(\w+\))?$", re.I | re.M)
_PROXIES = {"DEF 14A", "DEF 14C"}
_FOREIGN_FORMS = {"20-F", "40-F"}
_RECENT = timedelta(days=500)
_FILINGS_TO_TRY = 6
_FIRST_TOTALS = date(2007, 1, 1)
"""When the rules began to ask for a total that counts stock and options."""


@dataclass(frozen=True, slots=True)
class PayReport:
    """The pay tables of one filing."""

    filing: OpenFiling
    rows: Sequence[PayRow]
    ratio: tuple[float, str] | None
    performance: PayVersusPerformance | None
    has_untagged_performance: bool
    """The filing has a pay-versus-performance section, but none of its figures is tagged."""
    currency: str | None
    """What the filing says of its currency when that is not the US dollar."""
    is_from_text: bool
    """The table was read as running text, so the usual order told which part is which."""
    passed_over: OpenFiling | None
    """A newer proxy whose table could not be read."""


class ExecutivePay:
    """Reads pay out of proxy statements."""

    def __init__(self, companies: Companies, filings: Filings, financials: FinancialData) -> None:
        self._companies = companies
        self._filings = filings
        self._financials = financials

    async def latest(self, company: Company, as_of: date) -> PayReport:
        """Read the newest filing with a summary compensation table.

        It is one of the filer that the company replaced, if the company has filed none since.
        """
        try:
            return await self._latest(company, as_of)
        except NotFoundError:
            earlier = await self._companies.predecessor(company.cik)
            if earlier is None:
                raise
            return await self._latest(earlier.company, min(as_of, earlier.until))

    async def _latest(self, company: Company, as_of: date) -> PayReport:
        passed_over: OpenFiling | None = None
        for filing in await self._candidates(company.cik, as_of):
            opened = await self._filings.open(index_url(company.cik, filing.accession))
            body = await self._filings.body(opened, opened.index.primary)
            rows = await asyncio.to_thread(parse_summary_compensation, body)
            text = (await self._filings.read(opened, opened.index.primary)).text
            as_text = [] if rows else await asyncio.to_thread(read_pay_as_text, text)
            if rows or as_text:
                return replace(
                    await self._report(opened, rows or as_text, text),
                    is_from_text=bool(as_text),
                    passed_over=passed_over,
                )
            if filing.form in _PROXIES and _HEADING.search(text):
                passed_over = passed_over or opened
        raise NotFoundError(await self._why_none(company, as_of, passed_over))

    async def _candidates(self, cik: str, as_of: date) -> list[Filing]:
        def may_hold_pay(filing: Filing) -> bool:
            return filing.form in _FORMS and filing.filed <= as_of

        found, _ = await self._companies.matching(cik, may_hold_pay, enough=_FILINGS_TO_TRY)
        return [filing for filing in found if found[0].filed - filing.filed <= _RECENT]

    async def _report(self, opened: OpenFiling, rows: Sequence[PayRow], text: str) -> PayReport:
        try:
            facts = await self._financials.instance(opened)
        except NotFoundError:
            facts = []  # Tagged since 2023, and never by the smallest companies.
        performance = read_pay_versus_performance(facts, rows)
        is_mentioned = "pay versus performance" in text.lower()
        return PayReport(
            opened,
            rows,
            ratio=pay_ratio(text),
            performance=performance,
            has_untagged_performance=is_mentioned and performance is None,
            currency=stated_currency(text),
            is_from_text=False,
            passed_over=None,
        )

    async def _why_none(
        self, company: Company, as_of: date, unread: OpenFiling | None = None
    ) -> str:
        if unread:
            return (
                f"The proxy statement {company.name.rstrip('.')} filed on {unread.index.filed} "
                "lays out its summary compensation table in a way this tool cannot read. Use "
                f"search_in_filing with filing='{unread.accession}' and query "
                "'summary compensation table'."
            )
        filed, is_all = await self._companies.matching(
            company.cik, lambda filing: filing.filed <= as_of, enough=1
        )
        if not filed and is_all:
            return f"{company.name} had filed nothing with the SEC by {as_of}."
        forms = {filing.form for filing in filed}
        if forms & _FOREIGN_FORMS and not forms & set(_FORMS):
            what = f"{company.name} is a foreign private issuer and files no proxy statement."
            if "20-F" in forms:
                return (
                    f"{what} Its annual report covers pay, usually of all executives together: "
                    f"search_in_filing with filing='{company.cik} 20-F' and query "
                    "'aggregate compensation paid to directors and executive officers'."
                )
            return (
                f"{what} Its circular for the shareholders' meeting has the pay table: find it "
                f"with search_filings, company='{company.cik}', forms=['6-K'] and query "
                "'\"summary compensation table\"'."
            )
        if as_of < _FIRST_TOTALS:
            return (
                "Tables of before fiscal 2006 seldom have a total, and this tool reads only those "
                f"that do. Look for {company.name}'s with search_in_filing on its DEF 14A, "
                "with query 'summary compensation table'."
            )
        return await self._companies.succession_note(company.cik) or (
            "Could read no summary compensation table in the recent proxies and annual reports of "
            f"{company.name.rstrip('.')}. If it is an operating company, look for it with "
            "search_in_filing on its DEF 14A, with query 'summary compensation table', or on its "
            "424B4 if it went public lately. Funds and shell companies have none."
        )
