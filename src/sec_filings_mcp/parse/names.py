"""Filer names: comparing them, and searching the SEC's lists of them."""

import gzip
import re

_NOT_ALPHANUMERIC = re.compile(r"[^A-Z0-9]+")
_STATE = re.compile(r"\s*[/\\](?:[A-Z]{2,4}|NEW)[/\\]*$")
"""EDGAR marks where a namesake is from, or that it is the newer one: ENRON CORP/OR/."""
_US = re.compile(r"\b(?:UNITED STATES|U S(?= ))\b")
_LEGAL_FORM = re.compile(
    r"(?:\s(?:INC|CORP|CORPORATION|CO|COS|COMPANY|COMPANIES|LTD|LIMITED|PLC|LLC|L L C|LP|L P|SA|"
    r"S A|NV|N V|AG|SE|THE|DE|NEW|TRUST|GROUP|HOLDINGS|HOLDING))+$"
)


def plain_name(value: str) -> str:
    """Reduce a name to what tells it apart: `Wells Fargo & Company/MN` is WELLS FARGO."""
    name = _STATE.sub("", value.upper().strip())
    name = _NOT_ALPHANUMERIC.sub(" ", name.replace("'", "").replace("’", ""))
    name = _US.sub("US", name.replace(" AND ", " ").strip())
    return _LEGAL_FORM.sub("", name.removeprefix("THE ")) or name


def is_named_like(name: str, words: str) -> bool:
    """Compare plain names: does one start with the other's words, or have them in another order?

    Spaces between letters do not count, so JP MORGAN fits JPMORGAN CHASE.
    """
    start = _beginning(words).match(b"\n" + name.encode())
    return start is not None or sorted(name.split()) == sorted(words.split())


def filers_named_like(lookup: bytes, start: str) -> list[tuple[str, str]]:
    """Search the SEC's list of every name a filer has had for the ones that start like this.

    Returns (CIK, name) pairs. Its lines are `NAME:CIK:`.
    """
    found = re.finditer(
        _beginning(start).pattern + rb"[^\n]*?:(?P<cik>\d{10}):", b"\n" + lookup.upper()
    )
    return [
        (match["cik"].decode(), match[0].strip().rpartition(b":")[0][:-11].decode("latin-1"))
        for match in found
    ]


def filers_of(form_index: bytes, form: str) -> dict[str, str]:
    """Return the CIK and name of whoever filed a form, from a quarter's index sorted by form."""
    lines = re.finditer(
        rb"^%b +(?P<name>\S.*?) +(?P<cik>\d+) +\d{4}-\d\d-\d\d +edgar/" % re.escape(form).encode(),
        gzip.decompress(form_index),
        re.M,
    )
    return {line["cik"].decode().zfill(10): line["name"].decode("latin-1") for line in lines}


def _beginning(start: str) -> re.Pattern[bytes]:
    words = [re.escape(word).encode() for word in plain_name(start).split()]
    spaced = [rb"[^A-Z0-9:\n]*".join(re.findall(rb".", word)) for word in words]
    spaced = [
        rb"(?:%b|UNITED STATES)" % word if name == b"US" else word
        for name, word in zip(words, spaced, strict=True)
    ]
    gap = rb"[^A-Z0-9:\n]*(?:AND[^A-Z0-9:\n]+)?"
    return re.compile(rb"\n(?:THE )?" + gap.join(spaced) + rb"(?![A-Z0-9])")
