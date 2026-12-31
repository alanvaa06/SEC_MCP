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
    r"""
    (?:
        (?:(?:SC|SCHEDULE|NT|DEF|PRE)\ )?
        (?:  # 10-K, 10-12B, DEF 14A, S-1
            \d{1,3}-?[A-Z][0-9A-Z-]* | \d\d-\d{1,2}[A-Z][0-9A-Z-]* | [A-Z]{1,5}-?\d{1,3}[0-9A-Z-]*
        )(?:\ POS)?
        | (?:NT\ )?N-?PORT(?:-[A-Z]+)? | (?:NT\ )?N-[A-Z]+\d? | NSAR-[ABU]T? | C-(?:AR|TR|U|W)
        | SC\ TO-[A-Z] | POS\ (?:AM[CI]?|EX) | POSASR | ABS-EE | DRS(?:LTR)? | F-[NX]
        | ARS | CERT | CORRESP | DOS | DSTRBRPT | EFFECT | FWP | NO\ ACT | QUALIF | REGDEX | RW
        | SD | SUPPL | UPLOAD | 425 | 487 | 497 | 144 | 25 | [3-5] | C | D
    )(?:/A)?
    | PROXY(?:\ STATEMENT)?
    """,
    re.X,
)
"""Only shapes that forms have: any capitals would take in half of `Old National Bancorp 10-K`."""
_QUARTER = re.compile(r"Q[1-4]", re.I)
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
    """Read `AAPL 10-K`, `AAPL 10-K 2023`, `AAPL 10-Q 2025 Q3` or `Ford proxy 2025`."""
    company, *rest = text.split() or [""]
    words = [company, *(word for word in rest if not _IDLE.fullmatch(word))]
    when = next((found for word in words[1:] if (found := _WHEN.fullmatch(word))), None)
    quarter = next((word for word in words[1:] if _QUARTER.fullmatch(word)), None)
    if when and quarter and when[0] == when["year"]:
        words.remove(quarter)
        words[words.index(when[0])] = when[0] + quarter
        when = _WHEN.fullmatch(when[0] + quarter)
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
            form = "DEF 14A" if form.startswith("PROXY") else form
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
