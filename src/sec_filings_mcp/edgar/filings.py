"""Opening filings and reading the documents inside them."""

import asyncio
import re
from collections import OrderedDict
from dataclasses import dataclass, replace

from sec_filings_mcp.edgar.companies import Companies
from sec_filings_mcp.errors import InvalidInputError, NotFoundError
from sec_filings_mcp.parse.filing_index import Document, FilingIndex, parse_filing_index
from sec_filings_mcp.parse.forms import FilingRequest, parse_request
from sec_filings_mcp.parse.identifiers import (
    FilingRef,
    index_url,
    normalize_cik,
    parse_filing_ref,
    submission_url,
)
from sec_filings_mcp.parse.notes import find_notes
from sec_filings_mcp.parse.sections import Section, find_sections
from sec_filings_mcp.parse.submission import SubmittedDocument, split_submission
from sec_filings_mcp.parse.submissions import own_reports
from sec_filings_mcp.parse.text import TextDocument, render
from sec_filings_mcp.parse.xml_text import is_xml_form, render_xml
from sec_filings_mcp.sec.client import FOREVER, SecClient
from sec_filings_mcp.sec.search import find_filer

_BINARY = re.compile(rb"^(?:%PDF|\x89PNG|\xff\xd8\xff|GIF8|PK\x03\x04|begin \d{3} )")
_RENDERED_DOCUMENTS = 12
_ANNUAL_REPORTS = ("10-K", "20-F", "40-F", "N-CSR", "1-K")


@dataclass(frozen=True, slots=True)
class OpenFiling:
    """A filing together with the folder it was found in."""

    cik: str
    index: FilingIndex
    is_named: bool = False
    """The caller named the company, or its folder: in a joint report, whose part to show."""

    @property
    def is_joint(self) -> bool:
        """True for one report of several companies, such as a parent and its utilities."""
        return len(self.index.filers) > 1

    @property
    def filer(self) -> str:
        """The name of the company whose folder it was found in."""
        return next((p.name for p in self.index.parties if p.cik == self.cik), self.cik)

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
    notes: tuple[Section, ...] = ()
    """The notes to the financial statements, which lie inside a section."""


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
            ref = await self._requested(filing)
        for cik in await self._folders(ref):
            url = index_url(cik, ref.accession)
            try:
                body = await self._client.get(url, ttl=FOREVER)
            except NotFoundError:
                continue
            index = parse_filing_index(body, ref.accession, url)
            self._client.cache.remember_filers({ref.accession: cik})
            return OpenFiling(cik, index, is_named=ref.cik is not None)
        raise NotFoundError(
            f"Could not find filing {ref.accession}. EDGAR needs the filer's CIK to locate it: "
            "pass the filing's sec.gov URL, or find it with list_filings."
        )

    async def _requested(self, text: str) -> FilingRef:
        """Read `AAPL 10-K` as Apple's latest 10-K, and `AAPL 10-K 2023` as the one for 2023."""
        request = parse_request(text)
        if request is None:
            raise InvalidInputError(
                f"{text!r} is not a filing. Pass an accession number (0000320193-26-000026), its "
                "sec.gov URL, or a company and form such as 'AAPL 10-K' or 'AAPL 10-K 2023'."
            )
        company = await self._companies.resolve(request.company)
        if found := await self._newest(company.cik, request):
            return found
        earlier = await self._companies.predecessor(company.cik)
        if earlier and (found := await self._newest(earlier.company.cik, request)):
            return found
        period = f" for a period that ended in {request.ended}" if request.ended else ""
        advice = await self._companies.succession_note(company.cik)
        if not advice:
            forms = {f.form for f in (await self._companies.history(company.cik)).filings}
            annual = next((f for f in _ANNUAL_REPORTS if f in forms - {request.form}), None)
            advice = f"Its annual reports are on form {annual}. " if annual and not period else ""
            advice += "See what it files with list_filings."
        raise NotFoundError(f"{company.name} has no {request.form}{period}. {advice}")

    async def _newest(self, cik: str, request: FilingRequest) -> FilingRef | None:
        found, _ = await self._companies.matching(
            cik,
            lambda filing: request.fits(filing.form, filing.period or filing.filed),
            enough=0,
        )
        return FilingRef(own_reports(found)[0].accession, cik) if found else None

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
            # Full-text search knows some files of around 2001 by the end of their name only.
            [d for d in documents if d.name.upper().endswith(f"-{wanted}")],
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
        notes: tuple[Section, ...] = ()
    else:
        content = render(body)
        sections = find_sections(content, form if document.sequence == 1 else document.type)
        notes = find_notes(content, sections)
    if document.size == 0:
        document = replace(document, size=len(body))
    return ReadableDocument(document, content.text, tuple(sections), content, notes)
