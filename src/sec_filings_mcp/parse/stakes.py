"""Schedules 13D and 13G: who owns more than 5% of a class of shares."""

from dataclasses import dataclass
from datetime import date, datetime

from lxml import etree

from sec_filings_mcp.parse.numbers import number
from sec_filings_mcp.parse.xml_text import local_name, parse_xml

_PERSON = {"reportingPersonInfo", "coverPageHeaderReportingPersonDetails"}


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
    owners = tuple(
        _owner(node)
        for node in root.iter()
        if isinstance(node.tag, str) and local_name(node) in _PERSON
    )
    if not any(owner.shares or owner.percent for owner in owners):
        owners = _in_item_4(root) or owners
    return Stake(
        issuer_cik=(_first(root, "issuerCIK") or _first(root, "issuerCik")).zfill(10),
        issuer=_first(root, "issuerName"),
        security=_first(root, "securitiesClassTitle"),
        cusip=_first(root, "issuerCusipNumber") or _first(root, "issuerCusip"),
        event=_date(
            _first(root, "dateOfEvent") or _first(root, "eventDateRequiresFilingThisStatement")
        ),
        filer_cik=_first(root, "cik").zfill(10),
        owners=owners,
        purpose=_first(root, "transactionPurpose"),
    )


def _owner(node: etree._Element) -> Owner:
    return Owner(
        name=_first(node, "reportingPersonName"),
        shares=number(
            _first(node, "aggregateAmountOwned")
            or _first(node, "reportingPersonBeneficiallyOwnedAggregateNumberOfShares")
        ),
        percent=number(_first(node, "percentOfClass") or _first(node, "classPercent")),
        sole_voting=number(_first(node, "soleVotingPower")),
        shared_voting=number(_first(node, "sharedVotingPower")),
    )


def _in_item_4(root: etree._Element) -> tuple[Owner, ...]:
    """Read the stake where a filer left the cover page empty."""
    item = next(root.iter("{*}item4"), None)
    shares = number(_first(item, "amountBeneficiallyOwned")) if item is not None else None
    if item is None or shares is None:
        return ()
    return (
        Owner(
            name=_first(root, "filingPersonName") or _first(root, "reportingPersonName"),
            shares=shares,
            percent=number(_first(item, "classPercent").rstrip("% ")),
            sole_voting=number(_first(item, "solePowerOrDirectToVote")),
            shared_voting=number(_first(item, "sharedPowerOrDirectToVote")),
        ),
    )


def _first(element: etree._Element, name: str) -> str:
    found = next(element.iter(f"{{*}}{name}"), None)
    return " ".join("".join(map(str, found.itertext())).split()) if found is not None else ""


def _date(text: str) -> date | None:
    try:
        return datetime.strptime(text, "%m/%d/%Y").date()
    except ValueError:
        return None
