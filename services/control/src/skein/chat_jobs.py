"""Durable full-duplex Router chat jobs: enqueue, claim, finish and cancel.

The HTTP request that submits a chat job returns at once with a job id; the Router's
background queue processes one job at a time when its session has no running turn. A
running job is cancelled cooperatively by cancelling its asyncio task; the queue marks it
cancelled and clears any half-written running turn so the session is usable again.
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from skein import db

TERMINAL = ("done", "failed", "cancelled")


def _view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "job_id": str(row["id"]),
        "session_id": str(row["session_id"]),
        "message": str(row["message"]),
        "client_message_id": str(row["client_message_id"] or ""),
        "state": str(row["state"]),
        "reply": str(row["reply"] or ""),
        "actions": db.json_list(row["actions"]),
        "tools": db.json_list(row["tools"]),
        "error": str(row["error"] or ""),
        "cancel_requested": bool(int(row["cancel_requested"] or 0)),
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "updated_at": row["updated_at"],
    }


def get(conn: sqlite3.Connection, job_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM router_chat_jobs WHERE id = ?", (job_id,)
    ).fetchone()
    return _view(row) if row is not None else None


def find_by_client_message(
    conn: sqlite3.Connection, session_id: str, client_message_id: str
) -> dict[str, Any] | None:
    if not client_message_id:
        return None
    row = conn.execute(
        "SELECT * FROM router_chat_jobs WHERE session_id = ? AND client_message_id = ?",
        (session_id, client_message_id),
    ).fetchone()
    return _view(row) if row is not None else None


def enqueue(
    conn: sqlite3.Connection,
    session_id: str,
    principal: dict[str, Any],
    message: str,
    client_message_id: str = "",
) -> tuple[dict[str, Any], bool]:
    """Insert a queued job; an identical client_message_id returns the existing job."""
    now = time.time()
    with db.write_transaction(conn) as tx:
        existing = find_by_client_message(tx, session_id, client_message_id)
        if existing is not None:
            return existing, False
        job_id = db.new_id()
        tx.execute(
            "INSERT INTO router_chat_jobs"
            " (id, session_id, principal, message, client_message_id, state,"
            "  created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)",
            (
                job_id,
                session_id,
                json.dumps(principal, ensure_ascii=False),
                message[:16000],
                client_message_id,
                now,
                now,
            ),
        )
        db.record_audit(
            tx,
            str(principal.get("sub") or "router"),
            "router.chat_job_enqueue",
            {"job_id": job_id, "session_id": session_id},
        )
    row = conn.execute("SELECT * FROM router_chat_jobs WHERE id = ?", (job_id,)).fetchone()
    return _view(row), True


def list_jobs(
    conn: sqlite3.Connection, *, session_id: str = "", limit: int = 50
) -> list[dict[str, Any]]:
    size = max(1, min(int(limit), 200))
    if session_id:
        rows = conn.execute(
            "SELECT * FROM router_chat_jobs WHERE session_id = ?"
            " ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (session_id, size),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM router_chat_jobs ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (size,),
        ).fetchall()
    return [_view(row) for row in rows]


def claim_next(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Claim the oldest queued job whose session has no running turn."""
    now = time.time()
    with db.write_transaction(conn) as tx:
        rows = tx.execute(
            "SELECT * FROM router_chat_jobs WHERE state = 'queued'"
            " ORDER BY created_at ASC, rowid ASC LIMIT 100"
        ).fetchall()
        chosen: str | None = None
        for row in rows:
            busy = tx.execute(
                "SELECT 1 FROM router_turns WHERE session_id = ? AND state = 'running'",
                (str(row["session_id"]),),
            ).fetchone()
            if busy is not None:
                continue
            cursor = tx.execute(
                "UPDATE router_chat_jobs SET state = 'running', started_at = ?,"
                " updated_at = ? WHERE id = ? AND state = 'queued'",
                (now, now, str(row["id"])),
            )
            if cursor.rowcount == 1:
                chosen = str(row["id"])
                break
    return get(conn, chosen) if chosen else None


def finish(
    conn: sqlite3.Connection,
    job_id: str,
    state: str,
    *,
    reply: str = "",
    actions: list | None = None,
    tools: list | None = None,
    error: str = "",
) -> dict[str, Any] | None:
    if state not in ("done", "failed", "cancelled"):
        raise ValueError(f"invalid job state: {state}")
    now = time.time()
    with db.write_transaction(conn) as tx:
        cursor = tx.execute(
            "UPDATE router_chat_jobs SET state = ?, reply = ?, actions = ?, tools = ?,"
            " error = ?, finished_at = ?, updated_at = ?"
            " WHERE id = ? AND state IN ('queued', 'running')",
            (
                state,
                reply[:16000],
                json.dumps(actions or [], ensure_ascii=False),
                json.dumps(tools or [], ensure_ascii=False),
                error[:1000],
                now,
                now,
                job_id,
            ),
        )
        if cursor.rowcount == 1:
            db.record_audit(
                tx,
                "router",
                "router.chat_job_" + state,
                {"job_id": job_id, "error": error[:200]},
            )
    return get(conn, job_id)


def request_cancel(conn: sqlite3.Connection, job_id: str) -> dict[str, Any] | None:
    row = get(conn, job_id)
    if row is None:
        return None
    if row["state"] in TERMINAL:
        return row
    now = time.time()
    with db.write_transaction(conn) as tx:
        if row["state"] == "queued":
            tx.execute(
                "UPDATE router_chat_jobs SET state = 'cancelled', error = 'cancelled',"
                " finished_at = ?, updated_at = ? WHERE id = ? AND state = 'queued'",
                (now, now, job_id),
            )
            db.record_audit(tx, "router", "router.chat_job_cancel", {"job_id": job_id})
        else:
            tx.execute(
                "UPDATE router_chat_jobs SET cancel_requested = 1, updated_at = ?"
                " WHERE id = ? AND state = 'running'",
                (now, job_id),
            )
            db.record_audit(tx, "router", "router.chat_job_stop", {"job_id": job_id})
    return get(conn, job_id)


def mark_cancelled(conn: sqlite3.Connection, job_id: str) -> dict[str, Any] | None:
    return finish(conn, job_id, "cancelled", error="cancelled")


def recover_interrupted(conn: sqlite3.Connection, *, now: float | None = None) -> list[dict]:
    """Settle every job a crash left ``running`` and clear its unfinished turn.

    A fresh process has no task behind a ``running`` row, so keeping it would leave it
    non-terminal forever. A stop requested before the crash settles as ``cancelled``;
    everything else becomes ``failed`` with ``error='interrupted'``.
    """
    current = time.time() if now is None else now
    recovered: list[dict] = []
    with db.write_transaction(conn) as tx:
        rows = tx.execute(
            "SELECT id, session_id, cancel_requested FROM router_chat_jobs"
            " WHERE state = 'running' ORDER BY created_at, rowid"
        ).fetchall()
        for row in rows:
            job_id = str(row["id"])
            session_id = str(row["session_id"])
            cancelled = bool(int(row["cancel_requested"] or 0))
            state = "cancelled" if cancelled else "failed"
            error = "cancelled" if cancelled else "interrupted"
            tx.execute(
                "UPDATE router_chat_jobs SET state = ?, error = ?, finished_at = ?,"
                " updated_at = ? WHERE id = ? AND state = 'running'",
                (state, error, current, current, job_id),
            )
            tx.execute(
                "UPDATE router_turns SET state = 'failed', error = ?, finished_at = ?"
                " WHERE session_id = ? AND state = 'running'",
                (error, current, session_id),
            )
            db.record_audit(
                tx,
                "router",
                "router.chat_job_" + state,
                {"job_id": job_id, "error": error},
            )
            recovered.append(
                {
                    "job_id": job_id,
                    "session_id": session_id,
                    "state": state,
                    "error": error,
                }
            )
    return recovered
