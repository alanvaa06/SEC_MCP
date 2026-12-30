"""A request limit shared by every process on the machine.

The SEC counts requests per user, not per process, and a desktop client starts one stdio server
per window. The next free slot therefore lives in a small SQLite file that all of them update.
"""

import asyncio
import sqlite3
import threading
import time
from pathlib import Path

from sec_filings_mcp.errors import UpstreamError

MAX_WAIT_SECONDS = 45.0
"""Past this, telling the model to come back later beats holding its call open."""

_STALE_AFTER_SECONDS = 1_800.0
"""A slot further ahead than any back-off we set means the clock moved: ignore it."""


class RateLimiter:
    """Hands out evenly spaced request slots."""

    def __init__(self, path: Path, requests_per_second: float) -> None:
        self._interval = 1.0 / requests_per_second
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=OFF")
        self._db.execute("CREATE TABLE IF NOT EXISTS slot (id INTEGER PRIMARY KEY, next REAL)")
        self._db.execute("INSERT OR IGNORE INTO slot VALUES (1, 0)")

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
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                now, slot = time.time(), self._next_slot()
                delay = max(0.0, slot - now)
                if delay > MAX_WAIT_SECONDS:
                    raise UpstreamError(
                        f"The SEC asked this server to slow down. Try again in {delay:.0f} seconds."
                    )
                self._db.execute("UPDATE slot SET next = ?", (now + delay + self._interval,))
            finally:
                self._db.execute("COMMIT")
        return delay

    def _push(self, seconds: float) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE slot SET next = MAX(next, ?) WHERE id = 1", (time.time() + seconds,)
            )

    def _next_slot(self) -> float:
        (slot,) = self._db.execute("SELECT next FROM slot WHERE id = 1").fetchone()
        return 0.0 if slot > time.time() + _STALE_AFTER_SECONDS else float(slot)
