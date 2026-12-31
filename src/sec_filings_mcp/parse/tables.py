"""HTML tables as grids: which text sits over and beside which number."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from lxml import html

from sec_filings_mcp.parse.text import is_raised, parse_html

_LINE_TAGS = frozenset({"br", "p", "div", "li", "tr"})
_SPACES = re.compile(r"[\s\u200b\u200e\u200f\ufeff]+")
_FOOTNOTE = re.compile(r"[\s(*]*\(?[\d*†‡]{0,2}[a-z]?\)?[\s)*,]*")
_NEARBY = 60


@dataclass(frozen=True, slots=True)
class Cell:
    """A cell, the grid columns it covers, and its text line by line."""

    first: int
    last: int
    lines: tuple[str, ...]

    @property
    def text(self) -> str:
        """All of the cell's text."""
        return " ".join(self.lines)


Row = tuple[Cell, ...]


def html_tables(body: bytes) -> Iterator[html.HtmlElement]:
    """Yield the innermost tables of a document, in order."""
    for table in parse_html(body).iter("table"):
        if table.find(".//table") is None:
            yield table


def grid(table: html.HtmlElement) -> list[Row]:
    """Lay a table out in columns, leaving out empty cells and rows."""
    rows: list[Row] = []
    held: dict[int, tuple[int, Cell]] = {}  # Column -> rows left and the cell that spans them.
    for row in table.iter("tr"):
        cells: list[Cell] = []
        column = 0
        still_held = {}
        for cell in row:
            if cell.tag not in {"td", "th"}:
                continue
            while column in held:
                column = held[column][1].last + 1
            width = _span(cell, "colspan")
            made = Cell(column, column + width - 1, tuple(_lines(cell)))
            if made.lines:
                cells.append(made)
            if (height := _span(cell, "rowspan")) > 1:
                still_held[column] = (height - 1, made)
            column += width
        held = {at: (left - 1, cell) for at, (left, cell) in held.items() if left > 1} | still_held
        if cells:
            rows.append(tuple(cells))
    return rows


def text_before(table: html.HtmlElement) -> str:
    """Return the last text ahead of a table, where its title is."""
    nodes = table.xpath(f"preceding::text()[normalize-space()][position() <= {_NEARBY}]")
    return _SPACES.sub(" ", " ".join(str(node) for node in nodes))


def column_titles(header: Sequence[Row], width: int) -> list[str]:
    """Join the header cells over each column, top to bottom. Titles of the whole table are not
    about any column and are left out."""
    titles: list[list[str]] = [[] for _ in range(width)]
    for row in header:
        for cell in row:
            if cell.last - cell.first + 1 > width * 0.6:
                continue
            for column in range(cell.first, min(cell.last + 1, width)):
                titles[column].append(cell.text)
    return [" ".join(words) for words in titles]


def _span(cell: html.HtmlElement, name: str) -> int:
    value = cell.get(name) or ""
    return max(1, min(int(value), 200)) if value.isdecimal() else 1


def _lines(cell: html.HtmlElement) -> Iterator[str]:
    parts: list[str] = []
    for text in _pieces(cell):
        if text is not None:
            parts.append(text)
            continue
        if line := _SPACES.sub(" ", "".join(parts)).strip():
            yield line
        parts.clear()
    if line := _SPACES.sub(" ", "".join(parts)).strip():
        yield line


def _pieces(element: html.HtmlElement) -> Iterator[str | None]:
    """Yield the text of a cell without footnote marks, and None where a line ends."""
    yield element.text or ""
    for child in element:
        if isinstance(child.tag, str) and not (
            is_raised(child) and _FOOTNOTE.fullmatch(child.text_content())
        ):
            if child.tag in _LINE_TAGS:
                yield None
            yield from _pieces(child)
            if child.tag in _LINE_TAGS:
                yield None
        yield child.tail or ""
