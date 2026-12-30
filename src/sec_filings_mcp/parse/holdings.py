"""Form 13F: what an institutional manager held at the end of a quarter."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from statistics import median
from typing import Literal

from lxml import etree

from sec_filings_mcp.parse.xml_text import local_name, parse_xml

DOLLARS_SINCE = date(2023, 1, 3)
"""Values filed before this day are in thousands of dollars; since then, in dollars."""
_THOUSAND = 1000
_LEAST_LIKELY_PRICE = 1.0
_FEWEST_TO_JUDGE = 5


@dataclass(frozen=True, slots=True)
class Holding:
    """A manager's position in one security."""

    issuer: str
    title: str
    cusip: str
    value: float
    """In dollars, whatever the filing's own scale."""
    amount: float
    unit: str
    """SH for shares, PRN for the principal amount of a debt security."""
    put_call: str

    @property
    def key(self) -> tuple[str, str, str]:
        """What makes two lines the same position."""
        return self.cusip, self.unit, self.put_call


@dataclass(frozen=True, slots=True)
class CoverPage:
    """What the first page of a 13F says about the report."""

    manager: str
    period: date
    amendment: Literal["", "RESTATEMENT", "NEW HOLDINGS"]
    report_type: str
    entries: int | None
    omits_confidential: bool
    reported_by: tuple[str, ...]
    """Managers whose own 13F holds other positions of this one."""


@dataclass(frozen=True, slots=True)
class Report:
    """One 13F filing with its positions."""

    accession: str
    form: str
    filed: date
    cover: CoverPage
    holdings: Sequence[Holding]


def parse_cover(body: bytes) -> CoverPage:
    """Read the XML cover page."""
    root = parse_xml(body)
    page = {local_name(e): (e.text or "").strip() for e in root.iter() if isinstance(e.tag, str)}
    manager = next((name for e in root.iter("{*}filingManager") for name in _texts(e, "name")), "")
    kind = page.get("amendmentType", "").upper()
    entries = page.get("tableEntryTotal", "")
    return CoverPage(
        manager=manager,
        period=datetime.strptime(page["reportCalendarOrQuarter"], "%m-%d-%Y").date(),
        amendment="NEW HOLDINGS" if "NEW" in kind else "RESTATEMENT" if kind else "",
        report_type=page.get("reportType", ""),
        entries=int(entries) if entries.isdecimal() else None,
        omits_confidential=page.get("isConfidentialOmitted", "").lower() in {"true", "y", "1"},
        reported_by=tuple(
            name for e in root.iter("{*}otherManagersInfo") for name in _texts(e, "name")
        ),
    )


def parse_information_table(body: bytes, filed: date) -> list[Holding]:
    """Read the XML table of positions, scaling every value to dollars."""
    scale = _THOUSAND if filed < DOLLARS_SINCE else 1
    holdings = []
    for row in parse_xml(body).iter("{*}infoTable"):
        cells = {
            local_name(e): (e.text or "").strip() for e in row.iter() if isinstance(e.tag, str)
        }
        holdings.append(
            Holding(
                issuer=" ".join(cells.get("nameOfIssuer", "").split()),
                title=" ".join(cells.get("titleOfClass", "").split()),
                cusip=cells.get("cusip", "").upper().zfill(9),
                value=_number(cells.get("value", "")) * scale,
                amount=_number(cells.get("sshPrnamt", "")),
                unit=cells.get("sshPrnamtType", "SH").upper(),
                put_call=cells.get("putCall", "").capitalize(),
            )
        )
    return holdings


def combine(reports: Iterable[Report]) -> list[Report]:
    """Return the filings that together make a quarter's report: the last full one and additions."""
    current: list[Report] = []
    for report in sorted(reports, key=lambda r: (r.filed, r.accession)):
        if report.cover.amendment == "NEW HOLDINGS" and current:
            current.append(report)
        else:
            current = [report]
    return current


def positions(reports: Iterable[Report]) -> dict[tuple[str, str, str], Holding]:
    """Add up lines of the same security, which managers split by who has discretion."""
    totals: dict[tuple[str, str, str], Holding] = {}
    for report in reports:
        for line in report.holdings:
            held = totals.get(line.key)
            totals[line.key] = (
                replace(held, value=held.value + line.value, amount=held.amount + line.amount)
                if held
                else line
            )
    return totals


def looks_unscaled(holdings: Iterable[Holding]) -> bool:
    """Tell whether values seem to be in thousands although the form asks for dollars."""
    prices = [
        line.value / line.amount
        for line in holdings
        if line.unit == "SH" and not line.put_call and line.amount and line.value
    ]
    return len(prices) >= _FEWEST_TO_JUDGE and median(prices) < _LEAST_LIKELY_PRICE


def split_ratio(before: Holding, after: Holding) -> str:
    """Name the stock split that explains a change in shares, if one does exactly."""
    if not (before.amount and after.amount and before.value and after.value):
        return ""
    shares = after.amount / before.amount
    price = (after.value / after.amount) / (before.value / before.amount)
    for ratio in (2, 3, 4, 5, 6, 7, 8, 10, 12, 15, 20, 25, 30, 40, 50, 100):
        if abs(shares / ratio - 1) < 0.001 and 0.5 < price * ratio < 2:
            return f"{ratio}-for-1"
        if abs(shares * ratio - 1) < 0.001 and 0.5 < price / ratio < 2:
            return f"1-for-{ratio}"
    return ""


def _texts(element: etree._Element, name: str) -> list[str]:
    return [" ".join((node.text or "").split()) for node in element.iter(f"{{*}}{name}")]


def _number(text: str) -> float:
    try:
        value = float(text.replace(",", ""))
    except ValueError:
        return 0
    return int(value) if value == int(value) else value
