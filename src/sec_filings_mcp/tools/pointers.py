"""Where to read on when a section only refers to text in another place."""

import re
from datetime import date, timedelta

from sec_filings_mcp.edgar.companies import Companies
from sec_filings_mcp.edgar.filings import OpenFiling, ReadableDocument
from sec_filings_mcp.parse.sections import Section
from sec_filings_mcp.tools.output import Page

NOTE_NUMBER = re.compile(r"notes?\s*(?:no\b\.?|#)?\s*(\d{1,2}|[a-z])\b", re.I)
SHORT = 1_500
"""Characters: a section with fewer may be no more than a reference."""

_SHORT_NOTE = 500
_REFERS = re.compile(
    r"\bincorporat\w+\b.{0,60}\bby reference|\b(?:see|refer to|set forth|included|contained|found"
    r"|appears?|presented|captions?|pages?|notes? \d{1,2})\b", re.I
)  # fmt: skip
_NOTE_REFERS = re.compile(
    r"\bincorporat\w+\b.{0,60}\bby reference|"
    r"\b(?:see|refer to|(?:included|contained|described|disclosed|discussed) in)\b", re.I
)  # fmt: skip
_IN_THE_PROXY = re.compile(r"\b(?:proxy|information)\s+statement\b", re.I)
_PROXY_ITEMS = {"10", "11", "12", "13", "14"}
_PROXIES = {"DEF 14A", "DEFC14A", "DEF 14C"}
_BEFORE, _AFTER = timedelta(days=45), timedelta(days=240)
_LEAST_BYTES = 20_000
"""EX-13 of a foreign company is a certificate of a page or two."""
_PART_BYTES = 150_000


async def older_filings(
    companies: Companies, cik: str, page: Page, since: date | None
) -> list[str]:
    """Say at the end of a filer's list where the filings of the one it replaced are."""
    note = "" if page.next_offset else await companies.succession_note(cik, since)
    return [note] if note else []


def annual_report(filing: OpenFiling) -> str | None:
    """Return the exhibit with the annual report to shareholders, if there is one."""
    kinds = ("EX-13", "EX-15") if filing.index.form.startswith("20-F") else ("EX-13",)
    reports = [
        document
        for document in filing.index.documents
        if document.type.startswith(kinds) and not 0 < document.size < _LEAST_BYTES
    ]
    return max(reports, key=lambda document: document.size).type if reports else None


def canadian_report(filing: OpenFiling) -> str | None:
    """Say which exhibits hold the parts of a Form 40-F, which itself is a cover for them."""
    exhibits = [
        repr(document.type)
        for document in filing.index.documents
        if document.type.startswith(("EX-1", "EX-2", "EX-99")) and document.size > _PART_BYTES
        if not document.type.startswith("EX-10")
    ]
    if not filing.index.form.startswith("40-F") or not exhibits:
        return None
    return (
        "The annual information form, the financial statements and the MD&A of a 40-F are often "
        f"exhibits: read_filing with document={' or '.join(exhibits)}."
    )


async def where_to_read_on(
    companies: Companies, filing: OpenFiling, content: ReadableDocument, section: Section
) -> str | None:
    """Say where the text is that a short section only refers to, or nothing if it is whole."""
    text = content.text[section.start : section.end]
    is_note = section in content.notes
    refers = (_NOTE_REFERS if is_note else _REFERS).search(text)
    if not refers or len(text) > (_SHORT_NOTE if is_note else SHORT):
        return None
    note = "This section is short and seems to refer to text elsewhere."
    is_annual = filing.index.form.startswith("10-K")
    if is_annual and section.id in _PROXY_ITEMS and _IN_THE_PROXY.search(text):
        return f"{note} {await _about_the_proxy(companies, filing)}"
    numbers = {f"note {found[1].lower()}" for found in NOTE_NUMBER.finditer(text)}
    if named := [repr(s.id) for s in content.notes if s.id.lower() in numbers and s != section]:
        return f"{note} Read section={' and section='.join(named)}."
    if content.document == filing.index.primary and (report := annual_report(filing)):
        return f"{note} The annual report to shareholders is document={report!r}."
    return f"{note} Find it with search_in_filing, or among the sections of get_filing."


async def _about_the_proxy(companies: Companies, filing: OpenFiling) -> str:
    """Name the proxy statement for the meeting that follows an annual report."""
    filed = filing.index.filed
    found, _ = await companies.matching(
        filing.cik,
        lambda one: one.form in _PROXIES and filed - _BEFORE <= one.filed <= filed + _AFTER,
        since=filed - _BEFORE,
        enough=1,
    )
    if not found:
        if filed + _AFTER > date.today():
            return "That is the proxy statement, which is not on EDGAR yet."
        return f"That is the proxy statement, and none was filed by {filed + _AFTER}."
    proxy = min(found, key=lambda one: abs(one.filed - filed))
    return f"That is the proxy statement: {proxy.form} {proxy.accession}, filed {proxy.filed}."
