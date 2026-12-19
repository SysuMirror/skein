"""Shared dispatch lifecycle transitions.

``fail_active_dispatch`` is the single implementation of "this dispatch ended before
delivery": fail it only while non-terminal, return its ticket to review when a candidate
or resume head exists (otherwise to staging) and detach its live writer. Callers wrap it
in their own ``db.write_transaction`` so the transition stays atomic with their audit or
worker bookkeeping.
"""

from __future__ import annotations

import json
import sqlite3
import time

from skein import scheduler, states, store


def mark_dispatch_failed(
    conn: sqlite3.Connection,
    dispatch: sqlite3.Row,
    *,
    detail: str,
    now: float,
    result: dict | None = None,
) -> bool:
    """Move one non-final dispatch to failed, optionally storing its result payload."""
    if str(dispatch["state"]) in scheduler.FINAL_STATES:
        return False
    if result is None:
        return scheduler.update_dispatch(
            conn,
            str(dispatch["id"]),
            state="failed",
            detail=detail[:500],
            keep_final=True,
            now=now,
        )
    cursor = conn.execute(
        "UPDATE dispatches SET state = 'failed', result = ?, detail = ?, updated_at = ?"
        f" WHERE id = ? AND state {states.NON_FINAL_DISPATCH_SQL}",
        (
            json.dumps(result, ensure_ascii=False),
            detail[:500],
            now,
            str(dispatch["id"]),
        ),
    )
    return cursor.rowcount == 1


def failed_ticket_destination(conn: sqlite3.Connection, dispatch: sqlite3.Row) -> str:
    """A failed dispatch keeps a candidate/resume on the review rail, else stages."""
    ticket_id = str(dispatch["ticket_id"])
    candidate = store.current_candidate(conn, ticket_id)
    if str(dispatch["resume_head_sha"] or "") or candidate is not None:
        return "review"
    return "staged"


def fail_active_dispatch(
    conn: sqlite3.Connection,
    dispatch_id: str,
    *,
    reason: str,
    now: float | None = None,
) -> dict | None:
    """Fail one non-terminal dispatch; return its transition facts or None if no-op."""
    current = time.time() if now is None else now
    dispatch = conn.execute(
        "SELECT * FROM dispatches WHERE id = ?", (dispatch_id,)
    ).fetchone()
    if dispatch is None:
        return None
    if not mark_dispatch_failed(conn, dispatch, detail=reason, now=current):
        return None
    ticket_id = str(dispatch["ticket_id"])
    candidate = store.current_candidate(conn, ticket_id)
    destination = failed_ticket_destination(conn, dispatch)
    if destination == "review":
        store.transition_ticket(
            conn, ticket_id, states.WORKER_RUNNING_TICKET_STATES, "review"
        )
    else:
        store.transition_ticket(conn, ticket_id, ("assigned", "running"), "staged")
    store.release_writer(conn, worker_id=str(dispatch["worker_id"]))
    return {
        "dispatch": dispatch,
        "ticket_id": ticket_id,
        "candidate": candidate,
        "worker_id": str(dispatch["worker_id"]),
    }


__all__ = [
    "fail_active_dispatch",
    "failed_ticket_destination",
    "mark_dispatch_failed",
]
