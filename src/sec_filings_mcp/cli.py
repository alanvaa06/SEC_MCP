"""The command that starts the server. Only this module knows about transports."""

import argparse
import logging
import sys
from collections.abc import Sequence
from importlib.metadata import version
from ipaddress import ip_address
from urllib.parse import urlsplit

from sec_filings_mcp.auth import auth_from_env
from sec_filings_mcp.config import ConfigError, Settings
from sec_filings_mcp.server import TOOLSETS, build_server


def main(arguments: Sequence[str] | None = None) -> None:
    """Start the server, or say on stderr why it cannot."""
    options = _parser().parse_args(arguments)
    set_up_logging(options.log_level)
    try:
        _run(options)
    except ConfigError as error:
        sys.exit(f"sec-filings-mcp: {error}")
    except KeyboardInterrupt:
        sys.exit(130)


_WITH_CONTENTS = ("fastmcp.server.mixins.mcp_operations", "mcp", "sse_starlette")
"""When debugging these write down calls and answers, with figures that are the user's own."""


def set_up_logging(level: str) -> None:
    """Send logs to stderr: over stdio, stdout belongs to the protocol."""
    least = logging.getLevelNamesMapping()[level.upper()]
    logging.basicConfig(
        stream=sys.stderr, level=least, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("fastmcp").setLevel(least)
    for name in _WITH_CONTENTS:
        logging.getLogger(name).setLevel(max(least, logging.INFO))


def _run(options: argparse.Namespace) -> None:
    settings = Settings.from_env()
    toolsets = _toolsets(options.toolsets)
    if options.transport == "stdio":
        if ignored := [name for name in ("host", "port", "public_url") if getattr(options, name)]:
            names = ", ".join(f"--{name.replace('_', '-')}" for name in ignored)
            raise ConfigError(f"{names} only make sense with --transport http.")
        build_server(settings, toolsets=toolsets).run(show_banner=False)
        return
    host, public_host = options.host or "127.0.0.1", _public_host(options.public_url)
    auth = auth_from_env(options.public_url)
    if auth is None and not (_is_loopback(host) and public_host is None):
        raise ConfigError(
            "Refusing to serve beyond this machine without authentication. Set SEC_MCP_AUTH_TOKEN, "
            "or the SEC_MCP_JWT_ variables, or listen on 127.0.0.1."
        )
    build_server(settings, toolsets=toolsets, auth=auth).run(
        transport="http",
        host=host,
        port=options.port or 8000,
        log_level=options.log_level,
        show_banner=False,
        # No tool keeps anything between calls, so any request can go to any instance.
        stateless_http=True,
        host_origin_protection=public_host is not None or _is_loopback(host),
        allowed_hosts=[public_host] if public_host else None,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sec-filings-mcp",
        description="MCP server for SEC EDGAR. SEC_USER_AGENT must hold your name and email, "
        "which the SEC asks of every client.",
    )
    parser.add_argument("--version", action="version", version=version("sec-filings-mcp"))
    parser.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    parser.add_argument("--host", help="HTTP: address to listen on (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, help="HTTP: port (default: 8000)")
    parser.add_argument(
        "--public-url",
        help="HTTP: address clients use, if there is a proxy in front: https://sec.example.com",
    )
    parser.add_argument(
        "--toolsets",
        default="all",
        help=f"comma-separated, to load fewer tools: {', '.join(TOOLSETS)} (default: all)",
    )
    parser.add_argument(
        "--log-level", choices=("debug", "info", "warning", "error"), default="warning"
    )
    return parser


def _toolsets(text: str) -> tuple[str, ...]:
    if text.strip().lower() == "all":
        return tuple(TOOLSETS)
    names = tuple(name.strip().lower() for name in text.split(",") if name.strip())
    unknown = [name for name in names if name not in TOOLSETS]
    if unknown or not names:
        raise ConfigError(
            f"Unknown toolset: {', '.join(unknown) or '(none)'}. There are: {', '.join(TOOLSETS)}."
        )
    return names


def _public_host(url: str | None) -> str | None:
    if url is None:
        return None
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ConfigError(f"--public-url must be a full address, not {url!r}.")
    return parts.hostname


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False
