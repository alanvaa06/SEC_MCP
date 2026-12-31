"""XBRL instance documents: every fact a filing tags, with the dimensions it is broken down by."""

import math
import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date

from lxml import etree

from sec_filings_mcp.parse.facts import Period
from sec_filings_mcp.parse.identifiers import normalize_cik
from sec_filings_mcp.parse.xml_text import parse_xml

_XBRLI = "{http://www.xbrl.org/2003/instance}"
_XBRLDI = "{http://xbrl.org/2006/xbrldi}"
_LINK = "{http://www.xbrl.org/2003/linkbase}"
_XLINK = "{http://www.w3.org/1999/xlink}"
_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
_LABEL_ROLES = ("terseLabel", "label", "verboseLabel")
_NOT_FACTS = (_XBRLI, _LINK)

Dimension = tuple[str, str]
"""An axis and the member of it."""


@dataclass(frozen=True, slots=True)
class InstanceFact:
    """A tagged value. `dimensions` pairs each axis with its member; empty means the total."""

    concept: str
    period: Period
    value: float | str
    unit: str | None
    dimensions: tuple[Dimension, ...]


def parse_instance(body: bytes) -> list[InstanceFact]:
    """Read all the facts of an instance document."""
    root = parse_xml(body)
    prefixes = {uri: prefix for prefix, uri in root.nsmap.items() if prefix and uri}
    contexts = {
        node.get("id"): context
        for node in root.iter(f"{_XBRLI}context")
        if (context := _context(node)) is not None
    }
    units = {node.get("id"): _unit(node) for node in root.iter(f"{_XBRLI}unit")}
    facts: dict[tuple[object, ...], InstanceFact] = {}
    precisions: dict[tuple[object, ...], float] = {}
    for node in root:
        reference = node.get("contextRef")
        if reference is None or not isinstance(node.tag, str) or node.tag.startswith(_NOT_FACTS):
            continue
        context = contexts.get(reference)
        if context is None or node.get(_NIL) == "true":
            continue
        name = etree.QName(node.tag)
        prefix = prefixes.get(name.namespace or "") or (node.prefix or "")
        unit = units.get(node.get("unitRef") or "")
        text = (node.text or "").strip()
        value: float | str = text
        if unit is not None:
            try:
                value = float(text)
            except ValueError:
                continue
        fact = InstanceFact(f"{prefix}:{name.localname}", context[0], value, unit, context[1])
        # A value shown in several places is tagged each time: "$40.0 billion" in the text, and
        # 39,973 in the statement.
        key = (fact.concept, fact.period, unit, fact.dimensions)
        precision = _precision(node)
        if key not in facts or precision > precisions[key]:
            facts[key], precisions[key] = fact, precision
    return list(facts.values())


def registrants(
    facts: Iterable[InstanceFact], filers: Collection[str]
) -> dict[str, Dimension | None]:
    """Map the CIK of each company in a joint report to what sets its facts apart.

    The main company's have nothing. Where a company's CIK is not tagged, but its name is, and it
    is the only one like that, it is known by elimination.
    """
    found: dict[str, Dimension | None] = {}
    named: list[Dimension | None] = []
    for fact in sorted(facts, key=lambda fact: len(fact.dimensions)):
        if len(fact.dimensions) > 1:
            break
        dimension = fact.dimensions[0] if fact.dimensions else None
        if fact.concept == "dei:EntityCentralIndexKey":
            found.setdefault(normalize_cik(str(fact.value)), dimension)
        elif fact.concept == "dei:EntityRegistrantName":
            named.append(dimension)
    unknown = [cik for cik in filers if cik not in found]
    unclaimed = [dimension for dimension in named if dimension not in found.values()]
    if len(unknown) == len(unclaimed) == 1:
        found[unknown[0]] = unclaimed[0]
    return found


def mark_of_main(
    facts: Collection[InstanceFact], others: Collection[Dimension]
) -> Dimension | None:
    """Return what sets the main company's facts apart, in the joint reports that mark them too.

    There no company's total is unmarked, so it is the name, of none of the others, used most.
    """
    if any(fact.concept == "us-gaap:Assets" and not fact.dimensions for fact in facts):
        return None
    axes = {axis for axis, _ in others}
    used = Counter(
        fact.dimensions[0] for fact in facts
        if len(fact.dimensions) == 1
        and fact.dimensions[0][0] in axes
        and fact.dimensions[0] not in others
    )  # fmt: skip
    return max(used, key=lambda dimension: used[dimension], default=None)


def facts_of(facts: Iterable[InstanceFact], company: Dimension) -> list[InstanceFact]:
    """Return what a joint report says of one company, as if that company had filed alone."""
    return [
        replace(fact, dimensions=tuple(one for one in fact.dimensions if one != company))
        for fact in facts
        if company in fact.dimensions or fact.concept.startswith("dei:Document")
    ]


def _context(node: etree._Element) -> tuple[Period, tuple[Dimension, ...]] | None:
    period = node.find(f"{_XBRLI}period")
    if period is None:
        return None
    end = period.findtext(f"{_XBRLI}instant") or period.findtext(f"{_XBRLI}endDate")
    start = period.findtext(f"{_XBRLI}startDate")
    if not end:
        return None
    members = []
    for member in node.iter(f"{_XBRLDI}explicitMember"):
        members.append((member.get("dimension") or "", (member.text or "").strip()))
    for member in node.iter(f"{_XBRLDI}typedMember"):
        text = " ".join(" ".join(str(part) for part in member.itertext()).split())
        members.append((member.get("dimension") or "", text))
    return (
        Period(_day(end), _day(start) if start else None),
        tuple(sorted(members)),
    )


def _precision(node: etree._Element) -> float:
    """Return how many decimals a value is exact to: -6 for one in millions."""
    try:
        return float(node.get("decimals") or "-inf")
    except ValueError:
        return -math.inf


def _day(text: str) -> date:
    return date.fromisoformat(text.strip()[:10])


def _unit(node: etree._Element) -> str:
    measures = [
        (measure.text or "").strip().rpartition(":")[2] for measure in node.iter(f"{_XBRLI}measure")
    ]
    return "/".join(measures)


def parse_labels(body: bytes) -> dict[str, str]:
    """Map concepts and members to the labels the filer gave them, from a label linkbase."""
    root = parse_xml(body)
    locators: dict[str, str] = {}
    texts: dict[str, dict[str, str]] = {}
    arcs: list[tuple[str, str]] = []
    for node in root.iter():
        if node.tag == f"{_LINK}loc":
            identifier = (node.get(f"{_XLINK}href") or "").rpartition("#")[2]
            locators[node.get(f"{_XLINK}label") or ""] = identifier.replace("_", ":", 1)
        elif node.tag == f"{_LINK}label":
            role = (node.get(f"{_XLINK}role") or "").rpartition("/")[2]
            texts.setdefault(node.get(f"{_XLINK}label") or "", {})[role] = node.text or ""
        elif node.tag == f"{_LINK}labelArc":
            arcs.append((node.get(f"{_XLINK}from") or "", node.get(f"{_XLINK}to") or ""))
    labels: dict[str, str] = {}
    for source, target in arcs:
        concept, found = locators.get(source), texts.get(target, {})
        text = next((found[role] for role in _LABEL_ROLES if found.get(role)), None)
        if concept and text:
            labels.setdefault(concept, re.sub(r"\s*\[Member\]$", "", " ".join(text.split())))
    return labels


def readable_name(name: str, labels: Mapping[str, str]) -> str:
    """Return a member's label, or its name split into words when the filer gave none."""
    if name in labels:
        return labels[name]
    short = name.rpartition(":")[2]
    short = re.sub(r"(Member|Axis|Domain)$", "", short) or short
    return " ".join(re.findall(r"[A-Z]+(?![a-z])|[A-Z][a-z]+|[a-z]+|\d+", short)) or short


def as_company_facts(
    facts: Iterable[InstanceFact], accession: str, form: str, filed: date
) -> dict[str, dict[str, dict[str, object]]]:
    """Arrange a filing's undimensioned numbers the way the company facts API does."""
    facts = list(facts)
    about = {fact.concept: fact.value for fact in facts if fact.concept.startswith("dei:")}
    year = str(about.get("dei:DocumentFiscalYearFocus") or "")
    quarter = about.get("dei:DocumentFiscalPeriodFocus")
    arranged: dict[str, dict[str, dict[str, object]]] = {}
    for fact in facts:
        if fact.dimensions or fact.unit is None or isinstance(fact.value, str):
            continue
        taxonomy, _, name = fact.concept.partition(":")
        row: dict[str, object] = {
            "end": fact.period.end.isoformat(),
            "val": fact.value,
            "accn": accession,
            "fy": int(year) if year.isdigit() else None,
            "fp": quarter,
            "form": form,
            "filed": filed.isoformat(),
        }
        if fact.period.start:
            row["start"] = fact.period.start.isoformat()
        concept = arranged.setdefault(taxonomy, {}).setdefault(name, {})
        rows = concept.setdefault(fact.unit, [])
        assert isinstance(rows, list)  # noqa: S101
        rows.append(row)
    return arranged
