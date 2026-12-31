"""The SEC's bulk files: what they are called, and finding rows in them without loading them."""

import io
import re
from collections.abc import Iterator
from csv import DictReader
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zipfile import ZipFile

_CHUNK = 1 << 22
_BY_DATES = re.compile(r"(\d{2}[a-z]{3}\d{4})-(\d{2}[a-z]{3}\d{4})_form13f")
_BY_QUARTER = re.compile(r"(\d{4})q([1-4])_(?:form13f|form345)")
_OLD_FAILS = re.compile(r"cnsp_sec_fails_(\d{4})q([1-4])")
_HALF_MONTH = re.compile(r"cnsfails(\d{4})(\d{2})([ab])")
# A file uploaded again gets a suffix: cnsfails201910a_0.zip.
_FILE_NAME = re.compile(r"(\w[\w-]*?)(?:_\d)?\.zip", re.I)
_LINK = re.compile(r'href="(/files/[^"]+\.zip)"')


@dataclass(frozen=True, slots=True)
class Dataset:
    """A bulk file and the days it covers: filing dates, or settlement dates for fails."""

    url: str
    first: date
    last: date


def parse_dataset_list(page: bytes) -> list[Dataset]:
    """Read the links on one of the SEC's dataset pages, newest first."""
    found = []
    for path in dict.fromkeys(_LINK.findall(page.decode("utf-8", "replace"))):
        name = _FILE_NAME.fullmatch(path.rpartition("/")[2])
        if name and (days := _days_covered(name[1].lower())):
            found.append(Dataset(f"https://www.sec.gov{path}", *days))
    return sorted(found, key=lambda dataset: dataset.first, reverse=True)


def _days_covered(name: str) -> tuple[date, date] | None:
    if match := _BY_DATES.fullmatch(name):
        first, last = (datetime.strptime(day, "%d%b%Y").date() for day in match.groups())
        return first, last
    if match := _BY_QUARTER.fullmatch(name) or _OLD_FAILS.fullmatch(name):
        year, quarter = int(match[1]), int(match[2])
        return date(year, quarter * 3 - 2, 1), month_end(year, quarter * 3)
    if match := _HALF_MONTH.fullmatch(name):
        year, month = int(match[1]), int(match[2])
        if match[3] == "a":
            return date(year, month, 1), date(year, month, 15)
        return date(year, month, 16), month_end(year, month)
    return None


def month_end(year: int, month: int) -> date:
    """Return the last day of a month."""
    return date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)


def matching_rows(
    archive: Path, table: str, value: str, *, or_longer: bool = False
) -> list[dict[str, str]]:
    """Find the rows of a tab-separated table that hold a value, in any case, in an inner column.
    With `or_longer`, also those with a value that starts like it.

    The holdings table of a quarter is over 400 MB: scanning the compressed file takes seconds
    and needs neither the memory to load it nor the disk to index it.
    """
    end = "" if or_longer else "\t"
    needle = f"\t{value}{end}".upper().encode()
    rows: list[bytes] = []
    with ZipFile(archive) as bundle, bundle.open(_member(bundle, table)) as file:
        names = file.readline().decode().rstrip("\r\n").split("\t")
        rest = b""
        while chunk := file.read(_CHUNK):
            block = rest + chunk
            cut = block.rfind(b"\n") + 1
            block, rest = block[:cut], block[cut:]
            rows += _lines_with(needle, block)
        rows += _lines_with(needle, rest + b"\n")
    return [
        dict(zip(names, row.decode("utf-8", "replace").rstrip("\r").split("\t"), strict=False))
        for row in rows
    ]


def _lines_with(needle: bytes, block: bytes) -> Iterator[bytes]:
    searched = block.upper()
    position = searched.find(needle)
    while position >= 0:
        end = block.find(b"\n", position)
        yield block[block.rfind(b"\n", 0, position) + 1 : end]
        position = searched.find(needle, end)


def read_table(archive: Path, table: str, delimiter: str = "\t") -> Iterator[dict[str, str]]:
    """Read every row of a small table."""
    with ZipFile(archive) as bundle, bundle.open(_member(bundle, table)) as file:
        text = io.TextIOWrapper(file, encoding="utf-8", errors="replace", newline="")
        yield from DictReader(text, delimiter=delimiter, quoting=3)


def _member(bundle: ZipFile, table: str) -> str:
    # Some archives keep their tables in a folder, and the case of names varies.
    for name in bundle.namelist():
        if table.lower() in name.rpartition("/")[2].lower():
            return name
    raise FileNotFoundError(f"{table} is not in {bundle.filename}")
