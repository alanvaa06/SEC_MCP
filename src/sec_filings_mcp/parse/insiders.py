"""Insider ownership reports: Forms 3, 4 and 5, and the sale notices on Form 144."""

import datetime as dt
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from lxml import etree

from sec_filings_mcp.parse.numbers import number
from sec_filings_mcp.parse.off_market import way_of_trading
from sec_filings_mcp.parse.xml_text import local_name, parse_xml

CODES = {
    "P": "purchase",
    "S": "sale",
    "A": "grant or award",
    "D": "returned to issuer",
    "F": "withheld for tax or exercise price",
    "I": "discretionary plan transaction",
    "M": "exercise or conversion (exempt)",
    "C": "conversion",
    "E": "short derivative expired",
    "H": "long derivative expired",
    "O": "out-of-the-money exercise",
    "X": "in-the-money exercise",
    "G": "gift",
    "L": "small acquisition",
    "W": "inheritance",
    "Z": "voting trust",
    "J": "other",
    "K": "equity swap",
    "U": "tendered in change of control",
}
"""Transaction codes, from the general instructions of Form 4."""

DEPOSITARY = re.compile(r"\bADS|\bADR|depositary", re.I)
"""How reports name shares that stand for others, held abroad."""

_ONE_SHARE = 1.01
"""Balances that differ by a share are the same one, rounded."""


@dataclass(frozen=True, slots=True)
class Insider:
    """Someone who reports: a director, an officer or a large holder."""

    cik: str
    name: str
    role: str


@dataclass(frozen=True, slots=True)
class Position:
    """One line of a report: a transaction, or a holding when it has no code."""

    security: str
    code: str
    date: dt.date | None
    shares: float | None
    """Negative when disposed of."""
    price: float | None
    owned_after: float | None
    nature: str
    """Empty for direct ownership; otherwise how the shares are held."""
    is_derivative: bool
    underlying_shares: float | None = None
    exercise_price: float | None = None
    expires: dt.date | None = None
    way: str = ""
    """How a purchase or sale was made, when its footnotes say that it was not on the exchange."""


@dataclass(frozen=True, slots=True)
class InsiderReport:
    """The content of a Form 3, 4 or 5."""

    issuer_cik: str
    issuer: str
    insiders: tuple[Insider, ...]
    is_planned: bool
    """The box for trades under a Rule 10b5-1 plan, on forms since April 2023."""
    positions: tuple[Position, ...]
    amends: dt.date | None
    """For an amendment, the day its original was filed."""


@dataclass(frozen=True, slots=True)
class SaleNotice:
    """A Form 144: the intention to sell restricted or control securities."""

    issuer_cik: str
    issuer: str
    seller: str
    relationship: str
    security: str
    shares: float | None
    value: float | None
    sale_date: dt.date | None
    acquired_by: str
    sold_past_3_months: float | None
    plan_adopted: dt.date | None


def parse_insider_report(body: bytes) -> InsiderReport:
    """Read the XML of a Form 3, 4 or 5."""
    root = parse_xml(body)
    footnotes = {
        note.get("id", ""): " ".join(str(note.xpath("string()")).split())
        for note in root.iterfind("footnotes/footnote")
    }
    positions = [
        _position(row, footnotes, is_derivative=local_name(table) == "derivativeTable")
        for table in root
        if isinstance(table.tag, str)
        and local_name(table) in {"nonDerivativeTable", "derivativeTable"}
        for row in table
        if isinstance(row.tag, str)
    ]
    return InsiderReport(
        issuer_cik=_get(root, "issuer/issuerCik").zfill(10),
        issuer=_get(root, "issuer/issuerName"),
        insiders=tuple(_insider(owner) for owner in root.findall("reportingOwner")),
        is_planned=_is_true(_get(root, "aff10b5One")),
        positions=tuple(positions),
        amends=_date(_get(root, "dateOfOriginalSubmission")),
    )


def parse_sale_notice(body: bytes) -> SaleNotice:
    """Read the XML of a Form 144."""
    root = parse_xml(body)
    fields: dict[str, list[str]] = {}
    for element in root.iter():
        if isinstance(element.tag, str) and not len(element):
            fields.setdefault(local_name(element), []).append((element.text or "").strip())

    def first(name: str) -> str:
        return next(iter(fields.get(name, [])), "")

    def total(name: str) -> float | None:
        numbers = [value for text in fields.get(name, []) if (value := number(text)) is not None]
        return sum(numbers) if numbers else None

    return SaleNotice(
        issuer_cik=first("issuerCik").zfill(10),
        issuer=first("issuerName"),
        seller=first("nameOfPersonForWhoseAccountTheSecuritiesAreToBeSold"),
        relationship=", ".join(dict.fromkeys(fields.get("relationshipToIssuer", []))),
        security=first("securitiesClassTitle"),
        shares=total("noOfUnitsSold"),
        value=total("aggregateMarketValue"),
        sale_date=_date(first("approxSaleDate")),
        acquired_by=", ".join(dict.fromkeys(fields.get("natureOfAcquisitionTransaction", []))),
        sold_past_3_months=total("amountOfSecuritiesSold"),
        plan_adopted=_date(first("planAdoptionDate")),
    )


def balances(lines: Sequence[Position], *, one_account: bool) -> list[float]:
    """Return what was left in each account after a report's lines on one security.

    Lines are successive trades of an account, where one starts from what another left, or belong
    to different accounts, such as two trusts. Holdings without a trade are an account each.
    """
    oldest_first, newest_first = _followed(lines), _followed(lines[::-1])
    left = newest_first[::-1] if len(newest_first) < len(oldest_first) else oldest_first
    return left[-1:] if one_account else left


def _followed(lines: Sequence[Position]) -> list[float]:
    """Follow each account from one trade to the next, and return where they end."""
    left: list[float] = []
    for line in lines:
        after = line.owned_after if line.owned_after is not None else line.underlying_shares
        if after is None:
            continue
        # Some give the balance at the end of the day on every line.
        known = (after - (line.shares or 0), after) if line.code else ()
        for index, balance in enumerate(left):
            if any(_is_same(balance, one) for one in known):
                left[index] = after
                break
        else:
            left.append(after)
    return left


def _is_same(balance: float, other: float) -> bool:
    return abs(balance - other) < _ONE_SHARE


def _insider(owner: etree._Element) -> Insider:
    relation = "reportingOwnerRelationship/"
    title = _get(owner, relation + "officerTitle")
    roles = []
    if _is_true(_get(owner, relation + "isDirector")):
        roles.append("Director")
    if _is_true(_get(owner, relation + "isOfficer")):
        roles.append(title or "Officer")
    if _is_true(_get(owner, relation + "isTenPercentOwner")):
        roles.append("10% owner")
    if _is_true(_get(owner, relation + "isOther")):
        roles.append(_get(owner, relation + "otherText") or "Other")
    return Insider(
        cik=_get(owner, "reportingOwnerId/rptOwnerCik").zfill(10),
        name=_get(owner, "reportingOwnerId/rptOwnerName"),
        role="; ".join(roles),
    )


def _position(
    row: etree._Element, footnotes: Mapping[str, str], *, is_derivative: bool
) -> Position:
    amounts = "transactionAmounts/"
    # Derivatives priced by total value, such as swaps, report that instead of a share count.
    shares = number(_get(row, amounts + "transactionShares/value"))
    disposed = _get(row, amounts + "transactionAcquiredDisposedCode/value") == "D"
    nature = _get(row, "ownershipNature/natureOfOwnership/value")
    is_indirect = _get(row, "ownershipNature/directOrIndirectOwnership/value") == "I"
    after = "postTransactionAmounts/"
    code = _get(row, "transactionCoding/transactionCode")
    cited = dict.fromkeys(mark.get("id", "") for mark in row.iter("footnoteId"))
    return Position(
        security=_get(row, "securityTitle/value"),
        code=code,
        date=_date(_get(row, "transactionDate/value")),
        shares=-shares if shares and disposed else shares,
        price=number(_get(row, amounts + "transactionPricePerShare/value")),
        owned_after=number(_get(row, after + "sharesOwnedFollowingTransaction/value")),
        nature=(nature or "indirect") if is_indirect else "",
        is_derivative=is_derivative,
        underlying_shares=number(_get(row, "underlyingSecurity/underlyingSecurityShares/value")),
        exercise_price=number(_get(row, "conversionOrExercisePrice/value")),
        expires=_date(_get(row, "expirationDate/value")),
        way=way_of_trading(code, (footnotes.get(note, "") for note in cited)),
    )


def _get(element: etree._Element, path: str) -> str:
    return " ".join((element.findtext(path) or "").split())


def _is_true(text: str) -> bool:
    return text.lower() in {"1", "true", "y", "yes"}


def _date(text: str) -> dt.date | None:
    text = text.strip()
    try:
        return dt.date.fromisoformat(text[:10])
    except ValueError:
        pass
    try:
        return dt.datetime.strptime(text[:10], "%m/%d/%Y").date()
    except ValueError:
        return None
