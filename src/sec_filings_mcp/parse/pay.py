"""Executive pay: the summary compensation table, and the pay-versus-performance facts."""

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from itertools import pairwise

from lxml import html

from sec_filings_mcp.parse.instance import InstanceFact
from sec_filings_mcp.parse.tables import Cell, Row, column_titles, grid, html_tables, text_before

PARTS = (
    "salary", "bonus", "stock_awards", "option_awards", "incentive_plan", "pension_change",
    "other",
)  # fmt: skip
_TITLES = (
    ("total", r"^total"),
    ("pension_change", r"pension|non-?qualified|deferred comp|retention plan"),
    ("incentive_plan", r"non-? ?equity|incentive"),
    ("other", r"all other|other annual|other comp"),
    ("total", r"\btotal"),
    ("option_awards", r"option|\bsars?\b|appreciation"),
    ("stock_awards", r"stock|share|\bunits?\b|equity"),
    ("bonus", r"bonus"),
    ("salary", r"salar|base pay"),
)
_YEAR = re.compile(
    r"(?:fiscal(?: year)?|fy|tp)?\s*(20\d{2})(?:\s*[-–/]\s*(?:20)?(\d{2}))?\s*"
    r"(?:\(\w{1,2}\)|\*)*",
    re.I,
)
_AMOUNT = re.compile(r"\$?\s*(\d[\d,]*(?:\.\d+)?)(?:[\s,]*(?:\(\w{1,3}\)|[*†‡]))*\s*")
_NEGATIVE = re.compile(r"\$?\s*(?:\(\$?|-)\s*(\d{1,3}(?:,\d{3})+|\d{3,}|\d+\.\d+)\s*\)?")
_NOTHING = re.compile(r"\$?\s*(?:[-–—]+|nil)\s*(?:\(\w{1,3}\)|\*|†)*", re.I)
_IN_THOUSANDS = re.compile(r"in thousands|\(\$?\s?000s?\)|\$000", re.I)
_MARK = re.compile(r"\s*(?:\(\w{1,2}\)|[*†‡])+(?=\s|,|$)")
_A_TITLE = (
    r"(?:(?:[Ff]ormer|[Ii]nterim|[Aa]cting|Our|Principal|Executive|Exec\.|Senior|Sr\.|Group|Global|"
    r"Corporate|Regional|Deputy|Associate|Assistant|Lead|First|Bank) |Co-|Non-)*"
    r"(?:Chief|President|Vice|Chair|[CG][A-Z]O\b|GC\b|[ES]?V\.?P\b|General Counsel|Director|"
    r"Managing|Treasurer|Secretary|Founder|Controller|Head|Principal|Executive|Technoking)"
)
_BEFORE_TITLE = re.compile(rf"\s*[,–-]?\s+(?=\(?{_A_TITLE})")
_NAMED_WITH_TITLE = re.compile(
    rf"(?!{_A_TITLE})[A-Z][\w.'’-]+(?: [A-Z][\w.'’-]*){{1,3}}\s*[–—,-]\s+{_A_TITLE}"
)
_HEADING = re.compile(r"summary\s+compensation\s+table", re.I)
_RATIO = re.compile(
    r"(?P<first>\d[\d,]*(?:\.\d+)?)\s*(?:-?\s?to\s?-?|:|-)\s*(?:1|one)\b(?![,.]?\d)"
    r"|\b(?:1|one)\s*(?:-?\s?to\s?-?|:)\s*(?P<second>\d[\d,]*(?:\.\d+)?)"
    r"|(?P<times>\d[\d,]*(?:\.\d+)?)\s+times\b",
    re.I,
)
_RATIO_TOPIC = re.compile(
    r"pay\s+ratio|ratio\s+of\s+(?:the\s+)?(?:annual|our|total|CEO|pay|compensation)", re.I
)
_SENTENCE_START = re.compile(r"\n|(?<!Mr)(?<!Ms)(?<!Dr)(?<!Mrs)\.\s+(?=[A-Z])")
_RATIO_REACH = 2500
_SENTENCE = 400
_ABBREVIATION = re.compile(r"\s*(?!III\b)[A-Z]{3,5}")
_LAST_NAME = 2
"""Words of a name that may have wrapped to a second line."""
_FEWEST_ROWS = 2
_LONGEST_LABEL = 200
_A_YEAR = 365
_ROUNDING = 0.002
_LINES_OF_TITLE = 3


@dataclass(frozen=True, slots=True)
class PayRow:
    """A year of an executive's pay, in dollars. Absent parts have no column in the table."""

    name: str
    title: str
    year: int
    parts: Mapping[str, float]
    total: float | None

    @property
    def adds_up(self) -> bool:
        """Whether the parts sum to the total, which shows the table was read right."""
        if self.total is None:
            return False
        # Under the rules a pension that lost value adds nothing, though companies show the loss.
        gains = sum(amount for amount in self.parts.values() if amount > 0)
        off = min(abs(gains - self.total), abs(sum(self.parts.values()) - self.total))
        return off <= max(5, self.total * 0.0005)


@dataclass(frozen=True, slots=True)
class PerformanceYear:
    """What a company reports for a year under the pay-versus-performance rule."""

    start: date
    end: date
    values: Mapping[str, float]
    ceos: Mapping[str, tuple[float | None, float | None]]
    """For each CEO of the year: total in the summary table, and "actually paid"."""


@dataclass(frozen=True, slots=True)
class PayVersusPerformance:
    """The tagged pay-versus-performance table."""

    measure: str
    years: tuple[PerformanceYear, ...]
    has_misdated_returns: bool = False
    """The filer tagged its shareholder returns for other years than its pay: they are left out."""


def parse_summary_compensation(body: bytes) -> list[PayRow]:
    """Find the summary compensation table in a proxy or annual report and read it.

    Proxies hold several tables like it, such as pay as the board sees it: the one under the
    right heading wins, then the one with most rows that add up. Long ones go on in further
    tables after a page break, with or without the header.
    """
    groups: list[tuple[bool, list[PayRow]]] = []
    fields: dict[int, str] = {}
    for table in html_tables(body):
        content = table.text_content()
        if not re.search(r"20\d\d", content):
            continue
        rows = grid(table)
        first = next((i for i, row in enumerate(rows) if _is_data(row)), None)
        if first is None:
            continue
        while first and _is_label(rows[first - 1]):
            first -= 1  # The first person's name, on a line of its own.
        found = _fields(rows[:first])
        if {"salary", "total"} <= set(found.values()) and len(set(found.values())) >= 3:
            near = _near(table, rows[:first])
            read = _read_rows(rows[first:], found, 1000 if _IN_THOUSANDS.search(near) else 1)
            is_titled = bool(_HEADING.search(near))
            if groups and not is_titled and _continues(groups[-1][1], read):
                groups[-1][1].extend(read)
            elif read:
                groups.append((is_titled, read))
            fields = found
        elif not found and fields:
            # A page break may cut the table: only what comes right after can be the rest.
            read = _read_rows(rows, fields)
            if _continues(groups[-1][1], read):
                groups[-1][1].extend(read)
            else:
                fields = {}
        else:
            fields = {}
    good = [
        (titled, rows)
        for titled, rows in groups
        if sum(row.adds_up for row in rows) >= min(_FEWEST_ROWS, len(rows))
    ]
    best = max(good, key=lambda g: (g[0], sum(row.adds_up for row in g[1])), default=(False, []))
    return best[1]


def pay_ratio(text: str) -> tuple[float, str] | None:
    """Find the ratio of the CEO's pay to the median employee's, and the sentence that says it."""
    for topic in _RATIO_TOPIC.finditer(text):
        window = text[topic.start() : topic.start() + _RATIO_REACH]
        for match in _RATIO.finditer(window):
            ratio = float(next(filter(None, match.groups())).replace(",", "").rstrip("."))
            before, after = window[: match.start()], window[match.end() :]
            if ratio > 1 and re.search(r"ratio|times", before[-_SENTENCE:] + match[0], re.I):
                start = max((m.end() for m in _SENTENCE_START.finditer(before)), default=0)
                sentence = f"{before[start:]}{match[0]}{after.partition(chr(10))[0]}"
                return ratio, " ".join(sentence[:_SENTENCE].split()).strip("■•| .")
    return None


def read_pay_versus_performance(
    facts: Iterable[InstanceFact], summary: Sequence[PayRow]
) -> PayVersusPerformance | None:
    """Collect the facts companies tag since 2023 (`ecd` taxonomy).

    The totals of the summary table tell who each CEO is: names are often tagged apart from pay.
    """
    tagged: list[tuple[str, str, date, date, str | float]] = []
    for fact in facts:
        taxonomy, _, concept = fact.concept.partition(":")
        axes = dict(fact.dimensions)
        person = axes.pop("ecd:IndividualAxis", "")
        is_ceo = "nonpeo" not in person.lower()  # Some give the average of the others a name too.
        if taxonomy == "ecd" and is_ceo and not axes and fact.period.start:
            tagged.append((concept, person, fact.period.start, fact.period.end, fact.value))
    years = []
    for start, end in _fiscal_years(tagged):
        # A CEO who came or left has a shorter period, and returns may count from an earlier year.
        of_year = [
            (concept, person, value)
            for concept, person, first, last, value in tagged
            if last == end or start <= first <= last <= end
        ]
        values: dict[str, float] = {}
        pay: dict[str, dict[str, float]] = defaultdict(dict)
        names: dict[str, list[str]] = defaultdict(list)
        for concept, person, value in of_year:
            if concept == "PeoName":
                names[person].append(str(value))
            elif concept in _CEO_CONCEPTS and isinstance(value, float):
                pay[person].setdefault(concept, value)
            elif concept in _YEAR_CONCEPTS and isinstance(value, float):
                values.setdefault(_YEAR_CONCEPTS[concept], value)
        if pay or len(values) > 1:
            totals = {row.name: row.total for row in summary if row.year in {start.year, end.year}}
            years.append(PerformanceYear(start, end, values, _ceos(pay, names, totals)))
    if not years:
        return None
    measures = [str(value) for concept, *_, value in tagged if concept == "CoSelectedMeasureName"]
    misdated = any(not y.ceos for y in years) and any("tsr" not in y.values for y in years)
    if misdated:
        years = [
            replace(y, values={k: v for k, v in y.values.items() if not k.endswith("tsr")})
            for y in years
            if y.ceos
        ]
    measure = _AFTER_A_NAME.sub("", measures[-1]) if measures else ""
    return PayVersusPerformance(measure, tuple(years), misdated)


_AFTER_A_NAME = re.compile(r"[\s*†‡]*(?:\b(?:is|was))?\s*$")
"""What is tagged with a measure's name by mistake: Adjusted EBITDA is."""


def _fiscal_years(
    tagged: Iterable[tuple[str, str, date, date, str | float]],
) -> list[tuple[date, date]]:
    """List the years reported, newest first, leaving out the parts of a year a CEO served."""
    periods = {
        (start, end)
        for concept, _, start, end, _ in tagged
        if concept in _CEO_CONCEPTS or concept in _YEAR_CONCEPTS
    }
    years: list[tuple[date, date]] = []
    for start, end in sorted(periods, key=lambda p: (abs((p[1] - p[0]).days - _A_YEAR), p[1])):
        if not any(first <= end and start <= last for first, last in years):
            years.append((start, end))
    return sorted(years, reverse=True)


_CEO_CONCEPTS = ("PeoTotalCompAmt", "PeoActuallyPaidCompAmt")
_YEAR_CONCEPTS = {
    "NonPeoNeoAvgTotalCompAmt": "others_total",
    "NonPeoNeoAvgCompActuallyPaidAmt": "others_paid",
    "TotalShareholderRtnAmt": "tsr",
    "PeerGroupTotalShareholderRtnAmt": "peer_tsr",
    "CoSelectedMeasureAmt": "measure",
}


def _ceos(
    pay: Mapping[str, Mapping[str, float]],
    names: Mapping[str, Sequence[str]],
    totals: Mapping[str, float | None],
) -> dict[str, tuple[float | None, float | None]]:
    """Name the CEOs of a year. Some filers tag a zero for those of other years, or one person
    twice."""
    found: dict[str, tuple[float | None, float | None]] = {}
    untold = []
    for person, amounts in pay.items():
        pair = (amounts.get(_CEO_CONCEPTS[0]), amounts.get(_CEO_CONCEPTS[1]))
        if not any(pair) or pair in found.values():
            continue
        same = [name for name, total in totals.items() if _is_near(total, pair[0])]
        if len(same) == 1 and same[0] not in found:
            found[same[0]] = pair
        elif person in names or not person:
            untold.append(person)
            found[person] = pair
        else:
            found[_member_name(person)] = pair
    for person in untold:
        others = {word for name in found if name != person for word in _name_words(name)}
        named = [name for name in names[person] if not _name_words(name) & others]
        found = {(named or [""])[0] if key == person else key: found[key] for key in found}
    return found


def _is_near(total: float | None, other: float | None) -> bool:
    return bool(total and other) and abs((total or 0) / (other or 1) - 1) < _ROUNDING


def _name_words(name: str) -> set[str]:
    return set(re.findall(r"[a-z]{3,}", name.lower()))


def _member_name(member: str) -> str:
    """Turn `sbux:KevinJohnsonMember` into a name."""
    name = member.rpartition(":")[2].removesuffix("Member")
    return re.sub(r"(?<=[a-z.])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)


def _near(table: html.HtmlElement, header: Sequence[Row]) -> str:
    return " ".join([text_before(table), *(cell.text for row in header for cell in row)])


def _is_data(row: Row) -> bool:
    amounts = sum(_amount(cell.lines[0]) is not None for cell in row)
    return any(_year(cell.lines[0]) for cell in row) and amounts >= 3


def _is_label(row: Row) -> bool:
    """Recognize a name, or the rest of a title, on a line of its own."""
    text = row[0].text
    return (
        len(row) == 1
        and len(text) < _LONGEST_LABEL
        and _amount(text) is None
        and not re.search(r"table|compensation|\(\$\)|^\(", text, re.I)
    )


def _year(text: str) -> int | None:
    """Read a fiscal year; 2025-26 is the one that ends in 2026."""
    match = _YEAR.fullmatch(text)
    if match is None:
        return None
    return int(match[1][:2] + match[2]) if match[2] else int(match[1])


def _fields(header: Sequence[Row]) -> dict[int, str]:
    """Say what each column holds, going by the titles above it. `=` marks a subtotal."""
    width = max((cell.last + 1 for row in header for cell in row), default=0)
    fields = {}
    for column, title in enumerate(column_titles(header, width)):
        words = " ".join(title.lower().split())
        if subtotal := re.search(r"(?:stock|equity) awards.*\btotal|incentive.*\btotal", words):
            is_stock = "awards" in subtotal[0]
            fields[column] = "stock_awards=" if is_stock else "incentive_plan="
            continue
        for name, pattern in _TITLES:
            if re.search(pattern, words):
                fields[column] = name
                break
    return fields


def _continues(before: Sequence[PayRow], after: Sequence[PayRow]) -> bool:
    known = {(row.name, row.year) for row in before}
    return (
        bool(after)
        and all(row.adds_up for row in after)
        and not any((row.name, row.year) in known for row in after)
    )


def _read_rows(rows: Sequence[Row], fields: Mapping[int, str], scale: int = 1) -> list[PayRow]:
    read: list[tuple[list[str], int, dict[str, float]]] = []
    who: list[str] = []
    label: list[str] = []
    first: list[str] = []
    rows = list(_one_year_per_row(rows))
    order = _order_of_years(rows)
    for row in rows:
        at = next((i for i, cell in enumerate(row) if _year(cell.text)), None)
        if at is None:
            if _is_label(row):
                label += row[0].lines
            continue
        year = _year(row[at].text) or 0
        beside = [line for cell in row[:at] for line in cell.lines]
        if beside and beside == first:
            beside = []  # Some repeat the name and title every year.
        is_next = bool(_NAMED_WITH_TITLE.match(" ".join(beside)))
        if not read or is_next or (year - read[-1][1]) * order <= 0:
            # When the years start over, so does the next person. Lines before that end the last
            # person's title, unless they are the name that `beside` lacks.
            first = beside
            has_name = bool(beside) and not re.match(_A_TITLE, beside[0])
            while label and (has_name or re.match(_A_TITLE, label[0])):
                who.append(label.pop(0))
            who = []
        who += label + beside
        label = []
        if amounts := _by_field(row[at + 1 :], fields):
            read.append((who, year, amounts))
    who += [line for line in label[:_LINES_OF_TITLE] if line[0].isalpha()]
    result = []
    for lines, year, amounts in read:
        name, title = _name_and_title(lines)
        scaled = {part: round(amount * scale, 2) for part, amount in amounts.items()}
        parts = {part: scaled[part] for part in PARTS if part in scaled}
        pay = PayRow(name, title, year, parts, scaled.get("total"))
        if name or pay.adds_up:
            result.append(pay)
    return result


def _order_of_years(rows: Iterable[Row]) -> int:
    """Return -1 if each person's years run backwards, as they nearly always do, or else 1."""
    years = [year for row in rows for cell in row if (year := _year(cell.text))]
    steps = [after - before for before, after in pairwise(years)]
    return 1 if steps.count(1) > steps.count(-1) else -1


def _one_year_per_row(rows: Iterable[Row]) -> Iterable[Row]:
    """Split rows that stack several years in each cell."""
    for row in rows:
        years = next((c for c in row if len(c.lines) > 1 and all(_year(x) for x in c.lines)), None)
        if years is None:
            yield row
            continue
        count = len(years.lines)
        for index in range(count):
            yield tuple(
                Cell(cell.first, cell.last, (cell.lines[index],))
                if len(cell.lines) == count and cell.first >= years.first
                else cell
                for cell in row
                if index == 0 or cell.first >= years.first
            )


def _by_field(cells: Sequence[Cell], fields: Mapping[int, str]) -> dict[str, float]:
    """Match each amount with the column title above it, or by order if that does not add up."""
    amounts = [(cell, value) for cell in cells if (value := _amount(cell.text)) is not None]
    placed: dict[str, float] = {}
    for cell, value in amounts:
        middle = (cell.first + cell.last) / 2
        name = fields[min(fields, key=lambda c: abs(c - middle))]
        if name == "total":
            placed.setdefault(name, value)
        elif name.endswith("="):
            placed[name[:-1]] = value
        else:
            placed[name] = placed.get(name, 0) + value
    order = list(dict.fromkeys(fields[column] for column in sorted(fields)))
    in_order = dict(zip(order, (value for _, value in amounts), strict=False))
    if len(order) == len(amounts) and _balance(in_order) < _balance(placed):
        return in_order
    return placed


def _balance(amounts: Mapping[str, float]) -> float:
    return abs(2 * amounts.get("total", 0) - sum(amounts.values()))


def _amount(text: str) -> float | None:
    if match := _AMOUNT.fullmatch(text.strip()):
        return float(match[1].replace(",", ""))
    if match := _NEGATIVE.fullmatch(text.strip()):
        return -float(match[1].replace(",", ""))
    return 0.0 if _NOTHING.fullmatch(text.strip()) else None


def _name_and_title(lines: Sequence[str]) -> tuple[str, str]:
    clean = [_MARK.sub("", line).strip(" ,") for line in lines]
    clean = [line for line in clean if line]
    if not clean:
        return "", ""
    if len(clean) > 1 and " " not in clean[0]:
        clean[:2] = [" ".join(clean[:2])]
    whole = " ".join(clean)
    words = _BEFORE_TITLE.split(whole, maxsplit=1)[0]
    added = words[len(clean[0]) :]
    if len(added.split()) > _LAST_NAME or "," in added or _ABBREVIATION.fullmatch(added):
        words = clean[0]  # What follows the first line is not the rest of a name.
    name = re.sub(r"(?<=[a-z.])\d{1,2}$", "", words.strip(" ,"))
    title = whole[len(words) :].strip(" ,–-")
    return name, title[1:-1] if re.fullmatch(r"\([^()]*\)", title) else title
