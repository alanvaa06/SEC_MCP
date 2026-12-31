"""Reading numbers as filers write them."""

import math
from typing import TypeVar

T = TypeVar("T")


def number(text: str | None) -> float | None:
    """Read `$1,234.50`, `12%` or `1000`; None if it is something else.

    A whole number comes back as an int, which prints without decimals.
    """
    try:
        value = float((text or "").replace(",", "").strip().lstrip("$").rstrip("%"))
    except ValueError:
        return None
    return whole(value) if math.isfinite(value) else None


def whole(value: T) -> T | int:
    """Turn 12.0 into 12, and leave anything else alone."""
    return int(value) if isinstance(value, float) and value.is_integer() else value
