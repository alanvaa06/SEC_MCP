"""Small helpers for reading tool results."""

from typing import Any


def records(table: dict[str, Any]) -> list[dict[str, Any]]:
    """Turn a compact table back into one dict per row; cut cells are missing."""
    return [dict(zip(table["columns"], row, strict=False)) for row in table["rows"]]


def record(table: dict[str, Any], **wanted: Any) -> dict[str, Any]:
    """Return the only row with these values."""
    found = [row for row in records(table) if wanted.items() <= row.items()]
    assert len(found) == 1, f"{len(found)} rows with {wanted}"
    return found[0]
