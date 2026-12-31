"""Telling the notes to the financial statements apart, however their filers number them."""

import pytest

from sec_filings_mcp.parse.notes import find_notes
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
