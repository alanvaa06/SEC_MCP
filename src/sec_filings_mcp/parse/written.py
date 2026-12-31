"""Figures as people write them: `(1,234.5)`, `46.9%`, `$416.2`.

The digits written say how far a figure was rounded, so they are kept: 416.20 is not 416.2.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

Scale = Literal["units", "thousands", "millions", "billions"]

POWERS: dict[Scale, int] = {"units": 0, "thousands": 3, "millions": 6, "billions": 9}
"""How many places each scale moves the decimal point."""

_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|\.[0-9]+"
_WRITTEN = re.compile(
    r"(?P<sign>[-+]?)\s*(?P<before>[A-Z]{0,3}[$€£¥]|[A-Z]{3}\b)?\s*(?P<inner>-?)\s*"
    rf"(?P<number>(?:{_NUMBER})(?:[eE][-+]?[0-9]{{1,2}})?)\s*"
    r"(?P<mark>[%x])?\s*(?P<after>[$€£¥]|\b[A-Z]{3})?"
)
_BRACKETS = re.compile(r"([^()0-9]*)\(([^()]*[0-9][^()]*)\)([^()0-9]*)")
"""They stand for a minus only around the whole number: `7.46(1)` refers to a note."""
_WITH_A_SCALE = re.compile(
    r"[0-9]\s*(?:k|m|mn|mm|mio|b|bn|t|tn|thousand|million|billion)s?\b", re.IGNORECASE
)
_MINUS = str.maketrans({"\u2212": "-", "\u2013": "-", "\u00d7": "x"})
_CURRENCIES = {
    "$": "USD CAD AUD NZD HKD SGD TWD MXN ARS CLP COP",
    "US$": "USD", "C$": "CAD", "A$": "AUD", "HK$": "HKD", "S$": "SGD", "NT$": "TWD", "MX$": "MXN",
    "R$": "BRL", "€": "EUR", "£": "GBP", "¥": "JPY CNY", "RMB": "CNY",
}  # fmt: skip
_CODES = frozenset(
    code for codes in (
        "USD CAD AUD NZD HKD SGD TWD MXN ARS CLP COP BRL PEN EUR GBP CHF DKK SEK NOK PLN ILS TRY",
        "ZAR JPY CNY KRW INR IDR PHP THB MYR RUB",
    ) for code in codes.split()
)  # fmt: skip


class UnreadableFigureError(ValueError):
    """A text that is not plainly one number. It says how to write it."""


@dataclass(frozen=True, slots=True)
class Currency:
    """A currency as written, and the codes of those it may be."""

    text: str
    codes: frozenset[str]


@dataclass(frozen=True, slots=True)
class Written:
    """An amount with the digits it was written with; a percentage is a fraction."""

    amount: Decimal
    mark: str = ""
    """`%`, or `x` for a multiple."""
    currency: Currency | None = None


def read_written(text: str) -> Written:
    """Read one figure, or refuse it: what looks like a number may not be the one that was meant."""
    plain = text.translate(_MINUS).strip()
    if not re.search(r"[0-9]", plain):
        raise UnreadableFigureError("there is no number in `value`")
    if _WITH_A_SCALE.search(plain):
        raise UnreadableFigureError("give the scale in `scale`, not in `value`")
    is_negative = False
    if brackets := _BRACKETS.fullmatch(plain):
        plain, is_negative = "".join(brackets.groups()).strip(), True
    found = _WRITTEN.fullmatch(plain)
    marker = found and (found["before"] or found["after"])
    currency = _currency(marker) if marker else None
    if found is None or (marker and not currency) or (found["before"] and found["after"]):
        raise UnreadableFigureError("`value` is not a plain number: write it as 1,234.56")
    signs = found["sign"] + found["inner"]
    if len(signs) + is_negative > 1:
        raise UnreadableFigureError("`value` has both a sign and parentheses, or two signs")
    amount = Decimal(found["number"].replace(",", ""))
    if not amount:
        amount = amount.quantize(Decimal(1)) if amount.adjusted() > 0 else amount  # 0E+12 is 0.
    elif is_negative or signs == "-":
        amount = -amount
    mark = found["mark"] or ""
    return Written(amount.scaleb(-2) if mark == "%" else amount, mark, currency)


def _currency(marker: str) -> Currency | None:
    codes = _CURRENCIES.get(marker, marker if marker in _CODES else "")
    return Currency(marker, frozenset(codes.split())) if codes else None


def agreement(given: Decimal, reported: Decimal) -> Literal["match", "rounded"] | None:
    """Tell whether an amount is a reported one, or that one rounded to its last digit written."""
    if given == reported:
        return "match"
    exponent = given.as_tuple().exponent
    assert isinstance(exponent, int)  # noqa: S101  # Only infinities and the like have another.
    return "rounded" if abs(given - reported) <= Decimal(5).scaleb(exponent - 1) else None


def significant_digits(amount: Decimal) -> int:
    """Count the digits that tell an amount from others, without the zeros at either end."""
    return len(amount.normalize().as_tuple().digits)
