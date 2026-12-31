"""Fixtures shared by the tests."""

from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Any

import pytest
import time_machine
from fastmcp import Client

from sec_filings_mcp.config import Settings
from sec_filings_mcp.server import build_server
from tests.replay import Recordings
from tests.scenarios import SCENARIOS

Call = Callable[[str], Awaitable[dict[str, Any]]]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Settings with an empty cache, and no waiting between requests."""
    return Settings(
        user_agent="Test Suite test@example.com",
        cache_dir=tmp_path,
        requests_per_second=100_000,
    )


@pytest.fixture(scope="session")
def recordings() -> Recordings:
    """What the SEC answered."""
    return Recordings()


@pytest.fixture
def recorded_day(recordings: Recordings) -> Iterator[None]:
    """Go back to the day of the recording: some answers depend on today's date."""
    noon = datetime.combine(recordings.recorded_on, time(12), UTC)
    with time_machine.travel(noon):
        yield


@pytest.fixture
async def client(
    settings: Settings, recordings: Recordings, recorded_day: None
) -> AsyncIterator[Client[Any]]:
    """An MCP client connected to the whole server, over recorded responses."""
    async with Client(build_server(settings, transport=recordings)) as connected:
        yield connected


@pytest.fixture
def call(client: Client[Any]) -> Call:
    """Make one of the calls in `tests.scenarios` and return its structured result."""

    async def make(name: str) -> dict[str, Any]:
        tool, arguments = SCENARIOS[name]
        result = await client.call_tool(tool, arguments)
        assert isinstance(result.structured_content, dict)
        return result.structured_content

    return make
