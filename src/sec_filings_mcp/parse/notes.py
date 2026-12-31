"""Finding the notes to the financial statements, which carry a number and no Item."""

import re
from collections.abc import Collection, Iterator, Sequence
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
_CONTINUED = re.compile(r"\bcontinued\b|\(cont|\bcont['’]d\b", re.I)
_TITLE_END = re.compile(r"(?<=[a-z)]{2})[.:](?=\s|$)|\s+\|?\s*\d{1,3}$|\s*\|")
_NO_TITLE = re.compile(
    r"(?:to|of|in|for|and|or|above|below|herein|is|are|provides?)\b|\W|\d|$"
    # The parts of Item 15 are numbered too.
    r"|(?:consolidated\s+)?financial\s+statements?(?:$|\s+(?:and\s+)?schedules?\b)"
    r"|exhibits?\b|reports?\s+on\s+form\b", re.I
)  # fmt: skip
_YEAR = re.compile(r"^(?:19|20)\d\d\s+(?=[A-Z][a-z])")
_MONTH = re.compile(
    r"(?:jan|febr)uary|march|april|may|june|july|august|(?:sept|nov|dec)ember|october", re.I
)
_AFTER_NOTES = re.compile(
    r"\W*(?:reports?\s+of\s+(?:the\s+)?(?:independent|management)\b"
    r"|independent\s+(?:registered\s+)?(?:public\s+)?(?:auditor|accountant)\S*\s+report\b"
    r"|management\S*\s+(?:annual\s+)?(?:report|responsibility)\b"
    r"|schedule\s+[IV]+\b|exhibit\s+index\b|index\s+to\s+exhibits\b|glossary\b"
    r"|power\s+of\s+attorney\b|signatures?\W*$)", re.I
)  # fmt: skip
_WITHOUT_NOTES = {"1", "1A", "1B", "1C", "2", "3", "4", "4A", "5", "6"}
"""Items of an annual report whose lists, and page numbers, are no notes to its statements."""
_LONG_TITLE = 160
_SHORT_LINE = 90
_FEWEST = 3
_OTHER_SET = 3.5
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
    before_statements = (
        [section for section in sections if section.id in _WITHOUT_NOTES]
        if any(section.id == "8" for section in sections)
        else []
    )
    labelled, unlabelled = (
        [
            candidate
            for candidate in _candidates(document.lines, is_labelled=way)
            if not any(s.start <= offsets[candidate.line] < s.end for s in before_statements)
        ]
        for way in (True, False)
    )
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
            stops = [
                *(section.start for section in sections),
                *(offsets[c.line] for c in found if (c.number, c.title) == (1, chain[0].title)),
                *_what_follows(document.lines, chain[-1].line, offsets),
            ]
            stop = min((offset for offset in stops if offset > last), default=end)
            best = total, _spans(chain, offsets, stop)
    return best[1]


def _candidates(lines: Sequence[Line], *, is_labelled: bool) -> list[_Candidate]:
    found = []
    for index, line in enumerate(lines):
        match = _HEADING.match(line.text.strip())
        if match is None or bool(match["label"]) is not is_labelled or line.links:
            continue
        token = match["number"]
        title = _title(match["title"], lines[index + 1 : index + 4])
        if not _is_title(title, is_labelled=is_labelled) or _CONTINUED.search(line.text):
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
    return _without_page_heads(found)


def _title(after_number: str, next_lines: Sequence[Line]) -> str:
    title = after_number.strip(" |")
    if not title:
        return next((line.text.strip() for line in next_lines if line.text), "")
    cut = _TITLE_END.search(title)
    return title[: cut.start()] if cut else title


def _is_title(title: str, *, is_labelled: bool) -> bool:
    words = _YEAR.sub("", title) if is_labelled else title
    return not (words[:1].islower() or _NO_TITLE.match(words) or _CONTINUED.search(title))


def _without_page_heads(found: Sequence[_Candidate]) -> list[_Candidate]:
    """Leave out the head or foot of a page, which follows its number page after page.

    The statements of a parent and its units may each have a note of the same title, but not with
    ever higher numbers.
    """
    numbers: dict[tuple[str, str], list[int]] = {}
    for candidate in found:
        numbers.setdefault((candidate.title, candidate.mark), []).append(candidate.number)
    heads = {
        key
        for key, on in numbers.items()
        if any(a < b < c for a, b, c in zip(on, on[1:], on[2:], strict=False))
    }
    return [candidate for candidate in found if (candidate.title, candidate.mark) not in heads]


def _what_follows(lines: Sequence[Line], last: int, offsets: Sequence[int]) -> Iterator[int]:
    """Find where the notes give way to the auditor's report, a schedule or the signatures."""
    for index in range(last + 1, len(lines)):
        text = lines[index].text.strip()
        if _AFTER_NOTES.match(text) and _is_short(text) and "|" not in text:
            yield offsets[index]
            return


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
    """Pick the headings numbered one after the other that best share out the text.

    A prospectus holds the statements of a year and those of the quarters after it, each with its
    notes, so a step over the start of another set costs more than the longest note gains.
    """
    scores: list[float] = []
    before: list[int | None] = []
    latest: dict[str, int] = {}
    set_starts: dict[str, int] = {}
    reached: dict[tuple[str, int], list[int]] = {}
    for index, candidate in enumerate(found):
        mark, number = candidate.mark, candidate.number
        if index in first and latest.get(mark, 1) > 1:  # Not a heading repeated on every page.
            set_starts[mark] = index
        latest[mark] = number
        best, previous = (candidate.score if index in first else 0.0), None
        for gap in (1, 2):
            for earlier in reached.get((mark, number - gap), ()):
                room = offsets[candidate.line] - offsets[found[earlier].line]
                gain = scores[earlier] + candidate.score + _room(room) - 3 * (gap - 1)
                gain -= _OTHER_SET * (earlier < set_starts.get(mark, 0))
                if gain > best:
                    best, previous = gain, earlier
        scores.append(best)
        before.append(previous)
        if best:
            reached.setdefault((mark, number), []).append(index)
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
