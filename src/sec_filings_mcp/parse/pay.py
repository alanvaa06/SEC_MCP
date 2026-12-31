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
_IGNORED = "ignored"
"""Columns that repeat others: a second total, or the same award under another rule."""
_SUBTOTAL = re.compile(
    r"(?P<awards>stock|equity|option) awards.*\btotal|incentive.*\btotal|"
    r"\btotal (?P<of>stock|equity|option)\b"
)
_TITLES = (
    (
        _IGNORED,
        r"\btotal (?:salary|cash|direct)|\btotal\b.*\b(?:without|excluding|less|with)\b|"
        r"\bgaap\b",
    ),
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
    r"(?:(?:fiscal(?: year)?|fy|tp)?\s*(20\d{2})(?:\s*[-–/]\s*(?:20)?(\d{2}))?|fy\s?['’]?(\d{2}))"
    r"\s*(?:\(\w{1,2}\)|\*|(?<=\s)\d)*",
    re.I,
)
_HAS_YEARS = re.compile(r"20\d\d|\bfy\s?['’]?\d\d\b", re.I)
_AMOUNT = re.compile(r"\$?\s*(\d[\d,]*(?:\.\d+)?)(?:[\s,]*(?:\(\w{1,3}\)|[*†‡]))*\s*")
_NEGATIVE = re.compile(r"\$?\s*(?:\(\$?|-)\s*(\d{1,3}(?:,\d{3})+|\d{3,}|\d+\.\d+)\s*\)?")
_NOTHING = re.compile(r"\$?\s*(?:[-–—]+|nil)\s*(?:\(\w{1,3}\)|\*|†)*", re.I)
_NOT_REPORTED = re.compile(r"\$?\s*(?:[-–—]+|n/?a)\s*(?:\(\w{1,3}\)|\*|†)*", re.I)
_IN_THOUSANDS = re.compile(r"in thousands|\(\$?\s?000s?\)|\$000", re.I)
_MARK = re.compile(r"\s*(?:\(\w{1,2}\)|[*†‡])+(?=\s|,|$)")
_A_TITLE = (
    r"(?:(?:[Ff]ormer|[Ii]nterim|[Aa]cting|Our|Principal|Executive|Exec\.|Senior|Sr\.|Group|Global|"
    r"Corporate|Regional|Deputy|Associate|Assistant|Lead|First|Bank) |Co-|Non-)*"
    r"(?:Chief|President|Vice|Chair|[CG][A-Z]O\b|GC\b|[ES]?V\.?P\b|General Counsel|Director|"
    r"Managing|Treasurer|Secretary|Founder|Controller|Comptroller|Head|Principal|Executive|"
    r"Strategic|Advis[eo]r|Technoking)"
)
A_TITLE = re.compile(_A_TITLE)
"""What a title begins with."""
_BEFORE_TITLE = re.compile(rf"\s*[,–-]?\s+(?=\(?{_A_TITLE})")
_NAMED_WITH_TITLE = re.compile(
    rf"(?!{_A_TITLE})[A-Z][\w.'’-]+(?: [A-Z][\w.'’-]*){{1,3}}\s*[–—,-]\s+{_A_TITLE}"
)
_HEADING = re.compile(r"summary\s+compensation\s+table", re.I)
_UNITS = (
    *("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven"),
    *("twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"),
)
_TENS = ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_NUMBERS = {word: value for value, word in enumerate(_UNITS, 1)} | {
    word: value * 10 for value, word in enumerate(_TENS, 2)
}
_A_NUMBER = "|".join((*_NUMBERS, "hundred", "thousand"))
_RATIO = re.compile(
    r"(?P<first>\d[\d,]*(?:\.\d+)?)\s*(?:-?\s?to\s?-?|:|-)\s*(?:1|one)\b(?![,.]?\d)"
    r"|\b(?:1|one)\s*(?:-?\s?to\s?-?|:)\s*(?P<second>\d[\d,]*(?:\.\d+)?)"
    r"|(?P<times>\d[\d,]*(?:\.\d+)?)\s+times\b"
    rf"|\b(?P<words>(?:{_A_NUMBER})(?:[\s-]+(?:and\s+)?(?:{_A_NUMBER}))+)\s+times\b",
    re.I,
)
_CURRENCY = re.compile(
    r"\b(?:(?:Canadian|Australian|New Zealand|Singapore|Hong Kong) dollars|euros?|"
    r"pounds? sterling|British pounds|Swiss francs|Israeli shekels|NIS)\b",
    re.I,
)
_SENTENCE_END = re.compile(r"[.\n]")
_ALL_AMOUNTS = re.compile(
    r"\b(?:all|unless|otherwise)\b.*\b(?:amounts?|figures|values|references)\b|"
    r"\b(?:amounts?|figures|values|references)\b.*\b(?:all|unless|otherwise)\b",
    re.I,
)
_CONVERTED = re.compile(
    r"\bconvert|\btranslat|exchange rate|(?:\bUS|U\.S\.|United States) dollar", re.I
)
_RATIO_TOPIC = re.compile(
    r"pay\s+ratio|ratio\s+of\s+(?:the\s+)?(?:annual|our|total|CEO|pay|compensation)", re.I
)
_SENTENCE_START = re.compile(r"\n|(?<!Mr)(?<!Ms)(?<!Dr)(?<!Mrs)\.\s+(?=[A-Z])")
_RATIO_REACH = 2500
_LONGEST_RATIO = 100
_SENTENCE = 400
_ABBREVIATION = re.compile(r"\s*(?!III\b)[A-Z]{3,5}")
_OF_A_TITLE = re.compile(
    r"\s*(?:Former|Special|Senior|Interim|Acting|Our|In|Until|Since|Effective|Through)\b"
)
_LAST_NAME = 2
"""Words of a name that may have wrapped to a second line."""
_FEWEST_ROWS = 2
_FEWEST_AMOUNTS = 3
_LONGEST_HEADER = 6
_LONGEST_LABEL = 200
_LONGEST_TITLE = 1_000
_A_YEAR = 365
_ROUNDING = 0.002
_LINES_OF_TITLE = 3


@dataclass(frozen=True, slots=True)
class PayRow:
    """A year of an executive's pay, in dollars. Absent parts have no column in the table.

    A year with nothing but dashes has neither parts nor total: that person was usually not one
    of the executives the filing had to name that year.
    """

    name: str
    title: str
    year: int
    parts: Mapping[str, float]
    total: float | None

    @property
    def is_blank(self) -> bool:
        """Whether the filing shows only dashes for the year."""
        return self.total is None and not self.parts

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
class CeoPay:
    """What a CEO got in a year. The name is missing if the filing does not tag it."""

    name: str | None
    total: float | None
    paid: float | None
    """Compensation "actually paid", as the rule defines it."""


@dataclass(frozen=True, slots=True)
class PerformanceYear:
    """What a company reports for a year under the pay-versus-performance rule."""

    start: date
    end: date
    values: Mapping[str, float]
    ceos: tuple["CeoPay", ...]


@dataclass(frozen=True, slots=True)
class PayVersusPerformance:
    """The tagged pay-versus-performance table."""

    measure: str
    years: tuple[PerformanceYear, ...]
    has_misdated_returns: bool = False
    """The filer tagged its shareholder returns for other years than its pay: they are left out."""


def parse_summary_compensation(body: bytes) -> list[PayRow]:
    """Find the summary compensation table in a proxy or annual report and read it.

    Proxies hold several tables like it, such as pay as the board sees it: those that name people
    win, then the one under the right heading, then the one with most rows that add up.
    """
    reader = _Reader()
    for table in html_tables(body):
        reader.read(table)
    ranked = []
    for titled, rows in reader.groups:
        right = sum(row.adds_up for row in rows)
        if right >= max(1, min(_FEWEST_ROWS, sum(not row.is_blank for row in rows))):
            ranked.append(((any(row.name for row in rows), titled, right), rows))
    return max(ranked, key=lambda group: group[0], default=((), []))[1]


class _Reader:
    """Reads the pay tables of a document in order.

    Long ones go on in further tables after a page break, with or without the header, and the
    header may be a table of its own.
    """

    def __init__(self) -> None:
        self.groups: list[tuple[bool, list[PayRow]]] = []
        """Each table read, and whether it has the heading of the one looked for."""
        self._fields: dict[int, str] = {}
        self._header = ""

    def read(self, table: html.HtmlElement) -> None:
        """Read a table if it is of pay, or goes on from the one before."""
        rows = grid(table)
        if not _HAS_YEARS.search(table.text_content()):
            alone = _fields(rows[-_LONGEST_HEADER:])
            if {"salary", "total"} <= set(alone.values()):
                self._fields, self._header = alone, _near(table, rows)
            return
        first = next((i for i, row in enumerate(rows) if _is_data(row)), None)
        if first is None:
            return
        while first and _is_label(rows[first - 1]):
            first -= 1  # The first person's name, on a line of its own.
        found = _fields(rows[:first])
        if {"salary", "total"} <= set(found.values()) and len(set(found.values())) >= 3:
            near = _near(table, rows[:first])
            read = _read_rows(rows[first:], found, 1000 if _IN_THOUSANDS.search(near) else 1)
            is_titled = bool(_HEADING.search(near))
            if is_titled or not self._goes_on(read):
                self._add(read, is_titled=is_titled)
            self._fields = found
        elif found or not self._fields or not self._is_rest(rows):
            self._fields = {}  # A page break may cut the table: only what comes next is the rest.
        self._header = ""

    def _is_rest(self, rows: Sequence[Row]) -> bool:
        read = _read_rows(rows, self._fields)
        if self._goes_on(read):
            return True
        if self._header and _all_add_up(read):
            self._add(read, is_titled=bool(_HEADING.search(self._header)))
            return True
        return False

    def _goes_on(self, read: Sequence[PayRow]) -> bool:
        """Join rows to the last table if they are the rest of it."""
        if not self.groups:
            return False
        before = self.groups[-1][1]
        known = {(row.name, row.year) for row in before}
        if not _all_add_up(read) or any((row.name, row.year) in known for row in read):
            return False
        before.extend(read)
        return True

    def _add(self, read: list[PayRow], *, is_titled: bool) -> None:
        if read:
            self.groups.append((is_titled, read))


def _all_add_up(rows: Sequence[PayRow]) -> bool:
    return any(row.adds_up for row in rows) and all(row.adds_up or row.is_blank for row in rows)


def stated_currency(text: str) -> str | None:
    """Return the sentence that says amounts are in a currency other than the US dollar."""
    for found in _CURRENCY.finditer(text):
        before = _SENTENCE_END.split(text[max(0, found.start() - _SENTENCE) : found.start()])[-1]
        after = _SENTENCE_END.split(text[found.start() : found.end() + _SENTENCE])[0]
        sentence = " ".join((before + after).split())
        if (
            len(sentence) < _SENTENCE
            and _ALL_AMOUNTS.search(sentence)
            and not _CONVERTED.search(sentence)
        ):
            return sentence
    return None


def pay_ratio(text: str) -> tuple[float, str] | None:
    """Find the ratio of the CEO's pay to the median employee's, and the sentence that says it."""
    searched = 0
    for topic in _RATIO_TOPIC.finditer(text):
        window = text[topic.start() : topic.start() + _RATIO_REACH]
        start = max(0, searched - _LONGEST_RATIO - topic.start())
        searched = topic.start() + _RATIO_REACH
        for match in _RATIO.finditer(window, start):
            written = next(filter(None, match.groups()))
            ratio = _in_words(written) if match["words"] else _in_digits(written)
            before, after = window[: match.start()], window[match.end() :]
            if ratio not in {0, 1} and re.search(
                r"ratio|times", before[-_SENTENCE:] + match[0], re.I
            ):
                begins = max((m.end() for m in _SENTENCE_START.finditer(before)), default=0)
                sentence = f"{before[begins:]}{match[0]}{after.partition(chr(10))[0]}"
                return ratio, " ".join(sentence[:_SENTENCE].split()).strip("■•| .")
    return None


def _in_digits(written: str) -> float:
    return float(written.replace(",", "").rstrip("."))


def _in_words(written: str) -> float:
    """Turn `four hundred and fifty-seven` into a number."""
    total = part = 0
    for word in re.findall(r"[a-z]+", written.lower()):
        if word == "hundred":
            part = max(part, 1) * 100
        elif word == "thousand":
            total, part = total + max(part, 1) * 1000, 0
        else:
            part += _NUMBERS.get(word, 0)
    return float(total + part)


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
        # Some give the average of the others a name too.
        is_right = concept.startswith("NonPeo") or "nonpeo" not in person.lower()
        if taxonomy == "ecd" and is_right and not axes and fact.period.start:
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
            totals = [
                (row.name, row.total) for row in summary if row.year in {start.year, end.year}
            ]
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
    measure = " ".join(_AFTER_A_NAME.sub("", measures[-1]).split()) if measures else ""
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
    totals: Sequence[tuple[str, float | None]],
) -> tuple[CeoPay, ...]:
    """Name the CEOs of a year. Some filers tag a zero for those of other years, or one person
    twice."""
    found: dict[str, CeoPay] = {}
    for person, amounts in pay.items():
        one = CeoPay(None, *(amounts.get(concept) for concept in _CEO_CONCEPTS))
        if (one.total or one.paid) and not any(_is_part(one, other) for other in found.values()):
            found = {key: other for key, other in found.items() if not _is_part(other, one)}
            found[person] = one
    named: dict[str, str] = {}
    for person, one in found.items():
        same = {name for name, total in totals if _is_near(total, one.total)}
        words = _name_words(_spaced(person))
        own = [name for name in names.get(person, ()) if _name_words(name) & words]
        own += [name for every in names.values() for name in every if _name_words(name) == words]
        if len(same) == 1 and not same & set(named.values()):
            named[person] = same.pop()
        elif own or (person and person not in names):
            named[person] = own[0] if own else _spaced(person)
    taken = {word for name in named.values() for word in _name_words(name)}
    for person in found:
        others = [name for name in names.get(person, ()) if not _name_words(name) & taken]
        if person not in named and others:
            named[person] = others[0]
    return tuple(replace(one, name=named.get(person)) for person, one in found.items())


def _is_part(one: CeoPay, other: CeoPay) -> bool:
    """Whether nothing in one is not in the other."""
    return one.total in {None, other.total} and one.paid in {None, other.paid}


def _is_near(total: float | None, other: float | None) -> bool:
    return bool(total and other) and abs((total or 0) / (other or 1) - 1) < _ROUNDING


def _name_words(name: str) -> set[str]:
    return set(re.findall(r"[a-z]{3,}", name.lower()))


def _spaced(member: str) -> str:
    """Turn `sbux:KevinJohnsonMember` into a name."""
    name = member.rpartition(":")[2].removesuffix("Member")
    return re.sub(r"(?<=[a-z.])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)


def _near(table: html.HtmlElement, header: Sequence[Row]) -> str:
    return " ".join([text_before(table), *(cell.text for row in header for cell in row)])


def _is_data(row: Row) -> bool:
    amounts = sum(
        _amount(cell.lines[0]) is not None or _amount(cell.text) is not None for cell in row
    )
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
    if match[3]:
        return 2000 + int(match[3])
    return int(match[1][:2] + match[2]) if match[2] else int(match[1])


def _fields(header: Sequence[Row]) -> dict[int, str]:
    """Say what each column holds, going by the titles above it. `=` marks a subtotal."""
    width = max((cell.last + 1 for row in header for cell in row), default=0)
    fields = {}
    for column, title in enumerate(column_titles(header, width)):
        words = " ".join(title.lower().split())[:_LONGEST_TITLE]
        if subtotal := _SUBTOTAL.search(words):
            of = subtotal["awards"] or subtotal["of"] or "incentive"
            part = {"option": "option_awards", "incentive": "incentive_plan"}.get(of)
            fields[column] = f"{part or 'stock_awards'}="
            continue
        for name, pattern in _TITLES:
            if re.search(pattern, words):
                fields[column] = name
                break
    return fields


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
        goes_on = bool(who) and re.search(r"(?:,|\band|&)$", who[-1]) is not None
        is_next = not goes_on and bool(_NAMED_WITH_TITLE.match(" ".join(beside)))
        if not read or is_next or (year - read[-1][1]) * order <= 0:
            # When the years start over, so does the next person. Lines before that end the last
            # person's title, unless they are the name that `beside` lacks.
            first = beside
            has_name = bool(beside) and not A_TITLE.match(beside[0])
            while label and (has_name or A_TITLE.match(label[0])):
                who.append(label.pop(0))
            who = []
        who += label + beside
        label = []
        amounts = _by_field(row[at + 1 :], fields)
        if amounts or _is_blank(row[at + 1 :]):
            read.append((who, year, amounts))
    who += [line for line in label[:_LINES_OF_TITLE] if line[0].isalpha()]
    result: list[PayRow] = []
    for lines, year, amounts in read:
        name, title = name_and_title(lines)
        scaled = {part: round(amount * scale, 2) for part, amount in amounts.items()}
        parts = {part: scaled[part] for part in PARTS if part in scaled}
        pay = PayRow(name, title, year, parts, scaled.get("total"))
        if pay.adds_up or (name and result) or (name and not pay.is_blank):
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
    if _is_blank(cells):
        return {}
    amounts = [(cell, value) for cell in cells if (value := _of_cell(cell)) is not None]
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
    placed.pop(_IGNORED, None)
    order = list(dict.fromkeys(fields[column] for column in sorted(fields)))
    in_order = dict(zip(order, (value for _, value in amounts), strict=False))
    if len(order) == len(amounts) and _balance(in_order) < _balance(placed):
        return in_order
    return placed


def _is_blank(cells: Sequence[Cell]) -> bool:
    """Tell a year someone was not reported on from one of no pay, which says 0 somewhere."""
    texts = [cell.text.strip() for cell in cells]
    return len(texts) >= _FEWEST_AMOUNTS and all(_NOT_REPORTED.fullmatch(text) for text in texts)


def _balance(amounts: Mapping[str, float]) -> float:
    return abs(2 * amounts.get("total", 0) - sum(amounts.values()))


def _of_cell(cell: Cell) -> float | None:
    """Read the amount of a cell, or the last one if the others in it add up to that."""
    values = [value for line in cell.lines if (value := _amount(line)) is not None]
    if len(values) == len(cell.lines) >= 3 and abs(sum(values[:-1]) - values[-1]) <= 1:
        return values[-1]
    return _amount(cell.text)


def _amount(text: str) -> float | None:
    if match := _AMOUNT.fullmatch(text.strip()):
        return float(match[1].replace(",", ""))
    if match := _NEGATIVE.fullmatch(text.strip()):
        return -float(match[1].replace(",", ""))
    return 0.0 if _NOTHING.fullmatch(text.strip()) else None


def name_and_title(lines: Sequence[str]) -> tuple[str, str]:
    """Tell a name from the title after it, over the lines beside someone's pay."""
    clean = [_MARK.sub("", line).strip(" ,") for line in lines]
    clean = [line for line in clean if line]
    if not clean:
        return "", ""
    if len(clean) > 1 and " " not in clean[0]:
        clean[:2] = [" ".join(clean[:2])]
    whole = " ".join(clean)
    words = _BEFORE_TITLE.split(whole, maxsplit=1)[0]
    added = words[len(clean[0]) :]
    is_name = not ("," in added or _ABBREVIATION.fullmatch(added) or _OF_A_TITLE.match(added))
    if len(added.split()) > _LAST_NAME or not is_name:
        words = clean[0]  # What follows the first line is not the rest of a name.
    name = re.sub(r"(?<=[a-z.])\d{1,2}$", "", words.strip(" ,"))
    title = whole[len(words) :].strip(" ,–-")
    return name, title[1:-1] if re.fullmatch(r"\([^()]*\)", title) else title
