"""Recover work that has no live owner.

A dispatch is an in-flight promise: tickets in ``assigned``/``running`` are not dispatchable
and the node's capacity counts it. If the node goes away, the promise has to be broken
explicitly. This module is the single place that turns an orphaned dispatch back into a
``staged`` ticket and frees the worker slot.
"""

from __future__ import annotations

import sqlite3
import time

from skein import db, dispatch_lifecycle, states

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
            f" WHERE d.state IN {states.ACTIVE_DISPATCH_SQL}"
            "   AND (n.last_seen < ? OR d.updated_at < ?)"
            " ORDER BY d.updated_at",
            (current - NODE_GRACE_S, current - DISPATCH_MAX_AGE_S),
        )
    )


def converge(conn: sqlite3.Connection, *, now: float | None = None) -> list[dict]:
    """Fail every orphaned dispatch, requeue its ticket, and release its worker."""
    current = time.time() if now is None else now
    changed: list[dict] = []
    with db.write_transaction(conn) as tx:
        for row in orphaned(tx, current):
            offline = str(row["status"]) != "online" or float(row["last_seen"]) < (
                current - NODE_GRACE_S
            )
            reason = "node_offline" if offline else "dispatch_timeout"
            result = dispatch_lifecycle.fail_active_dispatch(
                tx, str(row["id"]), reason=reason, now=current
            )
            if result is None:
                continue
            tx.execute(
                "UPDATE workers SET state = 'released', updated_at = ? WHERE id = ?",
                (current, row["worker_id"]),
            )
            candidate = result["candidate"]
            db.record_audit(
                tx,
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
                    "ticket_id": row["ticket_id"],
                    "worker_id": str(row["worker_id"]),
                    "node_id": row["node_id"],
                    "reason": reason,
                }
            )
    return changed

__all__ = ["DISPATCH_MAX_AGE_S", "NODE_GRACE_S", "converge", "orphaned"]
