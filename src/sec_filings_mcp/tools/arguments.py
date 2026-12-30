"""Arguments that many tools take, described once."""

import json
from datetime import UTC, date, datetime
from typing import Annotated, Any

from pydantic import BeforeValidator, Field

from sec_filings_mcp.errors import InvalidInputError
from sec_filings_mcp.parse.datasets import month_end


def _listed(value: Any) -> Any:
    """Take `10-K` or `10-K, 10-Q` for a list, which is how models often write one."""
    if not isinstance(value, str):
        return value
    if value.lstrip().startswith("["):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return [part.strip() for part in value.split(",") if part.strip()]


ManyArg = Annotated[
    list[Annotated[str, Field(max_length=150)]], BeforeValidator(_listed), Field(max_length=60)
]
"""Several words or codes. The length of each keeps a search from being made to crawl."""
CompanyArg = Annotated[
    str, Field(description="Ticker (AAPL, BRK.B), CIK, or full name.", min_length=1, max_length=150)
]
FilingArg = Annotated[
    str,
    Field(
        description="Accession number, sec.gov URL, or a company and form for the latest one: "
        "'AAPL 10-K'. Add when its period ended for an earlier one: 'AAPL 10-K 2023', "
        "'AAPL 10-Q 2026-06'.",
        min_length=3,
        max_length=300,
    ),
]
AsOfArg = Annotated[
    date | None,
    Field(description="Use only what had been filed by this date (YYYY-MM-DD). Default: today."),
]
FiledFromArg = Annotated[date | None, Field(description="Earliest filing date, YYYY-MM-DD.")]
FiledToArg = Annotated[date | None, Field(description="Latest filing date, YYYY-MM-DD.")]
QuarterArg = Annotated[
    str | None,
    Field(
        description="Calendar quarter: 2026Q3. Default: the latest available.",
        pattern=r"^\d{4}Q[1-4]$",
    ),
]
SecurityArg = Annotated[
    str,
    Field(description="Ticker (AAPL, BRK.B, SPY) or CUSIP.", min_length=1, max_length=20),
]
OffsetArg = Annotated[
    int, Field(description="Where to resume: `next_offset` of the previous page.", ge=0)
]


def check_window(filed_from: date | None, filed_to: date | None) -> None:
    """Refuse dates in the wrong order, which would look like a filer without filings."""
    if filed_from and filed_to and filed_from > filed_to:
        raise InvalidInputError(
            f"`filed_from` ({filed_from}) is later than `filed_to` ({filed_to})."
        )


def quarter_ending(quarter: str) -> date:
    """Return the last day of a quarter such as 2026Q3."""
    end = month_end(int(quarter[:4]), int(quarter[5]) * 3)
    if end >= datetime.now(UTC).date():
        raise InvalidInputError(f"{quarter} has not ended yet.")
    return end
