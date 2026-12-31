"""Form 13F both ways: what a manager holds, and which managers hold a security."""

import asyncio
import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import date, datetime
from functools import partial
from pathlib import Path
from statistics import median
from typing import Any

from sec_filings_mcp.edgar.bulk import DUE, THIRTEEN_F, BulkData, quarter_end
from sec_filings_mcp.edgar.companies import Companies, Company
from sec_filings_mcp.edgar.filings import Filings
from sec_filings_mcp.errors import NotFoundError
from sec_filings_mcp.parse.datasets import Dataset, matching_rows, read_table
from sec_filings_mcp.parse.fails import plain_symbol
from sec_filings_mcp.parse.holdings import (
    DOLLARS_SINCE,
    CoverPage,
    Report,
    combine,
    in_dollars,
    parse_cover,
    parse_information_table,
)
from sec_filings_mcp.parse.identifiers import index_url
from sec_filings_mcp.parse.names import is_named_like, plain_name
from sec_filings_mcp.parse.splits import split_among_holders, split_at_switch_among_holders
from sec_filings_mcp.parse.submissions import Filing
from sec_filings_mcp.sec.client import SecClient

_FEWEST_TO_JUDGE = 5


@dataclass(frozen=True, slots=True)
class HeldBy:
    """One manager's position in the security asked about."""

    manager: str
    cik: str
    shares: float
    value: float
    accession: str
    filed: str
    note: str = ""

    @property
    def price(self) -> float:
        """What the filing implies one share was worth."""
        return self.value / self.shares if self.shares else 0.0


@dataclass(frozen=True, slots=True)
class Holders:
    """Every manager that reported a security for a quarter."""

    period: date
    title: str
    held: Mapping[str, HeldBy]
    filers: frozenset[str]
    """Every manager with a full report for the quarter, whether it held this security or not."""
    price: float
    suspect: int
    """How many positions imply a price far from what the others do."""


class Institutions:
    """Reads 13F filings one manager at a time, and the quarterly files with all of them."""

    def __init__(
        self, client: SecClient, companies: Companies, filings: Filings, bulk: BulkData
    ) -> None:
        self._client = client
        self._companies = companies
        self._filings = filings
        self._bulk = bulk

    async def manager(self, query: str) -> Company:
        """Return the 13F filer meant by a name, a CIK or a ticker.

        A name fits many filers, most of them funds or people; the ones that file 13F are tried
        first, so Citadel is not the partnership that stopped filing in 2013.
        """
        if not query.isupper() and any(letter.isalpha() for letter in query):
            wanted = plain_name(query)
            filers = await self._companies.institutions()
            fitting = {
                c: name for c, name in filers.items() if is_named_like(plain_name(name), wanted)
            }
            exact = {cik: name for cik, name in fitting.items() if plain_name(name) == wanted}
            if len(chosen := exact or fitting) == 1:
                return Company(*next(iter(chosen.items())))
            if fitting:
                options = "; ".join(f"{n} (CIK {int(c)})" for c, n in list(fitting.items())[:15])
                raise NotFoundError(
                    f"{len(fitting)} managers that file 13F have a name like {query!r}. Pass the "
                    f"CIK of one: {options}."
                )
        return await self._companies.resolve(query)

    async def quarters(self, cik: str, as_of: date | None) -> dict[date, list[Filing]]:
        """List a manager's 13F filings by the quarter they report, newest first."""
        found, _ = await self._companies.matching(
            cik,
            lambda filing: (
                filing.form.startswith("13F-") and (as_of is None or filing.filed <= as_of)
            ),
            enough=10_000,
        )
        quarters: dict[date, list[Filing]] = defaultdict(list)
        for filing in found:
            if filing.period:
                quarters[filing.period].append(filing)
        return dict(sorted(quarters.items(), reverse=True))

    async def reports(self, cik: str, filings: Iterable[Filing]) -> list[Report]:
        """Read the filings that together make a manager's report for a quarter."""
        return combine(await asyncio.gather(*(self._report(cik, filing) for filing in filings)))

    async def _report(self, cik: str, filing: Filing) -> Report:
        opened = await self._filings.open(index_url(cik, filing.accession))
        documents = opened.index.documents
        if not documents or not documents[0].name.endswith(".xml"):
            raise NotFoundError(
                f"{filing.accession}, filed {filing.filed}, is plain text: 13F tables are "
                "structured since mid-2013. Open it with read_filing."
            )
        cover = parse_cover(await self._filings.body(opened, documents[0]), filing.filed)
        tables = [d for d in documents if "INFORMATION TABLE" in d.type.upper()]
        bodies = await asyncio.gather(*(self._filings.body(opened, table) for table in tables))
        lines = [
            line
            for body in bodies
            for line in await asyncio.to_thread(parse_information_table, body, filing.filed)
        ]
        holdings, was_scaled = in_dollars(lines)
        return Report(filing.accession, filing.form, filing.filed, cover, holdings, was_scaled)

    async def latest_quarter(self) -> date:
        """Return the last quarter whose bulk file is out."""
        newest = (await self._bulk.datasets(THIRTEEN_F))[0]
        return quarter_end(newest.last - DUE)

    async def cusip(self, security: str, period: date) -> str:
        """Return a CUSIP as it is, or a ticker's around a quarter's end.

        A class that seldom trades may be missing from the files that name tickers. The CUSIPs of
        an issuer start alike, so that of another class leads to it: BRK-B to BRK-A.
        """
        try:
            return await self._bulk.cusip(security, period)
        except NotFoundError:
            company = await self._companies.listed(security)
            if company is None or (known := await self._any_cusip(company, period)) is None:
                raise
        dataset = await self._file_of(period)
        key, reader = f"13f-issuer:{known[:6]}", partial(_classes, issuer=known[:6])
        classes: dict[str, str] = await self._bulk.extract(key, dataset, reader)
        its_class = re.compile(rf"\bCL(?:ASS)?\W*{plain_symbol(security)[-1]}\b")
        if not classes:
            raise NotFoundError(f"No 13F for {period} lists a security of {company.name}.")
        named = [cusip for cusip, title in classes.items() if its_class.search(title)]
        if len(named) == 1:
            return named[0]
        raise NotFoundError(
            f"Which security of {company.name} is {security}? Pass its CUSIP. The 13Fs for "
            f"{period} have: {', '.join(f'{cusip} ({title})' for cusip, title in classes.items())}."
        )

    async def _any_cusip(self, company: Company, period: date) -> str | None:
        for ticker in company.tickers:
            with suppress(NotFoundError):
                return await self._bulk.cusip(ticker, period)
        return None

    async def holders(self, cusips: Collection[str], period: date, position: str = "") -> Holders:
        """Find who held a security at a quarter's end: its shares, or `Call` or `Put` options.

        It takes all the CUSIPs the security had around then: some managers are late to change.
        """
        dataset = await self._file_of(period)
        quarter = period.isoformat()
        parts = await asyncio.gather(
            *(
                self._bulk.extract(f"13f-lines:{one}", dataset, partial(_lines_about, cusip=one))
                for one in cusips
            )
        )
        rows = [row for part in parts for row in part]
        filers = await self._bulk.extract("13f-full-reports", dataset, _filers)
        lines = [row for row in rows if row["period"] == quarter and row["put_call"] == position]
        return _holders(period, lines, frozenset(filers.get(quarter, ())))

    async def _file_of(self, period: date) -> Dataset:
        dataset = await self._bulk.covering(THIRTEEN_F, period + DUE)
        if dataset is None:
            raise NotFoundError(
                f"The SEC has not published the 13F file for the quarter ending {period}. "
                f"The latest is {await self.latest_quarter()}; files start in mid-2013. "
                "get_13f_portfolio reads single managers as soon as they file."
            )
        return dataset


def _filers(path: Path) -> dict[str, list[str]]:
    """List who filed all their holdings for each quarter: for others, silence proves nothing.

    A combination report leaves some positions to other managers, and a confidential one may have
    an empty table behind a cover page that states a trillion dollars.
    """
    incomplete = {
        row["ACCESSION_NUMBER"]
        for row in read_table(path, "SUMMARYPAGE")
        if row["ISCONFIDENTIALOMITTED"] == "Y"
    }
    covers = {
        row["ACCESSION_NUMBER"]: _day(row["REPORTCALENDARORQUARTER"]).isoformat()
        for row in read_table(path, "COVERPAGE")
        if row["REPORTTYPE"] == "13F HOLDINGS REPORT" and row["ACCESSION_NUMBER"] not in incomplete
    }
    filers: dict[str, set[str]] = defaultdict(set)
    for row in read_table(path, "SUBMISSION"):
        if row["SUBMISSIONTYPE"].startswith("13F-HR") and row["ACCESSION_NUMBER"] in covers:
            filers[covers[row["ACCESSION_NUMBER"]]].add(row["CIK"].zfill(10))
    return {period: sorted(ciks) for period, ciks in filers.items()}


def _classes(path: Path, issuer: str) -> dict[str, str]:
    """Map the CUSIPs of an issuer that several managers hold to the class they write next to it."""
    titles: dict[str, Counter[str]] = defaultdict(Counter)
    for row in matching_rows(path, "INFOTABLE", issuer, or_longer=True):
        if row["CUSIP"].upper().startswith(issuer):
            titles[row["CUSIP"].upper()][row["TITLEOFCLASS"].upper()] += 1
    return {
        cusip: names.most_common(1)[0][0]
        for cusip, names in sorted(titles.items(), key=lambda item: -item[1].total())
        if names.total() >= _FEWEST_TO_JUDGE
    }


def _lines_about(path: Path, cusip: str) -> list[dict[str, Any]]:
    """Read a security's lines from the filings that stand, amendments considered."""
    covers = {row["ACCESSION_NUMBER"]: row for row in read_table(path, "COVERPAGE")}
    filed: dict[tuple[str, date], list[Report]] = defaultdict(list)
    for row in read_table(path, "SUBMISSION"):
        cover = covers.get(row["ACCESSION_NUMBER"])
        if cover is None or not row["SUBMISSIONTYPE"].startswith("13F-HR"):
            continue
        kind = cover.get("AMENDMENTTYPE", "").upper()
        report = Report(
            accession=row["ACCESSION_NUMBER"],
            form=row["SUBMISSIONTYPE"],
            filed=_day(row["FILING_DATE"]),
            cover=CoverPage(
                manager=cover["FILINGMANAGER_NAME"],
                period=_day(cover["REPORTCALENDARORQUARTER"]),
                amendment="NEW HOLDINGS" if "NEW" in kind else "RESTATEMENT" if kind else "",
                report_type="",
                entries=None,
                value=None,
                omits_confidential=False,
                reported_by=(),
            ),
            holdings=(),
        )
        filed[row["CIK"].zfill(10), report.cover.period].append(report)
    standing = {
        report.accession: (cik, period, report)
        for (cik, period), reports in filed.items()
        for report in combine(reports)
    }
    lines = []
    for row in matching_rows(path, "INFOTABLE", cusip):
        if (
            row["ACCESSION_NUMBER"] not in standing
            or row["SSHPRNAMTTYPE"] != "SH"
            or not float(row["SSHPRNAMT"] or 0)
        ):
            continue
        cik, period, report = standing[row["ACCESSION_NUMBER"]]
        lines.append(
            {
                "cik": cik,
                "manager": report.cover.manager,
                "period": period.isoformat(),
                "accession": report.accession,
                "filed": report.filed.isoformat(),
                "title": f"{row['NAMEOFISSUER']} {row['TITLEOFCLASS']}".strip(),
                "put_call": row["PUTCALL"].capitalize(),
                "shares": float(row["SSHPRNAMT"] or 0),
                "value": float(row["VALUE"] or 0) * (1000 if report.filed < DOLLARS_SINCE else 1),
            }
        )
    return lines


def _holders(period: date, lines: Sequence[Mapping[str, Any]], filers: frozenset[str]) -> Holders:
    held: dict[str, HeldBy] = {}
    for line in lines:
        known = held.get(line["cik"])
        held[line["cik"]] = HeldBy(
            manager=line["manager"],
            cik=line["cik"],
            shares=line["shares"] + (known.shares if known else 0),
            value=line["value"] + (known.value if known else 0),
            accession=line["accession"],
            filed=line["filed"],
        )
    prices = [holder.price for holder in held.values() if holder.price]
    price = median(prices) if len(prices) >= _FEWEST_TO_JUDGE else 0.0
    judged = {cik: _against(price, holder) for cik, holder in held.items()}
    titles = Counter(line["title"].upper() for line in lines)
    return Holders(
        period=period,
        title=titles.most_common(1)[0][0] if titles else "",
        held=judged,
        filers=filers,
        price=price,
        suspect=sum(holder.note.startswith("check") for holder in judged.values()),
    )


def _against(price: float, holder: HeldBy) -> HeldBy:
    """Compare a position with the price that all the others imply, and fix the known mistake."""
    if not price or not holder.price:
        return holder
    ratio = holder.price / price
    if 0.0005 < ratio < 0.002:
        return replace(holder, value=holder.value * 1000, note="value filed in thousands, scaled")
    if 500 < ratio < 2000:
        return replace(
            holder, value=holder.value / 1000, note="value filed 1000x too large, scaled"
        )
    if not 0.2 < ratio < 5:
        return replace(holder, note="check: value and shares do not fit the market price")
    return holder


def split_between(before: Holders, after: Holders, change: float | None = None) -> float | None:
    """Return how many shares each old one became, if most managers' counts say it was split.

    `change` is by how much the price was multiplied on the day the security got a new CUSIP, if it
    did. None means that it was split then, but not how.
    """
    ratios = [
        after.held[cik].shares / holder.shares
        for cik, holder in before.held.items()
        if cik in after.held and holder.shares
    ]
    if change is not None:
        return split_at_switch_among_holders(change, median(ratios) if ratios else 1)
    if len(ratios) < _FEWEST_TO_JUDGE or not before.price or not after.price:
        return 1
    return split_among_holders(median(ratios), after.price / before.price)


def _day(text: str) -> date:
    return datetime.strptime(text, "%d-%b-%Y").date()
