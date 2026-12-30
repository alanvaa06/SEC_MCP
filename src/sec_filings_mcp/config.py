"""Settings, read once from the environment at startup."""

import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryFile

SEC_LIMIT_PER_SECOND = 10
"""The SEC's fair-access ceiling, per user and across all of that user's machines."""

_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class ConfigError(Exception):
    """The environment does not describe a server that can start."""


@dataclass(frozen=True, slots=True)
class Settings:
    """Everything the SEC client needs to know."""

    user_agent: str
    cache_dir: Path
    requests_per_second: float = 8.0
    cache_max_bytes: int = 2_000_000_000

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Settings":
        """Read the settings, or explain which variable has to change."""
        user_agent = env.get("SEC_USER_AGENT", "").strip()
        if not _EMAIL.search(user_agent):
            raise ConfigError(
                "SEC_USER_AGENT must name a contact, for example "
                "SEC_USER_AGENT='Jane Doe jane@example.com'. The SEC refuses anonymous clients: "
                "https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data"
            )
        if not user_agent.isascii() or not user_agent.isprintable():
            raise ConfigError("SEC_USER_AGENT must be plain printable ASCII: it is an HTTP header.")
        rate = _number(env, "SEC_MCP_REQUESTS_PER_SECOND", 8.0)
        if not 0 < rate <= SEC_LIMIT_PER_SECOND:
            raise ConfigError(
                f"SEC_MCP_REQUESTS_PER_SECOND must be above 0 and at most {SEC_LIMIT_PER_SECOND}, "
                "the SEC's fair-access limit."
            )
        max_megabytes = _number(env, "SEC_MCP_CACHE_MAX_MB", 2_000)
        if max_megabytes <= 0:
            raise ConfigError("SEC_MCP_CACHE_MAX_MB must be above 0.")
        cache_dir = _cache_dir(env)
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            with TemporaryFile(dir=cache_dir):
                pass
        except OSError as error:
            raise ConfigError(
                f"Cannot write to the cache folder {cache_dir} ({error.strerror}). Set "
                "SEC_MCP_CACHE_DIR to one that this user can write to."
            ) from error
        return cls(
            user_agent=user_agent,
            cache_dir=cache_dir,
            requests_per_second=rate,
            cache_max_bytes=int(max_megabytes * 1_000_000),
        )


def _number(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ConfigError(f"{name} must be a number, not {raw!r}.")
    return value


def _cache_dir(env: Mapping[str, str]) -> Path:
    if explicit := env.get("SEC_MCP_CACHE_DIR", "").strip():
        return Path(explicit).expanduser()
    base = env.get("XDG_CACHE_HOME", "").strip() or "~/.cache"
    return Path(base).expanduser() / "sec-filings-mcp"
