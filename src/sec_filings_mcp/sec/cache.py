"""On-disk cache of SEC responses.

A filed document never changes, so it is kept without an expiry. Indexes and company facts do
change and carry one. The least recently used bodies go first when the cache is full.
"""

import sqlite3
import threading
import time
import zlib
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS responses (
    url TEXT PRIMARY KEY, body BLOB NOT NULL, bytes INTEGER NOT NULL,
    expires_at REAL, used_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS responses_by_use ON responses (used_at, bytes);
CREATE TABLE IF NOT EXISTS accessions (accession TEXT PRIMARY KEY, cik TEXT NOT NULL);
"""


class ResponseCache:
    """URL to body, plus the one fact an accession number does not carry: whose it is."""

    def __init__(self, path: Path, max_bytes: int) -> None:
        self._max_bytes = max_bytes
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(_SCHEMA)

    def get(self, url: str) -> bytes | None:
        """Return the stored body, unless it has expired."""
        now = time.time()
        with self._lock:
            row = self._db.execute(
                "SELECT body FROM responses "
                "WHERE url = ? AND (expires_at IS NULL OR expires_at > ?)",
                (url, now),
            ).fetchone()
            if row is None:
                return None
            self._db.execute("UPDATE responses SET used_at = ? WHERE url = ?", (now, url))
        return zlib.decompress(row[0])

    def put(self, url: str, body: bytes, ttl_seconds: float | None) -> None:
        """Store a body; `None` keeps it until space runs out."""
        packed, now = zlib.compress(body, 3), time.time()
        expires_at = None if ttl_seconds is None else now + ttl_seconds
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO responses VALUES (?, ?, ?, ?, ?)",
                (url, packed, len(packed), expires_at, now),
            )
            self._evict(now)

    def remember_filers(self, owners: dict[str, str]) -> None:
        """Record which CIK each accession number was filed under."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.executemany(
                    "INSERT OR IGNORE INTO accessions VALUES (?, ?)", list(owners.items())
                )
            finally:
                self._db.execute("COMMIT")

    def filer_of(self, accession: str) -> str | None:
        """Return the CIK an accession number was seen under, if any."""
        with self._lock:
            row = self._db.execute(
                "SELECT cik FROM accessions WHERE accession = ?", (accession,)
            ).fetchone()
        return None if row is None else str(row[0])

    def close(self) -> None:
        """Release the database file."""
        with self._lock:
            self._db.close()

    def _evict(self, now: float) -> None:
        (total,) = self._db.execute("SELECT COALESCE(SUM(bytes), 0) FROM responses").fetchone()
        if total <= self._max_bytes:
            return
        self._db.execute("DELETE FROM responses WHERE expires_at <= ?", (now,))
        (total,) = self._db.execute("SELECT COALESCE(SUM(bytes), 0) FROM responses").fetchone()
        while total > self._max_bytes * 0.9:
            row = self._db.execute(
                "SELECT url, bytes FROM responses ORDER BY used_at LIMIT 1"
            ).fetchone()
            if row is None:
                return
            self._db.execute("DELETE FROM responses WHERE url = ?", (row[0],))
            total -= row[1]
