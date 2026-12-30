"""Rendering documents, finding their sections, passages and changes."""

from itertools import pairwise

import pytest

from sec_filings_mcp.parse.forms import edgar_forms, is_form
from sec_filings_mcp.parse.passages import compare, find_passages
from sec_filings_mcp.parse.sections import find_sections
from sec_filings_mcp.parse.submission import split_submission
from sec_filings_mcp.parse.text import render
from sec_filings_mcp.parse.xml_text import render_xml


def test_cells_that_belong_together_are_joined() -> None:
    """Filers put currency signs, parentheses and percent signs in cells of their own."""
    page = b"""<html><table>
    <tr><td>Net sales</td><td>$</td><td>416,161</td><td></td><td>(1.5</td><td>)%</td></tr>
    <tr><td>Cost</td><td>$</td><td>(220,960</td><td>)</td><td>2</td><td>%</td></tr></table></html>"""
    assert render(page).text == "Net sales | $416,161 | (1.5)%\nCost | $(220,960) | 2%"


def test_only_visible_text_is_kept() -> None:
    page = b"""<html><head><title>t</title><style>p {}</style></head><body>
    <div style="display: none">hidden facts</div><script>alert(1)</script>
    <p>Net&nbsp;sales <b>rose</b>.</p><p>a<br>b</p></body></html>"""
    assert render(page).text == "Net sales rose.\na\nb"


def test_the_header_edgar_adds_is_not_part_of_the_document() -> None:
    page = (
        b"<DOCUMENT>\n<TYPE>EX-99.1\n<SEQUENCE>2\n<FILENAME>a.htm\n<TEXT>\n<html><p>Hi</p></html>"
    )
    assert render(page).text == "Hi"


@pytest.mark.parametrize("encoding", ["utf-8", "windows-1252"])
def test_quotes_survive_whatever_the_encoding(encoding: str) -> None:
    page = "<p>Registrant\u2019s \u201cmoat\u201d</p>".encode(encoding)
    assert render(page).text == "Registrant\u2019s \u201cmoat\u201d"


def annual_report() -> bytes:
    """Build a small 10-K that also names Items in its contents page and in its prose."""
    items = {
        "1.": "Business",
        "1A.": "Risk Factors",
        "2.": "Properties",
        "3.": "Legal Proceedings",
        "7.": "Management\u2019s Discussion and Analysis of Financial Condition",
        "8.": "Financial Statements and Supplementary Data",
    }
    contents = "".join(
        f"<tr><td>Item {number}</td><td>{title}</td><td>{page}</td></tr>"
        for page, (number, title) in enumerate(items.items(), 3)
    )
    body = "".join(
        f"<p>Item {number} {title}</p><p>{'Words about it. ' * 80}</p>"
        "<p>See Item 7 of this report and Item 1A, Risk Factors.</p>"
        for number, title in items.items()
    )
    return f"<h1>ANNUAL REPORT</h1><table>{contents}</table>{body}".encode()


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


TEXT = (
    "First paragraph about tariffs on goods.\n"
    "Second line about supply.\n"
    "Third: Tariffs and trade tariffs."
)


def test_passages_say_where_they_are() -> None:
    passages, terms = find_passages(TEXT, "tariffs", width=60)
    assert terms == 1
    assert [(p.offset, p.text) for p in passages] == [
        (0, "First paragraph about tariffs on goods."),
        (66, "Third: Tariffs and trade tariffs."),
    ]
    assert all(TEXT[p.offset :].startswith(p.text) for p in passages)


def test_passages_with_more_of_the_terms_come_first() -> None:
    text = "Supply is fine.\n" + "Filler.\n" * 100 + "Supply of chips is short."
    passages, terms = find_passages(text, 'supply "chips is"', width=400)
    assert terms == 2
    assert passages[0].text == "Supply of chips is short."


def test_a_long_line_gives_no_repeated_passage() -> None:
    text = "tariffs " + "x " * 180 + "tariffs " + "y " * 100 + "tariffs"
    passages, _ = find_passages(text, "tariffs", width=700)
    assert len(passages) == 1


@pytest.mark.parametrize("query", ["", "...", '""'])
def test_a_query_without_words_finds_nothing(query: str) -> None:
    assert find_passages(TEXT, query, width=60) == ([], 0)


def test_compare_shows_rewording_in_place() -> None:
    before = (
        "Same text here that stays.\n"
        "We sell phones in ten countries of the world.\n"
        "Gone paragraph entirely about pandas and bears."
    )
    after = (
        "Same text here that stays.\n"
        "We sell phones in twelve countries of the world.\n"
        "New paragraph on quantum computers and rockets."
    )
    changes, similarity = compare(before, after)
    assert {change.kind: change.text for change in changes} == {
        "reworded": "We sell phones in [-ten-] {+twelve+} countries of the world.",
        "added": "New paragraph on quantum computers and rockets.",
        "removed": "Gone paragraph entirely about pandas and bears.",
    }
    assert 0.5 < similarity < 1


def test_a_moved_paragraph_is_not_a_change() -> None:
    before = "One paragraph of text.\nAnother paragraph of text."
    after = "Another paragraph of text.\nOne paragraph of text."
    assert compare(before, after) == ([], 1.0)


def test_forms_people_ask_for_become_edgar_forms() -> None:
    assert edgar_forms(["13D", "13f", "s-1"]) == (
        "SCHEDULE 13D", "SC 13D", "13F-HR", "13F-NT", "S-1",
    )  # fmt: skip
    assert is_form("10-K/A", ("10-K",))
    assert not is_form("10-K", ("10-K/A",))
    assert not is_form("10-KT", ("10-K",))


def test_split_submission() -> None:
    submission = (
        b"<SEC-DOCUMENT>\n<DOCUMENT>\n<TYPE>10-K\n<SEQUENCE>1\n<FILENAME>a.htm\n<TEXT>\n"
        b"<p>Hi</p>\n</TEXT>\n</DOCUMENT>\n<DOCUMENT>\n<TYPE>EX-101.INS\n<SEQUENCE>2\n"
        b"<FILENAME>a.xml\n<TEXT>\n<XBRL>\n<?xml version='1.0'?><x/>\n</XBRL>\n</TEXT>\n"
        b"</DOCUMENT>\n"
    )
    first, second = split_submission(submission)
    assert (first.type, first.sequence, first.name, first.body) == (
        "10-K",
        1,
        "a.htm",
        b"<p>Hi</p>",
    )
    assert second.body == b"<?xml version='1.0'?><x/>"


def test_xml_forms_read_as_an_outline() -> None:
    body = b"<form><issuer><name>Acme</name><cik>1</cik></issuer><empty/></form>"
    document, _ = render_xml(body)
    assert document.text == "issuer:\n  name: Acme\n  cik: 1"


def test_xml_entities_are_not_expanded() -> None:
    body = b"""<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x><a>&e;</a><b>ok</b></x>"""
    document, _ = render_xml(body)
    assert "root:" not in document.text
    assert "b: ok" in document.text
