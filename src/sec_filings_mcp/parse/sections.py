"""Finding the sections of a filing.

A 10-K names each Item at least twice: on the contents page and at the heading, and often again
as a cross-reference in the prose or in a running header. Candidates are therefore scored, and
the best-scoring sequence that follows the form's own order wins. Documents without Items fall
back to the links of their contents page.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Literal

from sec_filings_mcp.parse.text import Line, TextDocument

FoundBy = Literal["item_heading", "contents_link", "xml_element", "whole_document"]


@dataclass(frozen=True, slots=True)
class Section:
    """A named span of a document's text."""

    id: str
    title: str
    start: int
    end: int
    found_by: FoundBy

    @property
    def length(self) -> int:
        """Characters in the section."""
        return self.end - self.start


ANNUAL: Mapping[str, str] = {
    "1": "Business",
    "1A": "Risk Factors",
    "1B": "Unresolved Staff Comments",
    "1C": "Cybersecurity",
    "2": "Properties",
    "3": "Legal Proceedings",
    "4": "Mine Safety Disclosures",
    "5": "Market for Registrant's Common Equity, Related Stockholder Matters and Issuer Purchases "
    "of Equity Securities",
    "6": "Selected Financial Data",
    "7": "Management's Discussion and Analysis of Financial Condition and Results of Operations",
    "7A": "Quantitative and Qualitative Disclosures About Market Risk",
    "8": "Financial Statements and Supplementary Data",
    "9": "Changes in and Disagreements with Accountants on Accounting and Financial Disclosure",
    "9A": "Controls and Procedures",
    "9B": "Other Information",
    "9C": "Disclosure Regarding Foreign Jurisdictions that Prevent Inspections",
    "10": "Directors, Executive Officers and Corporate Governance",
    "11": "Executive Compensation",
    "12": "Security Ownership of Certain Beneficial Owners and Management and Related "
    "Stockholder Matters",
    "13": "Certain Relationships and Related Transactions, and Director Independence",
    "14": "Principal Accountant Fees and Services",
    "15": "Exhibits and Financial Statement Schedules",
    "16": "Form 10-K Summary",
}
QUARTERLY: Mapping[str, str] = {
    "I-1": "Financial Statements",
    "I-2": "Management's Discussion and Analysis of Financial Condition and Results of Operations",
    "I-3": "Quantitative and Qualitative Disclosures About Market Risk",
    "I-4": "Controls and Procedures",
    "II-1": "Legal Proceedings",
    "II-1A": "Risk Factors",
    "II-2": "Unregistered Sales of Equity Securities and Use of Proceeds",
    "II-3": "Defaults Upon Senior Securities",
    "II-4": "Mine Safety Disclosures",
    "II-5": "Other Information",
    "II-6": "Exhibits",
}
FOREIGN_ANNUAL: Mapping[str, str] = {
    "1": "Identity of Directors, Senior Management and Advisers",
    "2": "Offer Statistics and Expected Timetable",
    "3": "Key Information",
    "4": "Information on the Company",
    "4A": "Unresolved Staff Comments",
    "5": "Operating and Financial Review and Prospects",
    "6": "Directors, Senior Management and Employees",
    "7": "Major Shareholders and Related Party Transactions",
    "8": "Financial Information",
    "9": "The Offer and Listing",
    "10": "Additional Information",
    "11": "Quantitative and Qualitative Disclosures About Market Risk",
    "12": "Description of Securities Other than Equity Securities",
    "13": "Defaults, Dividend Arrearages and Delinquencies",
    "14": "Material Modifications to the Rights of Security Holders and Use of Proceeds",
    "15": "Controls and Procedures",
    "16": "Reserved",
    "16A": "Audit Committee Financial Expert",
    "16B": "Code of Ethics",
    "16C": "Principal Accountant Fees and Services",
    "16D": "Exemptions from the Listing Standards for Audit Committees",
    "16E": "Purchases of Equity Securities by the Issuer and Affiliated Purchasers",
    "16F": "Change in Registrant's Certifying Accountant",
    "16G": "Corporate Governance",
    "16H": "Mine Safety Disclosure",
    "16I": "Disclosure Regarding Foreign Jurisdictions that Prevent Inspections",
    "16J": "Insider Trading Policies",
    "16K": "Cybersecurity",
    "17": "Financial Statements",
    "18": "Financial Statements",
    "19": "Exhibits",
}
CURRENT_REPORT: Mapping[str, str] = {
    "1.01": "Entry into a Material Definitive Agreement",
    "1.02": "Termination of a Material Definitive Agreement",
    "1.03": "Bankruptcy or Receivership",
    "1.04": "Mine Safety - Reporting of Shutdowns and Patterns of Violations",
    "1.05": "Material Cybersecurity Incidents",
    "2.01": "Completion of Acquisition or Disposition of Assets",
    "2.02": "Results of Operations and Financial Condition",
    "2.03": "Creation of a Direct Financial Obligation or an Off-Balance Sheet Obligation",
    "2.04": "Triggering Events That Accelerate or Increase a Financial Obligation",
    "2.05": "Costs Associated with Exit or Disposal Activities",
    "2.06": "Material Impairments",
    "3.01": "Notice of Delisting or Failure to Satisfy a Listing Rule; Transfer of Listing",
    "3.02": "Unregistered Sales of Equity Securities",
    "3.03": "Material Modification to Rights of Security Holders",
    "4.01": "Changes in Registrant's Certifying Accountant",
    "4.02": "Non-Reliance on Previously Issued Financial Statements",
    "5.01": "Changes in Control of Registrant",
    "5.02": "Departure or Election of Directors or Certain Officers; Compensatory Arrangements",
    "5.03": "Amendments to Articles of Incorporation or Bylaws; Change in Fiscal Year",
    "5.04": "Temporary Suspension of Trading Under Employee Benefit Plans",
    "5.05": "Amendments to the Code of Ethics, or Waiver of a Provision",
    "5.06": "Change in Shell Company Status",
    "5.07": "Submission of Matters to a Vote of Security Holders",
    "5.08": "Shareholder Director Nominations",
    "6.01": "ABS Informational and Computational Material",
    "6.02": "Change of Servicer or Trustee",
    "6.03": "Change in Credit Enhancement or Other External Support",
    "6.04": "Failure to Make a Required Distribution",
    "6.05": "Securities Act Updating Disclosure",
    "6.06": "Static Pool",
    "7.01": "Regulation FD Disclosure",
    "8.01": "Other Events",
    "9.01": "Financial Statements and Exhibits",
}
_VOTE = "Submission of Matters to a Vote of Security Holders"
_FORMER_TITLES: Mapping[str, tuple[str, ...]] = {
    "4": (_VOTE,),
    "10": ("Directors and Executive Officers of the Registrant",),
    "13": ("Certain Relationships and Related Transactions",),
    "II-2": ("Changes in Securities and Use of Proceeds",),
    "II-4": (_VOTE,),
}

_ITEM_LINE = re.compile(
    r"^\W*(?:PART\s+(?:I{1,3}|IV)\b[\s.,:|\-–—]*)?"
    r"ITEMS?[\s|\-–—]*(?P<number>\d{1,2}(?:\.\d{2})?)[\s|]*(?:\(?(?P<letter>[A-K])\)?(?![A-Za-z']))?"
    r"(?:\s*\(T\))?(?:(?:\s*(?:,|and|&|through|[-–])\s*(?:Items?\s*)?\d{1,2}[A-C]?(?![\d.]))*)"
    r"[\s.:|\-–—]*(?P<title>.*)$",
    re.I,
)
_PART_LINE = re.compile(r"^\W*PART\s+(I{1,3}|IV)\b", re.I)
_WORD = re.compile(r"[a-z]+")
_STOP_WORDS = frozenset({"and", "of", "the", "in", "s", "on", "for", "to", "or", "by", "with", "a"})
_REFERENCE = re.compile(
    r"^(?:of|in|above|below|under|and|to|or|see|as|is|was|which|herein|for)\b|"
    r"\b(?:of|in) (?:this|our|the) (?:annual|quarterly|form|report)|incorporated by reference$"
)

_PAGE_REFERENCE = re.compile(r"[\s|.]*(?:[A-Z]-?)?[\divx]*(?:[-–,\s]+[\divx]+)*$")

_LONG_SECTION = 1_500
_LISTED_WITHIN = 400
_MIN_LISTED = 4
_MIN_ITEMS = 3


@dataclass(frozen=True, slots=True)
class _Candidate:
    line: int
    offset: int
    id: str
    order: int
    title: str
    score: float


def find_sections(document: TextDocument, form: str) -> list[Section]:
    """Divide a document into the sections its form defines, or its contents page lists."""
    offsets = document.offsets()
    end = len(document.text)
    vocabulary = vocabulary_of(form)
    if vocabulary is None:
        return _from_contents_links(document, offsets, end, {})
    chosen = _best_sequence(_item_candidates(document, offsets, vocabulary), end)
    sections = _spans(chosen, end)
    if vocabulary is CURRENT_REPORT:
        return sections or [_whole(end)]
    if len(chosen) < _MIN_ITEMS or _is_only_an_index(sections, end):
        linked = _from_contents_links(document, offsets, end, vocabulary)
        if len(linked) > 1 or not sections:
            return linked
    return sections


def _is_only_an_index(sections: list[Section], end: int) -> bool:
    """Tell a cross-reference table at the end of a long report from real headings."""
    inside = sum(section.length for section in sections[1:-1])
    return end > 100_000 and inside < 0.15 * end


def vocabulary_of(form: str) -> Mapping[str, str] | None:
    """Return the Items a form is divided into, if it has them."""
    base = form.upper().removesuffix("/A")
    if base.startswith("10-K"):
        return ANNUAL
    if base.startswith("10-Q"):
        return QUARTERLY
    if base.startswith("20-F"):
        return FOREIGN_ANNUAL
    if base.startswith("8-K"):
        return CURRENT_REPORT
    return None


def _item_candidates(
    document: TextDocument, offsets: list[int], vocabulary: Mapping[str, str]
) -> list[_Candidate]:
    order = {id_: index for index, id_ in enumerate(vocabulary)}
    best: dict[tuple[int, str], _Candidate] = {}

    def add(line: int, title: str, readings: list[tuple[str, float]], bonus: float) -> None:
        for id_, score in readings:
            known = best.get((line, id_))
            if score + bonus > (known.score if known else 0.0):
                best[line, id_] = _Candidate(
                    line, offsets[line], id_, order[id_], title, score + bonus
                )

    part = "I"
    for index, line in enumerate(document.lines):
        if heading := _PART_LINE.match(line.text):
            part = heading.group(1).upper()
        match = _ITEM_LINE.match(line.text)
        if match is None:
            continue
        number = match["number"] + (match["letter"] or "").upper()
        title = match["title"].strip(" |.") or _next_text(document.lines, index)
        readings = _readings(number, title, part, vocabulary)
        target = document.anchors.get(line.link_target or "", index)
        if target <= index:
            add(index, title, readings, 0.2 * line.bold)
        elif index < target < len(offsets) and not _is_labelled(document.lines, target):
            # A contents entry that links to a heading without its Item number.
            add(target, _PAGE_REFERENCE.sub("", title), readings, 0.2)
    ordered = sorted(best.values(), key=lambda candidate: (candidate.line, candidate.order))
    return _without_contents_page(ordered, offsets)


def _is_labelled(lines: list[Line], index: int) -> bool:
    return any(_ITEM_LINE.match(line.text) for line in lines[index : index + 3])


def _next_text(lines: list[Line], index: int) -> str:
    return next((line.text for line in lines[index + 1 : index + 3] if line.text), "")


def _readings(
    number: str, title: str, part: str, vocabulary: Mapping[str, str]
) -> list[tuple[str, float]]:
    """Say which Items a heading could be, judging its title before its number.

    Filers misnumber Items, and a 10-Q uses the same numbers in both of its parts.
    """
    lowered = title.lower().replace("’", "'")
    if _REFERENCE.search(lowered):
        return []
    readings = []
    for id_, expected in vocabulary.items():
        overlap = max(
            _overlap(lowered, title) for title in (expected, *_FORMER_TITLES.get(id_, ()))
        )
        id_part, _, id_number = id_.rpartition("-")
        if id_number == number:
            if any(word in lowered for word in ("reserved", "removed", "omitted")):
                overlap = max(overlap, 0.6)
            readings.append((id_, 0.4 + overlap + (0.1 if id_part == part else 0.0)))
        elif overlap >= 0.75:
            readings.append((id_, overlap - 0.1))
    best = max((score for _, score in readings), default=0.0)
    return [reading for reading in readings if reading[1] > best - 0.5]


def _overlap(found: str, expected: str) -> float:
    """Return how much of the expected title is there, less for text that runs on as prose."""
    words = set(_WORD.findall(expected.lower())) - _STOP_WORDS
    heading = set(_WORD.findall(found)[: len(words) + 12])
    prose = 0.3 if len(found) > max(200, 2.5 * len(expected)) else 0.0
    return len(words & heading) / len(words) - prose


def _without_contents_page(candidates: list[_Candidate], offsets: list[int]) -> list[_Candidate]:
    """Drop runs of closely packed Items that are nearly all listed again further on."""
    last_seen = {candidate.id: candidate.line for candidate in candidates}
    likeliest: dict[int, _Candidate] = {}
    for candidate in candidates:
        known = likeliest.get(candidate.line)
        if known is None or candidate.score > known.score:
            likeliest[candidate.line] = candidate
    kept: list[_Candidate] = []
    run: list[_Candidate] = []
    for candidate in candidates:
        if run and candidate.line != run[-1].line:
            before, here = likeliest[run[-1].line], likeliest[candidate.line]
            if here.order < before.order or here.offset - before.offset > _LISTED_WITHIN:
                kept += _headings_in(run, last_seen, offsets)
                run = []
        run.append(candidate)
    return kept + _headings_in(run, last_seen, offsets)


def _headings_in(
    run: list[_Candidate], last_seen: Mapping[str, int], offsets: list[int]
) -> list[_Candidate]:
    """Return a run as it is, or what a contents page still tells about unlabelled headings."""
    lines = {candidate.line for candidate in run}
    end = max(lines, default=0)
    repeated = {candidate.line for candidate in run if last_seen[candidate.id] > end}
    if len(lines) < _MIN_LISTED or len(repeated) < 0.5 * len(lines):
        return run
    first = run[0]
    if first.line in repeated or end + 1 >= len(offsets):
        return []
    # The first Item has no heading of its own, so it starts where the contents page ends.
    return [replace(first, line=end + 1, offset=offsets[end + 1])]


def _best_sequence(candidates: list[_Candidate], end: int) -> list[_Candidate]:
    """Pick the in-order chain with the best headings and the most text between them."""
    best: list[tuple[float, int | None]] = [(0.0, None)] * len(candidates)
    for i in range(len(candidates) - 1, -1, -1):
        this = candidates[i]
        value, following = this.score + _reward(end - this.offset), None
        for j in range(i + 1, len(candidates)):
            if candidates[j].order > this.order:
                total = this.score + _reward(candidates[j].offset - this.offset) + best[j][0]
                if total > value:
                    value, following = total, j
        best[i] = (value, following)
    if not candidates:
        return []
    position: int | None = max(range(len(candidates)), key=lambda i: (best[i][0], -i))
    chain = []
    while position is not None:
        chain.append(candidates[position])
        position = best[position][1]
    return chain


def _reward(gap: int) -> float:
    return min(gap, _LONG_SECTION) / _LONG_SECTION


def _spans(chosen: list[_Candidate], end: int) -> list[Section]:
    bounds = [*(candidate.offset for candidate in chosen), end]
    sections = [
        Section(candidate.id, candidate.title[:200], start, stop, "item_heading")
        for candidate, start, stop in zip(chosen, bounds, bounds[1:], strict=False)
    ]
    if bounds[0] > 0 and chosen:
        front = Section("front", "Everything before the first Item", 0, bounds[0], "item_heading")
        sections.insert(0, front)
    return sections


def _whole(end: int) -> Section:
    return Section("all", "Whole document", 0, end, "whole_document")


def _from_contents_links(
    document: TextDocument, offsets: list[int], end: int, vocabulary: Mapping[str, str]
) -> list[Section]:
    """Use the contents page's own links, for filers who do not print Item headings."""
    entries: dict[int, str] = {}
    for line in document.lines:
        target = document.anchors.get(line.link_target or "")
        title = _PAGE_REFERENCE.sub("", line.text)
        if target is not None and target < len(offsets) and len(title) > 2:
            entries.setdefault(target, title)
    if len(entries) < _MIN_ITEMS:
        return [_whole(end)]
    starts = sorted(entries)
    used: set[str] = set()
    sections = []
    if offsets[starts[0]] > 0:
        front = Section(
            "front", "Everything before the first", 0, offsets[starts[0]], "contents_link"
        )
        sections.append(front)
    for number, (first, following) in enumerate(zip(starts, [*starts[1:], None], strict=True), 1):
        title = entries[first]
        id_ = _matching_item(title, vocabulary, used) or f"s{number}"
        used.add(id_)
        stop = end if following is None else offsets[following]
        sections.append(Section(id_, title[:200], offsets[first], stop, "contents_link"))
    return sections


def _matching_item(title: str, vocabulary: Mapping[str, str], used: set[str]) -> str | None:
    words = set(_WORD.findall(title.lower())) - _STOP_WORDS - {"item"}
    for id_, expected in vocabulary.items():
        wanted = set(_WORD.findall(expected.lower())) - _STOP_WORDS
        if id_ not in used and words and len(words & wanted) / len(words | wanted) >= 0.6:
            return id_
    return None
