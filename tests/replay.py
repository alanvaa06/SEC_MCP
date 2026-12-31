"""Recorded SEC responses, and a transport that plays them back."""

import gzip
import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2

FIXTURES = Path(__file__).parent / "fixtures"
INDEX = FIXTURES / "index.json"


def fixture_path(url: str) -> str:
    """Name the file that holds a response, after its address."""
    parts = urlsplit(url)
    query = f"@{hashlib.sha256(parts.query.encode()).hexdigest()[:12]}" if parts.query else ""
    return f"{parts.netloc}{parts.path}{query}.gz"


def read_fixture(url: str) -> bytes:
    """Return a recorded body."""
    return gzip.decompress((FIXTURES / fixture_path(url)).read_bytes())


class Recordings(httpx2.AsyncBaseTransport):
    """Answers with what the SEC answered on the day of the recording."""

    def __init__(self) -> None:
        index: dict[str, Any] = json.loads(INDEX.read_text())
        self.recorded_on = date.fromisoformat(index["recorded_on"])
        self.responses: dict[str, dict[str, Any]] = index["responses"]
        self.requested: list[str] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """Play a response back, or fail loudly: the default tests never use the network."""
        url = str(request.url)
        self.requested.append(url)
        if url not in self.responses:
            raise AssertionError(f"Not recorded: {url}. Run: uv run python -m tests.record")
        found = self.responses[url]
        body = read_fixture(url) if found["status"] == httpx2.codes.OK else b""
        headers = {"content-type": found["type"]}
        return httpx2.Response(found["status"], headers=headers, content=body, request=request)
