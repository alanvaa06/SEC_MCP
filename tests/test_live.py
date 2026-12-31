"""The same calls against the SEC itself, to notice when its services change.

SEC_USER_AGENT='Jane Doe jane@example.com' uv run pytest -m live
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Any

import pytest
import time_machine
from fastmcp import Client
from fastmcp.client.client import CallToolResult

from sec_filings_mcp.config import Settings
from sec_filings_mcp.server import build_server
from tests.helpers import record, records
from tests.replay import Recordings
from tests.scenarios import SCENARIOS

pytestmark = pytest.mark.live


@pytest.fixture
async def live() -> AsyncIterator[Client[Any]]:
    async with Client(build_server(Settings.from_env())) as connected:
        yield connected


@pytest.mark.parametrize("name", SCENARIOS)
async def test_the_sec_still_answers(recordings: Recordings, tmp_path: Path, name: str) -> None:
    """Every part of the answer that has something in the recording has something today."""
    noon = datetime.combine(recordings.recorded_on, time(12), UTC)
    settings = Settings(
        user_agent="Test Suite test@example.com", cache_dir=tmp_path, requests_per_second=100_000
    )
    with time_machine.travel(noon):
        async with Client(build_server(settings, transport=recordings)) as replayed:
            before = await replayed.call_tool(*SCENARIOS[name])
    async with Client(build_server(Settings.from_env())) as connected:
        now = await connected.call_tool(*SCENARIOS[name])
    assert _filled(before) - _filled(now) <= {"warnings", "differences"}


def _filled(result: CallToolResult) -> set[str]:
    """Name the fields with a value; tables count when they have rows."""
    assert isinstance(result.structured_content, dict)
    return {
        name
        for name, value in result.structured_content.items()
        if (value["rows"] if isinstance(value, dict) and "rows" in value else value)
    }


async def test_figures_have_not_moved(live: Client[Any]) -> None:
    """Fiscal 2025 as printed in Apple's 10-K."""
    result = await live.call_tool(*SCENARIOS["annual"])
    assert isinstance(result.structured_content, dict)
    revenue = record(result.structured_content["values"], metric="revenue")
    assert revenue["FY2025"] == 416_161_000_000


async def test_companies_with_the_same_figure_have_one_order(live: Client[Any]) -> None:
    """Pages of a list only fit together if every process sorts it alike."""
    result = await live.call_tool(*SCENARIOS["screen_of_gross_margins"])
    assert isinstance(result.structured_content, dict)
    rows = records(result.structured_content["companies"])
    ranked = [(-row["gross_margin"], row["cik"]) for row in rows]
    assert len({margin for margin, _ in ranked}) < len(rows)
    assert ranked == sorted(ranked)
