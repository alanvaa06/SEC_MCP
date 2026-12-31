"""A filer's profile and filing history, from data.sec.gov/submissions."""

from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any


@dataclass(frozen=True, slots=True)
class Filing:
    """One line of a filer's history."""

    accession: str
    form: str
    filed: date
    period: date | None
    accepted: str
    items: tuple[str, ...]
    primary_document: str
    description: str
    size: int
    has_xbrl: bool


@dataclass(frozen=True, slots=True)
class OlderPage:
    """A file with filings too old for the main one."""

    name: str
    first: date
    last: date


@dataclass(frozen=True, slots=True)
class FilerHistory:
    """Who a filer is and what it has filed, newest first."""

    cik: str
    profile: Mapping[str, Any]
    filings: list[Filing]
    older_pages: list[OlderPage]


def parse_history(data: Mapping[str, Any]) -> FilerHistory:
    """Read the main submissions document."""
    filings = data["filings"]
    return FilerHistory(
        cik=str(data["cik"]).zfill(10),
        profile={key: value for key, value in data.items() if key != "filings"},
        filings=list(parse_page(filings["recent"])),
        older_pages=[
            OlderPage(
                page["name"],
                date.fromisoformat(page["filingFrom"]),
                date.fromisoformat(page["filingTo"]),
            )
            for page in filings["files"]
        ],
    )


def parse_page(columns: Mapping[str, list[Any]]) -> Iterator[Filing]:
    """Turn the SEC's parallel columns into rows."""
    for accession, form, filed, period, accepted, items, document, description, size, xbrl in zip(
        columns["accessionNumber"],
        columns["form"],
        columns["filingDate"],
        columns["reportDate"],
        columns["acceptanceDateTime"],
        columns["items"],
        columns["primaryDocument"],
        columns["primaryDocDescription"],
        columns["size"],
        columns["isXBRL"],
        strict=True,
    ):
        yield Filing(
            accession=accession,
            form=form,
            filed=date.fromisoformat(filed),
            period=date.fromisoformat(period) if period else None,
            accepted=accepted.replace(".000Z", "Z"),
            items=tuple(item.strip() for item in items.split(",") if item.strip()),
            primary_document=document,
            description=description,
            size=size,
            has_xbrl=bool(xbrl),
        )


def own_reports(filings: Collection[Filing]) -> list[Filing]:
    """Leave out the annual reports of the bond issuers that a company has set up.

    A utility's history has their 10-K too, filed after its own and a small fraction of its size.
    """
    largest: dict[date | None, int] = {}
    for filing in filings:
        if filing.form == "10-K":
            largest[filing.period] = max(filing.size, largest.get(filing.period, 0))
    return [f for f in filings if f.form != "10-K" or f.size * 10 >= largest[f.period]]
