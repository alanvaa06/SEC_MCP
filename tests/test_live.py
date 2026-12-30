"""The same calls against the SEC itself, to notice when its services change.

SEC_USER_AGENT='Jane Doe jane@example.com' uv run pytest -m live
"""

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastmcp import Client

from sec_filings_mcp.config import Settings
from sec_filings_mcp.server import build_server
from tests.helpers import record
from tests.scenarios import SCENARIOS

pytestmark = pytest.mark.live


@pytest.fixture
async def live() -> AsyncIterator[Client[Any]]:
    async with Client(build_server(Settings.from_env())) as connected:
        yield connected


@pytest.mark.parametrize("name", SCENARIOS)
async def test_the_sec_still_answers(live: Client[Any], name: str) -> None:
    tool, arguments = SCENARIOS[name]
    result = await live.call_tool(tool, arguments)
    assert len(json.dumps(result.structured_content)) > 50


async def test_figures_have_not_moved(live: Client[Any]) -> None:
    """Fiscal 2025 as printed in Apple's 10-K."""
    result = await live.call_tool(*SCENARIOS["annual"])
    assert isinstance(result.structured_content, dict)
    revenue = record(result.structured_content["values"], metric="revenue")
    assert revenue["FY2025"] == 416_161_000_000
