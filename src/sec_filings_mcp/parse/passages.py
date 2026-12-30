"""Finding passages in a document, and what changed between two versions of a text."""

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

_TERM = re.compile(r'"([^"]+)"|(\S+)')
_WORD = re.compile(r"\w+")
_MEANINGFUL = re.compile(r"\w+|[$€£¥%]|[(\-−](?=[$€£¥]?\d)")
"""Words, and the signs that change what a number says."""
_LETTERS = re.compile(r"[^\W\d_]{2}")
_MARGIN = 160
_CURLY_QUOTES = str.maketrans("“”„", '"""')
_ALIKE = {mark: f"[{marks}]" for marks in ("'’‘`´", "\\-–—‑−") for mark in marks if mark != "\\"}
"""Marks that readers do not tell apart, and filers use as they come."""
_WHOLE_WORD = 3


@dataclass(frozen=True, slots=True)
class Passage:
    """A piece of text around a match, and where it starts in the document."""

    offset: int
    text: str
    matched: int


@dataclass(frozen=True, slots=True)
class Change:
    """A paragraph that is new, gone or reworded."""

    kind: str
    before: str
    after: str

    @property
    def text(self) -> str:
        """The paragraph, with a rewording shown in place: [-old words-] {+new words+}."""
        if self.before and self.after:
            return _inline_diff(self.before, self.after)
        return self.before or self.after


def find_passages(text: str, query: str, width: int) -> tuple[list[Passage], int]:
    """Return the passages that hold the most of the query's terms, and how many terms it has.

    Terms are words or "exact phrases", matched at word starts without regard to case. Words of
    up to three letters must be there whole, or `AI` would find `air`.
    """
    terms = [
        phrase or word
        for phrase, word in _TERM.findall(query.translate(_CURLY_QUOTES))
        if word not in {"OR", "AND"}
    ]
    patterns = [_pattern(term) for term in terms if _WORD.search(term)]
    if not patterns:
        return [], 0
    hits = sorted((match.start(), index) for index, pattern in enumerate(patterns)
                  for match in pattern.finditer(text))  # fmt: skip
    reach = max(0, width - 2 * _MARGIN)
    windows: list[Passage] = []
    position = shown_to = 0
    while position < len(hits):
        start = hits[position][0]
        found: set[int] = set()
        last = start
        while position < len(hits) and hits[position][0] - start <= reach:
            last = hits[position][0]
            found.add(hits[position][1])
            position += 1
        begin, end = _line_bounds(text, start, last, width)
        while position < len(hits) and hits[position][0] < end:
            found.add(hits[position][1])
            position += 1
        begin = max(begin, shown_to)
        shown_to = end
        windows.append(Passage(begin, text[begin:end].strip("\n"), len(found)))
    ranked = sorted(windows, key=lambda window: (-window.matched, window.offset))
    return ranked, len(patterns)


def _pattern(term: str) -> re.Pattern[str]:
    words = r"\s+".join(
        "".join(_ALIKE.get(mark) or re.escape(mark) for mark in word) for word in term.split()
    )
    end = r"(?:e?s)?(?!\w)" if len(term) <= _WHOLE_WORD else ""
    return re.compile(rf"(?<!\w){words}{end}", re.I)


def _line_bounds(text: str, first: int, last: int, width: int) -> tuple[int, int]:
    """Widen a match to whole lines, or to `width` characters when lines are longer."""
    begin = text.rfind("\n", 0, first) + 1
    end = text.find("\n", last)
    end = len(text) if end < 0 else end
    if first - begin > _MARGIN and end - begin > width:
        begin = text.find(" ", first - _MARGIN) + 1
    if end - begin > width:
        cut = text.rfind(" ", last, begin + width)
        end = cut if cut > last else begin + width
    return begin, end


def compare(before: str, after: str) -> tuple[list[Change], float]:
    """Return what changed between two texts, paragraph by paragraph, and how alike they are."""
    old, new = _paragraphs(before), _paragraphs(after)
    matcher = SequenceMatcher(
        None, [_key(line) for line in old], [_key(line) for line in new], autojunk=False
    )
    changes: list[Change] = []
    moved_from = {_key(line) for line in old}
    moved_to = {_key(line) for line in new}
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag == "equal":
            continue
        gone = [line for line in old[old_start:old_end] if _key(line) not in moved_to]
        added = [line for line in new[new_start:new_end] if _key(line) not in moved_from]
        changes += _pair_up(gone, added)
    return changes, _similarity(old, new)


def _similarity(old: list[str], new: list[str]) -> float:
    """Return the share of words the two texts have in common, wherever they moved to."""
    before = Counter(word for line in old for word in _WORD.findall(line.lower()))
    after = Counter(word for line in new for word in _WORD.findall(line.lower()))
    total = before.total() + after.total()
    return 2 * (before & after).total() / total if total else 1.0


def _paragraphs(text: str) -> list[str]:
    return [line for line in text.splitlines() if _LETTERS.search(line)]


def _key(line: str) -> str:
    return " ".join(_MEANINGFUL.findall(line.lower()))


def _pair_up(gone: list[str], added: list[str]) -> list[Change]:
    """Match each new paragraph with the removed one it rewords, if there is one."""
    left = dict(enumerate(gone))
    words = {index: set(_WORD.findall(line.lower())) for index, line in left.items()}
    changes = []
    for line in added:
        mine = set(_WORD.findall(line.lower()))
        best, score = None, 0.5
        for index in left:
            both = len(mine & words[index]) / max(1, len(mine | words[index]))
            if both > score:
                best, score = index, both
        if best is None:
            changes.append(Change("added", "", line))
        else:
            changes.append(Change("reworded", left.pop(best), line))
    return changes + [Change("removed", line, "") for line in left.values()]


def _inline_diff(before: str, after: str) -> str:
    """Show a rewording in place: [-old words-] {+new words+}."""
    old, new = before.split(), after.split()
    matcher = SequenceMatcher(None, old, new, autojunk=False)
    parts: list[str] = []
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag == "equal":
            parts.append(_shorten(old[old_start:old_end]))
            continue
        if old_end > old_start:
            parts.append(f"[-{' '.join(old[old_start:old_end])}-]")
        if new_end > new_start:
            parts.append(f"{{+{' '.join(new[new_start:new_end])}+}}")
    return " ".join(parts)


def _shorten(words: Sequence[str]) -> str:
    """Keep the words around a change, not the whole unchanged paragraph."""
    keep = 12
    if len(words) <= 2 * keep + 5:
        return " ".join(words)
    return " ".join([*words[:keep], "...", *words[-keep:]])
