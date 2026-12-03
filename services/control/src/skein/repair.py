"""Recover work that has no live owner.

A dispatch is an in-flight promise: tickets in ``assigned``/``running`` are not dispatchable
and the node's capacity counts it. If the node goes away, the promise has to be broken
explicitly. This module is the single place that turns an orphaned dispatch back into a
``staged`` ticket and frees the worker slot.
"""

from __future__ import annotations

import sqlite3
import time

from skein import db, store

NODE_GRACE_S = 60.0
DISPATCH_MAX_AGE_S = 2 * 3600


def orphaned(conn: sqlite3.Connection, now: float | None = None) -> list[sqlite3.Row]:
    current = time.time() if now is None else now
    return list(
        conn.execute(
            "SELECT d.id, d.ticket_id, d.worker_id, d.node_id, d.state, d.updated_at,"
            "       n.status, n.last_seen"
            " FROM dispatches AS d"
            " JOIN nodes AS n ON n.id = d.node_id"
            " WHERE d.state IN ('pending', 'created', 'dispatched')"
            "   AND (n.last_seen < ? OR d.updated_at < ?)"
            " ORDER BY d.updated_at",
            (current - NODE_GRACE_S, current - DISPATCH_MAX_AGE_S),
        )
    )


def converge(conn: sqlite3.Connection, *, now: float | None = None) -> list[dict]:
    """Fail every orphaned dispatch, requeue its ticket, and release its worker."""
    current = time.time() if now is None else now
    changed: list[dict] = []
    for row in orphaned(conn, current):
        offline = str(row["status"]) != "online" or float(row["last_seen"]) < (
            current - NODE_GRACE_S
        )
        reason = "node_offline" if offline else "dispatch_timeout"
        cursor = conn.execute(
            "UPDATE dispatches SET state = 'failed', detail = ?, updated_at = ?"
            " WHERE id = ? AND state IN ('pending', 'created', 'dispatched')",
            (reason, current, row["id"]),
        )
        if cursor.rowcount != 1:
            continue
        ticket_id = str(row["ticket_id"])
        candidate = store.current_candidate(conn, ticket_id)
        if candidate is not None:
            # The worker was not the only owner of the work: keep the candidate as the
            # ticket's review anchor instead of sending it back to a candidate-less stage.
            store.transition_ticket(
                conn, ticket_id, ("assigned", "running", "revising"), "review"
            )
        else:
            store.transition_ticket(
                conn, ticket_id, ("assigned", "running"), "staged"
            )
        conn.execute(
            "UPDATE workers SET state = 'released', updated_at = ? WHERE id = ?",
            (current, row["worker_id"]),
        )
        conn.execute(
            "UPDATE subscriptions SET state = 'released', released_at = ?"
            " WHERE worker_id = ? AND state = 'active'",
            (current, row["worker_id"]),
        )
        db.record_audit(
            conn,
            "skein",
            "dispatch.orphaned",
            {
                "dispatch_id": row["id"],
                "ticket_id": row["ticket_id"],
                "worker_id": row["worker_id"],
                "node_id": row["node_id"],
                "reason": reason,
                "candidate_id": candidate["id"] if candidate is not None else "",
            },
        )
        changed.append(
            {
                "dispatch_id": str(row["id"]),
                "ticket_id": str(row["ticket_id"]),
                "worker_id": str(row["worker_id"]),
                "node_id": str(row["node_id"]),
                "reason": reason,
            }
        )
    return changed


__all__ = ["DISPATCH_MAX_AGE_S", "NODE_GRACE_S", "converge", "orphaned"]
