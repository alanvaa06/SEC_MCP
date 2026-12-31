"""The server as clients see it: its tools, its errors and its HTTP door."""

import json
import os
import re
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from sec_filings_mcp.auth import SharedToken
from sec_filings_mcp.config import Settings
from sec_filings_mcp.server import TOOLSETS, build_server
from tests.replay import Recordings
from tests.scenarios import APPLE_2025, SCENARIOS

TOOLS = {
    "find_company", "list_filings", "search_filings", "get_filing", "read_filing",
    "search_in_filing", "compare_filings", "get_financials", "get_concept_history",
    "get_statement", "get_breakdown", "screen_companies", "get_insider_activity",
    "get_large_owners", "get_13f_portfolio", "get_13f_holders", "get_fund_holdings",
    "get_executive_pay", "rank_insider_trades", "get_fails_to_deliver",
}  # fmt: skip
TOKEN = "a-secret-of-more-than-thirty-two-characters"
CHARACTERS_PER_TOKEN = 4


async def test_tools_are_described_and_read_only(client: Client[Any]) -> None:
    tools = await client.list_tools()
    assert {tool.name for tool in tools} == TOOLS
    for tool in tools:
        assert tool.description, tool.name
        assert tool.annotations, tool.name
        assert tool.annotations.read_only_hint, tool.name
        for name, field in tool.input_schema["properties"].items():
            explained = name == "limit" or "enum" in field or field.get("description")
            assert explained, f"{tool.name}.{name}"


async def test_tool_descriptions_stay_small(client: Client[Any]) -> None:
    """Every conversation pays for them, whether or not it calls a tool."""
    tools = await client.list_tools()
    shown = [{"n": t.name, "d": t.description, "i": t.input_schema} for t in tools]
    assert len(json.dumps(shown)) / CHARACTERS_PER_TOKEN < 8_000


@pytest.mark.parametrize("name", SCENARIOS)
async def test_answers_stay_small(client: Client[Any], name: str) -> None:
    tool, arguments = SCENARIOS[name]
    result = await client.call_tool(tool, arguments)
    assert len(json.dumps(result.structured_content)) / CHARACTERS_PER_TOKEN < 5_000


async def test_a_toolset_loads_only_its_tools(settings: Settings) -> None:
    async with Client(build_server(settings, toolsets=["filings"])) as client:
        names = {tool.name for tool in await client.list_tools()}
    assert "find_company" in names
    assert "read_filing" in names
    assert "get_financials" not in names


async def test_every_tool_belongs_to_a_toolset(settings: Settings) -> None:
    found: set[str] = set()
    for toolset in TOOLSETS:
        async with Client(build_server(settings, toolsets=[toolset])) as client:
            found |= {tool.name for tool in await client.list_tools()}
    assert found == TOOLS


async def test_prompts(client: Client[Any]) -> None:
    prompts = {prompt.name for prompt in await client.list_prompts()}
    assert prompts == {"company_brief", "quarter_review", "insider_check", "manager_moves"}
    brief = await client.get_prompt("company_brief", {"company": "AAPL"})
    assert "AAPL" in str(brief.messages[0].content)


async def test_prompts_name_only_tools_that_are_loaded(settings: Settings) -> None:
    async with Client(build_server(settings, toolsets=["ownership"])) as client:
        tools = {tool.name for tool in await client.list_tools()}
        prompts = {prompt.name for prompt in await client.list_prompts()}
        assert prompts == {"manager_moves"}
        text = str(await client.get_prompt("manager_moves", {"manager": "Berkshire"}))
    named = set(re.findall(r"\b(?:get|find|list|read|search|compare)_\w+", text))
    assert named
    assert named <= tools


@pytest.mark.parametrize(
    ("tool", "arguments", "advice"),
    [
        ("get_filing", {"filing": "0000320193"}, "AAPL 10-K"),
        ("read_filing", {"filing": "0000320193-25-000079", "section": "99"}, "1A"),
        ("get_financials", {"company": "zzxqj nonexistent"}, "find_company"),
        ("get_filing", {"filing": "https://example.com/x"}, "accession number"),
        ("get_filing", {"filing": "KR"}, "a company and form"),
        ("get_fund_holdings", {"fund": "BRK-B"}, "get_filing(filing='1067983 10-Q')"),
        (
            "list_filings",
            {"company": "AAPL", "filed_from": "2025-02-01", "filed_to": "2025-01-01"},
            "filed_from",
        ),
        ("get_filing", {"filing": "AAPL 20-F"}, "list_filings"),
        ("read_filing", {"filing": APPLE_2025, "document": "EX-77"}, "EX-21.1"),
        ("read_filing", {"filing": APPLE_2025, "offset": 9_999_999}, "past the end"),
        ("search_filings", {"items": ["9.99"]}, "8.01 Other Events"),
        ("search_filings", {"query": "x", "offset": 9_999, "limit": 20}, "Narrow the dates"),
        ("search_filings", {"query": "x", "filed_to": "1999-01-01"}, "list_filings"),
        ("get_financials", {"company": "AAPL", "metrics": ["zebra"]}, "free_cash_flow"),
        ("get_financials", {"company": "AAPL", "as_of": "2005-01-01"}, "2005-01-01"),
        ("get_concept_history", {"company": "AAPL", "concept": "zebra"}, "get_statement"),
        (
            "get_concept_history",
            {"company": "AAPL", "concept": "InventoryNet", "unit": "EUR"},
            "USD",
        ),
        ("get_statement", {"filing": APPLE_2025, "report": "zebra"}, "report='list'"),
        ("get_statement", {"filing": APPLE_2025, "report": "details"}, "Pass a number"),
        ("get_breakdown", {"filing": APPLE_2025, "axis": "zebra"}, "srt:ProductOrServiceAxis"),
        (
            "get_breakdown",
            {"filing": APPLE_2025, "axis": "product", "concept": "Assets"},
            "CostOfGoodsAndServicesSold",
        ),
        (
            "get_breakdown",
            {"filing": APPLE_2025, "axis": "product", "concept": "operating_income"},
            "It is by us-gaap:StatementBusinessSegmentsAxis",
        ),
        ("get_filing", {"filing": "TSM 10-K"}, "Its annual reports are on form 20-F."),
        ("get_executive_pay", {"company": "TSM"}, "files no proxy statement"),
        (
            "get_executive_pay",
            {"company": "2007855", "as_of": "2023-01-01"},
            "Venture Global, Inc. had filed nothing with the SEC by 2023-01-01.",
        ),
        ("get_fund_holdings", {"fund": "S999999999"}, "No fund has that ID"),
        ("get_fund_holdings", {"fund": "ark etf"}, "ARK Innovation ETF"),
        ("get_financials", {}, "`company` is required. Arguments: company (required)"),
        ("get_financials", {"ticker": "AAPL"}, "there is no argument `ticker`"),
        ("screen_companies", {"metrics": ["total debt"]}, "parts: long_term_debt, current_debt"),
        (
            "screen_companies",
            {"metrics": ["revenue"], "filters": [{"metric": "net_margin", "min": 50, "max": 10}]},
            "The filter on net_margin has its `min` above its `max`.",
        ),
        (
            "get_breakdown",
            {"filing": "0000320193-25-000079", "concept": "goodwill"},
            "splits no figure like 'goodwill'",
        ),
        ("get_financials", {"company": "AAPL", "frequency": "weekly"}, "'quarterly'"),
        ("rank_insider_trades", {"quarter": "2001Q1"}, "get_insider_activity"),
        (
            "get_fails_to_deliver",
            {"security": "GME", "settled_from": "2001-01-01", "settled_to": "2001-02-01"},
            "from 2004-",
        ),
    ],
)
async def test_errors_say_what_to_do(
    client: Client[Any], tool: str, arguments: dict[str, Any], advice: str
) -> None:
    result = await client.call_tool(tool, arguments, raise_on_error=False)
    assert result.is_error
    assert advice in str(result.content)


async def test_bugs_are_not_shown_to_the_caller(
    client: Client[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr("sec_filings_mcp.tools.filings.vocabulary_of", broken)
    result = await client.call_tool(*SCENARIOS["filing"], raise_on_error=False)
    assert result.is_error
    assert "secret detail" not in str(result.content)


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


def _call(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    params = {"name": tool, "arguments": arguments}
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}


HEADERS = {
    "authorization": f"Bearer {TOKEN}",
    "accept": "application/json, text/event-stream",
}


@pytest.mark.usefixtures("recorded_day")
async def test_http_answers_a_call_with_the_token(
    settings: Settings, recordings: Recordings
) -> None:
    body = _call(*SCENARIOS["annual_reports"])
    async with web(settings, recordings) as http:
        answer = await http.post("/mcp", json=body, headers=HEADERS)
    assert answer.status_code == 200
    assert "0000320193-25-000079" in answer.text


@pytest.mark.usefixtures("recorded_day")
@pytest.mark.parametrize(
    ("changed", "status"),
    [
        ({"authorization": ""}, 401),
        ({"authorization": "Bearer wrong"}, 401),
        ({"host": "evil.example.com"}, 421),
        ({"origin": "https://evil.example.com"}, 403),
    ],
)
async def test_http_turns_away(
    settings: Settings, recordings: Recordings, changed: dict[str, str], status: int
) -> None:
    body = _call(*SCENARIOS["annual_reports"])
    async with web(settings, recordings) as http:
        answer = await http.post("/mcp", json=body, headers=HEADERS | changed)
    assert answer.status_code == status


async def test_health_needs_no_token(settings: Settings, recordings: Recordings) -> None:
    async with web(settings, recordings) as http:
        answer = await http.get("/health")
    assert (answer.status_code, answer.json()) == (200, {"status": "ok"})


async def test_stdio_carries_nothing_but_the_protocol(settings: Settings) -> None:
    env = {
        **os.environ,
        "SEC_USER_AGENT": settings.user_agent,
        "SEC_MCP_CACHE_DIR": str(settings.cache_dir),
    }
    command = [sys.executable, "-m", "sec_filings_mcp"]
    async with Client(StdioTransport(command[0], command[1:], env=env)) as client:
        assert {tool.name for tool in await client.list_tools()} == TOOLS
    hello = subprocess.run(  # noqa: ASYNC221
        [*command, "--log-level", "debug"], input=b"", env=env, capture_output=True, check=False
    )
    assert hello.stdout == b""
