"""CIKs, accession numbers and the sec.gov URLs built from them."""

import re
from dataclasses import dataclass

from sec_filings_mcp.errors import InvalidInputError

ARCHIVES = "https://www.sec.gov/Archives/edgar/data"
XBRL = "https://data.sec.gov/api/xbrl"

_ACCESSION = re.compile(r"(?<!\d)(\d{10})-?(\d{2})-?(\d{6})(?!\d)")
_URL_CIK = re.compile(r"/data/(\d{1,10})(?:/|$)")


@dataclass(frozen=True, slots=True)
class FilingRef:
    """A filing's accession number and, when the caller gave a URL, whose folder it is in."""

    accession: str
    cik: str | None = None


def normalize_cik(value: str | int) -> str:
    """Zero-pad a CIK to the ten digits every SEC endpoint expects."""
    digits = str(value).strip().upper().removeprefix("CIK").lstrip("0")
    if not digits.isdecimal() or len(digits) > 10:
        raise InvalidInputError(f"{value!r} is not a CIK: a CIK is a number of up to 10 digits.")
    return digits.zfill(10)


def parse_filing_ref(value: str) -> FilingRef:
    """Read an accession number, with or without dashes, or any sec.gov URL that holds one."""
    match = _ACCESSION.search(value)
    if match is None:
        raise InvalidInputError(
            f"{value!r} is not an accession number. Expected something like 0000320193-26-000026; "
            "list_filings and search_filings return them."
        )
    cik = _URL_CIK.search(value)
    return FilingRef("-".join(match.groups()), normalize_cik(cik.group(1)) if cik else None)


def folder_url(cik: str, accession: str) -> str:
    """Return the folder that holds a filing's documents."""
    return f"{ARCHIVES}/{int(cik)}/{accession.replace('-', '')}"


def index_url(cik: str, accession: str) -> str:
    """Return the human-readable landing page of a filing."""
    return f"{folder_url(cik, accession)}/{accession}-index.htm"


def submission_url(cik: str, accession: str) -> str:
    """Return the single text file that holds a filing's every document."""
    return f"{ARCHIVES}/{int(cik)}/{accession}.txt"


def company_facts_url(cik: str) -> str:
    """Return the SEC's collection of a company's XBRL facts."""
    return f"{XBRL}/companyfacts/CIK{cik}.json"


def frame_url(concept: str, unit: str, period: str) -> str:
    """Return the SEC's table of a concept across companies for a period, such as `CY2025Q3I`."""
    taxonomy, _, name = concept.rpartition(":")
    return (
        f"{XBRL}/frames/{taxonomy or 'us-gaap'}/{name}/{unit.replace('/', '-per-')}/{period}.json"
    )
