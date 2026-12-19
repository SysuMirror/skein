"""Node registry and capacity-based placement.

A node dials in, registers the repository targets it serves and the capabilities it has,
and heartbeats. Placement only considers online nodes that accept the target and have free
worker slots.
"""

from __future__ import annotations

import json
import sqlite3
import time

from skein import db

ONLINE_WINDOW_S = 60.0
ACTIVE_STATES = ("pending", "created", "dispatched")
FINAL_STATES = ("done", "failed", "cancelled")


def upsert_node(
    conn: sqlite3.Connection,
    node_id: str,
    name: str = "",
    host: str = "",
    repo_targets: list[str] | None = None,
    capabilities: list[str] | None = None,
    max_workers: int = 3,
) -> None:
    conn.execute(
        "INSERT INTO nodes"
        " (id, name, host, repo_targets, capabilities, status, max_workers, last_seen)"
        " VALUES (?, ?, ?, ?, ?, 'online', ?, ?)"
        " ON CONFLICT(id) DO UPDATE SET name=excluded.name, host=excluded.host,"
        " repo_targets=excluded.repo_targets, capabilities=excluded.capabilities,"
        " status=CASE WHEN nodes.status = 'draining' THEN 'draining' ELSE 'online' END,"
        " max_workers=excluded.max_workers, last_seen=excluded.last_seen",
        (
            node_id,
            name,
            host,
            json.dumps(repo_targets or []),
            json.dumps(capabilities or []),
            max_workers,
            time.time(),
        ),
    )


def touch(conn: sqlite3.Connection, node_id: str) -> None:
    conn.execute(
        "UPDATE nodes SET last_seen = ?,"
        " status = CASE WHEN status = 'draining' THEN 'draining' ELSE 'online' END"
        " WHERE id = ?",
        (time.time(), node_id),
    )


def set_status(conn: sqlite3.Connection, node_id: str, status: str) -> None:
    conn.execute("UPDATE nodes SET status = ? WHERE id = ?", (status, node_id))


def set_draining(conn: sqlite3.Connection, node_id: str, draining: bool) -> str | None:
    """Stop or resume new placement for one node; returns its new status or None."""
    row = conn.execute("SELECT status FROM nodes WHERE id = ?", (node_id,)).fetchone()
    if row is None:
        return None
    status = "draining" if draining else "online"
    conn.execute("UPDATE nodes SET status = ? WHERE id = ?", (status, node_id))
    return status


def online(conn: sqlite3.Connection, now: float | None = None) -> list[sqlite3.Row]:
    cutoff = (now if now is not None else time.time()) - ONLINE_WINDOW_S
    return list(
        conn.execute(
            "SELECT id, name, host, repo_targets, capabilities, max_workers, last_seen"
            " FROM nodes WHERE status = 'online' AND last_seen >= ?",
            (cutoff,),
        )
    )


def active_count(conn: sqlite3.Connection, node_id: str) -> int:
    marks = ",".join("?" for _ in ACTIVE_STATES)
    row = conn.execute(
        f"SELECT COUNT(*) FROM dispatches WHERE node_id = ? AND state IN ({marks})",
        (node_id, *ACTIVE_STATES),
    ).fetchone()
    return int(row[0])


def _accepts(repo_targets_json: str, repo_target: str | None) -> bool:
    if not repo_target:
        return True
    try:
        targets = json.loads(repo_targets_json)
    except json.JSONDecodeError:
        return False
    return not targets or "*" in targets or repo_target in targets


def online_repo_targets(conn: sqlite3.Connection, now: float | None = None) -> list[str]:
    found: set[str] = set()
    for row in online(conn, now):
        for item in db.json_list(row["repo_targets"]):
            if item:
                found.add(str(item))
    return sorted(found)


def _has_capabilities(row: sqlite3.Row, required: list[str] | tuple[str, ...] | None) -> bool:
    if not required:
        return True
    have = {str(item) for item in db.json_list(row["capabilities"])}
    return all(str(item) in have for item in required)


def pick_node(
    conn: sqlite3.Connection,
    repo_target: str | None = None,
    now: float | None = None,
    only_node: str = "",
    required_capabilities: list[str] | tuple[str, ...] | None = None,
) -> str | None:
    """Pick an online, under-capacity, capable node for a repo target.

    ``only_node`` restricts the choice to one node — used when a candidate is only
    available there (an unpushed head exists solely in that node's repository).
    """
    candidates = [
        row
        for row in online(conn, now)
        if (not only_node or str(row["id"]) == only_node)
        and _accepts(row["repo_targets"], repo_target)
        and _has_capabilities(row, required_capabilities)
        and active_count(conn, row["id"]) < row["max_workers"]
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda row: (active_count(conn, row["id"]), row["id"]))
    return candidates[0]["id"]


def missing_capabilities(
    conn: sqlite3.Connection,
    repo_target: str | None = None,
    required_capabilities: list[str] | tuple[str, ...] | None = None,
    now: float | None = None,
    only_node: str = "",
) -> bool:
    """True when online nodes accept the target but none has all required capabilities."""
    required = list(required_capabilities or [])
    if not required:
        return False
    matching = [
        row
        for row in online(conn, now)
        if (not only_node or str(row["id"]) == only_node)
        and _accepts(row["repo_targets"], repo_target)
    ]
    return bool(matching) and not any(_has_capabilities(row, required) for row in matching)


def update_dispatch(
    conn: sqlite3.Connection,
    dispatch_id: str,
    state: str | None = None,
    detail: str | None = None,
    keep_final: bool = False,
    *,
    now: float | None = None,
) -> bool:
    """Update a dispatch, optionally refusing to overwrite a terminal state."""
    sets = ["updated_at = ?"]
    params: list[object] = [time.time() if now is None else now]
    if state is not None:
        sets.append("state = ?")
        params.append(state)
    if detail is not None:
        sets.append("detail = ?")
        params.append(detail)
    sql = f"UPDATE dispatches SET {', '.join(sets)} WHERE id = ?"
    params.append(dispatch_id)
    if keep_final:
        marks = ",".join("?" for _ in FINAL_STATES)
        sql += f" AND state NOT IN ({marks})"
        params.extend(FINAL_STATES)
    cursor = conn.execute(sql, tuple(params))
    return cursor.rowcount == 1


def list_nodes(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT id, name, host, repo_targets, capabilities, status, max_workers, last_seen"
        " FROM nodes ORDER BY id"
    ).fetchall()
    nodes = []
    for row in rows:
        item = dict(row)
        for key in ("repo_targets", "capabilities"):
            item[key] = db.json_list(item[key])
        nodes.append(item)
    return nodes
