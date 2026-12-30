"""Arguments that many tools take, described once."""

from datetime import date
from typing import Annotated

from pydantic import Field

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
OffsetArg = Annotated[
    int, Field(description="Where to resume: `next_offset` of the previous page.", ge=0)
]
