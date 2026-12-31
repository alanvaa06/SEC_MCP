"""Filing documents as plain text a model can read, with the anchors that divide them.

Tables become one line per row with cells separated by ` | `, currency signs and closing
parentheses joined to their number. Hidden XBRL blocks, page numbers and running
"Table of Contents" links are dropped.
"""

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from html import unescape
from itertools import pairwise

from lxml import etree, html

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
_INLINE = frozenset({"span", "font", "a", "small", "b", "i"})
_SKIPPED = frozenset({"script", "style", "head", "title", "noscript", "ix:header"})
_HIDDEN = re.compile(r"display\s*:\s*none", re.I)
_PAGE_BREAK = re.compile(r"(?:page-)?break-(?:before|after)\s*:\s*(?:always|page)", re.I)
_BOLD = re.compile(r"font-weight\s*:\s*(?:bold|[6-9]00)", re.I)
_SPACES = re.compile(r"[\s\u200b\u200e\u200f\ufeff]+")
_RAISED = re.compile(r"vertical-align\s*:\s*(?:super|text-top)|(?<![\w-])top\s*:\s*-\s*[\d.]", re.I)
_NOTE_MARKS = re.compile(r"(?:\d{1,2}|[a-n])(?:\s*,\s*(?:\d{1,2}|[a-n]))*")
_POWER = re.compile(r"[-\u2013\u2212]?\d{1,2}")
_TEN = re.compile(r"(?:^|[x×*]\s*|and\s+|to\s+)10$")
_MEASURE = re.compile(r"(?:^|[\s\d])(?:m|ft|km|cm|mm|in|R|r)$")
_PAGE_NUMBER = re.compile(r"(?:page\s+)?[-–—(\s]*(?:[A-Z]-?)?\d{1,3}[-–—)\s]*|[ivxl]{1,6}", re.I)
_EDGE_NUMBER = re.compile(r"^\d{1,3}(?=\s*\|)|(?<=[|\s])\d{1,3}$")
_FOOTER_PAGES = 4
_PAGE_TOP = 3
_PART_HEAD = re.compile(r"PART\s+[IVX]+\W*", re.I)
_ITEM_HEAD = re.compile(r"(?:PART\s+[IVX]+\W*)?ITEMS?[\s|]*(\d{1,2}[A-C]?)\b", re.I)
_CONTENTS_LINK = re.compile(r"(?:back to |return to )?(?:table of )?contents", re.I)
_CLOSES_PREVIOUS = re.compile(r"[)%\]]+%?")
_OPENS_NEXT = re.compile(r"[$€£¥(]+|\(?[A-Z]{0,3}\$\(?")
_SGML_HEADER = re.compile(rb"\s*<DOCUMENT>\s*<TYPE>.{0,2000}?<TEXT>\s*", re.S)
"""What EDGAR puts before most documents: their type, number, file name and description."""
_HTML = re.compile(rb"<(?:html|body|div|p|font|tr|td|br)\b", re.I)
"""Tags that no plain text filing has. Those use `<TABLE>`, `<PAGE>`, `<S>` and `<C>`."""
_SGML_PAGE = re.compile(r"^[ \t]*<PAGE>[ \t\divx-]*$", re.I | re.M)
_SGML_TAG = re.compile(r"</?(?:PAGE|TABLE|CAPTION|S|C|FN|TEXT|DOCUMENT)>", re.I)
_ENTITY = re.compile(r"&(?:amp|lt|gt|quot|nbsp|#\d{2,4});")
_INLINE_TAG = re.compile(rb"</?(?:font|b|i|u|em|strong|big|small|span)\b[^>]{0,500}>", re.I)
_SGML_NOTE = re.compile(r"<F(\d{1,2})>", re.I)


@dataclass(slots=True)
class Line:
    """One line of rendered text and what the markup said about it."""

    text: str
    bold: bool = False
    links: tuple[tuple[str, str], ...] = ()
    """The places in the document it links to, each with the words that do."""

    @property
    def link_target(self) -> str | None:
        """The first place it links to."""
        return self.links[0][0] if self.links else None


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
    if header := _SGML_HEADER.match(body):
        body = body[header.end() :]
    if _HTML.search(body, 0, 4000):
        return _HtmlRenderer().render(body)
    return _plain(decode(body))


def parse_html(body: bytes) -> html.HtmlElement:
    """Parse an HTML document in whichever encoding it is."""
    encoding = "utf-8"
    try:
        body.decode("utf-8")
    except UnicodeDecodeError:
        encoding = "cp1252"
    parser = html.HTMLParser(encoding=encoding, huge_tree=True)
    try:
        tree = html.document_fromstring(body, parser=parser)
    except etree.ParserError:  # Nothing but a declaration, or tags cut short.
        return html.document_fromstring("<html><body></body></html>")
    if any("depth" in error.message for error in parser.error_log):
        # Past some 2,000 open tags the rest of the document is dropped without them.
        return html.document_fromstring(_INLINE_TAG.sub(b"", body), parser=parser)
    return tree


def is_raised(element: html.HtmlElement) -> bool:
    """Tell whether an element is set as a superscript, by its tag or by its style."""
    return element.tag == "sup" or (
        element.tag in _INLINE and _RAISED.search(element.get("style") or "") is not None
    )


def decode(body: bytes) -> str:
    """Decode a document: UTF-8 when it is, otherwise the Windows encoding older filings used."""
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return body.decode("cp1252", errors="replace")


def _plain(text: str) -> TextDocument:
    text = _SGML_PAGE.sub("", text.expandtabs(8))
    # Blanks in place of a tag keep the columns of a table where they were.
    text = _SGML_TAG.sub(lambda tag: " " * len(tag[0]), text)
    text = _ENTITY.sub(lambda entity: unescape(entity[0]).replace("\xa0", " "), text)
    lines = _SGML_NOTE.sub(r"(\1)", text).splitlines()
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
        self._links: list[tuple[str, str]] = []
        self._open_link: str | None = None
        self._anchors: dict[str, int] = {}
        self._breaks: set[int] = set()
        self._as_typed = 0

    def render(self, body: bytes) -> TextDocument:
        self._walk(parse_html(body), bold=False)
        self._end_line()
        return self._without_page_furniture()

    def _walk(self, root: html.HtmlElement, *, bold: bool) -> None:
        """Visit a tree in order, without recursion: tags left open nest hundreds deep."""
        to_visit = [(root, bold, False)]
        while to_visit:
            element, outer, is_closing = to_visit.pop()
            if not is_closing and (inner := self._open(element, bold=outer)) is not None:
                to_visit.append((element, outer, True))
                to_visit.extend((child, inner, False) for child in reversed(element))
                continue
            if is_closing:
                self._close(element)
            if element is not root:
                self._add(element.tail, bold=outer)

    def _open(self, element: html.HtmlElement, *, bold: bool) -> bool | None:
        """Start an element. Return whether its children are bold, or None to leave them out."""
        tag = element.tag
        if not isinstance(tag, str):
            return None
        style = element.get("style") or ""
        if tag in _SKIPPED or (style and _HIDDEN.search(style)):
            return None
        for name in (element.get("id"), element.get("name") if tag == "a" else None):
            if name:
                self._anchors.setdefault(name, len(self._lines))
        if tag in _BLOCKS or tag == "br":
            self._end_line()
        if tag == "hr" or (style and _PAGE_BREAK.search(style)):
            self._breaks.add(len(self._lines))
        if is_raised(element) and (mark := self._mark(element)):
            self._add(mark, bold=bold)
            return None
        if tag == "tr":
            self._row(element, bold=bold)
            self._end_line()
            return None
        if tag == "a" and (element.get("href") or "").startswith("#"):
            self._open_link = element.get("href")[1:]
        self._as_typed += tag == "pre"
        bold = bold or tag in {"b", "strong"} or bool(style and _BOLD.search(style))
        self._add(element.text, bold=bold)
        return bold

    def _mark(self, raised: html.HtmlElement) -> str | None:
        """Write a footnote mark so that it does not pass for a digit of the number before it."""
        text = " ".join(raised.text_content().split())
        before = "".join(self._parts[-3:])
        if _POWER.fullmatch(text) and _TEN.search(before):
            return f"^{text}"
        if not _NOTE_MARKS.fullmatch(text):
            return None
        if self._is_fraction(raised):  # As in 6 7/8.
            return f" {text}" if before[-1:].isdigit() else text
        return text if _MEASURE.search(before) else f"({text})"

    def _is_fraction(self, raised: html.HtmlElement) -> bool:
        after, following = raised.tail, raised.getnext()
        if not after and following is not None and isinstance(following.tag, str):
            after = following.text_content()
        return (after or "").lstrip().startswith(("/", "\u2044"))

    def _close(self, element: html.HtmlElement) -> None:
        if element.tag == "a":
            self._open_link = None
        if element.tag in _BLOCKS:
            self._end_line()
        self._as_typed -= element.tag == "pre"

    def _row(self, row: html.HtmlElement, *, bold: bool) -> None:
        cells: list[str] = []
        for cell in row:
            if cell.tag not in {"td", "th"} or _HIDDEN.search(cell.get("style") or ""):
                continue
            if cell.find(".//table") is not None or cell.find(".//tr") is not None:
                self._flush_cells(cells)
                self._walk(cell, bold=bold)
                continue
            inner = _HtmlRenderer()
            inner._walk(cell, bold=bold)
            inner._end_line()
            for name in inner._anchors:
                self._anchors.setdefault(name, len(self._lines))
            for line in inner._lines:
                self._links.extend(line.links)
                self._bold_chars += len(line.text) if line.bold else 0
            text = " ".join(line.text for line in inner._lines).strip()
            if not text:
                continue
            if cells and (_CLOSES_PREVIOUS.fullmatch(text) or _OPENS_NEXT.fullmatch(cells[-1])):
                cells[-1] += text
            else:
                cells.append(text)
        self._flush_cells(cells)

    def _flush_cells(self, cells: list[str]) -> None:
        if cells:
            self._parts = [" | ".join(cells)]
            self._end_line()
            cells.clear()

    def _add(self, text: str | None, *, bold: bool) -> None:
        if text and self._as_typed and "\n" in text:
            for line in text.splitlines(keepends=True):
                self._add(line.rstrip("\r\n"), bold=bold)
                if line.endswith("\n"):
                    self._end_line()
        elif text:
            self._parts.append(text)
            if bold:
                self._bold_chars += len(text.strip())
            if self._open_link and text.strip():
                if self._links and self._links[-1][0] == self._open_link:
                    text = self._links.pop()[1] + text
                self._links.append((self._open_link, text))

    def _end_line(self) -> None:
        text = "".join(self._parts)
        text = text.expandtabs(8).rstrip() if self._as_typed else _SPACES.sub(" ", text).strip()
        if text:
            is_bold = self._bold_chars >= len(text) * 0.8
            links = tuple((target, " ".join(words.split())) for target, words in self._links)
            self._lines.append(Line(text, is_bold, links))
        self._parts, self._bold_chars, self._links = [], 0, []

    def _running_lines(self) -> set[str]:
        """Find footers: lines at the bottom of many pages that differ only in page number."""
        seen = Counter(
            _without_number(self._lines[index].text)
            for position in self._breaks
            for index in _just_before(position, len(self._lines))
        )
        return {text for text, times in seen.items() if "#" in text and times >= _FOOTER_PAGES}

    def _running_heads(self) -> set[int]:
        """Find headers that name the Item each page belongs to: they pass for its heading."""
        tops: list[tuple[int, str]] = []
        for position in sorted(self._breaks):
            page = range(position, min(position + _PAGE_TOP, len(self._lines)))
            found = next(((i, item) for i in page if (item := self._item(i))), None)
            if found and found not in tops[-1:]:  # Two breaks in a row mark one page.
                tops.append(found)
        if sum(item == following for (_, item), (_, following) in pairwise(tops)) < _FOOTER_PAGES:
            return set()
        heads: set[int] = set()
        for (before, item_before), (top, item) in pairwise([(tops[0][0], ""), *tops]):
            # The one at the top of an Item's first page may be the only heading there is.
            page_end = min((at for at in self._breaks if at > top), default=len(self._lines))
            around = (*range(before + 1, top), *range(top + 1, min(top + 5, page_end)))
            if item == item_before or any(self._item(i) == item for i in around):
                heads.add(top)
                if top - 1 in range(before, top) and _PART_HEAD.fullmatch(
                    self._lines[top - 1].text
                ):
                    heads.add(top - 1)
        return heads

    def _item(self, index: int) -> str | None:
        match = _ITEM_HEAD.match(self._lines[index].text)
        return match[1].upper() if match else None

    def _without_page_furniture(self) -> TextDocument:
        """Drop page numbers, running heads and links back to the contents page."""
        dropped = self._running_heads() | {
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
