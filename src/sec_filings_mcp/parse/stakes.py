"""Schedules 13D and 13G: who owns more than 5% of a class of shares."""

import re
from dataclasses import dataclass
from datetime import date, datetime

from lxml import etree

from sec_filings_mcp.parse.xml_text import local_name, parse_xml

_PERSON = {"reportingPersonInfo", "coverPageHeaderReportingPersonDetails"}
_NUMBER = r"(?P<number>\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_AGGREGATE = re.compile(
    r"aggregate\s+amount\s+(?:of\s+\w+\s+)?beneficially\s+owned(?:\s+by\s+(?:each\s+)?"
    r"(?:reporting\s+)?(?:persons?|owner))?[\s:.*|)]*(?:\(\w+\))?[\s:.*|]*" + _NUMBER,
    re.I,
)
_PERCENT = re.compile(
    r"percent(?:age)?\s+of\s+(?:the\s+)?class\s+represented\s+by\s+(?:the\s+)?amount\s+in\s+"
    r"row\s*\(?\s*\d+\s*\)?[^0-9%]{0,80}?(?P<number>\d{1,3}(?:\.\d+)?|\.\d+)\s*%",
    re.I,
)
_ITEM_4_AMOUNT = re.compile(r"amount\s+beneficially\s+owned[\s:.*|]*" + _NUMBER, re.I)
_ITEM_4_PERCENT = re.compile(
    r"percent\s+of\s+class[\s:.*|]*(?P<number>\d{1,3}(?:\.\d+)?|\.\d+)\s*%", re.I
)
_EVENT = re.compile(
    r"(?P<date>[A-Z][a-z]+\s+\d{1,2},\s+\d{4}|\d{1,2}/\d{1,2}/\d{4})[\s|_-]*\(?\s*Date\s+of\s+Event"
)
_NAMED_PERSON = re.compile(
    r"NAMES? OF REPORTING PERSONS?[.:]?(?:\s*\|)?(?:\s*(?:S\.S\.|I\.R\.S\.)[^\n|]*)?\s*"
    r"(?P<name>[A-Z][^\n|]{2,80})",
    re.I,
)
_CUSIP = re.compile(r"\b(?=[0-9A-Z]*\d)[0-9A-Z]{6}[ -]?[0-9A-Z]{2}[ -]?\d\b")


@dataclass(frozen=True, slots=True)
class Owner:
    """One reporting person and what they own."""

    name: str
    shares: float | None
    percent: float | None
    sole_voting: float | None = None
    shared_voting: float | None = None


@dataclass(frozen=True, slots=True)
class Stake:
    """The content of a Schedule 13D or 13G."""

    issuer_cik: str
    issuer: str
    security: str
    cusip: str
    event: date | None
    filer_cik: str
    owners: tuple[Owner, ...]
    purpose: str

    @property
    def main(self) -> Owner | None:
        """The person with the largest stake: the members of a group often report the same one."""
        return max(self.owners, key=lambda o: (o.percent or 0, o.shares or 0), default=None)


def parse_stake(body: bytes) -> Stake:
    """Read the XML of a Schedule 13D or 13G, in use since December 2024."""
    root = parse_xml(body)
    return Stake(
        issuer_cik=(_first(root, "issuerCIK") or _first(root, "issuerCik")).zfill(10),
        issuer=_first(root, "issuerName"),
        security=_first(root, "securitiesClassTitle"),
        cusip=_first(root, "issuerCusipNumber") or _first(root, "issuerCusip"),
        event=_date(
            _first(root, "dateOfEvent") or _first(root, "eventDateRequiresFilingThisStatement")
        ),
        filer_cik=_first(root, "cik").zfill(10),
        owners=tuple(
            _owner(node)
            for node in root.iter()
            if isinstance(node.tag, str) and local_name(node) in _PERSON
        ),
        purpose=_first(root, "transactionPurpose"),
    )


def parse_stake_text(text: str) -> tuple[Owner, ...]:
    """Read the cover pages of an older schedule, which are free text: names are not reliable."""
    owners = []
    start = 0
    for percent in _PERCENT.finditer(text):
        amount = _AGGREGATE.search(text, start, percent.start())
        shares = _number(amount["number"]) if amount else None
        owners.append(Owner("", shares, _number(percent["number"])))
        start = percent.end()
    if not owners and (item := _ITEM_4_PERCENT.search(text)):
        amount = _ITEM_4_AMOUNT.search(text)
        shares = _number(amount["number"]) if amount else None
        owners.append(Owner("", shares, _number(item["number"])))
    return tuple(owners)


def person_in(text: str) -> str:
    """Find the first reporting person named on an older schedule's cover pages."""
    found = _NAMED_PERSON.search(text)
    return found["name"].strip() if found else ""


def event_in(text: str) -> date | None:
    """Find the date of the event that required an older schedule."""
    found = _EVENT.search(text)
    if found is None:
        return None
    written = " ".join(found["date"].split())
    for style in ("%B %d, %Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(written, style).date()
        except ValueError:
            continue
    return None


def cusip_in(text: str) -> str:
    """Find the CUSIP on a schedule's cover page."""
    position = text.upper().find("CUSIP")
    found = _CUSIP.search(text, max(0, position - 200), position + 300) if position >= 0 else None
    return re.sub(r"[ -]", "", found[0]) if found else ""


def _owner(node: etree._Element) -> Owner:
    return Owner(
        name=_first(node, "reportingPersonName"),
        shares=_number(
            _first(node, "aggregateAmountOwned")
            or _first(node, "reportingPersonBeneficiallyOwnedAggregateNumberOfShares")
        ),
        percent=_number(_first(node, "percentOfClass") or _first(node, "classPercent")),
        sole_voting=_number(_first(node, "soleVotingPower")),
        shared_voting=_number(_first(node, "sharedVotingPower")),
    )


def _first(element: etree._Element, name: str) -> str:
    found = next(element.iter(f"{{*}}{name}"), None)
    return " ".join("".join(map(str, found.itertext())).split()) if found is not None else ""


def _number(text: str) -> float | None:
    try:
        value = float(text.replace(",", "").rstrip("%"))
    except ValueError:
        return None
    return int(value) if value == int(value) else value


def _date(text: str) -> date | None:
    try:
        return datetime.strptime(text, "%m/%d/%Y").date()
    except ValueError:
        return None
