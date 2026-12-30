"""Insiders' trades and large owners' stakes, read from the forms they file."""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date
from typing import TypeVar

from sec_filings_mcp.edgar.companies import Companies
from sec_filings_mcp.edgar.filings import Filings
from sec_filings_mcp.parse.forms import edgar_forms, is_form
from sec_filings_mcp.parse.identifiers import folder_url, index_url
from sec_filings_mcp.parse.insiders import (
    InsiderReport,
    SaleNotice,
    parse_insider_report,
    parse_sale_notice,
)
from sec_filings_mcp.parse.stakes import (
    Owner,
    Stake,
    cusip_in,
    event_in,
    parse_stake,
    parse_stake_text,
    person_in,
)
from sec_filings_mcp.parse.submissions import Filing
from sec_filings_mcp.sec.client import FOREVER, SecClient

T = TypeVar("T")


class Ownership:
    """Reads the ownership forms filed about, or by, a company or person."""

    def __init__(self, client: SecClient, companies: Companies, filings: Filings) -> None:
        self._client = client
        self._companies = companies
        self._filings = filings

    async def filed(
        self,
        cik: str,
        forms: Sequence[str],
        *,
        since: date | None,
        until: date | None,
        enough: int,
    ) -> tuple[list[Filing], bool]:
        """List ownership filings about or by this CIK, newest first, and whether these are all."""
        wanted = edgar_forms(forms)
        return await self._companies.matching(
            cik,
            lambda filing: (
                is_form(filing.form, wanted)
                and (since is None or filing.filed >= since)
                and (until is None or filing.filed <= until)
            ),
            since=since,
            enough=enough,
        )

    async def insider_reports(
        self, cik: str, filings: Sequence[Filing]
    ) -> list[tuple[Filing, InsiderReport]]:
        """Read Forms 3, 4 and 5. Those from before mid-2003 are not structured and left out."""
        return await self._read(cik, filings, parse_insider_report)

    async def sale_notices(
        self, cik: str, filings: Sequence[Filing]
    ) -> list[tuple[Filing, SaleNotice]]:
        """Read Forms 144. Those from before 2023 are mostly on paper and left out."""
        return await self._read(cik, filings, parse_sale_notice)

    async def stakes(self, cik: str, filings: Sequence[Filing]) -> list[tuple[Filing, Stake]]:
        """Read Schedules 13D and 13G, structured or not."""

        async def one(filing: Filing) -> tuple[Filing, Stake]:
            if filing.primary_document.endswith(".xml"):
                return filing, parse_stake(await self._document(cik, filing))
            return filing, await self._older_stake(cik, filing)

        return list(await asyncio.gather(*(one(filing) for filing in filings)))

    async def _older_stake(self, cik: str, filing: Filing) -> Stake:
        opened = await self._filings.open(index_url(cik, filing.accession))
        text = (await self._filings.read(opened, opened.index.primary)).text
        subject = next((p for p in opened.index.parties if "subject" in p.role.lower()), None)
        filer = next((p for p in opened.index.parties if "filed" in p.role.lower()), None)
        if filer and subject and filer.cik == subject.cik:
            # Companies file for their executives: the name is only on the cover.
            filer = None
        name = filer.name if filer else person_in(text)
        owners = parse_stake_text(text) or (Owner("", None, None),)
        largest = max(owners, key=lambda o: (o.percent or 0, o.shares or 0))
        owners = tuple(replace(o, name=name) if o is largest else o for o in owners)
        return Stake(
            issuer_cik=subject.cik if subject else "",
            issuer=subject.name if subject else "",
            security="",
            cusip=cusip_in(text[:6000]),
            event=event_in(text[:20_000]),
            filer_cik=filer.cik if filer else "",
            owners=owners,
            purpose="",
        )

    async def _read(
        self, cik: str, filings: Sequence[Filing], parse: Callable[[bytes], T]
    ) -> list[tuple[Filing, T]]:
        structured = [f for f in filings if f.primary_document.endswith(".xml")]
        bodies = await asyncio.gather(*(self._document(cik, filing) for filing in structured))
        return [(filing, parse(body)) for filing, body in zip(structured, bodies, strict=True)]

    async def _document(self, cik: str, filing: Filing) -> bytes:
        # EDGAR lists the form as styled for people, `xslF345X06/form4.xml`; the data is one up.
        name = filing.primary_document.rpartition("/")[2]
        return await self._client.get(f"{folder_url(cik, filing.accession)}/{name}", ttl=FOREVER)
