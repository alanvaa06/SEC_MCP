"""Opening filings and reading the documents inside them."""

import asyncio
import re
from collections import OrderedDict
from dataclasses import dataclass, replace

from sec_filings_mcp.edgar.companies import Companies
from sec_filings_mcp.errors import InvalidInputError, NotFoundError
from sec_filings_mcp.parse.filing_index import Document, FilingIndex, parse_filing_index
from sec_filings_mcp.parse.identifiers import (
    FilingRef,
    index_url,
    normalize_cik,
    parse_filing_ref,
    submission_url,
)
from sec_filings_mcp.parse.sections import Section, find_sections
from sec_filings_mcp.parse.submission import SubmittedDocument, split_submission
from sec_filings_mcp.parse.submissions import Filing
from sec_filings_mcp.parse.text import TextDocument, render
from sec_filings_mcp.parse.xml_text import is_xml_form, render_xml
from sec_filings_mcp.sec.client import FOREVER, SecClient
from sec_filings_mcp.sec.search import find_filer

_LATEST = re.compile(
    r"(?P<company>.+?)\s+(?P<form>[0-9A-Z][0-9A-Z/ -]*?)(?:\s+(?P<year>(?:19|20)\d{2}))?"
)
_FORM = re.compile(
    r"(?:\d+-?[A-Z]+|[A-Z]+-?\d+|SCHEDULE|DEF|PRE|N)[0-9A-Z/ -]*|[3-5]|144|D|C", re.I
)
_BINARY = re.compile(rb"^(?:%PDF|\x89PNG|\xff\xd8\xff|GIF8|PK\x03\x04|begin \d{3} )")
_RENDERED_DOCUMENTS = 12


@dataclass(frozen=True, slots=True)
class OpenFiling:
    """A filing together with the folder it was found in."""

    cik: str
    index: FilingIndex

    @property
    def accession(self) -> str:
        """The filing's accession number."""
        return self.index.accession

    @property
    def url(self) -> str:
        """The filing's landing page, for people."""
        return index_url(self.cik, self.index.accession)


@dataclass(frozen=True, slots=True)
class ReadableDocument:
    """A document's text and the sections it divides into."""

    document: Document
    text: str
    sections: tuple[Section, ...]
    content: TextDocument


class Filings:
    """Finds filings from what a caller knows about them, and reads their documents."""

    def __init__(self, client: SecClient, companies: Companies) -> None:
        self._client = client
        self._companies = companies
        self._rendered: OrderedDict[str, ReadableDocument] = OrderedDict()

    async def open(self, filing: str) -> OpenFiling:
        """Open a filing by accession number, sec.gov URL, or company and form (`AAPL 10-K`)."""
        try:
            ref = parse_filing_ref(filing)
        except InvalidInputError:
            ref = await self._latest(filing)
        for cik in await self._folders(ref):
            url = index_url(cik, ref.accession)
            try:
                body = await self._client.get(url, ttl=FOREVER)
            except NotFoundError:
                continue
            index = parse_filing_index(body, ref.accession, url)
            self._client.cache.remember_filers({ref.accession: cik})
            return OpenFiling(cik, index)
        raise NotFoundError(
            f"Could not find filing {ref.accession}. EDGAR needs the filer's CIK to locate it: "
            "pass the filing's sec.gov URL, or find it with list_filings."
        )

    async def _latest(self, text: str) -> FilingRef:
        """Read `AAPL 10-K` as Apple's latest 10-K, and `AAPL 10-K 2023` as the one for 2023."""
        match = _LATEST.fullmatch(text.strip())
        if match is None or not _FORM.fullmatch(match["form"]):
            raise InvalidInputError(
                f"{text!r} is not a filing. Pass an accession number (0000320193-26-000026), its "
                "sec.gov URL, or a company and form such as 'AAPL 10-K' or 'AAPL 10-K 2023'."
            )
        company = await self._companies.resolve(match["company"])
        form, year = match["form"].upper(), match["year"]
        newest = await self._newest(company.cik, form, int(year) if year else None)
        if newest is None:
            period = f" for a period ending in {year}" if year else ""
            advice = (
                await self._companies.succession_note(company.cik)
                or "See what it files with list_filings."
            )
            raise NotFoundError(f"{company.name} has no {form}{period}. {advice}")
        return FilingRef(newest.accession, company.cik)

    async def _newest(self, cik: str, form: str, year: int | None) -> Filing | None:
        for complete in (False, True):
            filings = (
                await self._companies.filings(cik)
                if complete
                else (await self._companies.history(cik)).filings
            )
            for filing in filings:
                if filing.form == form and (
                    year is None or (filing.period is not None and filing.period.year == year)
                ):
                    return filing
        return None

    async def _folders(self, ref: FilingRef) -> list[str]:
        """List the filers whose folder may hold the filing, likeliest first."""
        if ref.cik:
            return [ref.cik]
        if known := self._client.cache.filer_of(ref.accession):
            return [known]
        if found := await find_filer(self._client, ref.accession):
            return [normalize_cik(found)]
        # Accession numbers start with the CIK of whoever submitted, often the filer itself.
        return [ref.accession.partition("-")[0]]

    async def document(self, filing: OpenFiling, name: str = "") -> Document:
        """Pick a document of a filing by file name, type (`EX-99.1`) or sequence number."""
        documents = filing.index.documents
        if not documents:
            raise NotFoundError(f"Filing {filing.accession} lists no documents: {filing.url}")
        if not name:
            return filing.index.primary
        wanted = name.strip().upper()
        for matches in (
            [d for d in documents if wanted in {d.name.upper(), d.type.upper(), str(d.sequence)}],
            [d for d in documents if d.type.upper().startswith(wanted)],
        ):
            if matches:
                return matches[0]
        available = ", ".join(f"{d.type} ({d.name})" if d.name else d.type for d in documents[:25])
        raise NotFoundError(f"{filing.accession} has no document {name!r}. It has: {available}.")

    async def body(self, filing: OpenFiling, document: Document) -> bytes:
        """Return a document's raw bytes."""
        if document.url:
            try:
                return await self._client.get(document.url, ttl=FOREVER)
            except NotFoundError:
                pass  # Some filings of around 2001 list files that exist only in the submission.
        for submitted in await self._submission(filing):
            if submitted.sequence == document.sequence:
                return submitted.body
        raise NotFoundError(f"The SEC lists {document.type} of {filing.accession} but has no file.")

    async def _submission(self, filing: OpenFiling) -> list[SubmittedDocument]:
        url = submission_url(filing.cik, filing.accession)
        return split_submission(await self._client.get(url, ttl=FOREVER))

    async def read(self, filing: OpenFiling, document: Document) -> ReadableDocument:
        """Return a document as text with its sections located."""
        key = f"{filing.accession}/{document.sequence}"
        if key not in self._rendered:
            body = await self.body(filing, document)
            if _BINARY.match(body):
                raise NotFoundError(
                    f"{document.name or document.type} is not a text document. "
                    f"A person can open it at {document.url or filing.url}."
                )
            self._rendered[key] = await asyncio.to_thread(_read, body, document, filing.index.form)
        self._rendered.move_to_end(key)
        while len(self._rendered) > _RENDERED_DOCUMENTS:
            self._rendered.popitem(last=False)
        return self._rendered[key]


def _read(body: bytes, document: Document, form: str) -> ReadableDocument:
    if is_xml_form(body):
        content, sections = render_xml(body)
    else:
        content = render(body)
        sections = find_sections(content, form if document.sequence == 1 else document.type)
    if document.size == 0:
        document = replace(document, size=len(body))
    return ReadableDocument(document, content.text, tuple(sections), content)
