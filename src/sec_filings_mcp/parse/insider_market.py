"""The SEC's quarterly file of all insider reports: every purchase and sale in it."""

import re
from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from sec_filings_mcp.parse.datasets import read_table
from sec_filings_mcp.parse.numbers import number
from sec_filings_mcp.parse.off_market import way_of_trading
from sec_filings_mcp.parse.repeats import ReportedTrade, replaced, shared

PURCHASE, SALE = "P", "S"
_INSIDE_ROLES = ("Director", "Officer")
_YES = {"1", "true"}
_MARK = re.compile(r"F\d+")


@dataclass(frozen=True, slots=True)
class MarketTrade:
    """One line of a Form 4 with a purchase or a sale."""

    issuer_cik: str
    issuer: str
    insider_cik: str
    is_officer_or_director: bool
    security: str
    day: date
    shares: float
    price: float
    is_planned: bool
    """Under a Rule 10b5-1 plan, set up in advance."""
    way: str
    """How it was made, when the footnotes say that it was not on the exchange."""

    @property
    def value(self) -> float:
        """Shares times price."""
        return self.shares * self.price


def read_market_trades(archive: Path, code: str) -> list[MarketTrade]:
    """Read the priced trades of one kind, each once, however many reports repeat it."""
    reports = {row["ACCESSION_NUMBER"]: row for row in read_table(archive, "SUBMISSION")}
    owners: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in read_table(archive, "REPORTINGOWNER"):
        owners[row["ACCESSION_NUMBER"]].append(row)
    footnotes = {
        (row["ACCESSION_NUMBER"], row["FOOTNOTE_ID"]): row["FOOTNOTE_TXT"]
        for row in read_table(archive, "FOOTNOTES")
    }
    found: list[tuple[MarketTrade, ReportedTrade]] = []
    for row in read_table(archive, "NONDERIV_TRANS"):
        accession = row["ACCESSION_NUMBER"]
        if (
            row["TRANS_CODE"] not in {PURCHASE, SALE}
            or accession not in reports
            or accession not in owners
        ):
            continue
        shares, price = number(row["TRANS_SHARES"]), number(row["TRANS_PRICEPERSHARE"])
        if not shares or not price:
            continue
        report = reports[accession]
        cited = dict.fromkeys(
            mark
            for column, marks in row.items()
            if column.endswith("_FN") and marks
            for mark in _MARK.findall(marks)
        )
        trade = MarketTrade(
            issuer_cik=report["ISSUERCIK"].zfill(10),
            issuer=report["ISSUERNAME"],
            insider_cik=owners[accession][0]["RPTOWNERCIK"],
            is_officer_or_director=_is_inside(owners[accession]),
            security=row["SECURITY_TITLE"],
            day=_day(row["TRANS_DATE"]),
            shares=shares,
            price=price,
            is_planned=report.get("AFF10B5ONE", "") in _YES,
            way=way_of_trading(
                row["TRANS_CODE"], (footnotes.get((accession, mark), "") for mark in cited)
            ),
        )
        found.append((trade, _as_reported(trade, row, report, owners[accession])))
    # Of the trades of a group, keep the report of its officer or director.
    found.sort(key=lambda pair: not pair[0].is_officer_or_director)
    corrected = replaced(line for _, line in found)
    standing = [pair for pair in found if pair[1] not in corrected]
    repeated = shared(line for _, line in standing)
    return [trade for trade, line in standing if line not in repeated and line.code == code]


def _as_reported(
    trade: MarketTrade,
    row: Mapping[str, str],
    report: Mapping[str, str],
    owners: Collection[Mapping[str, str]],
) -> ReportedTrade:
    filed, original = _day(report["FILING_DATE"]), report.get("DATE_OF_ORIG_SUB", "")
    return ReportedTrade(
        accession=row["ACCESSION_NUMBER"],
        issuer_cik=trade.issuer_cik,
        insiders=frozenset(owner["RPTOWNERCIK"] for owner in owners),
        filed=filed,
        amends=(_day(original) if original else filed)
        if report["DOCUMENT_TYPE"].endswith("/A")
        else None,
        has_large_owner=any("Ten" in owner["RPTOWNER_RELATIONSHIP"] for owner in owners),
        code=row["TRANS_CODE"],
        day=trade.day,
        security=trade.security,
        shares=trade.shares,
        price=trade.price,
        owned_after=number(row["SHRS_OWND_FOLWNG_TRANS"]) or 0,
    )


def _is_inside(owners: Collection[Mapping[str, str]]) -> bool:
    return any(role in owner["RPTOWNER_RELATIONSHIP"] for owner in owners for role in _INSIDE_ROLES)


def _day(text: str) -> date:
    return datetime.strptime(text.title(), "%d-%b-%Y").date()
