"""Small helpers for calling tools over HTTP and reading their results."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2

from sec_filings_mcp.auth import SharedToken
from sec_filings_mcp.config import Settings
from sec_filings_mcp.server import build_server
from tests.replay import Recordings

TOKEN = "a-secret-of-more-than-thirty-two-characters"


def records(table: dict[str, Any]) -> list[dict[str, Any]]:
    """Turn a compact table back into one dict per row; cut cells are missing."""
    return [dict(zip(table["columns"], row, strict=False)) for row in table["rows"]]


def record(table: dict[str, Any], **wanted: Any) -> dict[str, Any]:
    """Return the only row with these values."""
    found = [row for row in records(table) if wanted.items() <= row.items()]
    assert len(found) == 1, f"{len(found)} rows with {wanted}"
    return found[0]


@asynccontextmanager
async def web(settings: Settings, recordings: Recordings) -> AsyncIterator[httpx2.AsyncClient]:
    """Serve the HTTP app behind a token, without a socket."""
    server = build_server(settings, auth=SharedToken(TOKEN), transport=recordings)
    app = server.http_app(stateless_http=True, host_origin_protection=True)
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app), base_url="http://127.0.0.1:8000"
        ) as http,
    ):
        yield http


def call_of(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    params = {"name": tool, "arguments": arguments}
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}


HEADERS = {
    "authorization": f"Bearer {TOKEN}",
    "accept": "application/json, text/event-stream",
}
