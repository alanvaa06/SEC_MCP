"""Record what the SEC answers to the calls in `tests.scenarios`.

    SEC_USER_AGENT='Jane Doe jane@example.com' uv run python -m tests.record [scenario ...]

Without names it records everything anew, and the values the tests expect may have changed since.
Bodies are kept as they came, except for the files that cover the whole market: those keep the
real rows of the companies the tests ask about. Files already in the local cache of bulk files
are read from there instead of being downloaded again.
"""

import asyncio
import csv
import gzip
import io
import json
import re
import shutil
import sys
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

import httpx2
import time_machine
from fastmcp import Client
from fastmcp.exceptions import ToolError
from lxml import etree

from sec_filings_mcp.config import Settings
from sec_filings_mcp.edgar.services import Services
from sec_filings_mcp.parse.pay import parse_summary_compensation
from sec_filings_mcp.parse.pay_text import read_pay_as_text
from sec_filings_mcp.parse.tables import html_tables, text_before
from sec_filings_mcp.sec.client import SecClient, name_on_disk
from sec_filings_mcp.server import build_server
from tests.replay import FIXTURES, INDEX, fixture_path
from tests.scenarios import PAY_AS_TEXT, PAY_TABLES, SCENARIOS

LARGEST_COMPANIES = 400
"""The SEC lists companies by market value: the first ones stay."""
FUNDS = {"ARKK", "SPY", "VOO", "VFIAX", "TQQQ", "BTAL"}
TICKERS = {
    "AAPL",
    "GME",
    "NVDA",
    "BRK-B",
    "BRKB",
    "TSM",
    "JEF",
    "SPG",
    "KOD",
    "AMRZ",
    "OVLY",
    "XOM",
    "IPB",
    "MOG-A",
    "MOG-B",
    "MOGA",
}
NAMES = (
    b"APPLE",
    b"BRIDGEWATER",
    b"COSTCO",
    b"EXXON",
    b"GOOGLE",
    b"MERRILL LYNCH & CO",
    b"NVIDIA",
    b"WALGREENS BOOTS",
    b"ZZXQJ",
)
FUND_COMPANIES = (b"ARK ETF Trust", b"SPDR S&P 500", b"ProShares UltraPro QQQ")
CUSIPS = {"037833100", "36467W109", "30231G102", "30233Q108"}
MOOG_A, MOOG_B = "615394202", "615394301"
"""No trade in class B has failed for years, so no other file has its CUSIP."""
BERKSHIRE = "0001067983"
HOLDERS = 40
# Large companies, several with fiscal years that do not end in December; then some that a proxy
# statement gives a wrong profit for, a chain of restaurants, two that report jointly, and two of
# amusement parks that merged into a new filer.
IN_FRAMES = {
    320193, 789019, 1018724, 1652044, 1326801, 1045810, 1067983, 104169, 731766, 64803, 34088,
    93410, 909832, 927653, 1140859, 721371, 19617, 70858, 831001, 72971, 354950, 56873, 37996,
    1467858, 40545, 732717, 732712, 1166691, 200406, 78003, 80424, 21344, 77476, 1744489, 50863,
    51143, 18230,
    1048911, 1004980, 1613103, 316709, 1596532, 1067294, 1056903, 92116,
    1999001, 811532, 701374,
}  # fmt: skip


class Recorder(httpx2.AsyncBaseTransport):
    """Passes requests on and keeps the answers."""

    def __init__(self, bulk_dir: Path) -> None:
        self.responses: dict[str, dict[str, object]] = {}
        self._bulk_dir = bulk_dir
        # A client, not a transport, so that proxies set in the environment apply.
        self._http = httpx2.AsyncClient(timeout=120, follow_redirects=False)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """Fetch, trim, save."""
        url = str(request.url)
        kept = self._bulk_dir / name_on_disk(url)
        if kept.suffix == ".zip" and kept.exists():
            status, kind, body = 200, "application/zip", await asyncio.to_thread(kept.read_bytes)
        else:
            answer = await self._http.get(url, headers=request.headers)
            status, kind = answer.status_code, answer.headers.get("content-type", "")
            body = answer.content
        if status == httpx2.codes.OK:
            body = await asyncio.to_thread(trim, url, body)
        if status < httpx2.codes.INTERNAL_SERVER_ERROR:
            self._save(url, status, kind, body)
        headers = {"content-type": kind}
        return httpx2.Response(status, headers=headers, content=body, request=request)

    def _save(self, url: str, status: int, kind: str, body: bytes) -> None:
        self.responses[url] = {"status": status, "type": kind}
        if status == httpx2.codes.OK:
            file = FIXTURES / fixture_path(url)
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(gzip.compress(body, 9, mtime=0))


def trim(url: str, body: bytes) -> bytes:
    """Cut the files about the whole market down to what the tests ask for."""
    name = urlsplit(url).path.rpartition("/")[2]
    if name == "company_tickers_exchange.json":
        data = json.loads(body)
        data["data"] = data["data"][:LARGEST_COMPANIES] + [
            row
            for row in data["data"][LARGEST_COMPANIES:]
            if row[2] in TICKERS or row[0] in IN_FRAMES
        ]
        return json.dumps(data).encode()
    if name == "company_tickers_mf.json":
        data = json.loads(body)
        data["data"] = [row for row in data["data"] if row[3] in FUNDS]
        return json.dumps(data).encode()
    if "/api/xbrl/frames/" in url:
        data = json.loads(body)
        data["data"] = [row for row in data["data"] if row["cik"] in IN_FRAMES]
        return json.dumps(data).encode()
    if name.startswith("investment-company-series-class") and name.endswith(".csv"):
        header, *rows = body.splitlines(keepends=True)
        return header + b"".join(row for row in rows if any(f in row for f in FUND_COMPANIES))
    if name == "cik-lookup-data.txt":
        return b"".join(row for row in body.splitlines(keepends=True) if row.startswith(NAMES))
    if "/full-index/" in url:
        rows = gzip.decompress(body).splitlines(keepends=True)
        wanted = (
            row
            for row in rows
            if row.startswith(b"13F-HR") and any(n in row.upper() for n in NAMES)
        )
        return gzip.compress(b"".join(wanted), 9, mtime=0)
    if name.endswith(".zip"):
        return _trim_archive(name, body)
    return body


def _trim_archive(name: str, body: bytes) -> bytes:
    source = ZipFile(io.BytesIO(body))
    if "fails" in name:
        return _filtered(source, lambda _, row: row.get("SYMBOL") in TICKERS, "|")
    moog: set[str] = set()
    if "form345" in name:
        accessions = {
            row["ACCESSION_NUMBER"]
            for row in _rows(source, "SUBMISSION")
            if row["ISSUERTRADINGSYMBOL"] in TICKERS
        }
    else:
        lines = [
            row
            for row in _rows(source, "INFOTABLE")
            if row["CUSIP"] in CUSIPS and not row["PUTCALL"]
        ]
        lines.sort(key=lambda row: -int(row["VALUE"]))
        accessions = {row["ACCESSION_NUMBER"] for row in lines[:HOLDERS]}
        accessions |= {
            row["ACCESSION_NUMBER"]
            for row in _rows(source, "SUBMISSION")
            if row["CIK"].zfill(10) == BERKSHIRE
        }
        moog = {
            row["ACCESSION_NUMBER"] for row in _rows(source, "INFOTABLE") if row["CUSIP"] == MOOG_B
        }

    def keep(table: str, row: dict[str, str]) -> bool:
        accession = row.get("ACCESSION_NUMBER")
        if "INFOTABLE" not in table:
            return accession in accessions | moog
        in_moog = accession in moog and row["CUSIP"] in {MOOG_A, MOOG_B}
        return in_moog or (accession in accessions and row["CUSIP"] in CUSIPS)

    return _filtered(source, keep, "\t")


def _rows(source: ZipFile, table: str, delimiter: str = "\t") -> Iterable[dict[str, str]]:
    member = next(n for n in source.namelist() if table in n.upper())
    with source.open(member) as file:
        text = io.TextIOWrapper(file, "utf-8", errors="replace", newline="")
        yield from csv.DictReader(text, delimiter=delimiter, quoting=csv.QUOTE_NONE)


def _filtered(
    source: ZipFile, keep: Callable[[str, dict[str, str]], bool], delimiter: str
) -> bytes:
    target = io.BytesIO()
    with ZipFile(target, "w", ZIP_DEFLATED) as archive:
        for member in source.namelist():
            if not member.lower().endswith((".tsv", ".txt")) and "fails" not in member.lower():
                continue
            with source.open(member) as file:
                header = file.readline().decode("utf-8", "replace").rstrip("\r\n")
                names = header.split(delimiter)
                lines = [header]
                for raw in file:
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    values = dict(zip(names, line.split(delimiter), strict=False))
                    if keep(member.upper(), values):
                        lines.append(line)
            archive.writestr(member, "\r\n".join(lines) + "\r\n")
    return target.getvalue()


async def _call(client: Client[Any], name: str) -> None:
    tool, arguments = SCENARIOS[name]
    try:
        result = await client.call_tool(tool, arguments)
        outcome = f"{len(json.dumps(result.structured_content)):,} characters"
    except ToolError as error:
        outcome = f"error: {error}"
    print(f"{name}: {outcome}", file=sys.stderr)


async def record(names: Iterable[str]) -> None:
    """Make every call once and write the fixtures."""
    settings = Settings.from_env()
    recorder = Recorder(settings.cache_dir / "bulk")
    index = json.loads(INDEX.read_text()) if INDEX.exists() else {}
    # The tests run on the day of the whole recording, whatever is added later.
    day = index.get("recorded_on", datetime.now(UTC).date().isoformat())
    with time_machine.travel(f"{day}T12:00:00+00:00"), tempfile.TemporaryDirectory() as folder:
        # The limiter stays shared with any other server on this machine.
        scratch = Path(folder)
        server = build_server(replace(settings, cache_dir=scratch), transport=recorder)
        async with Client(server) as client:
            await asyncio.gather(*(_call(client, name) for name in names))
    contact = settings.user_agent.encode()
    for file in FIXTURES.rglob("*.gz"):
        if contact in gzip.decompress(file.read_bytes()):
            sys.exit(f"{file} holds the contact details of SEC_USER_AGENT: do not commit it.")
    index = {
        "recorded_on": day,
        "responses": dict(sorted({**index.get("responses", {}), **recorder.responses}.items())),
    }
    INDEX.write_text(json.dumps(index, indent=1) + "\n")


async def record_pay_tables() -> None:
    """Keep only the pay table of some proxy statements."""
    async with SecClient(Settings.from_env()) as client:
        services = Services(client)
        for name, (filing, _) in (PAY_TABLES | PAY_AS_TEXT).items():
            opened = await services.filings.open(filing)
            document = opened.index.primary
            if name in PAY_TABLES:
                page = _only_pay_table(await services.filings.body(opened, document))
                file = FIXTURES / "pay" / f"{name}.html.gz"
            else:
                page = _only_pay_text((await services.filings.read(opened, document)).text)
                file = FIXTURES / "pay" / f"{name}.txt.gz"
            file.parent.mkdir(exist_ok=True)
            file.write_bytes(gzip.compress(page, 9, mtime=0))
            print(f"{name}: {opened.index.accession}, {len(page):,} bytes", file=sys.stderr)


def _only_pay_table(body: bytes) -> bytes:
    wanted = parse_summary_compensation(body)
    tables = [
        f"<p>{escape(text_before(table)[-300:])}</p>".encode() + etree.tostring(table)
        for table in html_tables(body)
    ]
    for count in range(1, 6):
        for start in range(len(tables) - count + 1):
            page = b"<html><body>" + b"".join(tables[start : start + count]) + b"</body></html>"
            if b"alary" in page and parse_summary_compensation(page) == wanted:
                return page
    raise ValueError("No run of tables gives the same rows as the whole document.")


def _only_pay_text(text: str) -> bytes:
    wanted = read_pay_as_text(text)
    for heading in re.finditer(r"summary\s+compensation\s+table", text, re.I):
        part = text[heading.start() : heading.start() + 9_000]
        if wanted and read_pay_as_text(part) == wanted:
            return part.encode()
    raise ValueError("No part of the text gives the same rows as all of it.")


if __name__ == "__main__":
    if chosen := sys.argv[1:]:
        asyncio.run(record(chosen))
    else:
        for host in ("www.sec.gov", "data.sec.gov", "efts.sec.gov"):
            shutil.rmtree(FIXTURES / host, ignore_errors=True)
        INDEX.unlink(missing_ok=True)
        asyncio.run(record(SCENARIOS))
        asyncio.run(record_pay_tables())
