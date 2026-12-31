"""Whose accounts a report has, told by the total assets in it.

After a holding-company reorganization the new filer's first report compares with a balance sheet
that the old one had published. The name does not always tell: Alphabet replaced Google, and after
their merger Six Flags carried on the accounts of Cedar Fair.
"""

import asyncio
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.identifiers import company_facts_url, frame_url
from sec_filings_mcp.sec.client import DAYS_1, HOURS_6, SecClient

_BALANCES = 3
"""Quarter ends to look at, the last ones before the change."""
_HALF_QUARTER = timedelta(days=45)
_TELLING = 1_000_000
"""Many shell companies have reported zero, or the same few dollars."""
_REPORTS = ("10-", "20-F", "40-F")
_CLOSE = 0.05
"""A new accounting rule moves total assets a little. After a merger, the first report may still be
of another company that took part, with other amounts for the same days."""


async def filers_with_same_assets(client: SecClient, cik: str, replaced: date) -> list[str]:
    """Return who else reported the total assets that a filer states for the time before."""
    try:
        data = await client.get_json(company_facts_url(cik), ttl=HOURS_6)
    except NotFoundError:
        return []
    stated = total_assets(data, replaced)
    ends = sorted(stated)[-_BALANCES:]
    tables = await asyncio.gather(*(_table(client, date.fromisoformat(end)) for end in ends))
    others = [
        str(row["cik"]).zfill(10)
        for end, table in zip(ends, tables, strict=True)
        for row in table
        if row["end"] == end and row["val"] in stated[end]
    ]
    return [other for other in dict.fromkeys(others) if other != cik]


def total_assets(data: Mapping[str, Any], before: date) -> dict[str, set[float]]:
    """Map each day before a change to the total assets that a company stated for it.

    The last amount, and the earlier ones that are close to it.
    """
    stated: dict[str, list[float]] = {}
    for row in _total_assets(data):
        if _is_report(row) and row["end"] < before.isoformat() and row["val"] >= _TELLING:
            stated.setdefault(row["end"], []).append(row["val"])
    return {
        end: {amount for amount in amounts if _is_close(amount, amounts[-1])}
        for end, amounts in stated.items()
    }


def first_with_assets(data: Mapping[str, Any], stated: Mapping[str, set[float]]) -> date | None:
    """Return when a filer's first report came that has some of these total assets."""
    days = (
        date.fromisoformat(row["filed"])
        for row in _total_assets(data)
        if _is_report(row) and row["val"] in stated.get(row["end"], ())
    )
    return next(days, None)


def filings_of_others(data: Mapping[str, Any]) -> set[str]:
    """Return the accession numbers of a filer's 8-Ks that have the accounts of another company.

    One that it bought, as a rule. An 8-K may also restate the company's own accounts, or bring
    those of a private company that goes on in its place, and then later reports say the same.
    Here they still say what an earlier one did.
    """
    by_day: dict[str, list[Mapping[str, Any]]] = {}
    for row in _total_assets(data):
        by_day.setdefault(row["end"], []).append(row)
    return {
        row["accn"]
        for rows in by_day.values()
        for row in rows
        if not _is_report(row)
        and any(
            _is_report(later)
            and later["filed"] > row["filed"]
            and not _is_close(later["val"], row["val"])
            and any(
                _is_report(earlier)
                and earlier["filed"] <= row["filed"]
                and _is_close(earlier["val"], later["val"])
                for earlier in rows
            )
            for later in rows
        )
    }


def _is_report(row: Mapping[str, Any]) -> bool:
    return str(row["form"]).startswith(_REPORTS)


def _is_close(amount: float, other: float) -> bool:
    return abs(amount - other) < _CLOSE * abs(other)


def _total_assets(data: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    concept = data["facts"].get("us-gaap", {}).get("Assets", {"units": {}})
    return sorted(concept["units"].get("USD", ()), key=lambda row: str(row["filed"]))


async def _table(client: SecClient, end: date) -> list[Mapping[str, Any]]:
    """Return everyone's total assets on the quarter end that is nearest to a day."""
    middle = end - _HALF_QUARTER
    period = f"CY{middle.year}Q{(middle.month + 2) // 3}I"
    try:
        frame = await client.get_json(frame_url("us-gaap:Assets", "USD", period), ttl=DAYS_1)
    except NotFoundError:
        return []
    rows: list[Mapping[str, Any]] = frame["data"]
    return rows
