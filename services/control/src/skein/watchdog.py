"""Watchdog facts: signals derived only from rows that already exist.

Every signal points at a concrete dispatch or node so a person can inspect it. The watchdog
process is separate and may file tickets through the HTTP API; it must not write the domain
database.
"""

from __future__ import annotations

import json
import sqlite3
import time


def signals(
    conn: sqlite3.Connection,
    dispatch_timeout_s: float = 3600,
    failure_lookback_s: float = 86400,
    now: float | None = None,
    stall_s: float = 300.0,
) -> list[dict]:
    now = now if now is not None else time.time()
    found: list[dict] = []

    cutoff = now - dispatch_timeout_s
    for row in conn.execute(
        "SELECT id, ticket_id, node_id, updated_at FROM dispatches"
        " WHERE state IN ('dispatched', 'created', 'pending') AND updated_at < ?",
        (cutoff,),
    ):
        found.append(
            {
                "kind": "dispatch_timeout",
                "id": row["id"],
                "ticket_id": row["ticket_id"],
                "node_id": row["node_id"],
                "age_s": int(now - row["updated_at"]),
            }
        )

    # A dispatch that has been running for a while without a more recent attempt is not
    # yet timed out, but it has stopped reporting progress: worth a person's look.
    stall_cutoff = now - stall_s
    for row in conn.execute(
        "SELECT id, ticket_id, node_id, progress, updated_at FROM dispatches"
        " WHERE state IN ('dispatched', 'created', 'pending') AND updated_at < ?"
        " AND updated_at >= ?",
        (stall_cutoff, cutoff),
    ):
        found.append(
            {
                "kind": "dispatch_stalled",
                "id": row["id"],
                "ticket_id": row["ticket_id"],
                "node_id": row["node_id"],
                "age_s": int(now - row["updated_at"]),
                "detail": _progress_detail(row["progress"]),
            }
        )

    since = now - failure_lookback_s
    for row in conn.execute(
        "SELECT id, ticket_id, node_id, detail, updated_at FROM dispatches"
        " WHERE state = 'failed' AND updated_at >= ?",
        (since,),
    ):
        found.append(
            {
                "kind": "dispatch_failed",
                "id": row["id"],
                "ticket_id": row["ticket_id"],
                "node_id": row["node_id"],
                "detail": row["detail"],
            }
        )

    for row in conn.execute(
        "SELECT d.id, d.ticket_id, d.node_id FROM dispatches AS d"
        " JOIN nodes AS n ON n.id = d.node_id"
        " WHERE d.state IN ('dispatched', 'created', 'pending')"
        "   AND (n.status = 'offline' OR n.last_seen < ?)",
        (now - 60,),
    ):
        found.append(
            {
                "kind": "node_offline_with_work",
                "id": row["id"],
                "ticket_id": row["ticket_id"],
                "node_id": row["node_id"],
            }
        )

    return found


def _progress_detail(raw: object) -> str:
    """The last reported step and message, for the stalled-dispatch signal."""
    try:
        progress = json.loads(str(raw or "{}"))
    except (TypeError, ValueError):
        return ""
    if not isinstance(progress, dict):
        return ""
    parts = [str(progress.get(key) or "").strip() for key in ("step", "message")]
    return " · ".join(part for part in parts if part)[:160]
