"""Versioned runbooks for one service and environment.

A version is append-only: ``save_version`` always inserts the next draft. Enabling a
version retires the previous enabled version of the same runbook in the same
transaction, and a version with no rollback action cannot be enabled.
"""

from __future__ import annotations

import json
import sqlite3
import time

from skein import db


def create_runbook(conn: sqlite3.Connection, *, service_id: str, environment: str, title: str) -> str:
    runbook_id = db.new_id()
    now = time.time()
    conn.execute(
        "INSERT INTO runbooks (id, service_id, environment, title, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (runbook_id, service_id, environment, title, now, now),
    )
    return runbook_id


def save_version(
    conn: sqlite3.Connection,
    runbook_id: str,
    *,
    preconditions: list,
    actions: list,
    rollback: list,
    escalation: str = "",
    approval: str = "",
    observe_window_s: int = 300,
    max_attempts: int = 3,
) -> int:
    """Append the next draft. An enabled version is never updated in place."""
    if not all(isinstance(item, list) for item in (preconditions, actions, rollback)):
        raise ValueError("preconditions, actions and rollback must be lists")
    conn.execute("BEGIN IMMEDIATE")
    try:
        found = conn.execute("SELECT id FROM runbooks WHERE id = ?", (runbook_id,)).fetchone()
        if found is None:
            raise ValueError("runbook_not_found")
        version = int(
            conn.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 FROM runbook_versions WHERE runbook_id = ?",
                (runbook_id,),
            ).fetchone()[0]
        )
        now = time.time()
        conn.execute(
            "INSERT INTO runbook_versions"
            " (runbook_id, version, state, preconditions, actions, rollback, escalation,"
            "  approval, observe_window_s, max_attempts, created_at)"
            " VALUES (?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                runbook_id,
                version,
                _dump(preconditions),
                _dump(actions),
                _dump(rollback),
                escalation,
                approval,
                int(observe_window_s),
                int(max_attempts),
                now,
            ),
        )
        conn.execute("UPDATE runbooks SET updated_at = ? WHERE id = ?", (now, runbook_id))
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return version


def enable_version(conn: sqlite3.Connection, runbook_id: str, version: int) -> str:
    """Enable one version. ``""`` on success; otherwise an error code.

    The version must contain at least one named rollback action. The previous enabled
    version of this runbook is retired in the same transaction.
    """
    if conn.execute("SELECT 1 FROM runbooks WHERE id = ?", (runbook_id,)).fetchone() is None:
        return "runbook_not_found"
    row = conn.execute(
        "SELECT rollback FROM runbook_versions WHERE runbook_id = ? AND version = ?",
        (runbook_id, version),
    ).fetchone()
    if row is None:
        return "version_not_found"
    if not _named(_loads(row["rollback"])):
        return "no_rollback_action"
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "UPDATE runbook_versions SET state = 'retired'"
            " WHERE runbook_id = ? AND state = 'enabled' AND version <> ?",
            (runbook_id, version),
        )
        conn.execute(
            "UPDATE runbook_versions SET state = 'enabled' WHERE runbook_id = ? AND version = ?",
            (runbook_id, version),
        )
        conn.execute("UPDATE runbooks SET updated_at = ? WHERE id = ?", (now, runbook_id))
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return ""


def retire_version(conn: sqlite3.Connection, runbook_id: str, version: int) -> str:
    row = conn.execute(
        "SELECT 1 FROM runbook_versions WHERE runbook_id = ? AND version = ?",
        (runbook_id, version),
    ).fetchone()
    if row is None:
        return "version_not_found"
    now = time.time()
    conn.execute(
        "UPDATE runbook_versions SET state = 'retired' WHERE runbook_id = ? AND version = ?",
        (runbook_id, version),
    )
    conn.execute("UPDATE runbooks SET updated_at = ? WHERE id = ?", (now, runbook_id))
    return ""


def get_runbook(conn: sqlite3.Connection, runbook_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM runbooks WHERE id = ?", (runbook_id,)).fetchone()
    if row is None:
        return None
    book = dict(row)
    book["versions"] = [
        _version_view(item)
        for item in conn.execute(
            "SELECT * FROM runbook_versions WHERE runbook_id = ? ORDER BY version",
            (runbook_id,),
        )
    ]
    return book


def list_runbooks(conn: sqlite3.Connection, *, service_id: str = "") -> list[dict]:
    if service_id:
        rows = conn.execute(
            "SELECT id FROM runbooks WHERE service_id = ? ORDER BY updated_at DESC, id",
            (service_id,),
        )
    else:
        rows = conn.execute("SELECT id FROM runbooks ORDER BY updated_at DESC, id")
    books = []
    for row in rows:
        book = get_runbook(conn, row["id"])
        if book is not None:
            books.append(book)
    return books


def enabled_version(conn: sqlite3.Connection, *, service_id: str, environment: str) -> dict | None:
    """The enabled version for this service.

    Exact ``(service_id, environment)`` wins. Otherwise the enabled version of a runbook
    with the same service and an empty environment.
    """
    found = _find_enabled(conn, service_id, environment)
    if found is None and environment != "":
        found = _find_enabled(conn, service_id, "")
    return found


def _find_enabled(conn: sqlite3.Connection, service_id: str, environment: str) -> dict | None:
    row = conn.execute(
        "SELECT v.*, r.service_id, r.environment, r.title"
        " FROM runbook_versions v"
        " JOIN runbooks r ON r.id = v.runbook_id"
        " WHERE r.service_id = ? AND r.environment = ? AND v.state = 'enabled'"
        " ORDER BY v.created_at DESC, v.version DESC LIMIT 1",
        (service_id, environment),
    ).fetchone()
    if row is None:
        return None
    view = _version_view(row)
    view["runbook_id"] = row["runbook_id"]
    view["service_id"] = row["service_id"]
    view["environment"] = row["environment"]
    view["title"] = row["title"]
    return view


def _version_view(row: sqlite3.Row) -> dict:
    view = dict(row)
    view["preconditions"] = _loads(view.get("preconditions"))
    view["actions"] = _loads(view.get("actions"))
    view["rollback"] = _loads(view.get("rollback"))
    return view


def _named(items: list) -> bool:
    return any(isinstance(item, dict) and str(item.get("name") or "").strip() for item in items)


def _dump(value: list) -> str:
    return json.dumps(value, ensure_ascii=False)


def _loads(value: object) -> list:
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    return parsed if isinstance(parsed, list) else []


__all__ = [
    "create_runbook",
    "enable_version",
    "enabled_version",
    "get_runbook",
    "list_runbooks",
    "retire_version",
    "save_version",
]
