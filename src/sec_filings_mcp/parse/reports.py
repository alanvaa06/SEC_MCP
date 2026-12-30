"""Statements and tagged notes as a filing presents them, from the SEC's rendering of its XBRL.

EDGAR renders each part of a filing's XBRL as a numbered report: `R4.htm` since 2011 and `R4.xml`
before. They keep the company's own line items, order and labels, custom ones included.
"""

import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Literal

from lxml import etree, html

from sec_filings_mcp.parse.instance import Dimension
from sec_filings_mcp.parse.numbers import number
from sec_filings_mcp.parse.xml_text import parse_xml

StatementName = Literal["income", "balance", "cash_flow", "comprehensive_income", "equity"]
Category = Literal["cover", "statement", "note", "table", "detail", "policy", "other"]
Value = float | str | None

_STATEMENT_TITLES: Mapping[StatementName, re.Pattern[str]] = {
    "income": re.compile(
        r"operations|(?<!comprehensive )\bincome\b|\bearnings\b|profit (or|and) loss|expenses", re.I
    ),
    "balance": re.compile(
        r"balance sheet|financial (position|condition)|assets and liabilities", re.I
    ),
    "cash_flow": re.compile(r"cash ?flow", re.I),
    "comprehensive_income": re.compile(r"comprehensive", re.I),
    "equity": re.compile(r"equity|capital|deficit|(share|stock)holders|net assets", re.I),
}
_NOT_INCOME = re.compile(r"balance|cash ?flow|equity|financial (position|condition)", re.I)
_CATEGORIES: Mapping[str, Category] = {
    "cover": "cover",
    "document": "cover",
    "statement": "statement",
    "polic": "policy",
    "table": "table",
    "detail": "detail",
    "note": "note",
    "disclosure": "note",
}
_SCALE = {"thousand": 10**3, "million": 10**6, "billion": 10**9, "trillion": 10**12}
_SCALES = re.compile(r"([^\s,]+)\s+in\s+(thousand|million|billion|trillion)s?", re.I)
_PLAIN_SCALE = re.compile(r"^\s*in\s+(thousand|million|billion|trillion)s?", re.I)
_TRAILING_SCALES = re.compile(
    r"(,?\s+\S+\s+in\s+(thousand|million|billion|trillion)s?)+(, unless.*)?$", re.I
)
_CURRENCY = re.compile(r" - ([A-Z]{3}) \(")
_CONCEPT = re.compile(r"defref_([^']+)'")
_NUMBER = re.compile(r"^\(?-?[^\d\w(]*[A-Za-z]{0,4}\$?\s*\(?-?[\d,]*\.?\d+\)?\s*%?$")
_DATA_TYPE = re.compile(r"Data Type:?\s*</strong>\s*</td>\s*<td>([^<]+)<", re.S)
_BLANK = {"", "\xa0", "-", "—"}
_HEADING_ROWS = 2
_FOOTNOTE_MARKS = re.compile(r"\[\d+\]|,|\s")
_COLUMN_CURRENCY = re.compile(r"\b([A-Z]{3}) \(([^)\s]+)\)")


@dataclass(frozen=True, slots=True)
class ReportEntry:
    """A line of the list of reports in `FilingSummary.xml`."""

    number: int
    title: str
    category: Category
    file: str


@dataclass(frozen=True, slots=True)
class ReportRow:
    """A line item; `values` lines up with the report's columns."""

    label: str
    concept: str
    values: tuple[Value, ...]

    @property
    def is_heading(self) -> bool:
        """True for a caption with no values of its own."""
        return all(value is None for value in self.values)


@dataclass(frozen=True, slots=True)
class Report:
    """One statement or note table, with numbers in base units."""

    title: str
    columns: tuple[str, ...]
    rows: tuple[ReportRow, ...]
    currency: str = ""
    """Set when the whole report is in one; else the column names say."""


def parse_filing_summary(body: bytes) -> list[ReportEntry]:
    """List the reports of a filing."""
    entries = []
    for node in parse_xml(body).iter("Report"):
        file = node.findtext("HtmlFileName") or node.findtext("XmlFileName") or ""
        number = re.fullmatch(r"R(\d+)\.(htm|xml)", file)
        if number is None:
            continue
        category = _category(node.findtext("MenuCategory"), node.findtext("LongName") or "")
        title = " ".join((node.findtext("ShortName") or "").split())
        entries.append(ReportEntry(int(number[1]), title, category, file))
    return entries


def _category(menu: str | None, long_name: str) -> Category:
    name = (menu or long_name.partition(" - ")[2].partition(" - ")[0]).strip().lower()
    if name in {"notes", "note", "disclosure"} and menu is None:
        # Before 2014 the kind of note was only in its name: "... (Details)".
        kind = re.search(r"\((policies|tables|details?)\b", long_name.lower())
        name = kind[1] if kind else "notes"
    return next((kind for start, kind in _CATEGORIES.items() if name.startswith(start)), "other")


def find_statements(entries: Sequence[ReportEntry], name: StatementName) -> list[ReportEntry]:
    """Pick the reports that hold a financial statement, likeliest first."""
    statements = [
        entry
        for entry in entries
        if entry.category == "statement" and "parenthetical" not in entry.title.lower()
    ]
    pattern = _STATEMENT_TITLES[name]
    matches = [entry for entry in statements if pattern.search(entry.title)]
    if name == "income":
        matches = [entry for entry in matches if not _NOT_INCOME.search(entry.title)]
        # "Operations and comprehensive income" is one statement; a pure one comes second.
        matches.sort(key=lambda e: bool(re.search("comprehensive", e.title, re.I)))
        if not matches:  # Some only file a statement of comprehensive income, which starts with it.
            matches = [e for e in statements if re.search("comprehensive", e.title, re.I)]
    if name == "comprehensive_income":
        matches.sort(key=lambda e: bool(re.search("operations|earnings", e.title, re.I)))
    if name == "equity":
        matches = [
            e for e in matches if not re.search("balance|cash ?flow|liabilit", e.title, re.I)
        ]
    return matches


def name_in(report: Report, company: Dimension) -> str:
    """Return what a joint report calls one of its companies, if it has rows of its own."""
    axis, member = company
    heading = f"{axis}={member.replace(':', '_', 1)}"
    names = (row.label.split(" | ")[0] for row in report.rows if row.concept == heading)
    return next(names, "")


def rows_of(report: Report, company: Dimension) -> Report | None:
    """Return the rows of a joint report that are under one company's name."""
    name = name_in(report, company)
    rows: list[ReportRow] = []
    is_inside = False
    for row in report.rows:
        if row.is_heading and "Axis=" in row.concept:
            words = row.label.split(" | ")
            is_inside = name in words
            if is_inside and len(words) > 1:
                words.remove(name)
                rows.append(replace(row, label=" | ".join(words)))
        elif is_inside:
            rows.append(row)
    return replace(report, rows=tuple(rows)) if rows else None


def columns_of(report: Report, names: Collection[str]) -> Report | None:
    """Return the columns of a joint report that have one company's name, or another of its."""
    name = "|".join(map(re.escape, names))
    at_an_end = re.compile(rf"^(?:{name})(?: |$)|(?:^| )(?:{name})$")
    places = {
        place: (at_an_end.sub("", column) if names else column) or "Total"
        for place, column in enumerate(report.columns)
    }
    own = [place for place, column in places.items() if column != report.columns[place]]
    rows = [
        replace(row, values=tuple(row.values[place] for place in own))
        for row in report.rows
        if row.is_heading or any(row.values[place] is not None for place in own)
    ]
    if all(row.is_heading for row in rows):
        return None
    return replace(report, columns=tuple(places[place] for place in own), rows=tuple(rows))


def parse_report(body: bytes, file: str) -> Report:
    """Read a rendered report, whichever format it is in."""
    return _parse_xml_report(body) if file.endswith(".xml") else _parse_html_report(body)


def _parse_html_report(body: bytes) -> Report:
    page = html.fromstring(body)
    table = next(
        (t for t in page.iter("table") if "report" in (t.get("class") or "").split()), None
    )
    if table is None:
        return Report("", (), ())
    types = _data_types(body)
    heads = [row for row in table.iter("tr") if row.find("th") is not None and not _label(row)]
    title, columns = _headings(heads)
    scales = _Scales(title, columns)
    rows = []
    for row in table.iter("tr"):
        label = _label(row)
        if label is None:
            continue
        found = _CONCEPT.search("".join(link.get("onclick") or "" for link in label.iter("a")))
        concept = found[1].replace("_", ":", 1) if found else ""
        texts = [_clean(cell) for cell in row.findall("td")[1:] if _is_value(cell)]
        cells = (texts + [""] * len(columns))[: len(columns)]
        kind = types.get(found[1] if found else "", "")
        values = tuple(scales.read(text, kind, column) for column, text in enumerate(cells))
        rows.append(ReportRow(_clean(label), concept, values))
    return Report(
        _TRAILING_SCALES.sub("", re.split(r" - (?=[A-Z]{3} \()", title)[0]).strip(),
        tuple(columns),
        tuple(rows),
        _currency(title),
    )


def _currency(heading: str) -> str:
    found = _CURRENCY.search(heading)
    return found[1] if found else ""


def _label(row: html.HtmlElement) -> html.HtmlElement | None:
    first = row.find("td")
    if first is not None and (first.get("class") or "").split()[:1] in (["pl"], ["rh"]):
        return first
    return None


def _is_value(cell: html.HtmlElement) -> bool:
    return (cell.get("class") or "") not in {"fn", "hide"} and cell.find(".//sup") is None


def _headings(rows: Sequence[html.HtmlElement]) -> tuple[str, list[str]]:
    """Read the title and one name per column from the two header rows.

    A name such as "3 Months Ended" stands over several columns, footnote marks included.
    """
    title = ""
    lines: list[list[tuple[int, str]]] = []
    for row in rows:
        place, line = 0, []
        for cell in row.findall("th"):
            text = _clean(cell)
            if "tl" in (cell.get("class") or "").split():
                title = title or text
                continue
            marks_only = cell.find(".//sup") is not None and not _FOOTNOTE_MARKS.sub("", text)
            if not marks_only:
                line.append((place, text))
            place += int(cell.get("colspan") or 1)
        lines.append(line)
    if len(lines) < _HEADING_ROWS or not lines[-1]:
        return title, [text for _, text in lines[0]] if lines else []
    above, below = lines[0], lines[-1]
    names = []
    for place, date in below:
        span = next((text for start, text in reversed(above) if start <= place), "")
        names.append(f"{span} {date}".strip())
    return title, names


def _data_types(body: bytes) -> dict[str, str]:
    """Map each concept on the page to its XBRL data type."""
    text = body.decode("utf-8", "replace")
    types = {}
    for part in text.split('id="defref_')[1:]:
        if found := _DATA_TYPE.search(part):
            types[part.partition('"')[0]] = found[1].rpartition(":")[2]
    return types


class _Scales:
    """Turns displayed figures back into base units."""

    def __init__(self, heading: str, columns: Sequence[str] = ()) -> None:
        scales = [
            (name.strip("()").lower(), _SCALE[scale.lower()])
            for name, scale in _SCALES.findall(heading)
        ]
        self._by_name = dict(scales)
        self._by_column = _scale_of_each_column(scales, columns)
        plain = _PLAIN_SCALE.search(heading.rpartition(") ")[2] or heading)
        self._plain = _SCALE[plain[1].lower()] if plain else None
        self._symbols: dict[int, str] = {}

    def read(self, text: str, data_type: str, column: int) -> Value:
        if text in _BLANK:
            return None
        if not _NUMBER.match(text):
            return text
        digits = re.sub(r"[^\d.]", "", text)
        if not digits.strip("."):
            return text
        value = Decimal(digits)
        if "(" in text or re.search(r"-\s*[\d$.]", text):
            value = -value
        if text.endswith("%"):
            return float(value / 100)
        symbol = re.sub(r"[\d.,()\-\s%]", "", text).lower()
        if symbol:
            self._symbols[column] = symbol
        scaled = value * self._scale(data_type, symbol or self._symbols.get(column, ""), column)
        return int(scaled) if scaled == int(scaled) else float(scaled)

    def _scale(self, data_type: str, symbol: str, column: int) -> int:
        kind = data_type.lower()
        if kind.startswith("pershare"):
            return 1
        if kind.startswith("shares"):
            return self._by_name.get("shares", self._by_name.get("data", 1))
        if kind.startswith("monetary"):
            if column in self._by_column:
                return self._by_column[column]
            money = {n: s for n, s in self._by_name.items() if n not in {"shares", "data"}}
            return money.get(symbol) or next(iter(money.values()), self._plain or 1)
        return 1


def _scale_of_each_column(
    scales: Sequence[tuple[str, int]], columns: Sequence[str]
) -> dict[int, int]:
    """Tell apart currencies that share a sign: "$ in Thousands, $ in Millions" for MXN and USD."""
    currencies = [_COLUMN_CURRENCY.search(column) for column in columns]
    codes = [found[1] if found else "" for found in currencies]
    signs = {found[2] for found in currencies if found}
    money = [scale for name, scale in scales if name in signs]
    in_order = [code for code in dict.fromkeys(codes) if code]
    if len(signs) != 1 or len(money) != len(in_order):
        return {}
    by_code = dict(zip(in_order, money, strict=True))
    return {number: by_code[code] for number, code in enumerate(codes) if code}


def _parse_xml_report(body: bytes) -> Report:
    root = parse_xml(body)
    columns = []
    for column in root.iter("Column"):
        labels = [label.get("Label") or "" for label in column.iter("Label")]
        columns.append(" ".join(" ".join(labels).split()))
    rows = []
    for row in root.iter("Row"):
        concept = (row.findtext("ElementName") or "").replace("_", ":", 1)
        values = tuple(_xml_value(cell) for cell in row.iter("Cell"))
        rows.append(ReportRow(" ".join((row.findtext("Label") or "").split()), concept, values))
    title = " ".join((root.findtext("ReportName") or "").split())
    currency = next((node.text or "" for node in root.iter("CurrencyCode") if node.text), "")
    return Report(re.sub(r"\s*\([A-Z]{3} .\)$", "", title), tuple(columns), tuple(rows), currency)


def _xml_value(cell: etree._Element) -> Value:
    if cell.findtext("IsNumeric") == "true":
        return number(cell.findtext("NumericAmount"))
    text = " ".join((cell.findtext("NonNumbericText") or "").split())
    return _clean(html.fromstring(text)) if "<" in text else text or None


def _clean(element: html.HtmlElement) -> str:
    return " ".join(" ".join(_texts(element)).split())


def _texts(element: html.HtmlElement) -> Iterator[str]:
    for node in element.iter():
        if isinstance(node.tag, str) and node.tag != "sup" and node.text:
            yield node.text
        if node is not element and node.tail:
            yield node.tail
