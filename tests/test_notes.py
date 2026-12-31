"""Telling the notes to the financial statements apart, however their filers number them."""

import pytest

from sec_filings_mcp.parse.notes import find_notes
from sec_filings_mcp.parse.sections import Section
from sec_filings_mcp.parse.text import render

TITLES = ("Basis of Presentation", "Revenue", "Income Taxes", "Leases", "Debt", "Legal Matters")
HEADING = "<p><b>Notes to Consolidated Financial Statements</b></p>"
PROSE = f"<p>{'Words about it. ' * 60}</p>"


def notes_of(page: str) -> list[tuple[str, str]]:
    """Render a page and return the id and title of its notes."""
    document = render(f"<html><body>{page}</body></html>".encode())
    return [(note.id, note.title) for note in find_notes(document, ())]


def numbered(style: str, *, tag: str = "b") -> str:
    """Build notes whose headings follow a style such as `Note {n}. {title}`."""
    return "".join(
        f"<p><{tag}>{style.format(n=n, letter=chr(64 + n), title=title)}</{tag}></p>{PROSE}"
        for n, title in enumerate(TITLES, 1)
    )


BY_NUMBER = [(f"note {n}", title) for n, title in enumerate(TITLES, 1)]


@pytest.mark.parametrize(
    "style",
    [
        "Note {n} – {title}",
        "NOTE {n}: {title}",
        "Note {n} | {title}",
        "{n}. {title}",
        "({n}) {title}",
        "{n}{title}",
        "{n} {title}",
    ],
)
def test_notes_are_found_in_every_style(style: str) -> None:
    assert notes_of(HEADING + numbered(style)) == BY_NUMBER


def test_notes_may_have_letters() -> None:
    found = notes_of(HEADING + numbered("NOTE {letter}. {title}"))
    assert found == [(f"note {'ABCDEF'[n]}", title) for n, title in enumerate(TITLES)]


def test_the_contents_page_and_continued_headings_are_no_notes() -> None:
    contents = "".join(
        f"<tr><td>{n}.</td><td>{t}</td><td>{60 + n}</td></tr>" for n, t in enumerate(TITLES, 1)
    )
    repeated = numbered("{n}. {title}").replace(
        PROSE, f"{PROSE}<p><b>3. Income Taxes (continued)</b></p>{PROSE}", 3
    )
    assert notes_of(f"{HEADING}<table>{contents}</table>{HEADING}{repeated}") == BY_NUMBER


def test_the_parts_of_a_note_are_no_notes() -> None:
    parts = "".join(
        f"<p><b>({mark}) {title}</b></p>{PROSE}"
        for marks in ("123456789", "ABCDEFGHI")
        for mark, title in zip(marks, ("Cash", "Goodwill", "Estimates") * 3, strict=True)
    )
    page = HEADING + numbered("{n}. {title}").replace(PROSE, PROSE + parts, 1)
    assert notes_of(page) == BY_NUMBER


def test_other_numbered_lists_are_no_notes() -> None:
    assert notes_of(numbered("{n}. {title}").replace("Basis of Presentation", "Strategy")) == []
    footnotes = "".join(f"<p>({n}) Excludes shares held in trust.</p>" for n in range(1, 9))
    assert notes_of(HEADING + footnotes) == []


def test_a_note_ends_where_the_next_begins() -> None:
    document = render(
        f"<html><body>{HEADING}{numbered('Note {n}. {title}')}</body></html>".encode()
    )
    notes = find_notes(document, ())
    assert document.text[notes[1].start : notes[1].end].startswith("Note 2. Revenue\nWords")
    assert [note.end for note in notes[:-1]] == [note.start for note in notes[1:]]
    assert notes[-1].end == len(document.text)


@pytest.mark.parametrize(
    "what_follows",
    [
        "Report of Independent Registered Public Accounting Firm",
        "SCHEDULE II - VALUATION AND QUALIFYING ACCOUNTS",
        "Signatures",
        "Glossary of Terms and Acronyms",
    ],
)
def test_the_last_note_ends_before_what_follows_the_notes(what_follows: str) -> None:
    body = f"{HEADING}{numbered('Note {n}. {title}')}<p>{what_follows}</p>{PROSE}"
    document = render(f"<html><body>{body}</body></html>".encode())
    last = find_notes(document, ())[-1]
    assert document.text[last.end :].startswith(what_follows)


def test_a_list_among_the_first_items_is_no_notes() -> None:
    # In reports of the nineties the number of a page comes before a line in capitals.
    page = f"{HEADING}{numbered('{n}. {title}')}<p>Item 8</p>"
    document = render(f"<html><body>{page}</body></html>".encode())
    end, middle = len(document.text), document.text.index("Item 8")
    assert find_notes(document, [Section("8", "Financial Statements", 0, end)])
    sections = [Section("1", "Business", 0, middle), Section("8", "Statements", middle, end)]
    assert find_notes(document, sections) == ()


def test_the_parts_of_item_15_are_no_notes() -> None:
    names = ("Financial Statements", "Financial Statement Schedules", "Exhibits")
    listed = "".join(f"<p><b>{n}. {name}</b></p>{PROSE}" for n, name in enumerate(names, 1))
    assert notes_of(HEADING + listed) == []


def test_statements_of_two_units_may_share_the_titles_of_notes() -> None:
    # WorldCom's note 7 was the note 6 and the note 4 of its two units.
    page = HEADING + numbered("({n}) {title}")
    others = "".join(f"<p><b>({n}) {TITLES[3]}</b></p>{PROSE}" for n in (3, 2))
    assert notes_of(page + others) == BY_NUMBER


def test_the_notes_of_the_year_and_of_the_quarter_do_not_mix() -> None:
    # In a prospectus, note 3 of the quarter is far longer than note 3 of the year.
    short = "<p>A few words that fill no more than a line or two of the page.</p>" * 6
    year = numbered("{n}. {title}")
    at = year.index(f"<p><b>4. {TITLES[3]}")
    before = year[:at].removesuffix(PROSE) + short
    document = render(
        f"<html><body>{HEADING}{before}{year[at:]}{HEADING}{year}</body></html>".encode()
    )
    notes = find_notes(document, ())
    assert [(note.id, note.title) for note in notes] == BY_NUMBER
    second = document.text.rindex(f"1. {TITLES[0]}")
    assert all(note.end <= second for note in notes) or notes[0].start == second


def test_the_title_of_a_note_may_begin_with_a_year() -> None:
    title = "1999 Adjustment of Postemployment Benefit Costs"
    page = HEADING + numbered("Note {n}. {title}").replace(TITLES[3], title)
    assert notes_of(page)[3] == ("note 4", title)
