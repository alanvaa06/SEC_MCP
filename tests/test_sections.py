"""Dividing reports into sections, however their filers mark them."""

from itertools import pairwise

from sec_filings_mcp.parse.sections import Section, find_sections
from sec_filings_mcp.parse.text import render

ITEMS = {
    "1.": "Business",
    "1A.": "Risk Factors",
    "2.": "Properties",
    "3.": "Legal Proceedings",
    "7.": "Management\u2019s Discussion and Analysis of Financial Condition",
    "8.": "Financial Statements and Supplementary Data",
}
PROSE = f"<p>{'Words about it. ' * 120}</p>"


def annual_report() -> bytes:
    """Build a small 10-K that also names Items in its contents page and in its prose."""
    contents = "".join(
        f"<tr><td>Item {number}</td><td>{title}</td><td>{page}</td></tr>"
        for page, (number, title) in enumerate(ITEMS.items(), 3)
    )
    body = "".join(
        f"<p>Item {number} {title}</p>{PROSE}"
        "<p>See Item 7 of this report and Item 1A, Risk Factors.</p>"
        for number, title in ITEMS.items()
    )
    return f"<h1>ANNUAL REPORT</h1><table>{contents}</table>{body}".encode()


def sections_of(page: str, form: str = "10-K") -> tuple[str, dict[str, Section]]:
    """Render a page and return its text and its sections by id."""
    document = render(f"<html><body>{page}</body></html>".encode())
    return document.text, {section.id: section for section in find_sections(document, form)}


def statements(page_break: str = "") -> str:
    """Build the financial statements, a few thousand characters each."""
    names = ("Statements of Income", "Balance Sheets", "Statements of Cash Flows")
    return "".join(f"{page_break}<p>Consolidated {name}</p>{PROSE * 2}" for name in names)


def test_sections_come_from_headings_not_from_mentions() -> None:
    document = render(annual_report())
    sections = {section.id: section for section in find_sections(document, "10-K")}
    assert list(sections) == ["front", "1", "1A", "2", "3", "7", "8"]
    for name, section in sections.items():
        text = document.text[section.start : section.end]
        if name != "front":
            assert text.startswith(f"Item {name}. ")
            assert len(text) > 1000


def test_sections_cover_the_document_without_overlap() -> None:
    document = render(annual_report())
    sections = find_sections(document, "10-K")
    assert sections[0].start == 0
    assert sections[-1].end == len(document.text)
    for before, after in pairwise(sections):
        assert before.end == after.start


def test_one_heading_may_cover_several_items() -> None:
    page = "".join(
        f"<p>{title}</p>{PROSE}"
        for title in (
            "Items 1 and 2. Business and Properties",
            "Item 3. Legal Proceedings",
            "Items 7. and 7A. Management\u2019s Discussion and Analysis and Market Risk",
            "Item 8. Financial Statements and Supplementary Data",
            "Items 10 through 14. Directors, Compensation, Ownership and Fees",
        )
    )
    _, sections = sections_of(page)
    assert sections["1"].also == ("2",)
    assert sections["7"].also == ("7A",)
    assert sections["10"].also == ("11", "12", "13", "14")


def test_a_header_on_every_page_does_not_start_an_item() -> None:
    page_break = '<hr style="page-break-after: always">'
    pages = [
        f"{page_break}<p>PART II</p><p>Item 7</p><p>{word} part of the discussion.</p>{PROSE}"
        for word in ("Second", "Third", "Fourth", "Fifth", "Sixth", "Seventh")
    ]
    page = (
        f"<p>Item 1. Business</p>{PROSE}<p>Item 1A. Risk Factors</p>{PROSE}{page_break}"
        f"<p>PART II</p><p>Item 7. {ITEMS['7.']}</p><p>First part.</p>{PROSE}{''.join(pages)}"
        f"{page_break}<p>PART II</p><p>Item 8. {ITEMS['8.']}</p>{PROSE}"
    )
    text, sections = sections_of(page)
    assert "First part." in text[sections["7"].start : sections["7"].end]
    assert "Seventh part" in text[sections["7"].start : sections["7"].end]


def test_a_heading_between_two_page_breaks_is_kept() -> None:
    page_break = '<hr style="page-break-after: always">'
    pages = "".join(f"{page_break}<p>Item 7</p><p>Part {n}.</p>{PROSE}" for n in range(6))
    page = (
        f"<p>Item 1. Business</p>{PROSE}{page_break}{page_break}<p>(Continued)</p>{page_break}"
        f"<p>Item 7. {ITEMS['7.']}</p><p>First part.</p>{PROSE}{pages}"
        f"{page_break}<p>Page left blank.</p>{page_break}<p>Item 8. {ITEMS['8.']}</p>{PROSE}"
    )
    text, sections = sections_of(page)
    assert list(sections) == ["1", "7", "8"]
    assert "First part." in text[sections["7"].start : sections["7"].end]


def test_links_listed_after_the_text_are_not_its_headings() -> None:
    last = ("Directors, Executive Officers and Corporate Governance", "Executive Compensation",
            "Security Ownership", "Certain Relationships", "Principal Accountant Fees")  # fmt: skip
    items = [*ITEMS.items(), *((f"{n}.", title) for n, title in enumerate(last, 10))]
    short = "<p>See the proxy statement.</p>"
    body = "".join(
        f"<p><a name=i{n}>Item {number} {title}</a></p>{short if title in last else PROSE}"
        for n, (number, title) in enumerate(items)
    )
    links = "".join(
        f"<p><a href=#i{n}>Item {number} {title}</a></p>" for n, (number, title) in enumerate(items)
    )
    text, sections = sections_of(f"{body}<p>QuickLinks</p>{links}")
    for number, title in items:
        heading = f"Item {number} {title}\n"
        assert sections[number.strip(".")].start == text.index(heading)
    # A heading may link back to its entry in the contents page and is still a heading.
    contents = links.replace("<a ", "<a name=c ", 1)
    headings = body.replace("<a name=i0>", "<a name=i0 href=#c>")
    text, sections = sections_of(f"{contents}{headings}")
    assert text[sections["1"].start :].startswith("Item 1. Business\nWords")


def test_a_contents_page_may_have_two_columns_and_link_only_its_page_numbers() -> None:
    rows = [
        ("Overview", "a", "Risk Factors", "d"),
        ("Critical Accounting Policies", "b", "Report of Independent Auditors", "e"),
        ("Management\u2019s Discussion and Analysis", "c", "Legal Actions", "f"),
    ]
    contents = "".join(
        f"<tr><td>{left}</td><td><a href=#{one}>{5}</a></td>"
        f"<td>{right}</td><td><a href=#{two}>{9}</a></td></tr>"
        for left, one, right, two in rows
    )
    body = "".join(f"<p id={name}>Part {name}</p>{PROSE}" for name in "abcdef")
    _, sections = sections_of(f"<table>{contents}</table>{body}", "EX-13")
    assert [section.title for section in sections.values()][1:] == [
        "Overview", "Critical Accounting Policies", "Management\u2019s Discussion and Analysis",
        "Risk Factors", "Report of Independent Auditors", "Legal Actions",
    ]  # fmt: skip
    assert sections["7"].title.startswith("Management")


def test_the_statements_are_found_after_the_last_item() -> None:
    page = (
        f"<p>Item 1. Business</p>{PROSE}<p>Item 7. {ITEMS['7.']}</p>{PROSE}"
        f"<p>Item 8. {ITEMS['8.']}</p><p>See the pages that follow Item 15.</p>"
        f"<p>Item 15. Exhibits</p>{PROSE}"
        f"<p>Report of Independent Registered Public Accounting Firm</p>{PROSE}{statements()}"
    )
    text, sections = sections_of(page)
    found = text[sections["8"].start : sections["8"].end]
    assert found.startswith("Report of Independent")
    assert "Consolidated Statements of Cash Flows" in found
    assert sections["15"].end == sections["8"].start


def test_the_selected_data_is_not_the_statements() -> None:
    page = (
        f"<p>Item 3. Key Information</p>{statements()}<p>Item 4. Information on the Company</p>"
        f"{PROSE}<p>Item 5. Operating and Financial Review and Prospects</p>{PROSE}"
        "<p>Item 18. Financial Statements</p><p>See page F-1.</p><p>Item 19. Exhibits</p>"
        f"<p>None.</p>{statements()}"
    )
    text, sections = sections_of(page, "20-F")
    assert "Cash Flows" in text[sections["3"].start : sections["3"].end]
    assert sections["18"].start > sections["19"].start


def test_the_discussion_may_be_elsewhere_than_its_item() -> None:
    page = (
        f"<p>Item 1. Business</p>{PROSE}"
        f"<p>Item 7. {ITEMS['7.']}</p><p>See page 12.</p><p>Item 8. {ITEMS['8.']}</p>"
        f"<p>See page 30.</p><p>Item 9A. Controls and Procedures</p>{PROSE}"
        f"<p>Management\u2019s Discussion and Analysis</p>{PROSE}{statements()}"
    )
    text, sections = sections_of(page)
    assert text[sections["7"].start :].startswith(
        "Management\u2019s Discussion and Analysis\nWords"
    )
    assert sections["7"].end == sections["8"].start
    assert text[sections["8"].start :].startswith("Consolidated Statements of Income")
