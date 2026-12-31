"""Who owns more than 5% of a company."""

import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from statistics import median
from typing import Annotated, Any, Literal

from fastmcp import Context
from pydantic import Field

from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.names import plain_name
from sec_filings_mcp.parse.stakes import Owner, Stake
from sec_filings_mcp.parse.submissions import Filing
from sec_filings_mcp.tools.arguments import (
    CompanyArg,
    FiledFromArg,
    FiledToArg,
    OffsetArg,
    check_window,
)
from sec_filings_mcp.tools.output import CompanyRef, Output, Page, Table, paginate, table
from sec_filings_mcp.tools.pointers import older_filings
from sec_filings_mcp.tools.registry import Toolset, services

toolset = Toolset()

_PURPOSE_CHARS = 300
_MUST_REPORT = 5.0
_ENOUGH_IN_COMMON = 2
_LEAST_PRECISE, _WHOLE_CLASS = 1.0, 90.0
"""Percentages come rounded; and who has a whole class has another one than the rest."""
_OTHER_SIZE = 1.9


class LargeOwners(Output):
    """Stakes above 5%, as reported on Schedules 13D and 13G."""

    subject: CompanyRef
    stakes: Table | None = Field(
        None,
        description="`percent` is of the class of shares, as computed by the filer. 13D means the "
        "owner may seek influence; 13G, that it is passive.",
    )
    purposes: dict[str, str] | None = Field(
        None, description="Start of Item 4, the purpose of the stake, by 13D accession number."
    )
    filings: Page
    warnings: list[str] = Field(default_factory=list)


@toolset.tool("Owners of more than 5%")
async def get_large_owners(
    context: Context,
    company: CompanyArg,
    view: Annotated[
        Literal["owners", "history", "stakes_held"],
        Field(
            description="owners: the last report of each owner of this company. history: every "
            "report, newest first. stakes_held: what this filer reports owning in others."
        ),
    ] = "owners",
    filed_from: FiledFromArg = None,
    filed_to: FiledToArg = None,
    offset: OffsetArg = 0,
    limit: Annotated[int, Field(description="Filings to read, newest first.", ge=1, le=60)] = 30,
) -> LargeOwners:
    """List who owns more than 5% of a company, from Schedules 13D and 13G, with percentages.

    For all institutional holders of any size use get_13f_holders; for directors and officers,
    get_insider_activity.
    """
    check_window(filed_from, filed_to)
    tools = services(context)
    subject = await tools.companies.resolve(company)
    filings, is_all = await tools.ownership.filed(
        subject.cik, ["13D", "13G"], since=filed_from, until=filed_to, enough=offset + limit
    )
    if not filings:
        raise NotFoundError(
            f"No Schedule 13D or 13G about or by {subject.name} in that window. "
            "The proxy statement also lists large owners: "
            "read_filing on its latest DEF 14A, or get_13f_holders for institutions."
        )
    shown, page = paginate(filings, offset, limit, is_complete=is_all)
    held = view == "stakes_held"
    read = [
        (filing, stake)
        for filing, stake in await tools.ownership.stakes(subject.cik, shown)
        if (stake.issuer_cik != subject.cik) == held
    ]
    retired = set() if held else retired_cusips(read)
    if view != "history":
        read = last_of_each(read, retired, by_issuer=held)
    rows = [_stake_row(filing, stake, subject.name if held else "") for filing, stake in read]
    return LargeOwners(
        subject=CompanyRef.of(subject),
        stakes=table(tuple(rows[0]), rows) if rows else None,
        purposes={
            filing.accession: _shorten(stake.purpose) for filing, stake in read if stake.purpose
        }
        or None,
        filings=page,
        warnings=[
            *_stake_warnings(read, view, page, retired),
            *_nothing_found(rows, view),
            *await older_filings(tools.companies, subject.cik, page, filed_from),
        ],
    )


@dataclass(frozen=True, slots=True)
class SizeChange:
    """A class of shares that came to count many more shares, or fewer, between two reports."""

    last_before: date
    before: float
    first_after: date
    after: float


@dataclass
class _Position:
    """An owner's stake in one security: its last report, and every name and CUSIP it went by."""

    filing: Filing
    stake: Stake
    names: set[frozenset[str]]
    cusips: set[str]

    def covers(
        self, stake: Stake, names: set[frozenset[str]], retired: Collection[str], *, by_issuer: bool
    ) -> bool:
        """Tell whether an older report is about this same position."""
        if self.cusips and stake.cusip and stake.cusip not in self.cusips:
            titles = {_title(self.stake.security), _title(stake.security)} - {""}
            is_known = bool(self.stake.security and stake.security)
            if len(titles) > 1 or not (is_known or stake.cusip in retired):
                return False
        if by_issuer:
            return self.stake.issuer_cik == stake.issuer_cik
        # A member that left a group does not speak for the others, so one name in common is not
        # enough, unless it is that of the main owner.
        same_filer = bool(stake.filer_cik) and self.stake.filer_cik == stake.filer_cik
        members = {_words(owner.name) for owner in stake.owners if owner.name}
        same_group = len(members & self.names) >= max(_ENOUGH_IN_COMMON, len(members) / 2)
        return same_filer or bool(names & self.names) or same_group


def retired_cusips(stakes: Iterable[tuple[Filing, Stake]]) -> set[str]:
    """Find the CUSIPs nobody reports on since another took over: shares were split or exchanged."""
    days: dict[str, list[date]] = {}
    for filing, stake in stakes:
        if stake.cusip:
            days.setdefault(stake.cusip, []).append(filing.filed)
    return {
        cusip
        for cusip, reported in days.items()
        if any(min(others) > max(reported) for others in days.values())
    }


def _title(security: str) -> str:
    return re.split(r"[,(]", security.casefold())[0].strip()


def last_of_each(
    stakes: Iterable[tuple[Filing, Stake]], retired: Collection[str], *, by_issuer: bool
) -> list[tuple[Filing, Stake]]:
    """Keep the last report on each position. Reports come newest first."""
    positions: list[_Position] = []
    for filing, stake in stakes:
        main = {_words(stake.main.name)} if stake.main and stake.main.name else set()
        names = {_words(owner.name) for owner in stake.owners if owner.name}
        known = next(
            (p for p in positions if p.covers(stake, main, retired, by_issuer=by_issuer)), None
        )
        if known:
            known.names |= names
            known.cusips |= {stake.cusip} - {""}
        else:
            positions.append(_Position(filing, stake, names, {stake.cusip} - {""}))
    positions.sort(key=lambda p: (p.stake.main.percent or 0) if p.stake.main else 0, reverse=True)
    return [(position.filing, position.stake) for position in positions]


def _words(name: str) -> frozenset[str]:
    """Compare names whatever the order and legal form: COHEN RYAN is Ryan Cohen."""
    return frozenset(plain_name(name).split())


def _stake_row(filing: Filing, stake: Stake, holder: str) -> dict[str, Any]:
    """Describe a stake by its largest owner, or by the holder that was asked about."""
    held = bool(holder)
    own = (o for o in stake.owners if held and _words(o.name) == _words(holder))
    main = next(own, stake.main)
    others = [_with_percent(o, main) for o in stake.owners if o is not main and o.name]
    return {
        "issuer": stake.issuer if held else None,
        "issuer_cik": stake.issuer_cik if held else None,
        "owner": main.name if main else None,
        "with": "; ".join(others[:3]) + (f" and {len(others) - 3} more" if len(others) > 3 else ""),
        "shares": main.shares if main else None,
        "percent": main.percent if main else None,
        "sole_voting": main.sole_voting if main else None,
        "security": stake.security or None,
        "cusip": stake.cusip or None,
        "event": stake.event,
        "form": filing.form.replace("SCHEDULE ", "").replace("SC ", ""),
        "filed": filing.filed,
        "accession": filing.accession,
    }


def _with_percent(owner: Owner, main: Owner | None) -> str:
    if owner.percent is None or (main and owner.percent == main.percent):
        return owner.name
    return f"{owner.name} ({owner.percent:g}%)"


def _shorten(text: str) -> str:
    return text if len(text) <= _PURPOSE_CHARS else text[:_PURPOSE_CHARS].rsplit(" ", 1)[0] + "…"


def _stake_warnings(
    read: Sequence[tuple[Filing, Stake]], view: str, page: Page, retired: Collection[str]
) -> list[str]:
    warnings = []
    changes = size_changes((stake.event or filing.filed, stake) for filing, stake in read)
    if changes and view != "stakes_held":
        sizes = "; ".join(
            f"{_millions(c.before)} on {c.last_before} and {_millions(c.after)} on {c.first_after}"
            for c in changes
        )
        warnings.append(
            f"The class had about {sizes}, as after a split or merger: `shares` from before and "
            "after do not compare, `percent` does."
        )
    if old := sorted({stake.cusip for _, stake in read} & set(retired)):
        warnings.append(
            f"No recent report is about {', '.join(old)}: those shares were split, exchanged or "
            "merged since, and their numbers do not compare with the others."
        )
    if view == "owners" and (repeated := _repeated_owners(read)):
        warnings.append(
            f"Listed under several CUSIPs: {'; '.join(repeated)}. Those may be different classes, "
            "or the older row is the same stake from before a split, exchange or merger."
        )
    if view == "owners" and any(
        s.main and s.main.percent is not None and s.main.percent < _MUST_REPORT for _, s in read
    ):
        warnings.append(
            "Owners shown below 5% reported having dropped under it and need not report again."
        )
    if any(s.main is None or s.main.percent is None for _, s in read):
        warnings.append(
            "Some older schedules are free text whose figures could not be read: they are left "
            "empty. Open those filings with read_filing."
        )
    if page.next_offset:
        warnings.append("Older filings were not read: an owner that last reported then is missing.")
    return warnings


def size_changes(stakes: Iterable[tuple[date, Stake]]) -> list[SizeChange]:
    """Find when a class of shares doubled or halved, from the shares and percentages reported.

    Shares are counted as of the day of each report, so a split makes them incomparable.
    """
    sizes: dict[str, list[tuple[date, float]]] = {}
    for day, stake in stakes:
        main = stake.main
        if main and main.shares and main.percent and _LEAST_PRECISE < main.percent < _WHOLE_CLASS:
            size = main.shares / main.percent * 100
            sizes.setdefault(stake.cusip, []).append((day, size))
    changes = []
    for known in sizes.values():
        known.sort()
        start = 0
        for i in range(1, len(known)):
            # Some count shares they could convert, so no size is taken from one report alone.
            before = median(size for _, size in known[max(start, i - 3) : i])
            after = median(size for _, size in known[i : i + 3])
            if all(
                max(size / before, before / size) > _OTHER_SIZE for size in (after, known[i][1])
            ):
                changes.append(SizeChange(*known[i - 1], *known[i]))
                start = i
    return changes


def _millions(shares: float) -> str:
    return f"{float(f'{shares / 1e6:.3g}'):,g} million shares"


def _repeated_owners(read: Iterable[tuple[Filing, Stake]]) -> list[str]:
    """Name those listed for several CUSIPs, unless each is known to be another class."""
    seen: dict[frozenset[str], list[Stake]] = {}
    for _, stake in read:
        if stake.main and stake.main.name and stake.cusip:
            seen.setdefault(_words(stake.main.name), []).append(stake)
    return [
        stakes[0].main.name
        for stakes in seen.values()
        if stakes[0].main
        and len({stake.cusip for stake in stakes}) > 1
        and not all(stake.security for stake in stakes)
    ]


def _nothing_found(rows: Sequence[object], view: str) -> list[str]:
    if rows:
        return []
    if view == "stakes_held":
        return ["The filings read are about this company, not by it: use view='owners'."]
    return ["The filings read are by this filer about others: use view='stakes_held'."]
