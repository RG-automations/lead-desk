import json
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
-- A human decision about one exact text (content_hash). This row, not the status, permits sending.
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY,
    ticket_id INTEGER NOT NULL REFERENCES tickets (id),
    content_hash TEXT NOT NULL,
    approved_by TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    revoked_at TEXT,
    sent_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    ticket_id INTEGER NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    status_before TEXT,
    status_after TEXT NOT NULL,
    details TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""


def var_dir() -> Path:
    return Path(os.environ.get("VAR_DIR", "var"))


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@contextmanager
def connect():
    """One transaction per block: commit on success, roll back on error, always close."""
    var_dir().mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(var_dir() / "lead.db", isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        # Takes the write lock up front, so check-then-write (e.g. send) cannot run twice at once.
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.rollback()
            raise
        conn.commit()
    finally:
        conn.close()


def get_ticket(conn: sqlite3.Connection, ticket_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()


def log_event(conn, ticket_id: int, actor: str, action: str, before, after, details="") -> None:
    conn.execute(
        "INSERT INTO audit_log (at, ticket_id, actor, action, status_before, status_after, "
        "details) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (now(), ticket_id, actor, action, before, after, details),
    )


def transition(conn, ticket_id: int, actor: str, action: str, details="", **columns) -> None:
    """Update a ticket and write the audit entry in the same transaction."""
    before = get_ticket(conn, ticket_id)["status"]
    if columns:
        names = ", ".join(f"{name} = ?" for name in columns)  # names come from our code only
        values = [json.dumps(v) if isinstance(v, list) else v for v in columns.values()]
        conn.execute(f"UPDATE tickets SET {names} WHERE id = ?", (*values, ticket_id))  # noqa: S608
    log_event(conn, ticket_id, actor, action, before, columns.get("status", before), details)
