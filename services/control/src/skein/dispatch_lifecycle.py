"""Shared dispatch lifecycle transitions.

``fail_active_dispatch`` is the single implementation of "this dispatch ended before
delivery": fail it only while non-terminal, return its ticket to review when a candidate
or resume head exists (otherwise to staging) and detach its live writer. Callers wrap it
in their own ``db.write_transaction`` so the transition stays atomic with their audit or
worker bookkeeping.
"""

from __future__ import annotations

import sqlite3
import time

from skein import scheduler, store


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
    if not scheduler.update_dispatch(
        conn,
        dispatch_id,
        state="failed",
        detail=reason[:500],
        keep_final=True,
        now=current,
    ):
        return None
    ticket_id = str(dispatch["ticket_id"])
    candidate = store.current_candidate(conn, ticket_id)
    if str(dispatch["resume_head_sha"] or "") or candidate is not None:
        store.transition_ticket(
            conn, ticket_id, ("assigned", "running", "revising"), "review"
        )
    else:
        store.transition_ticket(
            conn, ticket_id, ("assigned", "running"), "staged"
        )
    store.release_writer(conn, worker_id=str(dispatch["worker_id"]))
    return {
        "dispatch": dispatch,
        "ticket_id": ticket_id,
        "candidate": candidate,
        "worker_id": str(dispatch["worker_id"]),
    }


__all__ = ["fail_active_dispatch"]
