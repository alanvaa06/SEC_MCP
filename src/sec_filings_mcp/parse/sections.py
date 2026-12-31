"""Finding the sections of a filing.

A 10-K names each Item at least twice: on the contents page and at the heading, and often again
as a cross-reference in the prose or in a running header. Candidates are therefore scored, and
the best-scoring sequence that follows the form's own order wins. Documents without Items fall
back to the links of their contents page.
"""

import re
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Self

from sec_filings_mcp.parse.text import Line, TextDocument


@dataclass(frozen=True, slots=True)
class Section:
    """A named span of a document's text."""

    id: str
    title: str
    start: int
    end: int
    through: str | None = None
    """The last of the sections listed after this one that are parts of it."""
    also: tuple[str, ...] = ()
    """Other Items its heading covers, as in `Items 7 and 7A`."""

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
SHAREHOLDER_REPORT: Mapping[str, str] = {id_: ANNUAL[id_] for id_ in ("7", "8")}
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
    # The numbers used until August 2004.
    "1": "Changes in Control of Registrant",
    "2": "Acquisition or Disposition of Assets",
    "3": "Bankruptcy or Receivership",
    "4": "Changes in Registrant's Certifying Accountant",
    "5": "Other Events and Regulation FD Disclosure",
    "6": "Resignations of Registrant's Directors",
    "7": "Financial Statements, Pro Forma Financial Information and Exhibits",
    "8": "Change in Fiscal Year",
    "9": "Regulation FD Disclosure",
    "10": "Amendments to the Registrant's Code of Ethics",
    "11": "Temporary Suspension of Trading Under Employee Benefit Plans",
    "12": "Results of Operations and Financial Condition",
}
_VOTE = "Submission of Matters to a Vote of Security Holders"
_OTHER_TITLES: Mapping[str, tuple[str, ...]] = {
    "4": (_VOTE,),
    "7": ("Management Discussion", "Financial Review"),
    "8": ("Consolidated Financial Statements", "Audited Financial Statements"),
    "10": ("Directors and Executive Officers of the Registrant",),
    "13": ("Certain Relationships and Related Transactions",),
    "II-2": ("Changes in Securities and Use of Proceeds",),
    "II-4": (_VOTE,),
}

_ITEM_LINE = re.compile(
    r"^\W*(?:PART\s+(?:I{1,3}|IV)\b[\s.,:|\-–—]*)?"
    r"ITEMS?[\s|\-–—]*(?P<number>\d{1,2}(?:\.\d{2})?|l(?=[.\s]))[\s|]*(?:\(?(?P<letter>[A-K])\)?(?![A-Za-z']))?"
    r"(?:\s*\(T\))?(?P<others>(?:[\s.]*(?:,|and|&|through|[-–])\s*(?:Items?\s*)?\d{1,2}[A-C]?"
    r"(?!\d|\.\d))*)"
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

_PAGE_REFERENCE = re.compile(
    r"(?:^|[\s|.,]|(?<=\d)[-–])(?:[A-Z]-?)?[\divx]+$|\|\s*(?:\d+[A-C]|[IVX]+)$"
)
_PAGES = re.compile(r"(?:[A-Z]-?)?\d{1,3}(?:\s*[-–,]\s*(?:[A-Z]-?)?\d{1,3})*|[ivx]+")
_PAGE_WORD = re.compile(r"\s*\|?\s*Pages?$", re.I)
_DISCUSSION = re.compile(
    r"[^\w\"“]*(?:combined\s+)?management(?:['’]s)?\s+discussion(?:\s+(?:and|&)\s+analysis)?"
    r"(?:\s+of\s+.{0,120})?|financial review",
    re.I,
)
_KINDS = tuple(
    re.compile(names)
    for names in ("income|operations|earnings|profit|loss", "balance|position|condition", "cash")
)
_REPORTS = re.compile(
    r"\W*(?:(?:index to|audited|condensed|unaudited)\s+)*(?:consolidated\s+)?financial statements"
    r"(?: and (?:supplementary data|notes))?\W*"
    r"|\W*reports? of (?:independent registered|independent auditor|management).{0,80}"
    r"|\W*management['’]s (?:annual )?(?:report on|responsibility for).{0,100}",
    re.I,
)
_STATEMENT = re.compile(
    r"(?:.{0,90}\bsubsidiaries\s+)?"
    r"(?:\(?(?:condensed|unaudited|interim|consolidated)\)?\s+)*"
    r"(?:(?:income |cash flow )?statements?|balance sheets?)"
    r"(?:\s+(?:of|in|\(|as|at|–|-|—)\b(?!.*\b(?:analysis|highlights)\b).{0,80}|\W{0,3})"
    r"(?<![.;])",
    re.I,
)

_LONG_SECTION = 1_500
_LONGEST_TITLE = 400
_LABEL = 10  # Characters of `Item 1C.`, or of a note's letter.
_LONGEST_HEADING = 240
_THREE_STATEMENTS = 30_000
_LONG_STATEMENT = 15_000
_LONG_STATEMENTS = 6_000
_LONG_REPORT = 40_000
_LEAST_LIKENESS = 0.6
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
    also: str = ""


def find_sections(document: TextDocument, form: str) -> list[Section]:
    """Divide a document into the sections its form defines, or its contents page lists."""
    offsets = document.offsets()
    end = len(document.text)
    vocabulary = vocabulary_of(form)
    if vocabulary is None:
        return _from_contents_links(document, offsets, end, {})
    if vocabulary is SHAREHOLDER_REPORT:
        sections = _from_contents_links(document, offsets, end, vocabulary)
        return _with_main_parts(document, offsets, sections, vocabulary)
    chosen = _best_sequence(_item_candidates(document, offsets, vocabulary), end)
    sections = _spans(chosen, end, vocabulary)
    if vocabulary is CURRENT_REPORT:
        return sections or [_whole(end)]
    if len(chosen) < _MIN_ITEMS or _is_only_an_index(sections, end):
        linked = _from_contents_links(document, offsets, end, vocabulary)
        if len(linked) > 1 or not sections:
            sections = linked
    return _with_main_parts(document, offsets, sections, vocabulary)


def _is_only_an_index(sections: list[Section], end: int) -> bool:
    """Tell a cross-reference table at the end of a long report from real headings."""
    lengths = sorted(section.length for section in sections[1:])
    return end > 100_000 and sum(lengths[:-1]) < 0.05 * end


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
    if base.startswith("EX-13"):
        return SHAREHOLDER_REPORT
    return None


def _item_candidates(
    document: TextDocument, offsets: list[int], vocabulary: Mapping[str, str]
) -> list[_Candidate]:
    order = {id_: index for index, id_ in enumerate(vocabulary)}
    best: dict[tuple[int, str], _Candidate] = {}

    def add(
        line: int, title: str, also: str, readings: list[tuple[str, float]], bonus: float
    ) -> None:
        for id_, score in readings:
            known = best.get((line, id_))
            if score + bonus > (known.score if known else 0.0):
                best[line, id_] = _Candidate(
                    line, offsets[line], id_, order[id_], title, score + bonus, also
                )

    part = "I"
    for index, line in enumerate(document.lines):
        if heading := _PART_LINE.match(line.text):
            part = heading.group(1).upper()
        match = _ITEM_LINE.match(line.text)
        if match is None:
            continue
        number = match["number"].lower().replace("l", "1") + (match["letter"] or "").upper()
        title = match["title"].strip(" |.") or _next_text(document.lines, index)
        readings = _readings(number, title, part, vocabulary)
        target = document.anchors.get(line.link_target or "", index)
        if target < index and not line.bold and _is_heading(document, target):
            continue  # An entry of a list of links that follows the text.
        if target <= index:
            add(index, title, match["others"], readings, 0.2 * line.bold)
        elif index < target < len(offsets) and not _is_labelled(document.lines, target):
            # A contents entry that links to a heading without its Item number.
            add(target, _without_page(title), match["others"], readings, 0.2)
    ordered = sorted(best.values(), key=lambda candidate: (candidate.line, candidate.order))
    return _without_contents_page(ordered, offsets)


def _without_page(title: str) -> str:
    """Drop the pages a contents entry ends with: `Risk Factors | 14, 30-51`."""
    title = title[:_LONGEST_TITLE].rstrip(" |.,-–")
    while shorter := _PAGE_REFERENCE.search(title):
        title = title[: shorter.start()].rstrip(" |.,-–")
    return title


def _is_labelled(lines: list[Line], index: int) -> bool:
    return any(_ITEM_LINE.match(line.text) for line in lines[index : index + 3])


def _is_heading(document: TextDocument, index: int) -> bool:
    """Tell an Item's own heading, near a line, from its entry in a contents page."""
    return any(
        _ITEM_LINE.match(line.text) is not None
        and document.anchors.get(line.link_target or "", 0) <= at
        for at, line in enumerate(document.lines[index : index + 3], index)
    )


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
    for id_ in vocabulary:
        overlap = max(_overlap(lowered, title) for title in _titles(id_, vocabulary))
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
    """Pick the in-order chain with the best headings and the most text between them.

    Beyond a certain length text earns nothing more. So of the headings that are further on than
    that, only the best one of each Item can follow.
    """
    best: list[tuple[float, int | None]] = [(0.0, None)] * len(candidates)
    far: dict[int, int] = {}
    near_until = len(candidates)
    for i in range(len(candidates) - 1, -1, -1):
        this = candidates[i]
        while near_until > i + 1 and (
            candidates[near_until - 1].offset - this.offset >= _LONG_SECTION
        ):
            near_until -= 1
            known = far.get(candidates[near_until].order)
            if known is None or best[near_until][0] >= best[known][0]:
                far[candidates[near_until].order] = near_until
        value, following = this.score + _reward(end - this.offset), None
        for j in (*range(i + 1, near_until), *sorted(far.values())):
            if candidates[j].order > this.order and candidates[j].line > this.line:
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


def _spans(chosen: list[_Candidate], end: int, vocabulary: Mapping[str, str]) -> list[Section]:
    bounds = [*(candidate.offset for candidate in chosen), end]
    sections = [
        Section(
            candidate.id,
            candidate.title[:200],
            start,
            stop,
            also=tuple(_also(candidate, vocabulary)) if candidate.also else (),
        )
        for candidate, start, stop in zip(chosen, bounds, bounds[1:], strict=False)
    ]
    if bounds[0] > 0 and chosen:
        front = Section("front", "Everything before the first Item", 0, bounds[0])
        sections.insert(0, front)
    return sections


def _also(candidate: _Candidate, vocabulary: Mapping[str, str]) -> Iterator[str]:
    """List the other Items of a heading such as `Items 7 and 7A` or `Items 10 through 14`."""
    part, dash, _ = candidate.id.rpartition("-")
    numbers = re.findall(r"\d{1,2}[A-C]?", candidate.also.upper())
    last = f"{part}{dash}{numbers[-1]}"
    is_range = re.search(r"through|[-–]", candidate.also, re.I) and last in vocabulary
    for order, id_ in enumerate(vocabulary):
        within = candidate.order < order <= list(vocabulary).index(last) if is_range else False
        if within or (id_ != candidate.id and id_ in {f"{part}{dash}{n}" for n in numbers}):
            yield id_


def _whole(end: int) -> Section:
    return Section("all", "Whole document", 0, end)


def _from_contents_links(
    document: TextDocument, offsets: list[int], end: int, vocabulary: Mapping[str, str]
) -> list[Section]:
    """Use the contents page's own links, for filers who do not print Item headings."""
    entries: dict[int, str] = {}
    indexed: dict[str, tuple[int, str]] = {}
    item, item_title = "", ""
    linking = [line.text.split(" | ") for line in document.lines if line.links]
    page_first = 2 * sum(bool(_PAGES.fullmatch(cells[0])) for cells in linking) > len(linking)
    for line in document.lines:
        for words, link in _contents_entries(line, page_first=page_first):
            target = document.anchors.get(link, len(offsets))
            title = _PAGE_WORD.sub("", words)
            entry = _ITEM_LINE.match(title)
            if entry and vocabulary:
                item = entry["number"] + (entry["letter"] or "").upper()
                item_title = title = entry["title"].strip(" |.:") or title
            elif title == words:
                item = ""
            if target >= len(offsets):
                continue
            if item in vocabulary:
                # A cross-reference index: the first page of an Item may be on any of its rows.
                indexed[item] = min(indexed.get(item, (target, item_title)), (target, item_title))
            elif len(title) > 2 and not _PART_LINE.fullmatch(title):
                entries.setdefault(target, title)
    ids = _identified(entries, indexed, vocabulary)
    if len(entries) < _MIN_ITEMS:
        return [_whole(end)]
    starts = sorted(entries)
    sections = []
    if offsets[starts[0]] > 0:
        sections.append(Section("front", "Everything before the first", 0, offsets[starts[0]]))
    for number, (first, following) in enumerate(zip(starts, [*starts[1:], None], strict=True), 1):
        stop = end if following is None else offsets[following]
        id_ = ids.get(first) or f"s{number}"
        sections.append(Section(id_, entries[first][:200], offsets[first], stop))
    return sections


def _contents_entries(line: Line, *, page_first: bool) -> list[tuple[str, str]]:
    """Return each title in a line of contents and where it links, or nothing if it does not.

    Two entries may share a line, side by side, and the link may be on the page number alone.
    """
    if not line.links:
        return [(_without_page(line.text), "")]
    cells = line.text.split(" | ")
    links = list(line.links)
    entries: list[tuple[str, str]] = []
    titles: list[str] = []
    linked: Counter[str] = Counter()

    def close() -> None:
        title = _without_page(" | ".join(titles))
        # A few linked words of many are a reference in the prose, not an entry.
        clear = (target for target, count in linked.most_common(1) if 2 * count > len(title))
        entries.append((title, next(clear, "")))
        titles.clear()
        linked.clear()

    for cell in cells:
        in_index = re.match(r"Pages? (?=.)", cell)
        is_page = bool(_PAGES.fullmatch(cell[in_index.end() if in_index else 0 :]))
        mine: Counter[str] = Counter()
        while links and links[0][1] in cell:
            target, words = links.pop(0)
            mine[target] += _LONGEST_TITLE if is_page else len(words)
        another = mine and not is_page and not mine.keys() & linked.keys()
        if titles and ((is_page and page_first) or (another and len(titles[-1]) > _LABEL)):
            close()
        linked.update(mine)
        if not is_page:
            titles.append(cell)
        elif titles and not page_first:
            close()
            if in_index:
                entries[-1] = (f"{entries[-1][0]} | Pages", entries[-1][1])
    if titles:
        close()
    return entries


def _identified(
    entries: dict[int, str], indexed: Mapping[str, tuple[int, str]], vocabulary: Mapping[str, str]
) -> dict[int, str]:
    """Say which contents entries are Items, by their titles first and then by the index."""
    likely = sorted(
        ((-score, start, id_) for start, title in entries.items() for id_ in vocabulary
         if (score := _likeness(title, id_, vocabulary)) >= _LEAST_LIKENESS)
    )  # fmt: skip
    ids: dict[int, str] = {}
    for _, start, id_ in likely:
        if start not in ids and id_ not in ids.values():
            ids[start] = id_
    discussion = next((start for start, id_ in ids.items() if id_ in {"7", "I-2"}), None)
    if discussion is not None and "8" in vocabulary and "8" not in ids.values():
        after = (s for s in sorted(entries) if s > discussion and _REPORTS.fullmatch(entries[s]))
        if (statements := next(after, None)) is not None:
            ids[statements] = "8"
    for id_, (start, title) in indexed.items():
        if start not in ids and id_ not in ids.values():
            ids[start] = id_
            entries.setdefault(start, title)
    return ids


def _titles(id_: str, vocabulary: Mapping[str, str]) -> tuple[str, ...]:
    """Return the titles an Item goes by."""
    others = _OTHER_TITLES.get(id_, ()) if vocabulary[id_] == ANNUAL.get(id_) else ()
    return (vocabulary[id_], *others)


def _likeness(title: str, id_: str, vocabulary: Mapping[str, str]) -> float:
    """Return how alike a title and an Item's own are, by the words in both."""
    if title.lower().startswith("note"):
        return 0.0
    alike = 0.0
    for cells in {title, title.partition(" | ")[0]}:
        words = set(_WORD.findall(cells.lower())) - _STOP_WORDS - {"item"}
        for expected in _titles(id_, vocabulary):
            wanted = set(_WORD.findall(expected.lower())) - _STOP_WORDS
            alike = max(alike, len(words & wanted) / len(words | wanted))
    # "Other information" is what many a heading is about.
    return alike if id_ not in {"9B", "II-5"} or alike == 1 else 0.0


def _with_main_parts(
    document: TextDocument,
    offsets: list[int],
    sections: list[Section],
    vocabulary: Mapping[str, str],
) -> list[Section]:
    """Give the discussion and the financial statements their whole text.

    Their Items may hold only a title, with the text under subtitles, or only refer to other
    pages of the document, often the last ones.
    """
    discussion, statements = "7", "8"
    if vocabulary is QUARTERLY:
        discussion, statements = "I-2", "I-1"
    elif vocabulary is FOREIGN_ANNUAL:
        discussion, statements = "5", "18"
    roles = (discussion, statements)
    sections = [
        _with_subtitles(sections, position, vocabulary)
        if section.id in {"1", *roles} and vocabulary is not FOREIGN_ANNUAL
        else section
        for position, section in enumerate(sections)
    ]
    fewest = {discussion: _LONG_SECTION, statements: _LONG_STATEMENTS}
    pointers = {
        s.id: s
        for s in sections
        if s.length < fewest.get(s.id, 0)
        or (s.id == discussion and _likeness(s.title, s.id, vocabulary) < _LEAST_LIKENESS)
    }
    missing = {role for role in roles if role in pointers or all(s.id != role for s in sections)}
    headings = _Headings.of(document, offsets)
    after = pointers[discussion].end if discussion in pointers else 0
    found: dict[str, int | None] = {}
    if statements in missing:
        # The selected data before the discussion has the same names as the statements.
        real = next((s for s in sections if s.id == discussion and discussion not in missing), None)
        found[statements] = headings.statements(sections, real.start if real else after)
        if found[statements] is None:
            earlier = headings.statements(sections, 0)
            is_audited = statements == "8" and earlier in headings.reports
            found[statements] = earlier if not real or is_audited else None
    if discussion in missing:
        found[discussion] = headings.discussion(after) or headings.discussion(0)
    starts = {id_: start for id_, start in found.items() if start is not None}
    kept = [s for s in sections if s.id not in starts]
    named = [s.start for s in kept if not _is_unnamed(s)]
    for id_, start in starts.items():
        stop = min(
            (other for other in [*named, *starts.values()] if other > start),
            default=sections[-1].end,
        )
        inside = [s.id for s in kept if start <= s.start < stop]
        kept = [replace(s, end=start) if s.start < start < s.end else s for s in kept]
        also = next((s.also for s in sections if s.id == id_), ())
        through = inside[-1] if inside else None
        kept.append(Section(id_, vocabulary[id_], start, stop, through, also))
    return sorted((s for s in kept if s.length), key=lambda section: (section.start, -section.end))


@dataclass(frozen=True, slots=True)
class _Headings:
    """Where the lines are that may open the main parts of a report."""

    discussions: list[int]
    reports: list[int]
    statement_names: list[tuple[int, str]]
    """The headings that name a financial statement, and which."""

    @classmethod
    def of(cls, document: TextDocument, offsets: list[int]) -> Self:
        """Find them, leaving out the entries of a contents page."""
        headings = cls([], [], [])
        for index, line in enumerate(document.lines):
            if (
                len(line.text) > _LONGEST_HEADING
                or "...." in line.text  # Up to the page number, in a contents page.
                or document.anchors.get(line.link_target or "", 0) > index
            ):
                continue
            if _DISCUSSION.fullmatch(line.text):
                headings.discussions.append(offsets[index])
            elif _REPORTS.fullmatch(line.text):
                headings.reports.append(offsets[index])
            elif _STATEMENT.fullmatch(line.text):
                headings.statement_names.append((offsets[index], line.text.lower()))
        return headings

    def discussion(self, after: int) -> int | None:
        """Return where management's discussion starts, past the Item that refers to it."""
        others = [*self.reports, *(start for start, _ in self.statement_names)]
        for start in self.discussions:
            listed = any(start < other < start + _LONG_SECTION for other in others)
            if start >= after and not listed:
                return start
        return None

    def statements(self, sections: list[Section], after: int) -> int | None:
        """Return where the statements follow each other, or the reports on them before."""
        named = [name for name in self.statement_names if name[0] > after]
        for names in ([name for name in named if "consolidated" in name[1]], named):
            for (start, name), (second, _) in pairwise(names):
                if not start + _LISTED_WITHIN < second < start + _LONG_STATEMENT:
                    continue  # The names in an index, or the last of them.
                together = [name] + [
                    other
                    for place, other in names
                    if start + _LISTED_WITHIN < place < start + _THREE_STATEMENTS
                ]
                kinds = sum(any(kind.search(name) for name in together) for kind in _KINDS)
                if len(together) > 2 and kinds > 1:
                    before = (s.start for s in sections if s.start <= start and not _is_unnamed(s))
                    floor = max(max(before, default=0), start - _LONG_REPORT)
                    return next((place for place in self.reports if floor <= place < start), start)
        return None


def _is_unnamed(section: Section) -> bool:
    return section.id.startswith("s")


def _with_subtitles(
    sections: list[Section], position: int, vocabulary: Mapping[str, str]
) -> Section:
    """Extend an Item that is little more than a title over the parts that follow it."""

    def is_part(other: Section) -> bool:
        if other.id in {"I-1", "I-2", "7", "8"}:
            return False
        return (
            _is_unnamed(other)
            or other.id == "6"  # Selected financial data was often in the discussion.
            or _likeness(other.title, other.id, vocabulary) < _LEAST_LIKENESS
        )

    section = sections[position]
    following = position + 1
    if any(_is_unnamed(other) for other in sections):
        while following < len(sections) and is_part(sections[following]):
            following += 1
    last = sections[following - 1]
    return replace(section, end=last.end, through=last.id) if last is not section else section
