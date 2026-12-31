"""Purchases and sales that insiders report like any other, but did not make on the exchange.

Codes P and S of Form 4 cover private deals too: only the footnotes tell them apart.
"""

import re
from collections.abc import Iterable

_BOUGHT = {
    "tender offer": r"(?:tender|exchange)\s+offer",
    "public offering": (
        r"(?:public|registered\s+direct|rights|secondary|follow-?on|underwritten)\s+offering|"
        r"directed\s+share\s+program|\bIPO\b"
    ),
    "private deal": (
        r"privately[\s-]+negotiated|private\s+(?:placement|transaction|sale|purchase)|"
        r"(?:purchase|subscription)\s+agreement"
    ),
    "purchase plan": (
        r"(?:dividends?|distributions?)\s+reinvest|reinvestment\s+(?:of|plan|program)|"
        r"(?:employee|direct)\s+(?:stock|share|unit)\s+purchase|\b(?:ESPP|DRIP|DRP)\b"
    ),
}
_SOLD = {way: words for way, words in _BOUGHT.items() if way != "purchase plan"}
_WAYS = {
    code: {way: re.compile(words, re.I) for way, words in ways.items()}
    for code, ways in {"P": _BOUGHT, "S": _SOLD}.items()
}
_ASIDE = re.compile(
    r"\bprior\s+to\b|\bpreviously\b|\bbefore\s+the\b|\bafter\s+the\b|\bfollowing\s+the\b|"
    r"\block-?up\b|\bexpires?\b|\bconver(?:ted|sion)\b|"
    r"\binclud(?:es?|ing)\b.{0,80}\b(?:acquired|purchased|received|issued|resulting|held)\b",
    re.I,
)
_SENTENCE = re.compile(r"(?<=[a-z)\"”][.;])\s+(?=[A-Z(\"“])")


def way_of_trading(code: str, footnotes: Iterable[str]) -> str:
    """Tell how a purchase or sale was made, or return nothing if it looks like an ordinary one."""
    sentences = [
        sentence
        for note in footnotes
        for sentence in _SENTENCE.split(note)
        if not _ASIDE.search(sentence)
    ]
    for way, words in _WAYS.get(code, {}).items():
        if any(words.search(sentence) for sentence in sentences):
            return way
    return ""
