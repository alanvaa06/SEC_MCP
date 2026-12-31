"""Rendering documents, finding passages in them, and what changed between two."""

import pytest

from sec_filings_mcp.parse.forms import edgar_forms, is_form
from sec_filings_mcp.parse.passages import compare, find_passages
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


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("$1,234<sup>1</sup> million", "$1,234(1) million"),
        ("Officer<span style='position: relative; top: -3pt'>2, 3</span>", "Officer(2, 3)"),
        ("Total<sup>a</sup><!-- end -->", "Total(a)"),
        ("Total <sup>(1)</sup>", "Total (1)"),
        ("5 x 10<sup>6</sup> cells, 40 m<sup>2</sup>", "5 x 10^6 cells, 40 m2"),
        ("6<sup>7</sup>/<sub>8</sub>% notes due May 1<sup>st</sup>", "6 7/8% notes due May 1st"),
    ],
)
def test_a_raised_mark_is_no_digit_of_the_number_before_it(written: str, read: str) -> None:
    assert render(f"<html><p>{written}</p></html>".encode()).text == read


@pytest.mark.parametrize(
    ("page", "read"),
    [
        (b"<!DOCTYPE html>\n<html", ""),
        (b"<FONT size=2>Revenue rose.</FONT><BR>Costs fell.", "Revenue rose.\nCosts fell."),
        (b"<TABLE><TR><TD>Sales</TD><TD>10</TD></TR></TABLE>", "Sales | 10"),
    ],
)
def test_pages_that_open_in_unusual_ways(page: bytes, read: str) -> None:
    assert render(page).text == read


def test_text_laid_out_with_spaces_keeps_its_lines() -> None:
    page = b"<html><p>Selected  data</p><pre>\nSales   10\nCosts    <b>4</b>\n</pre>after</html>"
    assert render(page).text == "Selected data\nSales   10\nCosts    4\nafter"


def test_the_tags_of_a_text_filing_go_but_not_the_words_beside_them() -> None:
    page = (
        b"<PAGE>    12\n<TABLE>               1994\n<S>                    <C>\nSales &amp; other  "
        b"   10 <F1>\n</TABLE>\n<F1> Restated.\n"
    )
    assert render(page).text == (
        "                      1994\n\nSales & other     10 (1)\n\n(1) Restated."
    )


@pytest.mark.parametrize("encoding", ["utf-8", "windows-1252"])
def test_quotes_survive_whatever_the_encoding(encoding: str) -> None:
    page = "<p>Registrant\u2019s \u201cmoat\u201d</p>".encode(encoding)
    assert render(page).text == "Registrant\u2019s \u201cmoat\u201d"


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


def test_marks_that_look_alike_match() -> None:
    text = "The Company\u2019s year\u2011end review."
    assert find_passages(text, '"company\'s year-end"', width=200)[0]


def test_a_short_word_is_matched_whole() -> None:
    passages, terms = find_passages("The air is fine. AI is new.", "AI OR", width=200)
    assert (len(passages), terms) == (1, 1)
    assert find_passages("The air is fine.", "AI", width=200) == ([], 1)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("Sales changed by 5% in all.", "Sales changed by (5)% in all."),
        ("We owe $5 to the bank.", "We owe \u20ac5 to the bank."),
        ("Competition\nMore to say here.", "More to say here."),
    ],
)
def test_small_changes_that_matter_are_changes(before: str, after: str) -> None:
    assert len(compare(before, after)[0]) == 1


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


SPLIT = (
    "Our supply chain depends on a few foundries in Asia, and any interruption there would delay "
    "shipments to customers for months.",
    "Customers may also cancel or postpone their orders without notice, which could leave us with "
    "excess inventory that we must write down.",
)


@pytest.mark.parametrize(
    "texts", [(" ".join(SPLIT), "\n".join(SPLIT)), ("\n".join(SPLIT), " ".join(SPLIT))]
)
def test_a_paragraph_split_in_two_or_joined_is_not_a_change(texts: tuple[str, str]) -> None:
    assert compare(*texts) == ([], 1.0)


def test_a_paragraph_both_split_and_reworded_is_one_change() -> None:
    after = "\n".join(SPLIT).replace("a few foundries", "two foundries")
    (change,), _ = compare(" ".join(SPLIT), after)
    assert change.kind == "reworded"
    assert "depends on [-a few-] {+two+} foundries" in change.text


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


def test_reads_tags_nested_thousands_deep() -> None:
    """Old filings leave tags open on every line, and each one nests in the last."""
    page = b"<html><body>" + b"<font><b>a</b> " * 3000 + b"</body></html>"
    assert render(page).text.split() == ["a"] * 3000
    form = b"<?xml version='1.0'?><form><part>" + b"<x>" * 2000 + b"y" + b"</x>" * 2000
    assert render_xml(form + b"</part></form>")[0].text.endswith("x: y")
