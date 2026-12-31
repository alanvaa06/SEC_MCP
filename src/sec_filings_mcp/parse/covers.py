"""The cover pages of Schedules 13D and 13G from before December 2024, which are free text.

Each person has a page of their own with numbered rows. The words are those of the SEC's form, but
every filer sets them in another way.
"""

import re
from datetime import date, datetime
from itertools import pairwise

from sec_filings_mcp.parse.numbers import number
from sec_filings_mcp.parse.stakes import Owner

_PERSON = (
    r"(?:names?\s+|(?<!type\s))of\s+(?:the\s+)?(?:above\s+)?"
    r"(?:(?:report(?:ing)?|filing)\s+persons?\b|reporting(?=\s+(?:S\.?S|I\.?R)))"
)
_LABEL = re.compile(_PERSON, re.I)
_COVER = re.compile(
    _PERSON + r"(?:\(s\))?(?!\W*furnish)(?P<name>.{3,1500}?)"
    r"(?:check\s+the\s+appropriate|(?:a\s+)?member\s+of\s+a\s+group)(?P<rows>.*)",
    re.I | re.S,
)
_AMOUNT = re.compile(
    r"aggregated?\s+amount\s+(?:of\s+\w+\s+)?beneficially(?:\s+owned)?(?!\s+excludes)(?P<rest>.*?)"
    r"(?:check\s+(?:box\s+)?if|excludes|percent(?:age)?\s+of|\Z)",
    re.I | re.S,
)
_PERCENT = re.compile(
    r"percent(?:age)?\s+of\s+(?:the\s+)?(?:class|series)\s+represented(?P<rest>.*?)"
    r"(?:types?\s+of\s+(?:reporting|person)|item\s+1\b|\Z)",
    re.I | re.S,
)
_ITEM_4_AMOUNT = re.compile(
    r"item\s+4\b.{0,200}?(?:amount|number\s+of\s+shares)\s+beneficially\s+owned(?P<rest>.{0,3000}?)"
    r"percent\s+of",
    re.I | re.S,
)
_ITEM_4_PERCENT = re.compile(
    r"item\s+4\b.{0,600}?percent\s+of\s+class(?P<rest>.*?)(?:number\s+of\s+shares|\(c\)|powers|\Z)",
    re.I | re.S,
)
_ROW_WORDS = re.compile(
    r"\((?:see|not|discretionary|including|in\s+row|\d{1,2}\))[^)]*\)|"
    r"\d{0,2}[.)]?\s*\bby\s+(?:each\s+(?:reporting\s+)?person|(?:the\s+)?amount\s+in)|"
    r"(?:in\s+)?(?:row|line|item|note)s?\s*\(?\s*\d+(?!\.?\d)\s*\)?(?:\s*\(\w\))?|-[1-9]\d*-|"
    r"^\W*(?:9|1\d)[.)]?\s*$",
    re.I | re.M,
)
_LEADERS = re.compile(r"\.{3,}|_{3,}")
_NEXT_ROW = re.compile(r"(?:^|[\s|(])\d{1,2}[\s|.):]*$")
_SHARES = re.compile(
    # Digits after a last group of three are the mark of a footnote.
    r"(?<![\w.,/$])(?:(?P<grouped>\d{1,3}(?:,\d{3})+)(?:\d{1,2})?|(?P<plain>\d+)(?![A-Za-z]\b))"
    r"(?:\.\d+)?"
    r"(?![\d,%/]|\.\d|\)|\s*%)"
)
_NONE = re.compile(r"\bnone\b|\bnil\b|\bzero\b|-0-", re.I)
_SHARE_OF_CLASS = re.compile(r"(?<![\w.,/$])(?P<number>\d{1,3}(?:\.\d+)?|\.\d+)(?![\d,/])")
_BELOW = re.compile(r"<|less\s+than|under\b", re.I)
_NUMBERS_OF_PERSONS = re.compile(
    r"\(?(?:S\.?\s*S\.?\s*)?(?:or|and|/)?\s*(?:I\.?\s*R\.?\s*S\.?\s*)?identification\s+no\w*\.?"
    r"(?:\s+of)?(?:\s+(?:the\s+)?above\s+persons?)?(?:\s*\([^)]*only\))?|\(entities\s+only\)",
    re.I,
)
_TAX_NUMBER = re.compile(
    r"[\s(;,|-]+(?:tax|I\.?R\.?S\.?|E\.?I\.?N\.?|employer|I\.?D\.?|S\.?S\.?)(?!\w).*$|"
    r"(?<=\S)[\s(;,|-]*\d{2}-?\d{7}.*$|^\W*\d{2}-?\d{7}",
    re.I,
)
_SHORT_NAME = re.compile(r"""\s*\((?:the\s+|collectively,?\s+)?["“'‘].*$""", re.I)
_ROW_NUMBER = re.compile(r"^\W*\d{1,2}[.)]?\s*$")
_EVENT = re.compile(
    r"(?P<date>[A-Z][a-z]+\s+\d{1,2},\s+\d{4}|\d{1,2}/\d{1,2}/\d{4})[\s|_-]*\(?\s*Date\s+of\s+Event"
)
_CUSIP = re.compile(r"\b(?=[0-9A-Z]*\d)[0-9A-Z]{6}[ -]?[0-9A-Z]{2}[ -]?\d\b")
_LONGEST_COVER = 6000
_LONGEST_ANSWER = 400
_LONGEST_FORM = 100_000
"""How far to look for Item 4 in a form without cover pages, as those of the nineties, all short."""


def parse_covers(text: str) -> tuple[Owner, ...]:
    """Read every person with the shares and the part of the class they own."""
    starts = [*(label.start() for label in _LABEL.finditer(text)), len(text)]
    owners = []
    for start, end in pairwise(starts):
        cover = _COVER.match(text, start, min(end, start + _LONGEST_COVER))
        if cover is None:
            continue
        amount = _AMOUNT.search(cover["rows"])
        percent = _PERCENT.search(cover["rows"])
        if amount or percent:
            owners.append(
                Owner(
                    _name(cover["name"]),
                    _shares(amount["rest"]) if amount else None,
                    _share_of_class(percent["rest"]) if percent else None,
                )
            )
    if owners:
        return tuple(owners)
    amount = _ITEM_4_AMOUNT.search(text, 0, _LONGEST_FORM)
    percent = _ITEM_4_PERCENT.search(text, 0, _LONGEST_FORM)
    if amount is None or percent is None:
        return ()
    return (Owner("", _shares(amount["rest"]), _share_of_class(percent["rest"])),)


def event_in(text: str) -> date | None:
    """Find the date of the event that required the schedule."""
    found = _EVENT.search(text)
    if found is None:
        return None
    written = " ".join(found["date"].split())
    for style in ("%B %d, %Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(written, style).date()
        except ValueError:
            continue
    return None


def cusip_in(text: str) -> str:
    """Find the CUSIP on a cover page."""
    position = text.upper().find("CUSIP")
    found = _CUSIP.search(text, max(0, position - 200), position + 300) if position >= 0 else None
    return re.sub(r"[ -]", "", found[0]) if found else ""


def _name(written: str) -> str:
    for line in re.split(r"[\n|]", _NUMBERS_OF_PERSONS.sub("\n", written)):
        if _ROW_NUMBER.match(line):
            continue
        name = _SHORT_NAME.sub("", _TAX_NUMBER.sub("", line)).strip(" \t:;*#_-–/")
        name = name.lstrip(".)( ").rstrip("( ")
        if len(name) > 1 and any(letter.isalpha() for letter in name):
            return " ".join(name.split())
    return ""


def _answer(rest: str) -> str:
    """Leave out what is not the answer: references to other rows, and the next row's number."""
    rest = _LEADERS.sub(" ", _NEXT_ROW.sub("", rest))
    return _ROW_WORDS.sub(" ", rest[:_LONGEST_ANSWER])


def _shares(rest: str) -> float | None:
    answer = _answer(rest)
    found = _SHARES.search(answer)
    nothing = _NONE.search(answer)
    if nothing and (found is None or nothing.start() < found.start()):
        return 0
    return number(found["grouped"] or found["plain"]) if found else None


def _share_of_class(rest: str) -> float | None:
    answer = _answer(rest)
    found = _SHARE_OF_CLASS.search(answer)
    nothing = _NONE.search(answer)
    if nothing and (found is None or nothing.start() < found.start()):
        return 0
    if found is None:
        return None
    if _BELOW.search(answer[: found.start()]):
        return None
    value = number(found["number"])
    return value if value is not None and value <= 100 else None
