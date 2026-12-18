"""Thread observations: tickets follow other Threads without taking their write slot.

A ticket can subscribe to additional Threads in observe mode; the subscription is a
``thread_bindings`` row with ``mode='observe'`` (never competing with the single active
write binding). Every new non-ignored trigger on an observed Thread is recorded in
``thread_observations`` for each observing ticket and is later inlined into that ticket's
Context Bundle and dispatch prompt. The observed Thread's write owner and routing do not
change.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

from skein import db, store

MAX_OBSERVERS_PER_THREAD = 50
MAX_EXCERPT_CHARS = 300


def _redact(text: object) -> str:
    from skein.context import redact

    return redact(text)


def _thread_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "source": str(row["source"]),
        "thread_key": str(row["thread_key"]),
    }


def _resolve_thread(
    conn: sqlite3.Connection, *, thread_id: str = "", thread_key: str = "", source: str = ""
) -> sqlite3.Row:
    raw_id = str(thread_id or "").strip()
    if raw_id:
        row = conn.execute(
            "SELECT id, source, thread_key FROM threads WHERE id = ?", (raw_id,)
        ).fetchone()
        if row is None:
            raise ValueError("thread_not_found")
        return row
    key = str(thread_key or "").strip()
    if not key:
        raise ValueError("thread_id or thread_key is required")
    if source:
        row = conn.execute(
            "SELECT id, source, thread_key FROM threads"
            " WHERE source = ? AND thread_key = ?",
            (source.strip(), key),
        ).fetchone()
    else:
        rows = conn.execute(
            "SELECT id, source, thread_key FROM threads WHERE thread_key = ?",
            (key,),
        ).fetchall()
        if len(rows) > 1:
            raise ValueError("thread_ambiguous")
        row = rows[0] if rows else None
    if row is None:
        raise ValueError("thread_not_found")
    return row


def subscribe(
    conn: sqlite3.Connection,
    ticket_ref: str,
    *,
    thread_id: str = "",
    thread_key: str = "",
    source: str = "",
    actor: str = "",
) -> dict[str, Any]:
    """Subscribe a ticket to observe one Thread; idempotent while an observe row is active."""
    ticket = store.ticket_ref(conn, ticket_ref)
    if ticket is None:
        raise ValueError("ticket_not_found")
    thread = _resolve_thread(conn, thread_id=thread_id, thread_key=thread_key, source=source)
    ticket_id = str(ticket["id"])
    thread_row_id = str(thread["id"])
    if thread_row_id == str(ticket["thread_id"]):
        return {
            "ok": True,
            "noop": True,
            "mode": "write",
            "ticket_id": ticket_id,
            "thread": _thread_view(thread),
        }
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = conn.execute(
            "SELECT mode, state FROM thread_bindings"
            " WHERE thread_id = ? AND work_kind = 'ticket' AND work_id = ?",
            (thread_row_id, ticket_id),
        ).fetchone()
        if existing is not None and existing["state"] == "active" and existing["mode"] == "write":
            conn.execute("COMMIT")
            return {
                "ok": True,
                "noop": True,
                "mode": "write",
                "ticket_id": ticket_id,
                "thread": _thread_view(thread),
            }
        if existing is None:
            count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM thread_bindings"
                    " WHERE thread_id = ? AND work_kind = 'ticket'"
                    " AND mode = 'observe' AND state = 'active'",
                    (thread_row_id,),
                ).fetchone()[0]
            )
            if count >= MAX_OBSERVERS_PER_THREAD:
                conn.execute("ROLLBACK")
                raise ValueError("too_many_observers")
            conn.execute(
                "INSERT INTO thread_bindings"
                " (thread_id, work_kind, work_id, mode, state, created_at)"
                " VALUES (?, 'ticket', ?, 'observe', 'active', ?)",
                (thread_row_id, ticket_id, now),
            )
        else:
            conn.execute(
                "UPDATE thread_bindings SET mode = 'observe', state = 'active',"
                " released_at = NULL WHERE thread_id = ? AND work_kind = 'ticket'"
                " AND work_id = ?",
                (thread_row_id, ticket_id),
            )
        db.record_audit(
            conn,
            actor.strip()[:120] or "skein",
            "observation.subscribe",
            {
                "ticket_id": ticket_id,
                "thread_id": thread_row_id,
                "source": str(thread["source"]),
                "thread_key": str(thread["thread_key"]),
            },
        )
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return {
        "ok": True,
        "noop": False,
        "mode": "observe",
        "ticket_id": ticket_id,
        "thread": _thread_view(thread),
    }


def unsubscribe(
    conn: sqlite3.Connection, ticket_ref: str, *, thread_id: str, actor: str = ""
) -> bool:
    """Release one observe subscription; a write binding is never released here."""
    ticket = store.ticket_ref(conn, ticket_ref)
    if ticket is None or not thread_id.strip():
        return False
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        changed = conn.execute(
            "UPDATE thread_bindings SET state = 'released', released_at = ?"
            " WHERE thread_id = ? AND work_kind = 'ticket' AND work_id = ?"
            " AND mode = 'observe' AND state = 'active'",
            (now, thread_id.strip(), str(ticket["id"])),
        ).rowcount
        if changed:
            db.record_audit(
                conn,
                actor.strip()[:120] or "skein",
                "observation.unsubscribe",
                {"ticket_id": str(ticket["id"]), "thread_id": thread_id.strip()},
            )
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return changed == 1


def list_subscriptions(conn: sqlite3.Connection, ticket_ref: str) -> list[dict[str, Any]]:
    ticket = store.ticket_ref(conn, ticket_ref)
    if ticket is None:
        raise ValueError("ticket_not_found")
    rows = conn.execute(
        "SELECT b.thread_id, b.mode, b.state, b.created_at, b.released_at,"
        " th.source, th.thread_key"
        " FROM thread_bindings AS b JOIN threads AS th ON th.id = b.thread_id"
        " WHERE b.work_kind = 'ticket' AND b.work_id = ? AND b.state = 'active'"
        " AND b.mode = 'observe'"
        " ORDER BY b.created_at ASC",
        (str(ticket["id"]),),
    ).fetchall()
    return [
        {
            "thread_id": str(row["thread_id"]),
            "source": str(row["source"]),
            "thread_key": str(row["thread_key"]),
            "mode": str(row["mode"]),
            "state": str(row["state"]),
            "created_at": row["created_at"],
        }
        for row in rows
    ]


def record_for_trigger(
    conn: sqlite3.Connection,
    trigger_id: str,
    thread_id: str,
    *,
    exclude_ticket_id: str = "",
    now: float | None = None,
) -> list[str]:
    """Record one durable observation per active observing ticket (caller owns transaction)."""
    now = now if now is not None else time.time()
    rows = conn.execute(
        "SELECT work_id FROM thread_bindings"
        " WHERE thread_id = ? AND work_kind = 'ticket' AND mode = 'observe'"
        " AND state = 'active' AND work_id <> ?"
        " ORDER BY created_at ASC LIMIT ?",
        (thread_id, exclude_ticket_id, MAX_OBSERVERS_PER_THREAD),
    ).fetchall()
    created: list[str] = []
    for row in rows:
        observation_id = db.new_id()
        cursor = conn.execute(
            "INSERT OR IGNORE INTO thread_observations"
            " (id, trigger_id, thread_id, ticket_id, state, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'recorded', ?, ?)",
            (observation_id, trigger_id, thread_id, str(row["work_id"]), now, now),
        )
        if cursor.rowcount == 1:
            created.append(observation_id)
    return created


def _trigger_title(row: sqlite3.Row) -> str:
    payload = db.json_object(row["payload"])
    meta = payload.get("_skein") if isinstance(payload.get("_skein"), dict) else {}
    stored = meta.get("title") if isinstance(meta.get("title"), str) else ""
    if stored.strip():
        return stored.strip()[:200]
    text = " ".join(str(row["text"] or "").split())
    return (text[:120] or f"Trigger {row['trigger_id']}")[:200]


def list_observations(
    conn: sqlite3.Connection, ticket_ref: str, *, limit: int = 20
) -> list[dict[str, Any]]:
    ticket = store.ticket_ref(conn, ticket_ref)
    if ticket is None:
        return []
    rows = conn.execute(
        "SELECT o.id, o.trigger_id, o.thread_id, o.state, o.created_at,"
        " th.source AS thread_source, th.thread_key,"
        " tr.source AS trigger_source, tr.actor, tr.text, tr.payload,"
        " tr.event_type, tr.source_url"
        " FROM thread_observations AS o"
        " JOIN threads AS th ON th.id = o.thread_id"
        " LEFT JOIN triggers AS tr ON tr.id = o.trigger_id"
        " WHERE o.ticket_id = ? ORDER BY o.created_at DESC, o.rowid DESC LIMIT ?",
        (str(ticket["id"]), max(1, min(int(limit), 100))),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        title = _redact(_trigger_title(row))
        excerpt = " ".join(str(row["text"] or "").split())
        excerpt = _redact(excerpt)[:MAX_EXCERPT_CHARS]
        out.append(
            {
                "id": str(row["id"]),
                "trigger_id": str(row["trigger_id"]),
                "thread_id": str(row["thread_id"]),
                "thread_key": str(row["thread_key"] or ""),
                "source": str(row["trigger_source"] or row["thread_source"] or ""),
                "actor": str(row["actor"] or ""),
                "title": title,
                "text": excerpt,
                "event_type": str(row["event_type"] or ""),
                "source_url": str(row["source_url"] or ""),
                "state": str(row["state"]),
                "created_at": row["created_at"],
                "refs": {
                    "trigger_id": str(row["trigger_id"]),
                    "thread_id": str(row["thread_id"]),
                    "ticket_id": str(ticket["id"]),
                },
            }
        )
    return out


def for_context(opaque_conn: sqlite3.Connection, ticket_id: str, *, limit: int = 5) -> list[dict]:
    return list_observations(opaque_conn, ticket_id, limit=limit)
