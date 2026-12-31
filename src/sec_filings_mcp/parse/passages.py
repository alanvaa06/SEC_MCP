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
_SAME_PARAGRAPH = 0.5
"""Share of words in common above which a paragraph is a rewording of another."""
_PART = 0.8
"""Share of its words that another has when a paragraph is a part split from it."""
_FEWEST_WORDS = 8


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
    old_words, new_words = _bags(gone), _bags(added)
    left = dict.fromkeys(range(len(gone)))
    olds: list[list[int]] = []
    news = [[index] for index in range(len(added))]
    for mine in new_words:
        best, score = None, _SAME_PARAGRAPH
        for index in left:
            if (both := _overlap(mine, old_words[index])) > score:
                best, score = index, both
        if best is not None:
            del left[best]
        olds.append([] if best is None else [best])
    olds += [[index] for index in left]
    news += [[] for _ in left]
    _join_parts(olds, news, old_words, new_words)
    _join_parts(news, olds, new_words, old_words)
    changes = []
    for old, new in zip(olds, news, strict=True):
        before = " ".join(gone[index] for index in sorted(old))
        after = " ".join(added[index] for index in sorted(new))
        if _key(before) != _key(after):
            kind = "reworded" if old and new else "removed" if old else "added"
            changes.append(Change(kind, before, after))
    return changes


def _join_parts(
    wholes: list[list[int]],
    parts: list[list[int]],
    whole_words: Sequence[frozenset[str]],
    part_words: Sequence[frozenset[str]],
) -> None:
    """Put the paragraphs that another was split into together with it, in the lists given."""
    for lone in [i for i, whole in enumerate(wholes) if not whole and len(parts[i]) == 1]:
        mine = part_words[parts[lone][0]]
        if len(mine) < _FEWEST_WORDS:
            continue
        for index, whole in enumerate(wholes):
            if not whole or index == lone:
                continue
            words = whole_words[whole[0]]
            if len(mine & words) < _PART * len(mine):
                continue
            now = frozenset().union(*(part_words[part] for part in parts[index]))
            if _overlap(now | mine, words) > _overlap(now, words):
                parts[index] += parts[lone]
                parts[lone] = []
                break


def _bags(lines: Sequence[str]) -> list[frozenset[str]]:
    return [frozenset(_WORD.findall(line.lower())) for line in lines]


def _overlap(one: frozenset[str], other: frozenset[str]) -> float:
    """Return the share of the words of two texts that both have."""
    return len(one & other) / max(1, len(one | other))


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
