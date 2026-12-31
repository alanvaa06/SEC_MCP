"""On-disk cache of SEC responses.

A filed document never changes, so it is kept without an expiry. Indexes and company facts do
change and carry one. The least recently used bodies go first when the cache is full.
"""

import logging
import sqlite3
import threading
import time
import zlib
from pathlib import Path

from sec_filings_mcp.sec.database import open_database

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS responses (
    url TEXT PRIMARY KEY, body BLOB NOT NULL, bytes INTEGER NOT NULL,
    expires_at REAL, used_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS responses_by_use ON responses (used_at, bytes);
CREATE TABLE IF NOT EXISTS accessions (accession TEXT PRIMARY KEY, cik TEXT NOT NULL);
"""


class ResponseCache:
    """URL to body, plus the one fact an accession number does not carry: whose it is.

    A cache that cannot be read or written, on a full disk for one, only makes answers slower.
    """

    def __init__(self, path: Path, max_bytes: int) -> None:
        self._max_bytes = max_bytes
        self._lock = threading.Lock()
        self._db = open_database(path, _SCHEMA)

    def get(self, url: str) -> bytes | None:
        """Return the stored body, unless it has expired."""
        now = time.time()
        try:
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
        except (sqlite3.DatabaseError, zlib.error) as error:
            logger.warning("The cache could not be read: %s", error)
            return None

    def put(self, url: str, body: bytes, ttl_seconds: float | None) -> None:
        """Store a body; `None` keeps it until space runs out."""
        packed, now = zlib.compress(body, 3), time.time()
        expires_at = None if ttl_seconds is None else now + ttl_seconds
        try:
            with self._lock:
                self._db.execute(
                    "INSERT OR REPLACE INTO responses VALUES (?, ?, ?, ?, ?)",
                    (url, packed, len(packed), expires_at, now),
                )
                self._evict(now)
        except sqlite3.DatabaseError as error:
            logger.warning("The cache could not be written: %s", error)

    def remember_filers(self, owners: dict[str, str]) -> None:
        """Record which CIK each accession number was filed under."""
        try:
            with self._lock, self._db:
                self._db.execute("BEGIN IMMEDIATE")
                self._db.executemany(
                    "INSERT OR IGNORE INTO accessions VALUES (?, ?)", list(owners.items())
                )
        except sqlite3.DatabaseError as error:
            logger.warning("The cache could not be written: %s", error)

    def filer_of(self, accession: str) -> str | None:
        """Return the CIK an accession number was seen under, if any."""
        try:
            with self._lock:
                row = self._db.execute(
                    "SELECT cik FROM accessions WHERE accession = ?", (accession,)
                ).fetchone()
        except sqlite3.DatabaseError as error:
            logger.warning("The cache could not be read: %s", error)
            return None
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
