"""Filing documents as plain text a model can read, with the anchors that divide them.

Tables become one line per row with cells separated by ` | `, currency signs and closing
parentheses joined to their number. Hidden XBRL blocks, page numbers and running
"Table of Contents" links are dropped.
"""

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field

from lxml import html

_BLOCKS = frozenset(
    {
        *(
            "address",
            "article",
            "blockquote",
            "body",
            "center",
            "dd",
            "div",
            "dl",
            "dt",
            "fieldset",
        ),
        *("footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "ol"),
        *("p", "pre", "section", "table", "tbody", "thead", "tfoot", "tr", "ul"),
    }
)
_SKIPPED = frozenset({"script", "style", "head", "title", "noscript", "ix:header"})
_HIDDEN = re.compile(r"display\s*:\s*none", re.I)
_PAGE_BREAK = re.compile(r"(?:page-)?break-(?:before|after)\s*:\s*(?:always|page)", re.I)
_BOLD = re.compile(r"font-weight\s*:\s*(?:bold|[6-9]00)", re.I)
_SPACES = re.compile(r"[\s\u200b\ufeff]+")
_PAGE_NUMBER = re.compile(r"(?:page\s+)?[-–—(\s]*(?:[A-Z]-?)?\d{1,3}[-–—)\s]*|[ivxl]{1,6}", re.I)
_EDGE_NUMBER = re.compile(r"^\d{1,3}(?=\s*\|)|(?<=[|\s])\d{1,3}$")
_FOOTER_PAGES = 4
_CONTENTS_LINK = re.compile(r"(?:back to |return to )?(?:table of )?contents", re.I)
_CLOSES_PREVIOUS = re.compile(r"[)%\]]+%?")
_OPENS_NEXT = re.compile(r"[$€£¥(]+|\(?[A-Z]{0,3}\$\(?")
_SGML_HEADER = re.compile(rb"\s*<DOCUMENT>\s*<TYPE>.{0,2000}?<TEXT>\s*", re.S)
"""What EDGAR puts before most documents: their type, number, file name and description."""
_SGML_TAG = re.compile(r"^\s*</?(?:PAGE|TABLE|CAPTION|S|C|FN|F\d+|TEXT)>.*$", re.I | re.M)


@dataclass(slots=True)
class Line:
    """One line of rendered text and what the markup said about it."""

    text: str
    bold: bool = False
    link_target: str | None = None


@dataclass(slots=True)
class TextDocument:
    """A document's text plus where its internal links point."""

    lines: list[Line]
    anchors: dict[str, int] = field(default_factory=dict)

    @property
    def text(self) -> str:
        """The whole document."""
        return "\n".join(line.text for line in self.lines)

    def offsets(self) -> list[int]:
        """Return the character position where each line starts."""
        offsets, position = [], 0
        for line in self.lines:
            offsets.append(position)
            position += len(line.text) + 1
        return offsets


def render(body: bytes) -> TextDocument:
    """Convert a filing document, HTML or plain text, to readable text."""
    head = body[:4000].lower()
    if b"<html" in head or b"<body" in head or b"<div" in head or b"<p>" in head or b"<p " in head:
        return _HtmlRenderer().render(body)
    return _plain(decode(body))


def parse_html(body: bytes) -> html.HtmlElement:
    """Parse an HTML document in whichever encoding it is."""
    if header := _SGML_HEADER.match(body):
        body = body[header.end() :]
    encoding = "utf-8"
    try:
        body.decode("utf-8")
    except UnicodeDecodeError:
        encoding = "cp1252"
    parser = html.HTMLParser(encoding=encoding, huge_tree=True)
    return html.document_fromstring(body, parser=parser)


def decode(body: bytes) -> str:
    """Decode a document: UTF-8 when it is, otherwise the Windows encoding older filings used."""
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return body.decode("cp1252", errors="replace")


def _plain(text: str) -> TextDocument:
    lines = _SGML_TAG.sub("", text.expandtabs(8)).splitlines()
    kept: list[Line] = []
    for raw in lines:
        line = raw.rstrip()
        if line or (kept and kept[-1].text):
            kept.append(Line(line))
    return TextDocument(kept)


class _HtmlRenderer:
    """Walks the tree once, building lines as blocks open and close."""

    def __init__(self) -> None:
        self._lines: list[Line] = []
        self._parts: list[str] = []
        self._bold_chars = 0
        self._link: str | None = None
        self._anchors: dict[str, int] = {}
        self._breaks: set[int] = set()

    def render(self, body: bytes) -> TextDocument:
        self._walk(parse_html(body), bold=False)
        self._end_line()
        return self._without_page_furniture()

    def _walk(self, element: html.HtmlElement, *, bold: bool) -> None:
        tag = element.tag
        if not isinstance(tag, str):
            return
        style = element.get("style") or ""
        if tag in _SKIPPED or (style and _HIDDEN.search(style)):
            return
        for name in (element.get("id"), element.get("name") if tag == "a" else None):
            if name:
                self._anchors.setdefault(name, len(self._lines))
        block = tag in _BLOCKS
        if block or tag == "br":
            self._end_line()
        if tag == "hr" or (style and _PAGE_BREAK.search(style)):
            self._breaks.add(len(self._lines))
        if tag == "tr":
            self._row(element, bold=bold)
        else:
            bold = bold or tag in {"b", "strong"} or bool(style and _BOLD.search(style))
            if tag == "a" and (element.get("href") or "").startswith("#"):
                self._link = element.get("href")[1:]
            self._add(element.text, bold=bold)
            for child in element:
                self._walk(child, bold=bold)
                self._add(child.tail, bold=bold)
        if block:
            self._end_line()

    def _row(self, row: html.HtmlElement, *, bold: bool) -> None:
        cells: list[str] = []
        for cell in row:
            if cell.tag not in {"td", "th"} or _HIDDEN.search(cell.get("style") or ""):
                continue
            if cell.find(".//table") is not None or cell.find(".//tr") is not None:
                self._flush_cells(cells)
                self._walk_children(cell, bold=bold)
                continue
            inner = _HtmlRenderer()
            inner._walk_children(cell, bold=bold)
            inner._end_line()
            for name, _ in inner._anchors.items():
                self._anchors.setdefault(name, len(self._lines))
            for line in inner._lines:
                self._link = self._link or line.link_target
                self._bold_chars += len(line.text) if line.bold else 0
            text = " ".join(line.text for line in inner._lines).strip()
            if not text:
                continue
            if cells and (_CLOSES_PREVIOUS.fullmatch(text) or _OPENS_NEXT.fullmatch(cells[-1])):
                cells[-1] += text
            else:
                cells.append(text)
        self._flush_cells(cells)

    def _walk_children(self, element: html.HtmlElement, *, bold: bool) -> None:
        for name in (element.get("id"),):
            if name:
                self._anchors.setdefault(name, len(self._lines))
        bold = bold or bool(_BOLD.search(element.get("style") or ""))
        self._add(element.text, bold=bold)
        for child in element:
            self._walk(child, bold=bold)
            self._add(child.tail, bold=bold)

    def _flush_cells(self, cells: list[str]) -> None:
        if cells:
            self._parts = [" | ".join(cells)]
            self._end_line()
            cells.clear()

    def _add(self, text: str | None, *, bold: bool) -> None:
        if text:
            self._parts.append(text)
            if bold:
                self._bold_chars += len(text.strip())

    def _end_line(self) -> None:
        text = _SPACES.sub(" ", "".join(self._parts)).strip()
        if text:
            self._lines.append(Line(text, self._bold_chars >= len(text) * 0.8, self._link))
        self._parts, self._bold_chars, self._link = [], 0, None

    def _running_lines(self) -> set[str]:
        """Find footers: lines at the bottom of many pages that differ only in page number."""
        seen = Counter(
            _without_number(self._lines[index].text)
            for position in self._breaks
            for index in _just_before(position, len(self._lines))
        )
        return {text for text, times in seen.items() if "#" in text and times >= _FOOTER_PAGES}

    def _without_page_furniture(self) -> TextDocument:
        """Drop page numbers beside page breaks and links back to the contents page."""
        dropped = {
            index
            for index, line in enumerate(self._lines)
            if line.link_target and _CONTENTS_LINK.fullmatch(line.text)
        }
        footers = self._running_lines()
        for position in self._breaks:
            for index in _just_before(position, len(self._lines)):
                if index in dropped:
                    continue
                text = self._lines[index].text
                if not _PAGE_NUMBER.fullmatch(text) and _without_number(text) not in footers:
                    break
                dropped.add(index)
        new_index: list[int] = []
        kept: list[Line] = []
        for index, line in enumerate(self._lines):
            new_index.append(len(kept))
            if index not in dropped:
                kept.append(line)
        new_index.append(len(kept))
        return TextDocument(kept, {name: new_index[at] for name, at in self._anchors.items()})


def _just_before(position: int, count: int) -> Iterator[int]:
    """Yield the last few lines of a page, from the bottom up."""
    yield from (index for index in range(position - 1, position - 4, -1) if 0 <= index < count)


def _without_number(text: str) -> str:
    return _EDGE_NUMBER.sub("#", text)
