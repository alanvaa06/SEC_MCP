"""A request limit shared by every process on the machine.

The SEC counts requests per user, not per process, and a desktop client starts one stdio server
per window. The next free slot therefore lives in a small SQLite file that all of them update.
"""

import asyncio
import threading
import time
from pathlib import Path

from sec_filings_mcp.errors import UpstreamError
from sec_filings_mcp.sec.database import open_database

MAX_WAIT_SECONDS = 45.0
"""Past this, telling the model to come back later beats holding its call open."""

_SCHEMA = """
CREATE TABLE IF NOT EXISTS turn (id INTEGER PRIMARY KEY, next REAL NOT NULL, said_at REAL NOT NULL);
INSERT OR IGNORE INTO turn VALUES (1, 0, 0);
"""


class RateLimiter:
    """Hands out evenly spaced request slots."""

    def __init__(self, path: Path, requests_per_second: float) -> None:
        self._interval = 1.0 / requests_per_second
        self._lock = threading.Lock()
        self._db = open_database(path, _SCHEMA)
        self._db.execute("PRAGMA synchronous=OFF")

    async def acquire(self) -> None:
        """Wait for this request's turn."""
        delay = await asyncio.to_thread(self._reserve)
        if delay > 0:
            await asyncio.sleep(delay)

    async def back_off(self, seconds: float) -> None:
        """Hold every process back after the SEC says to slow down."""
        await asyncio.to_thread(self._push, seconds)

    def close(self) -> None:
        """Release the database file."""
        with self._lock:
            self._db.close()

    def _reserve(self) -> float:
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            now = time.time()
            delay = max(0.0, self._next_turn(now) - now)
            if delay > MAX_WAIT_SECONDS:
                raise UpstreamError(
                    f"The SEC asked this server to slow down. Try again in {delay:.0f} seconds."
                )
            self._set(now + delay + self._interval, now)
        return delay

    def _push(self, seconds: float) -> None:
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            now = time.time()
            self._set(max(self._next_turn(now), now + seconds), now)

    def _next_turn(self, now: float) -> float:
        turn, said_at = self._db.execute("SELECT next, said_at FROM turn").fetchone()
        # What was said in the future was said before the clock was set back.
        return 0.0 if said_at > now + 1 else float(turn)

    def _set(self, turn: float, now: float) -> None:
        self._db.execute("UPDATE turn SET next = ?, said_at = ?", (turn, now))
