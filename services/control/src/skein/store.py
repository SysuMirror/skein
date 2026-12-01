"""Domain reads and writes for threads and tickets.

All writes go through this module; routes and services do not assemble SQL. A ticket is the
human-visible unit of work; a thread is the conversation key several triggers and tickets
share.
"""

from __future__ import annotations

import sqlite3
import time

from skein import db

ACTIVE_TICKET_STATES = ("staged", "assigned", "running", "review")


def kv_get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def kv_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO kv (key, value) VALUES (?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def ensure_thread(conn: sqlite3.Connection, source: str, thread_key: str) -> str:
    now = time.time()
    conn.execute(
        "INSERT INTO threads (id, source, thread_key, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(source, thread_key) DO UPDATE SET updated_at = excluded.updated_at",
        (db.new_id(), source, thread_key, now, now),
    )
    row = conn.execute(
        "SELECT id FROM threads WHERE source = ? AND thread_key = ?",
        (source, thread_key),
    ).fetchone()
    return str(row["id"]) if row else ""


def create_ticket(
    conn: sqlite3.Connection,
    *,
    title: str,
    thread_id: str,
    source: str,
    external_id: str,
    summary: str = "",
    requester: str = "",
    connector_id: str = "",
) -> str:
    ticket_id = db.new_id()
    code = "SK-" + ticket_id[:8].upper()
    now = time.time()
    conn.execute(
        "INSERT INTO tickets"
        " (id, code, thread_id, connector_id, title, summary, source, external_id, requester,"
        "  status, public_status, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'staged', 'received', ?, ?)",
        (
            ticket_id,
            code,
            thread_id,
            connector_id,
            title,
            summary,
            source,
            external_id,
            requester,
            now,
            now,
        ),
    )
    return ticket_id


def ticket_by_external(
    conn: sqlite3.Connection, source: str, external_id: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM tickets WHERE source = ? AND external_id = ?"
        " ORDER BY created_at DESC LIMIT 1",
        (source, external_id),
    ).fetchone()


def active_ticket_for_thread(
    conn: sqlite3.Connection, thread_id: str
) -> sqlite3.Row | None:
    marks = ",".join("?" for _ in ACTIVE_TICKET_STATES)
    return conn.execute(
        f"SELECT * FROM tickets WHERE thread_id = ? AND status IN ({marks})"
        " ORDER BY created_at DESC LIMIT 1",
        (thread_id, *ACTIVE_TICKET_STATES),
    ).fetchone()


def ticket_ref(conn: sqlite3.Connection, ref: str) -> sqlite3.Row | None:
    value = str(ref or "").strip().lstrip("#").strip()
    if not value:
        return None
    row = conn.execute("SELECT * FROM tickets WHERE id = ?", (value,)).fetchone()
    if row is not None:
        return row
    return conn.execute(
        "SELECT * FROM tickets WHERE upper(code) = upper(?)"
        " ORDER BY created_at DESC LIMIT 1",
        (value,),
    ).fetchone()


def transition_ticket(
    conn: sqlite3.Connection,
    ticket_id: str,
    from_states: tuple[str, ...],
    to_state: str,
) -> bool:
    """Move a ticket only if it is still in one of ``from_states``.

    Returns False when another writer already moved it; the caller must not overwrite a
    terminal state. This is the state guard that prevents a late worker result from reviving
    a cancelled or accepted ticket.
    """
    if not from_states:
        return False
    marks = ",".join("?" for _ in from_states)
    cursor = conn.execute(
        f"UPDATE tickets SET status = ?, updated_at = ? WHERE id = ? AND status IN ({marks})",
        (to_state, time.time(), ticket_id, *from_states),
    )
    return cursor.rowcount == 1
