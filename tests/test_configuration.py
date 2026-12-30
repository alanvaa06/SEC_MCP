"""Settings, authentication and the command line."""

from pathlib import Path

import pytest
from fastmcp.server.auth import JWTVerifier, RemoteAuthProvider

from sec_filings_mcp.auth import SharedToken, auth_from_env
from sec_filings_mcp.cli import main
from sec_filings_mcp.config import ConfigError, Settings

AGENT = {"SEC_USER_AGENT": "Jane Doe jane@example.com"}
JWT = {
    "SEC_MCP_JWT_JWKS_URL": "https://id.example.com/jwks",
    "SEC_MCP_JWT_ISSUER": "https://id.example.com",
    "SEC_MCP_JWT_AUDIENCE": "sec",
}


def test_settings(tmp_path: Path) -> None:
    folder = tmp_path / "new" / "cache"
    settings = Settings.from_env(
        AGENT | {"SEC_MCP_CACHE_DIR": str(folder), "SEC_MCP_CACHE_MAX_MB": "5"}
    )
    assert settings.cache_dir == folder
    assert settings.cache_max_bytes == 5_000_000
    assert settings.requests_per_second < 10


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({}, "SEC_USER_AGENT must name a contact"),
        ({"SEC_USER_AGENT": "curl/8"}, "SEC_USER_AGENT must name a contact"),
        ({"SEC_USER_AGENT": "José jose@example.com"}, "ASCII"),
        ({"SEC_USER_AGENT": "a@b.co\r\nX-Evil: 1"}, "printable"),
        (AGENT | {"SEC_MCP_REQUESTS_PER_SECOND": "11"}, "at most 10"),
        (AGENT | {"SEC_MCP_REQUESTS_PER_SECOND": "fast"}, "must be a number"),
        (AGENT | {"SEC_MCP_CACHE_MAX_MB": "0"}, "above 0"),
        (AGENT | {"SEC_MCP_CACHE_MAX_MB": "inf"}, "must be a number"),
        (AGENT | {"SEC_MCP_CACHE_DIR": f"{__file__}/x"}, "Cannot write to the cache folder"),
    ],
)
def test_bad_settings_say_what_to_change(env: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        Settings.from_env(env)


async def test_shared_token() -> None:
    secret = "s" * 40
    auth = auth_from_env(env={"SEC_MCP_AUTH_TOKEN": secret})
    assert isinstance(auth, SharedToken)
    assert await auth.verify_token(secret)
    assert await auth.verify_token("é" * 40) is None
    assert await auth.verify_token("") is None


def test_signed_tokens() -> None:
    assert isinstance(auth_from_env(env=JWT), JWTVerifier)
    assert isinstance(auth_from_env("https://sec.example.com", env=JWT), RemoteAuthProvider)
    assert auth_from_env(env={}) is None


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"SEC_MCP_AUTH_TOKEN": "short"}, "at least 32"),
        ({"SEC_MCP_JWT_ISSUER": "https://id.example.com"}, "all three"),
        (JWT | {"SEC_MCP_AUTH_TOKEN": "s" * 40}, "not both"),
        (JWT | {"SEC_MCP_JWT_ISSUER": "id.example.com"}, "ISSUER must be an https"),
    ],
)
def test_bad_authentication_says_what_to_change(env: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        auth_from_env(env=env)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--transport", "http", "--host", "0.0.0.0"], "without authentication"),
        (["--transport", "http", "--public-url", "https://sec.example.com"], "without authentic"),
        (["--transport", "http", "--public-url", "sec.example.com"], "full address"),
        (["--toolsets", "filings,prices"], "Unknown toolset: prices"),
        (["--port", "9000"], "--port only make sense with --transport http"),
    ],
)
def test_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str], message: str
) -> None:
    for name in ("SEC_MCP_AUTH_TOKEN", *JWT):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SEC_USER_AGENT", AGENT["SEC_USER_AGENT"])
    with pytest.raises(SystemExit) as stopped:
        main(arguments)
    assert message in str(stopped.value.code)


def test_needs_a_user_agent_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    with pytest.raises(SystemExit, match="SEC_USER_AGENT must name a contact"):
        main([])
