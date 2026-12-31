"""Funds: who they are, and the portfolio they report each quarter on Form N-PORT."""

import csv
import io
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import date
from textwrap import shorten

from lxml import etree

from sec_filings_mcp.parse.identifiers import normalize_cik
from sec_filings_mcp.parse.numbers import number
from sec_filings_mcp.parse.xml_text import local_name, parse_xml

ASSET_TYPES: Mapping[str, str] = {
    "EC": "common equity",
    "EP": "preferred equity",
    "DBT": "debt",
    "STIV": "short-term investment",
    "RA": "repurchase agreement",
    "LON": "loan",
    "SN": "structured note",
    "ABS-MBS": "mortgage-backed security",
    "ABS-APCP": "asset-backed commercial paper",
    "ABS-CBDO": "collateralized bond or debt obligation",
    "ABS-O": "other asset-backed security",
    "COMM": "commodity",
    "RE": "real estate",
    "DCO": "commodity derivative",
    "DCR": "credit derivative",
    "DE": "equity derivative",
    "DFE": "foreign exchange derivative",
    "DIR": "interest rate derivative",
    "DO": "other derivative",
}
_CSV_LINK = re.compile(r'href="(/files/[^"]*investment-company-series-class-\d{4}\.csv)"')
_NOT_GIVEN = {"", "N/A", "NA", "000000000", "XXXX"}
_NAMES = ("name", "title")


@dataclass(frozen=True, slots=True)
class FundClass:
    """A share class of a fund, which is one series of a registered trust."""

    cik: str
    trust: str
    series_id: str
    series: str
    class_id: str
    name: str
    ticker: str


@dataclass(frozen=True, slots=True)
class FundHolding:
    """One position. `value` and `weight` are negative for shorts and losing derivatives."""

    name: str
    cusip: str
    isin: str
    ticker: str
    amount: float
    unit: str
    """`shares`, `principal`, `contracts` or `other`."""
    currency: str
    value: float
    weight: float
    """Percent of net assets."""
    side: str
    kind: str
    country: str
    level: str
    """Fair value level, 1 to 3."""
    maturity: str
    coupon: float | None
    derivative: str
    notional: float | None
    """What a future or a swap in dollars stands for, 0 for anything else, and None for a swap whose
    filer gave its number of shares instead."""

    def plus(self, other: "FundHolding") -> "FundHolding":
        """Add another line of the same security."""
        return replace(
            self,
            amount=self.amount + other.amount,
            value=self.value + other.value,
            weight=self.weight + other.weight,
        )

    @property
    def key(self) -> tuple[str, ...]:
        """What identifies the position from one report to the next."""
        code = self.cusip or self.isin
        return (code, self.side) if code else (self.name, self.derivative, self.maturity, self.side)


@dataclass(frozen=True, slots=True)
class MonthlyFlow:
    """What investors put in and took out in a month, in dollars."""

    sales: float
    reinvested: float
    redemptions: float


@dataclass(frozen=True, slots=True)
class FundReport:
    """A fund's portfolio at a month end."""

    trust: str
    series: str
    series_id: str
    day: date
    total_assets: float
    total_liabilities: float
    net_assets: float
    returns: Mapping[str, tuple[float | None, ...]]
    """Percent total return of each share class in the three months of the quarter."""
    flows: tuple[MonthlyFlow, ...]
    holdings: tuple[FundHolding, ...]


def newest_fund_list(page: bytes) -> str | None:
    """Find the link to the latest list of funds; the SEC names one file per year."""
    links = _CSV_LINK.findall(page.decode("utf-8", "replace"))
    newest = max(links, key=lambda link: link[-8:], default=None)
    return f"https://www.sec.gov{newest}" if newest else None


def parse_fund_list(body: bytes) -> list[FundClass]:
    """Read the SEC's list of every fund and share class."""
    rows = csv.DictReader(io.StringIO(body.decode("utf-8-sig", "replace")))
    return [
        FundClass(
            cik=normalize_cik(row["CIK Number"]),
            trust=row["Entity Name"].strip(),
            series_id=row["Series ID"].strip(),
            series=row["Series Name"].strip(),
            class_id=row["Class ID"].strip(),
            name=row["Class Name"].strip(),
            ticker=(row["Class Ticker"] or "").strip().upper(),
        )
        for row in rows
        if row["CIK Number"] and row["Series ID"]
    ]


def parse_fund_report(body: bytes) -> FundReport:
    """Read the public part of a Form N-PORT."""
    root = parse_xml(body)
    general = _child(root, "formData", "genInfo")
    fund = _child(root, "formData", "fundInfo")
    returns = {}
    for node in root.iter("{*}monthlyTotReturn"):
        rates = tuple(number(node.get(f"rtn{month}")) for month in (1, 2, 3))
        returns[node.get("classId") or ""] = rates
    flows = [
        MonthlyFlow(*(number(flow.get(k)) or 0 for k in ("sales", "reinvestment", "redemption")))
        for month in (1, 2, 3)
        if (flow := fund.find(f"{{*}}mon{month}Flow")) is not None
    ]
    return FundReport(
        trust=_text(general, "regName"),
        series=_text(general, "seriesName"),
        series_id=_text(general, "seriesId"),
        day=date.fromisoformat(_text(general, "repPdDate")),
        total_assets=number(_text(fund, "totAssets")) or 0,
        total_liabilities=number(_text(fund, "totLiabs")) or 0,
        net_assets=number(_text(fund, "netAssets")) or 0,
        returns=returns,
        flows=tuple(flows),
        holdings=tuple(_holding(node) for node in root.iter("{*}invstOrSec")),
    )


def _holding(node: etree._Element) -> FundHolding:
    identifiers = node.find("{*}identifiers")
    codes = {
        local_name(child): (child.get("value") or "").strip()
        for child in (identifiers if identifiers is not None else ())
        if isinstance(child.tag, str)
    }
    debt = node.find("{*}debtSec")
    derivative = node.find("{*}derivativeInfo")
    shares = _is_share_count(node, derivative)
    units = _text(node, "units")
    kind = _text(node, "assetCat") or _attribute(node, "assetConditional", "assetCat")
    description = _attribute(node, "assetConditional", "desc")
    return FundHolding(
        name=max((_given(_text(node, tag)) for tag in _NAMES), key=len),
        cusip=_given(_text(node, "cusip")),
        isin=_given(codes.get("isin", "")),
        ticker=_given(codes.get("ticker", "")),
        amount=number(_text(node, "balance")) or 0,
        unit={"NS": "shares", "PA": "principal", "NC": "contracts"}.get(units, "other"),
        currency=_text(node, "curCd") or _attribute(node, "currencyConditional", "curCd"),
        value=number(_text(node, "valUSD")) or 0,
        weight=number(_text(node, "pctVal")) or 0,
        side=_given(_text(node, "payoffProfile")).lower(),
        kind=ASSET_TYPES.get(kind, description or kind.lower() or "other"),
        country=_given(_text(node, "invCountry")),
        level=_given(_text(node, "fairValLevel")),
        maturity=_text(debt, "maturityDt"),
        coupon=number(_text(debt, "annualizedRt")),
        derivative=_derivative(derivative, shares) if derivative is not None else "",
        notional=None if shares else _notional(derivative),
    )


def _notional(derivative: etree._Element | None) -> float:
    contract = next(iter(derivative), None) if derivative is not None else None
    if contract is None or _text(contract, "curCd") not in {"USD", ""}:
        return 0
    return abs(number(_text(contract, "notionalAmt")) or 0)


def _is_share_count(node: etree._Element, derivative: etree._Element | None) -> bool:
    """Tell whether the filer repeated the number of shares where the notional amount goes."""
    contract = next(iter(derivative), None) if derivative is not None else None
    if contract is None or _text(node, "units") not in {"NS", "NC"}:
        return False
    amount = number(_text(contract, "notionalAmt"))
    return bool(amount) and amount == number(_text(node, "balance"))


def _derivative(node: etree._Element, gives_shares: bool) -> str:
    """Describe a contract in a line: type, underlying, expiry and notional."""
    contract = next((child for child in node if isinstance(child.tag, str)), None)
    if contract is None:
        return ""
    kind = local_name(contract).removesuffix("Deriv")
    names = {"fut": "future", "fwd": "currency forward", "optionSwaptionWarrant": "option"}
    parts = [names.get(kind, kind)]
    option = (_text(contract, "putOrCall"), _text(contract, "writtenOrPur"))
    parts += [word.lower() for word in option if word]
    bought = _text(contract, "amtCurPur"), _text(contract, "curPur")
    sold = _text(contract, "amtCurSold"), _text(contract, "curSold")
    if all(bought) and all(sold):
        parts.append(f"buys {_rounded(bought[0])} {bought[1]}, sells {_rounded(sold[0])} {sold[1]}")
    for tag in ("indexName", "issueTitle", "issuerName"):
        if (name := next((_own(n) for n in contract.iter(f"{{*}}{tag}")), "")) not in _NOT_GIVEN:
            parts.append(f"on {name}")
            break
    if legs := [f"{verb} {leg}" for verb, leg in _legs(contract) if leg]:
        parts.append(f"({', '.join(legs)})")
    for tag, label in (
        ("exercisePrice", "strike"),
        ("notionalAmt", "shares" if gives_shares else "notional"),
        ("expDate", "expires"),
        ("terminationDt", "ends"),
        ("settlementDt", "settles"),
    ):
        if (value := _text(contract, tag)) not in _NOT_GIVEN:
            parts.append(f"{label} {_rounded(value) if tag == 'notionalAmt' else value}")
    return " ".join(parts)


def _legs(contract: etree._Element) -> Iterator[tuple[str, str]]:
    """Say what each side of a swap pays: a rate, an index, or something in words.

    The spread over the index is left out: some filers give the whole rate in its place.
    """
    for verb, end in (("receives", "RecDesc"), ("pays", "PmntDesc")):
        for node in contract.iter("{*}fixed" + end, "{*}floating" + end, "{*}other" + end):
            rate = number(node.get("fixedRt") or "")
            words = (node.get("floatingRtIndex") or "").strip() or _own(node)
            yield verb, f"{rate:g}%" if rate else shorten(_given(words), 60, placeholder=" [...]")
            break


def _rounded(text: str) -> str:
    return f"{number(text) or 0:.0f}"


def _child(root: etree._Element, *path: str) -> etree._Element:
    found: etree._Element | None = root.find("/".join(f"{{*}}{name}" for name in path))
    return found if found is not None else etree.Element("missing")


def _text(node: etree._Element | None, tag: str) -> str:
    return _own(node.find(f"{{*}}{tag}")) if node is not None else ""


def _own(node: etree._Element | None) -> str:
    return " ".join((node.text or "").split()) if node is not None else ""


def _attribute(node: etree._Element, tag: str, name: str) -> str:
    child = node.find(f"{{*}}{tag}")
    return (child.get(name) or "").strip() if child is not None else ""


def _given(value: str) -> str:
    return "" if value.upper() in _NOT_GIVEN else value
