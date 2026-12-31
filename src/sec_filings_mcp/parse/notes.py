"""Finding the notes to the financial statements, which carry a number and no Item."""

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from sec_filings_mcp.parse.sections import Section
from sec_filings_mcp.parse.text import Line, TextDocument

_HEADING = re.compile(
    r"^(?P<label>(?i:notes?)\s*(?:(?i:no)\.?\s*)?)?\(?(?P<number>\d{1,2}|(?<!\w)[A-Z](?![\w’']))"
    r"(?P<mark>\s*[).:|–—-]+)?(?:\s+|(?<=[).:|–—-])|(?=[A-Z])|$)(?P<title>.*)$"
)
_BEGINNING = re.compile(
    r"^(?!\W*(?:see|refer)\b).{0,60}\bnotes\s+"
    r"(?:(?:to|on)\b.{0,80}\b(?:statements?\b|financial\s*$)"
    r"|.{0,60}\bintegral\s+part\b)", re.I
)  # fmt: skip
_FIRST_TITLE = re.compile(
    r"accounting polic|basis of pres|nature of|organi[sz]ation|description of (?:the )?business",
    re.I,
)
_CONTINUED = re.compile(r"\bcontinued\b|\(cont", re.I)
_TITLE_END = re.compile(r"(?<=[a-z)]{2})[.:](?=\s|$)|\s+\|?\s*\d{1,3}$|\s*\|")
_SENTENCE = re.compile(r"(?:to|of|in|for|and|or|above|below|herein|is|are|provides?)\b|\W", re.I)
_MONTH = re.compile(
    r"(?:jan|febr)uary|march|april|may|june|july|august|(?:sept|nov|dec)ember|october", re.I
)
_LONG_TITLE = 160
_SHORT_LINE = 90
_FEWEST = 3
_NEAR = 60
"""Lines from the heading of all the notes to the first one, after which some have a page head."""


@dataclass(frozen=True, slots=True)
class _Candidate:
    line: int
    number: int
    token: str
    title: str
    mark: str
    """What sets the number off: the notes of a filing look alike, and its lists look different."""
    score: float


def find_notes(document: TextDocument, sections: Sequence[Section]) -> tuple[Section, ...]:
    """Return the numbered notes, each up to the next, or nothing if they cannot be told apart."""
    offsets = document.offsets()
    end = len(document.text)
    beginnings = [
        index
        for index, line in enumerate(document.lines)
        if _BEGINNING.match(line.text) and not line.links and "|" not in line.text
    ]
    labelled, unlabelled = (_candidates(document.lines, is_labelled=way) for way in (True, False))
    best: tuple[float, tuple[Section, ...]] = (0, ())
    for found, is_labelled in (
        (labelled, True),
        ([candidate for candidate in unlabelled if candidate.token.isdigit()], False),
        ([candidate for candidate in unlabelled if candidate.token.isalpha()], False),
    ):
        if best[1] and found and not is_labelled and found[0].token.isalpha():
            break  # Letters are for the parts of a note, unless no note has a number.
        ones = {index for index, candidate in enumerate(found) if candidate.number == 1}
        at_beginning = {
            index
            for index in ones
            if any(0 < found[index].line - beginning <= _NEAR for beginning in beginnings)
        }
        # Without that heading, the word `Note` or the usual first title tells notes from a list.
        chain = _best_chain(
            found,
            at_beginning or {i for i in ones if is_labelled or _FIRST_TITLE.search(found[i].title)},
            offsets,
        )
        missing = chain[-1].number - len(chain) if chain else 0
        fewest = _FEWEST if is_labelled or (chain and chain[0].mark) else 2 * _FEWEST
        if len(chain) < fewest or missing > max(2, len(chain) / 10):
            continue
        total = sum(candidate.score for candidate in chain)
        if total > best[0]:
            last = offsets[chain[-1].line]
            stop = min((section.start for section in sections if section.start > last), default=end)
            best = total, _spans(chain, offsets, stop)
    return best[1]


def _candidates(lines: Sequence[Line], *, is_labelled: bool) -> list[_Candidate]:
    found = []
    for index, line in enumerate(lines):
        match = _HEADING.match(line.text.strip())
        if match is None or bool(match["label"]) is not is_labelled:
            continue
        if _CONTINUED.search(line.text) or line.links:
            continue
        token = match["number"]
        title = match["title"].strip(" |")
        if not title:
            title = next((n.text.strip() for n in lines[index + 1 : index + 4] if n.text), "")
        elif cut := _TITLE_END.search(title):
            title = title[: cut.start()]
        if not title or title[0].islower() or title[0].isdigit() or _SENTENCE.match(title):
            continue
        mark = "" if is_labelled else _mark(line.text.strip(), match)
        is_heading = is_labelled or line.bold or title.isupper() or _is_capitalized(title)
        if not (is_heading or (not mark.startswith("(") and _is_short(line.text))):
            continue
        if not is_labelled and (
            "|" in match["title"].strip(" |") or (not mark and _MONTH.match(title))
        ):
            continue  # A row of a table, or a date.
        if not (token.isdigit() or is_labelled or mark):
            continue
        if not (mark or is_labelled or line.bold) and line.text.rstrip().endswith("."):
            continue  # A footnote.
        score = (
            1.0
            + 2.0 * is_labelled
            + 1.0 * line.bold
            + 0.5 * title.isupper()
            + 0.5 * bool(match["mark"])
            - 2.0 * (len(title) > _LONG_TITLE)
        )
        number = int(token) if token.isdigit() else ord(token.upper()) - ord("A") + 1
        if score > 0 and number:
            found.append(_Candidate(index, number, token, title[:_LONG_TITLE], mark, score))
    # The head or foot of a page follows its number, page after page.
    numbers: dict[tuple[str, str], set[int]] = {}
    for candidate in found:
        numbers.setdefault((candidate.title, candidate.mark), set()).add(candidate.number)
    return [c for c in found if len(numbers[c.title, c.mark]) < _FEWEST]


def _mark(text: str, match: re.Match[str]) -> str:
    before = "(" if text[: match.start("number")].endswith("(") else ""
    return before + (match["mark"] or "").strip(" |")[:1]


def _is_capitalized(title: str) -> bool:
    words = [word for word in title.split() if len(word) > 3 and word[0].isalpha()]
    return sum(word[0].isupper() for word in words) >= len(words) * 0.6


def _is_short(line: str) -> bool:
    """Tell a heading from a footnote or an item of a list, which are sentences."""
    return len(line) < _SHORT_LINE and not line.rstrip().endswith((".", ":", ",", ";"))


def _best_chain(
    found: Sequence[_Candidate], first: Collection[int], offsets: Sequence[int]
) -> list[_Candidate]:
    """Pick the headings numbered one after the other that best share out the text."""
    scores: list[float] = []
    before: list[int | None] = []
    for index, candidate in enumerate(found):
        best, previous = (candidate.score if index in first else 0.0), None
        for earlier in range(index):
            gap = candidate.number - found[earlier].number
            if scores[earlier] and gap in (1, 2) and candidate.mark == found[earlier].mark:
                room = offsets[candidate.line] - offsets[found[earlier].line]
                gain = scores[earlier] + candidate.score + _room(room) - 3 * (gap - 1)
                if gain > best:
                    best, previous = gain, earlier
        scores.append(best)
        before.append(previous)
    if not scores or not max(scores):
        return []
    at: int | None = max(range(len(scores)), key=lambda i: scores[i])
    chain = []
    while at is not None:
        chain.append(found[at])
        at = before[at]
    return chain[::-1]


def _room(characters: int) -> float:
    """A contents page has its entries a line apart; notes run to hundreds of characters."""
    return 2.0 if characters > 800 else 1.0 if characters > 250 else -1.0


def _spans(chain: Sequence[_Candidate], offsets: Sequence[int], end: int) -> tuple[Section, ...]:
    starts = [offsets[candidate.line] for candidate in chain]
    return tuple(
        Section(f"note {candidate.token}", candidate.title, start, stop)
        for candidate, start, stop in zip(chain, starts, [*starts[1:], end], strict=True)
    )
