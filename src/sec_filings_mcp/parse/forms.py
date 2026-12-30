"""Form types: the names EDGAR uses, and the ones people do."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

_OTHER_NAMES: dict[str, tuple[str, ...]] = {
    "13D": ("SCHEDULE 13D", "SC 13D"),
    "SC 13D": ("SCHEDULE 13D", "SC 13D"),
    "SCHEDULE 13D": ("SCHEDULE 13D", "SC 13D"),
    "13G": ("SCHEDULE 13G", "SC 13G"),
    "SC 13G": ("SCHEDULE 13G", "SC 13G"),
    "SCHEDULE 13G": ("SCHEDULE 13G", "SC 13G"),
    "13F": ("13F-HR", "13F-NT"),
    "PROXY": ("DEF 14A", "DEFA14A", "DEFM14A"),
    # 10-K405 was a 10-K with a box ticked, until 2002.
    "10-K": ("10-K", "10-K405"),
    "10K": ("10-K", "10-K405"),
    "10-KSB": ("10KSB", "10KSB40"),
    "10-QSB": ("10QSB",),
    "10Q": ("10-Q",),
    "8K": ("8-K",),
    "20F": ("20-F",),
    "6K": ("6-K",),
    "NPORT": ("NPORT-P",),
    "N-PORT": ("NPORT-P",),
    "424B": tuple(f"424B{number}" for number in range(1, 9)),
}
_FORM = re.compile(
    r"(?:\d+-?[A-Z]+|[A-Z]+-?\d+|SCHEDULE|DEF|PRE|N)[0-9A-Z/ -]*|PROXY|[3-5]|144|D|C"
)
_IDLE = re.compile(r"latest|last|newest|most|recent|form", re.I)
_WHEN = re.compile(
    r"(?P<year>(?:19|20)\d\d)(?:-(?P<month>0[1-9]|1[0-2])|-?Q(?P<quarter>[1-4]))?", re.I
)


@dataclass(frozen=True, slots=True)
class FilingRequest:
    """A filing asked for in words: a company, a form, and when its period ended."""

    company: str
    form: str
    ended: str = ""
    year: int | None = None
    months: range = range(1, 13)

    def fits(self, form: str, day: date) -> bool:
        """Tell whether a filing of this form, on a period that ended this day, is one asked for."""
        when = self.year is None or (day.year == self.year and day.month in self.months)
        return when and form in edgar_forms([self.form])


def parse_request(text: str) -> FilingRequest | None:
    """Read `AAPL 10-K`, `AAPL 10-K 2023`, `AAPL 10-Q 2026-06` or `Ford proxy 2025`."""
    company, *rest = text.split() or [""]
    words = [company, *(word for word in rest if not _IDLE.fullmatch(word))]
    when = next((found for word in words[1:] if (found := _WHEN.fullmatch(word))), None)
    year, months = None, range(1, 13)
    if when:
        words.remove(when[0])
        year = int(when["year"])
        if when["month"]:
            months = range(int(when["month"]), int(when["month"]) + 1)
        elif when["quarter"]:
            months = range(int(when["quarter"]) * 3 - 2, int(when["quarter"]) * 3 + 1)
    for position in range(1, len(words)):
        form = " ".join(words[position:]).upper()
        if _FORM.fullmatch(form):
            form = "DEF 14A" if form == "PROXY" else form
            ended = when[0] if when else ""
            return FilingRequest(" ".join(words[:position]), form, ended, year, months)
    return None


def edgar_forms(names: Iterable[str]) -> tuple[str, ...]:
    """Translate form names to the ones EDGAR files them under: 13D is SCHEDULE 13D or SC 13D."""
    forms: list[str] = []
    for name in names:
        clean = " ".join(name.upper().split()).removeprefix("FORM ")
        base = clean.removesuffix("/A")
        amended = "/A" if clean != base else ""
        forms += [form + amended for form in _OTHER_NAMES.get(base, (base,))]
    return tuple(dict.fromkeys(forms))


def is_form(form: str, wanted: tuple[str, ...]) -> bool:
    """Match a form type. Asking for a form includes its amendments; asking for `/A`, only them."""
    return not wanted or form in wanted or form.removesuffix("/A") in wanted
