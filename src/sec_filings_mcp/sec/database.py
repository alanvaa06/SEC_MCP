"""Opening the small SQLite files that every server on a machine shares."""

import sqlite3
import time
from pathlib import Path

_ATTEMPTS = 50
_PAUSE_SECONDS = 0.1


def open_database(path: Path, schema: str) -> sqlite3.Connection:
    """Open a file, creating it if needed, whatever other servers are doing to it.

    What these files hold can be fetched again, so a damaged one is replaced.
    """
    for attempt in range(1, _ATTEMPTS + 1):
        db = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript(schema)
        except sqlite3.OperationalError:
            # Two servers that start at once both switch the journal, and one is told to wait.
            db.close()
            if attempt == _ATTEMPTS:
                raise
            time.sleep(_PAUSE_SECONDS)
        except sqlite3.DatabaseError:
            db.close()
            for damaged in path.parent.glob(f"{path.name}*"):
                damaged.unlink(missing_ok=True)
        else:
            return db
    raise sqlite3.OperationalError(f"{path} could not be created.")
