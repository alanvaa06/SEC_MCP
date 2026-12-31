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
from sec_filings_mcp.parse.names import plain_name
from sec_filings_mcp.parse.numbers import number
from sec_filings_mcp.parse.xml_text import parse_xml

StatementName = Literal["income", "balance", "cash_flow", "comprehensive_income", "equity"]
Category = Literal["cover", "statement", "note", "table", "detail", "policy", "other"]
Value = float | str | None

_STATEMENT_TITLES: Mapping[StatementName, re.Pattern[str]] = {
    "income": re.compile(
        r"operations?\b|(?<!comprehensive )\bincome\b|(?<!retained )\bearnings\b"
        r"|profit (or|and) loss|expenses",
        re.I,
    ),
    "balance": re.compile(
        r"balance sheet|financial position|statements? of condition|financial condition"
        r"|assets and liabilities",
        re.I,
    ),
    "cash_flow": re.compile(r"cash ?flow", re.I),
    "comprehensive_income": re.compile(r"comprehensive", re.I),
    "equity": re.compile(
        r"equit(y|ies)|capital(?!ization)|deficit|(share|stock)holder|net assets", re.I
    ),
}
_NOT_INCOME = re.compile(r"balance|cash ?flow|equity|financial position|condition", re.I)
_A_STATEMENT = re.compile(r"([\w,]+ )*(balance sheets?|statements? of [^()]+)", re.I)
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
_DATE = re.compile(r"[A-Z][a-z]{2}\. \d\d, \d{4}")
_UNIT = re.compile(r"^[A-Z]{3} \(.+\)$|^shares$| / ")
_PART = " | "
_CONCEPT = re.compile(r"defref_([^']+)'")
_NUMBER = re.compile(r"^\(?-?[^\d\w(]*[A-Za-z]{0,4}\$?\s*\(?-?[\d,]*\.?\d+\)?\s*%?$")
_ENDS_IN_000 = re.compile(r",000\D*$|^\D*0\D*$")
_DATA_TYPE = re.compile(r"Data Type:?\s*</strong>\s*</td>\s*<td>([^<]+)<", re.S)
_BLANK = {"", "\xa0", "-", "—"}
_NOT_MONEY = {"shares", "data"}
_CURRENCY_SIGN = re.compile(r"[a-z]{1,3}|\w*[^\w\s]\w*")
_HEADING_ROWS = 2
_DIGITS_OF_A_MILLION = 7
_EXACT_DIGITS = 5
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
    may_be_whole: bool = False
    """The heading speaks of thousands or more, yet the amounts are as long as whole ones."""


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
    """Read a report's place in the menu of the filing, or its long name: "1003 - Statement - ...".

    Filings from before 2014 have no menu, and in early 2022 it left out many balance sheets.
    """
    name = long_name.partition(" - ")[2].partition(" - ")[0].strip().lower()
    in_menu = (menu or "uncategorized").lower()
    if in_menu != "uncategorized" and not (in_menu == "cover" and name == "statement"):
        name = in_menu
    elif name == "disclosure":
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
    if not matches:  # Some are filed as notes.
        matches = [
            entry
            for entry in entries
            if entry.category == "note"
            and pattern.search(entry.title)
            and _A_STATEMENT.fullmatch(entry.title)
        ]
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
    names = (row.label.split(_PART)[0] for row in report.rows if row.concept == heading)
    return next(names, "")


def part_of(report: Report, names: Collection[str]) -> Report | None:
    """Return the rows of a joint report under one company's names, or else the columns."""
    rows: list[ReportRow] = []
    for words, block in _blocks(report):
        left = _without(words, names)
        if len(left) < len(words):
            if left:
                rows.append(replace(block[0], label=_PART.join(left)))
            rows += block[1:]
    if rows:
        return replace(report, rows=tuple(rows))
    columns = [column.split(_PART) for column in report.columns]
    own = {
        place: _PART.join(_without(words, names)) or "Total"
        for place, words in enumerate(columns)
        if len(_without(words, names)) < len(words)
    }
    return _columns(report, own)


def part_without(report: Report, names: Collection[str]) -> Report | None:
    """Return a joint report less the rows and the columns under some companies' names.

    None if its title ends with one of them: `Statements of Income - Utility Company`.
    """
    if not _without([report.title.rpartition(" - ")[2]], names):
        return None
    rows: list[ReportRow] = []
    for words, block in _blocks(report):
        if len(_without(words, names)) == len(words):
            rows += block
    own = {
        place: column
        for place, column in enumerate(report.columns)
        if len(_without(column.split(_PART), names)) == len(column.split(_PART))
    }
    return _columns(replace(report, rows=tuple(rows)), own)


def _blocks(report: Report) -> Iterator[tuple[list[str], list[ReportRow]]]:
    """Split a report by the members its rows are under, whose names come first."""
    words: list[str] = []
    block: list[ReportRow] = []
    for row in report.rows:
        if row.is_heading and "Axis=" in row.concept:
            yield words, block
            words, block = row.label.split(_PART), []
        block.append(row)
    yield words, block


def _without(words: Sequence[str], names: Collection[str]) -> list[str]:
    """Drop a company's name, which may stand with or without `Company` or `Inc.`."""
    plain = {plain_name(name) for name in names}
    return [word for word in words if plain_name(word) not in plain]


def _columns(report: Report, names: Mapping[int, str]) -> Report | None:
    """Return some columns of a report, and the rows that have a value there."""
    rows = [
        replace(row, values=tuple(row.values[place] for place in names))
        for row in report.rows
        if row.is_heading or any(row.values[place] is not None for place in names)
    ]
    if all(row.is_heading for row in rows):
        return None
    return replace(report, columns=tuple(names.values()), rows=tuple(rows))


def parse_report(body: bytes, file: str, *, is_whole: bool = False) -> Report:
    """Read a rendered report, whichever format it is in.

    `is_whole` reads its amounts as they are printed, whatever scale its heading gives.
    """
    return _parse_xml_report(body) if file.endswith(".xml") else _parse_html_report(body, is_whole)


def agree(one: Report, other: Report) -> bool:
    """Tell whether two statements of a filing share an amount, such as cash or net income."""
    return not _exact_amounts(one).isdisjoint(_exact_amounts(other))


def _exact_amounts(report: Report) -> set[float]:
    amounts = {abs(v) for row in report.rows for v in row.values if isinstance(v, int | float)}
    return {amount for amount in amounts if len(f"{amount:.0f}".rstrip("0")) >= _EXACT_DIGITS}


def _parse_html_report(body: bytes, is_whole: bool) -> Report:
    page = html.fromstring(body)
    table = next(
        (t for t in page.iter("table") if "report" in (t.get("class") or "").split()), None
    )
    if table is None:
        return Report("", (), ())
    types = _data_types(body)
    heads = [row for row in table.iter("tr") if row.find("th") is not None and not _label(row)]
    title, columns = _headings(heads)
    lines = []
    amounts: list[list[str]] = [[] for _ in columns]
    for row in table.iter("tr"):
        label = _label(row)
        if label is None:
            continue
        found = _CONCEPT.search("".join(link.get("onclick") or "" for link in label.iter("a")))
        concept = found[1] if found else ""
        texts = [_clean(cell) for cell in row.findall("td")[1:] if _is_value(cell)]
        cells = (texts + [""] * len(columns))[: len(columns)]
        kind = types.get(concept, "").lower()
        lines.append((_clean(label), concept.replace("_", ":", 1), kind, cells))
        if kind.startswith("monetary"):
            for place, text in enumerate(cells):
                if _NUMBER.match(text):
                    amounts[place].append(text)
    scales = _Scales("" if is_whole else title, columns, amounts)
    longest = max((len(re.sub(r"\D", "", text)) for texts in amounts for text in texts), default=0)
    rows = [
        ReportRow(label, concept, tuple(scales.read(text, kind, i) for i, text in enumerate(cells)))
        for label, concept, kind, cells in lines
    ]
    return Report(
        _TRAILING_SCALES.sub("", re.split(r" - (?=[A-Z]{3} \()", title)[0]).strip(),
        tuple(columns),
        tuple(rows),
        _currency(title),
        may_be_whole=longest >= _DIGITS_OF_A_MILLION and bool(_SCALES.search(title)),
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
            text = _heading(cell)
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


def _heading(cell: html.HtmlElement) -> str:
    """Return a heading, with a bar between the members of a column as there is in the rows."""
    text, *others = [_clean(part) for part in cell.findall("div")] or [_clean(cell)]
    for part in others:
        text += f" {part}" if _DATE.match(text) or _UNIT.search(part) else f"{_PART}{part}"
    return text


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

    def __init__(
        self, heading: str, columns: Sequence[str] = (), amounts: Sequence[Sequence[str]] = ()
    ) -> None:
        scales = [
            (name.strip("()").lower(), _SCALE[scale.lower()])
            for name, scale in _SCALES.findall(heading)
        ]
        self._by_name = dict(scales)
        self._by_column = _scale_of_each_column(scales, columns, amounts)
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
        if data_type.startswith("pershare"):
            return 1
        if data_type.startswith("shares"):
            return self._by_name.get("shares", self._by_name.get("data", 1))
        if data_type.startswith("monetary"):
            if column in self._by_column:
                return self._by_column[column]
            money = {n: s for n, s in self._by_name.items() if n not in _NOT_MONEY}
            return money.get(symbol) or next(iter(money.values()), self._plain or 1)
        return 1


def _scale_of_each_column(
    scales: Sequence[tuple[str, int]], columns: Sequence[str], amounts: Sequence[Sequence[str]]
) -> dict[int, int]:
    """Tell apart the currencies of a report, by column.

    "₫ in Millions" leaves the dollars next to them as they are. "$ in Thousands, $ in Millions" is
    about pesos and dollars, in the order of the columns. Of a single "$ in Thousands" for both,
    the one whose amounts all end in 000 is left out.
    """
    found = [_COLUMN_CURRENCY.search(column) for column in columns]
    currencies = [(one[1], one[2].lower()) if one else None for one in found]
    if not any(currencies) or not any(_CURRENCY_SIGN.fullmatch(name) for name, _ in scales):
        return {}
    by_currency: dict[tuple[str, str] | None, int] = {}
    for sign in {sign for _, sign in filter(None, currencies)}:
        listed = [scale for name, scale in scales if name == sign]
        sharing = [one for one in dict.fromkeys(currencies) if one and one[1] == sign]
        if len(listed) < len(sharing):
            shown = {
                one: [text for i, of in enumerate(amounts) if currencies[i] == one for text in of]
                for one in sharing
            }
            sharing = [one for one in sharing if not all(map(_ENDS_IN_000.search, shown[one]))]
        by_currency |= dict(zip(sharing, listed + listed[-1:] * len(sharing), strict=False))
    return {place: by_currency.get(one, 1) for place, one in enumerate(currencies) if one}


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
