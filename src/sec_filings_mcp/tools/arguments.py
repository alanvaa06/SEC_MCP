"""Arguments that many tools take, described once."""

from datetime import UTC, date, datetime
from typing import Annotated

from pydantic import Field

from sec_filings_mcp.errors import InvalidInputError
from sec_filings_mcp.parse.datasets import month_end

CompanyArg = Annotated[
    str, Field(description="Ticker (AAPL, BRK.B), CIK, or full name.", min_length=1, max_length=150)
]
FilingArg = Annotated[
    str,
    Field(
        description="Accession number, sec.gov URL, or a company and form for the latest one: "
        "'AAPL 10-K', or 'AAPL 10-K 2023' for the period ending in 2023.",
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


def quarter_ending(quarter: str) -> date:
    """Return the last day of a quarter such as 2026Q3."""
    end = month_end(int(quarter[:4]), int(quarter[5]) * 3)
    if end >= datetime.now(UTC).date():
        raise InvalidInputError(f"{quarter} has not ended yet.")
    return end
