"""Building the MCP server. It does not know which transport will carry it."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastmcp import FastMCP

from sec_filings_mcp.config import Settings
from sec_filings_mcp.edgar.services import Services
from sec_filings_mcp.sec.client import SecClient
from sec_filings_mcp.tools import (
    companies,
    filings,
    financials,
    funds,
    governance,
    institutions,
    market,
    ownership,
    screening,
)

logger = logging.getLogger(__name__)

TOOLSETS = {
    module.toolset.name: module.toolset
    for module in (
        companies,
        filings,
        financials,
        screening,
        ownership,
        institutions,
        funds,
        governance,
        market,
    )
}

INSTRUCTIONS = """\
Data straight from SEC EDGAR."""


def build_server(settings: Settings, *, transport: Any = None) -> FastMCP[Any]:
    """Create the server with its tools."""

    @asynccontextmanager
    async def lifespan(_: FastMCP[Any]) -> AsyncIterator[dict[str, Any]]:
        async with SecClient(settings, transport=transport) as client:
            yield {"services": Services(client)}

    server: FastMCP[Any] = FastMCP(
        "SEC filings",
        instructions=INSTRUCTIONS,
        lifespan=lifespan,
        mask_error_details=True,
    )
    for toolset in TOOLSETS.values():
        toolset.register(server)
    return server
