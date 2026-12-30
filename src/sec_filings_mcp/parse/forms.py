"""Form types: the names EDGAR uses, and the ones people do."""

from collections.abc import Iterable

_OTHER_NAMES: dict[str, tuple[str, ...]] = {
    "13D": ("SCHEDULE 13D", "SC 13D"),
    "SC 13D": ("SCHEDULE 13D", "SC 13D"),
    "SCHEDULE 13D": ("SCHEDULE 13D", "SC 13D"),
    "13G": ("SCHEDULE 13G", "SC 13G"),
    "SC 13G": ("SCHEDULE 13G", "SC 13G"),
    "SCHEDULE 13G": ("SCHEDULE 13G", "SC 13G"),
    "13F": ("13F-HR", "13F-NT"),
    "PROXY": ("DEF 14A", "DEFA14A", "DEFM14A"),
    "10K": ("10-K",),
    "10Q": ("10-Q",),
    "8K": ("8-K",),
    "20F": ("20-F",),
    "6K": ("6-K",),
    "FORM 144": ("144",),
}


def edgar_forms(names: Iterable[str]) -> tuple[str, ...]:
    """Translate form names to the ones EDGAR files them under: 13D is SCHEDULE 13D or SC 13D."""
    forms: list[str] = []
    for name in names:
        clean = " ".join(name.upper().split())
        base = clean.removesuffix("/A")
        amended = "/A" if clean != base else ""
        forms += [form + amended for form in _OTHER_NAMES.get(base, (base,))]
    return tuple(dict.fromkeys(forms))


def is_form(form: str, wanted: tuple[str, ...]) -> bool:
    """Match a form type. Asking for a form includes its amendments; asking for `/A`, only them."""
    return not wanted or form in wanted or form.removesuffix("/A") in wanted
