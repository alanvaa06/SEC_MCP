"""The summary compensation table of a document that has it as text, not as a table.

Some small companies filed plain text for years, and a few large ones place each word on the page.
What holds in both: a year, then its amounts, then the total they add up to.
"""

import re
from itertools import pairwise

from sec_filings_mcp.parse.pay import A_TITLE, PARTS, PayRow, name_and_title

_HEADING = re.compile(r"summary\s+compensation\s+table", re.I)
_A_YEAR = re.compile(r"20\d{2}")
_A_ROW = re.compile(
    r"(?<![\w,/-])(?P<year>20\d{2})(?:\s*\(\w{1,2}\))*"
    r"(?P<amounts>(?:[\s|$]+(?:\d{1,3}(?:,\d{3})*|[-–—]{1,3})(?![\d,.–—-])(?:\s?\(\w{1,3}\))*){3,10})"
)
_AN_AMOUNT = re.compile(r"(?<![\d,(])(?:\d{1,3}(?:,\d{3})*|[-–—]{1,3})(?![\d,)])")
_COLUMNS = {
    "salary": r"salar",
    "bonus": r"bonus",
    "stock_awards": r"stock|share",
    "option_awards": r"option|\bsars?\b",
    "incentive_plan": r"non-?\s*equity|incentive",
    "pension_change": r"pension|non-?qualified",
    "other": r"other",
}
_A_NAME = re.compile(r"(?:[A-Z][\w.'’-]*,? ){1,4}[A-Z][\w.'’-]+(?:,? (?:Jr|Sr|I{2,3}|IV)\.?)?\W*$")
_RULE = re.compile(r"[-=_]{4,}")
_REACH = 12_000
_LONGEST_HEADER = 1_500
_FEWEST_ROWS = 2


def read_pay_as_text(text: str) -> list[PayRow]:
    """Find the table in a document's text, and return it if its rows add up."""
    best: list[PayRow] = []
    for heading in _HEADING.finditer(text):
        if not _A_YEAR.search(text, heading.end(), heading.end() + _LONGEST_HEADER + 4):
            continue
        window = text[heading.end() : heading.end() + _REACH]
        found = list(_A_ROW.finditer(window))
        if len(found) < _FEWEST_ROWS or found[0].start() > _LONGEST_HEADER:
            continue
        rows = _read(window, _until_a_gap(found))
        if sum(row.adds_up for row in rows) >= max(_FEWEST_ROWS, 0.8 * len(rows), len(best) + 1):
            best = rows
    return best


def _until_a_gap(found: list[re.Match[str]]) -> list[re.Match[str]]:
    """Leave out the rows of the next table."""
    for index, (before, after) in enumerate(pairwise(found), 1):
        if after.start() - before.end() > _LONGEST_HEADER / 2:
            return found[:index]
    return found


def _read(window: str, found: list[re.Match[str]]) -> list[PayRow]:
    header = _RULE.sub("", window[: found[0].start()]).lower()
    header = header[-_LONGEST_HEADER // 2 :]
    present = [part for part in PARTS if re.search(_COLUMNS[part], header)]
    read: list[tuple[list[str], int, list[float]]] = []
    who: list[str] = []
    end = 0
    for match in found:
        amounts = [_value(amount[0]) for amount in _AN_AMOUNT.finditer(match["amounts"])]
        beside = _RULE.sub("", window[end : match.start()])
        lines = [line.strip(" |") for line in beside.splitlines() if line.strip(" |")]
        year = int(match["year"])
        if not read or year >= read[-1][1]:
            # The years start over with the next person: what comes before the name is the rest
            # of the last one's title.
            at = len(lines) - 1
            while at > 0 and A_TITLE.match(lines[at]):
                at -= 1
            name = _A_NAME.search(lines[at]) if lines else None
            who += lines[:at] if read and lines else []
            who = [name[0], *lines[at + 1 :]] if name else lines[-1:]
        else:
            who += lines
        read.append((who, year, amounts))
        end = match.end()
    rows = []
    for lines, year, amounts in read:
        parts = PARTS if len(amounts) == len(PARTS) + 1 else present
        if len(amounts) == len(parts) + 1:
            name_, title = name_and_title(lines)
            values = dict(zip(parts, amounts, strict=False))
            rows.append(PayRow(name_, title, year, values, amounts[-1]))
    return rows


def _value(amount: str) -> float:
    return float(amount.replace(",", "")) if amount[0].isdigit() else 0.0
