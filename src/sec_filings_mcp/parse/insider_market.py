"""The SEC's quarterly file of all insider reports: every open-market trade in it."""

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from sec_filings_mcp.parse.datasets import read_table

PURCHASE, SALE = "P", "S"
_INSIDE_ROLES = ("Director", "Officer")
_YES = {"1", "true"}


@dataclass(frozen=True, slots=True)
class MarketTrade:
    """One line of a Form 4 with a purchase or a sale in the market."""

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

    @property
    def value(self) -> float:
        """Shares times price."""
        return self.shares * self.price


def read_market_trades(archive: Path, code: str) -> list[MarketTrade]:
    """Read the priced trades of one kind, each once.

    An amendment repeats the trades of the report it corrects, and so do the reports of the other
    members of a group: among reports with the same trade, the newest one counts.
    """
    reports = {row["ACCESSION_NUMBER"]: row for row in read_table(archive, "SUBMISSION")}
    owners: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in read_table(archive, "REPORTINGOWNER"):
        owners[row["ACCESSION_NUMBER"]].append(row)
    same: dict[tuple[str, ...], dict[str, list[MarketTrade]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for row in read_table(archive, "NONDERIV_TRANS"):
        accession = row["ACCESSION_NUMBER"]
        if row["TRANS_CODE"] != code or accession not in reports or accession not in owners:
            continue
        shares, price = _number(row["TRANS_SHARES"]), _number(row["TRANS_PRICEPERSHARE"])
        if not shares or not price:
            continue
        report = reports[accession]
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
        )
        key = (trade.issuer_cik, row["TRANS_DATE"], row["TRANS_SHARES"])
        same[(*key, row["SHRS_OWND_FOLWNG_TRANS"])][accession].append(trade)

    def filed(accession: str) -> tuple[date, str]:
        return _day(reports[accession]["FILING_DATE"]), accession

    return [trade for by_report in same.values() for trade in by_report[max(by_report, key=filed)]]


def _is_inside(owners: Collection[dict[str, str]]) -> bool:
    return any(role in owner["RPTOWNER_RELATIONSHIP"] for owner in owners for role in _INSIDE_ROLES)


def _number(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return 0.0


def _day(text: str) -> date:
    return datetime.strptime(text.title(), "%d-%b-%Y").date()
