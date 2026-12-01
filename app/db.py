import os
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    name TEXT NOT NULL,
    company TEXT NOT NULL,
    message TEXT NOT NULL,
    status TEXT NOT NULL,
    category TEXT,
    urgency TEXT,
    purchase_intent INTEGER,
    ai_source TEXT,
    retrieved TEXT NOT NULL DEFAULT '[]',
    draft TEXT,
    draft_sources TEXT NOT NULL DEFAULT '[]',
    draft_source TEXT,
    violations TEXT NOT NULL DEFAULT '[]'
);
"""


def var_dir() -> Path:
    return Path(os.environ.get("VAR_DIR", "var"))


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@contextmanager
def connect():
    """One transaction per block: commit on success, roll back on error, always close."""
    var_dir().mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(var_dir() / "lead.db")
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        with conn:
            yield conn
    finally:
        conn.close()
