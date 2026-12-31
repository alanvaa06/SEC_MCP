"""No document may keep the server busy: the time to read one grows with its length only.

Each phrase, repeated without end, once took a parser quadratic time.
"""

from time import process_time

import pytest

from sec_filings_mcp.parse.covers import event_in, parse_covers
from sec_filings_mcp.parse.notes import find_notes
from sec_filings_mcp.parse.passages import find_passages
from sec_filings_mcp.parse.pay import parse_summary_compensation, pay_ratio, stated_currency
from sec_filings_mcp.parse.pay_text import read_pay_as_text
from sec_filings_mcp.parse.sections import find_sections
from sec_filings_mcp.parse.text import render

LENGTH = 250_000
SECONDS = 15


@pytest.mark.parametrize(
    "phrase",
    [
        "Item 1. ",
        "pay ratio ",
        "the total ",
        "summary compensation table ",
        "in all amounts ",
        "1 ",
    ],
)
@pytest.mark.parametrize("markup", ["<p>{}</p>", "<table><tr><td>{}</td></tr></table>", "{} "])
def test_a_phrase_without_end(phrase: str, markup: str) -> None:
    several = markup.format(phrase * 3)
    for body in (
        several * (LENGTH // len(several)),
        markup.format(phrase * (LENGTH // len(phrase))),
    ):
        page = f"<html><body>{body}</body></html>".encode()
        started = process_time()
        document = render(page)
        for form in ("10-K", "10-Q", "20-F", "DEF 14A"):
            find_sections(document, form)
        find_notes(document, ())
        for read in (parse_covers, event_in, stated_currency, pay_ratio, read_pay_as_text):
            read(document.text)
        find_passages(document.text, "the first item", 800)
        parse_summary_compensation(page)
        assert process_time() - started < SECONDS
