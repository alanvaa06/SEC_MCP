"""Shapes that tool results share: small, typed, and without empty fields."""

from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any, TypeVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
)

from sec_filings_mcp.edgar.companies import Company
from sec_filings_mcp.edgar.filings import OpenFiling
from sec_filings_mcp.parse.identifiers import index_url
from sec_filings_mcp.parse.numbers import whole

T = TypeVar("T")


class Output(BaseModel):
    """A result that leaves out what it has nothing to say about."""

    model_config = ConfigDict(extra="forbid")

    @model_serializer(mode="wrap")
    def _without_empty_fields(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        fields = type(self).model_fields
        return {
            name: value
            for name, value in handler(self).items()
            if value not in (None, "", [], {}) or fields[name].is_required()
        }


class Table(Output):
    """Rows under shared column names; null means the filing did not report the value."""

    columns: list[str]
    rows: list[list[Any]] = Field(default_factory=list)

    @field_validator("rows")
    @classmethod
    def _without_idle_decimals(cls, rows: list[list[Any]]) -> list[list[Any]]:
        return [[whole(cell) for cell in row] for row in rows]


class CompanyRef(Output):
    """Which filer the result is about."""

    cik: str
    name: str
    tickers: list[str] = Field(default_factory=list)

    @classmethod
    def of(cls, company: Company) -> "CompanyRef":
        """Describe a filer briefly."""
        return cls(cik=company.cik, name=company.name, tickers=list(company.tickers[:4]))


class FilingSource(Output):
    """The filing a figure or passage comes from."""

    accession: str
    form: str
    filed: date
    period: date | None = None
    url: str

    @classmethod
    def of(cls, filing: OpenFiling) -> "FilingSource":
        """Describe an open filing."""
        index = filing.index
        return cls(
            accession=index.accession,
            form=index.form,
            filed=index.filed,
            period=index.period,
            url=filing.url,
        )


def joint_notes(filing: OpenFiling) -> list[str]:
    """Say whose figures are shown, when several companies file one report."""
    if not filing.is_joint:
        return []
    names = "; ".join(f"{party.name} (CIK {int(party.cik)})" for party in filing.index.filers)
    if filing.is_named:
        return [f"Filed jointly by {names}. The figures are those of {filing.filer}."]
    return [
        f"Filed jointly by {names}. These are the main company's figures. For another's, pass the "
        f"filing as its CIK and the form, such as '{int(filing.index.filers[0].cik)} "
        f"{filing.index.form}'."
    ]


class Page(Output):
    """Where a list stands: pass `next_offset` as `offset` to go on."""

    total: int | None = Field(None, description="Absent when older ones were not counted.")
    next_offset: int | None = None


def paginate(
    items: Sequence[T], offset: int, limit: int, *, is_complete: bool = True
) -> tuple[Sequence[T], Page]:
    """Cut one page out of a list, which may be only the start of a longer one."""
    end = offset + limit
    return items[offset:end], Page(
        total=len(items) if is_complete else None,
        next_offset=end if end < len(items) or not is_complete else None,
    )


def table(columns: Sequence[str], rows: Iterable[Mapping[str, Any]]) -> Table:
    """Build a table where what is missing is null, without the columns that are all missing."""
    cells = [{name: None if value == "" else value for name, value in row.items()} for row in rows]
    used = [name for name in columns if any(row.get(name) is not None for row in cells)]
    return Table(columns=used, rows=[[row.get(name) for name in used] for row in cells])


def source_url(cik: str, accession: str) -> str:
    """Return the page where a person can check a figure."""
    return index_url(cik, accession)
