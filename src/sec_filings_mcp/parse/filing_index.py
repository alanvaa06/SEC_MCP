"""A filing's landing page: who filed it, when it became public, and the documents inside."""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from lxml import html

from sec_filings_mcp.errors import NotFoundError

_EDGAR_TIME = ZoneInfo("America/New_York")
_PARTY = re.compile(r"^(?P<name>.*?)\s*\((?P<role>[^()]*)\)\s*CIK\s*:?\s*(?P<cik>\d{1,10})", re.S)
_ITEM = re.compile(r"Item\s+(\d{1,2}(?:\.\d{2})?)\b")


@dataclass(frozen=True, slots=True)
class Party:
    """A company or person the filing is about or by."""

    cik: str
    name: str
    role: str


@dataclass(frozen=True, slots=True)
class Document:
    """One file inside a filing."""

    sequence: int
    type: str
    description: str
    name: str
    url: str
    size: int


@dataclass(frozen=True, slots=True)
class FilingIndex:
    """What the landing page says about a filing."""

    accession: str
    form: str
    filed: date
    accepted: str | None
    period: date | None
    items: tuple[str, ...]
    parties: tuple[Party, ...]
    documents: tuple[Document, ...]

    @property
    def filers(self) -> tuple[Party, ...]:
        """The companies it reports on: several for a joint report of a parent and subsidiaries."""
        return tuple({p.cik: p for p in self.parties if p.role == "Filer"}.values())

    @property
    def primary(self) -> Document:
        """The main document: the first one, or its text when that is a PDF."""
        first = self.documents[0]
        if first.name.lower().endswith(".pdf"):
            return next((d for d in self.documents if d.type == "TEXT-EXTRACT"), first)
        return first


def parse_filing_index(body: bytes, accession: str, url: str) -> FilingIndex:
    """Read a `-index.htm` page."""
    page = html.fromstring(body)
    facts = _facts(page)
    # The SEC's own notice that a registration statement is effective has a date of another name.
    filed = facts.get("Filing Date") or facts.get("Effectiveness Date")
    if not filed:
        raise NotFoundError(f"The SEC's page for {accession} has no filing on it: {url}")
    # `Form 8-K - Current report`; the description may be missing, but not its dash.
    form = _text(page.findall(".//*[@id='formName']")).partition(" -")[0].removeprefix("Form ")
    return FilingIndex(
        accession=accession,
        form=form.strip(),
        filed=date.fromisoformat(filed),
        accepted=_accepted(facts["Accepted"]),
        period=_period(facts.get("Period of Report")),
        items=tuple(_ITEM.findall(facts.get("Items", ""))),
        parties=tuple(_parties(page)),
        documents=tuple(_documents(page, url)),
    )


def _facts(page: html.HtmlElement) -> dict[str, str]:
    heads = page.xpath("//div[@class='infoHead']")
    return {_text([head]): _text(head.xpath("following-sibling::div[1]")) for head in heads}


def _accepted(value: str) -> str | None:
    if value.endswith("00:00:00"):
        return None  # Filings from the 1990s carry the day only.
    local = datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=_EDGAR_TIME)
    return local.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _period(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _parties(page: html.HtmlElement) -> list[Party]:
    parties = []
    for element in page.xpath("//span[@class='companyName']"):
        if match := _PARTY.match(_text([element])):
            parties.append(
                Party(match["cik"].zfill(10), match["name"].strip(), match["role"].strip())
            )
    return parties


def _documents(page: html.HtmlElement, url: str) -> list[Document]:
    documents = []
    for row in page.xpath("//table[@class='tableFile']//tr[td]"):
        sequence, description, _, kind, size = (_text([cell]) for cell in row.xpath("td")[:5])
        if not sequence.isdecimal():
            continue  # The complete-submission text file and its zip have no sequence.
        hrefs = row.xpath("td[3]//a/@href")
        target = urljoin(url, hrefs[0].removeprefix("/ix?doc=")) if hrefs else ""
        path = urlsplit(target).path
        if "/xsl" in path:
            continue  # The same XML document rendered as HTML.
        documents.append(
            Document(
                sequence=int(sequence),
                type=kind,
                description=description,
                name=path.rpartition("/")[2],
                url=target if not path.endswith("/") else "",
                size=int(size) if size.isdecimal() else 0,
            )
        )
    return documents


def _text(elements: list[html.HtmlElement]) -> str:
    return " ".join(elements[0].text_content().split()) if elements else ""
