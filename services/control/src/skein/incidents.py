"""Incident records and how raw service events join them.

An event with a fingerprint joins the one active incident for
``(service, environment, fingerprint)``. An empty fingerprint never joins an existing
incident. The same ``(incident, kind, source, external_id)`` is ignored when
``external_id`` is non-empty. A non-empty ``external_id`` that already sits on a
different active incident of the same service is ambiguous: the event is not merged.
The partial unique index allows only one active row per fingerprint, so the separate
incident keeps a blank fingerprint. Both incident ids and the requested fingerprint
are stored on an ``ambiguous`` event.

``recovered`` and ``closed`` are terminal for that row. The same fingerprint can open
a new incident afterwards.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager

from skein import db
from skein.services import get_service

ACTIVE_STATES = ("open", "recovering", "escalated")
INCIDENT_STATES = ACTIVE_STATES + ("recovered", "closed")

_INCIDENT_FIELDS = (
    "id",
    "service_id",
    "environment",
    "fingerprint",
    "state",
    "title",
    "ticket_id",
    "opened_at",
    "updated_at",
    "recovered_at",
    "closed_at",
)

_INSERT_INCIDENT = (
    "INSERT INTO incidents"
    " (id, service_id, environment, fingerprint, state, title, ticket_id,"
    "  opened_at, updated_at)"
    " VALUES (?, ?, ?, ?, 'open', ?, '', ?, ?)"
    " ON CONFLICT (service_id, environment, fingerprint)"
    " WHERE fingerprint <> '' AND state IN ('open','recovering','escalated')"
    " DO NOTHING"
)

_INSERT_EVENT = (
    "INSERT INTO incident_events"
    " (id, incident_id, kind, source, external_id, detail, created_at)"
    " VALUES (?, ?, ?, ?, ?, ?, ?)"
    " ON CONFLICT (incident_id, kind, source, external_id)"
    " WHERE external_id <> ''"
    " DO NOTHING"
)


@contextmanager
def _transaction(conn: sqlite3.Connection) -> Iterator[None]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def _load_obj(value: object) -> dict:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or not value:
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _incident_dict(row: sqlite3.Row) -> dict:
    return {key: row[key] for key in _INCIDENT_FIELDS}


def _event_dict(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "incident_id": row["incident_id"],
        "kind": row["kind"],
        "source": row["source"],
        "external_id": row["external_id"],
        "detail": _load_obj(row["detail"]),
        "created_at": row["created_at"],
    }


def _events(conn: sqlite3.Connection, incident_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, incident_id, kind, source, external_id, detail, created_at"
        " FROM incident_events WHERE incident_id = ? ORDER BY created_at, rowid",
        (incident_id,),
    ).fetchall()
    return [_event_dict(row) for row in rows]


def _active(
    conn: sqlite3.Connection, service_id: str, environment: str, fingerprint: str
) -> sqlite3.Row | None:
    if not fingerprint:
        return None
    placeholders = ", ".join("?" for _ in ACTIVE_STATES)
    return conn.execute(
        "SELECT * FROM incidents"
        " WHERE service_id = ? AND environment = ? AND fingerprint = ?"
        f" AND state IN ({placeholders})",
        (service_id, environment, fingerprint, *ACTIVE_STATES),
    ).fetchone()


def _inserted(conn: sqlite3.Connection, before: int) -> bool:
    return conn.total_changes > before


def _dump(detail: dict) -> str:
    return json.dumps(detail, ensure_ascii=False)


def _ok(**extra: object) -> dict:
    body: dict[str, object] = {
        "ok": True,
        "created": False,
        "merged": False,
        "ambiguous": False,
        "duplicate": False,
        "incident_id": "",
        "service_event_id": "",
        "event_id": "",
    }
    body.update(extra)
    return body


def _append_event(
    conn: sqlite3.Connection,
    incident_id: str,
    *,
    kind: str,
    source: str,
    external_id: str,
    detail: dict,
    now: float,
) -> str:
    """Insert one incident event. An empty id means the external id was already recorded."""
    event_id = db.new_id()
    before = conn.total_changes
    conn.execute(
        _INSERT_EVENT,
        (event_id, incident_id, kind, source, external_id, _dump(detail), now),
    )
    if _inserted(conn, before):
        return event_id
    return ""


def _open(
    conn: sqlite3.Connection,
    *,
    service_id: str,
    environment: str,
    fingerprint: str,
    title: str,
    now: float,
) -> tuple[str, bool]:
    """Insert an incident. A lost race returns the active row that already owns the key."""
    incident_id = db.new_id()
    before = conn.total_changes
    conn.execute(
        _INSERT_INCIDENT,
        (incident_id, service_id, environment, fingerprint, title, now, now),
    )
    if _inserted(conn, before):
        return incident_id, True
    existing = _active(conn, service_id, environment, fingerprint)
    if existing is None:
        raise RuntimeError("active incident missing after fingerprint conflict")
    return str(existing["id"]), False


def _touch(conn: sqlite3.Connection, incident_id: str, now: float) -> None:
    conn.execute(
        "UPDATE incidents SET updated_at = ? WHERE id = ?",
        (now, incident_id),
    )


def _other_owner(
    conn: sqlite3.Connection, service_id: str, external_id: str, exclude_id: str
) -> str:
    if not external_id:
        return ""
    placeholders = ", ".join("?" for _ in ACTIVE_STATES)
    row = conn.execute(
        "SELECT i.id FROM incident_events AS e"
        " JOIN incidents AS i ON i.id = e.incident_id"
        " WHERE e.external_id = ? AND i.service_id = ? AND i.id <> ?"
        f" AND i.state IN ({placeholders})"
        " LIMIT 1",
        (external_id, service_id, exclude_id, *ACTIVE_STATES),
    ).fetchone()
    return str(row["id"]) if row is not None else ""


def _has_ambiguous(
    conn: sqlite3.Connection, incident_id: str, source: str, external_id: str
) -> bool:
    row = conn.execute(
        "SELECT 1 FROM incident_events"
        " WHERE incident_id = ? AND kind = 'ambiguous' AND source = ?"
        " AND external_id = ? LIMIT 1",
        (incident_id, source, external_id),
    ).fetchone()
    return row is not None


def _ambiguous(
    conn: sqlite3.Connection,
    found: sqlite3.Row,
    *,
    service_id: str,
    environment: str,
    fingerprint: str,
    title: str,
    kind: str,
    source: str,
    external_id: str,
    payload: dict,
    service_event_id: str,
    now: float,
) -> dict:
    # A second active row with this fingerprint would violate
    # idx_incidents_active_fingerprint, so the separate record is stored with a
    # blank fingerprint. The requested fingerprint stays on the ambiguous detail.
    if _has_ambiguous(conn, str(found["id"]), source, external_id):
        return _ok(
            duplicate=True,
            ambiguous=True,
            incident_id=str(found["id"]),
            service_event_id=service_event_id,
        )
    new_id, created = _open(
        conn,
        service_id=service_id,
        environment=environment,
        fingerprint="",
        title=title,
        now=now,
    )
    if not created:
        raise RuntimeError("blank fingerprint collided with an active incident")
    detail = {
        "incidents": [str(found["id"]), new_id],
        "fingerprint": fingerprint,
        "kind": kind,
        "source": source,
        "external_id": external_id,
        "payload": payload,
        "service_event_id": service_event_id,
    }
    old_event = _append_event(
        conn,
        str(found["id"]),
        kind="ambiguous",
        source=source,
        external_id=external_id,
        detail=detail,
        now=now,
    )
    new_event = _append_event(
        conn,
        new_id,
        kind="ambiguous",
        source=source,
        external_id=external_id,
        detail=detail,
        now=now,
    )
    _touch(conn, str(found["id"]), now)
    return _ok(
        created=True,
        ambiguous=True,
        incident_id=new_id,
        service_event_id=service_event_id,
        event_id=new_event or old_event,
    )


def _merge(
    conn: sqlite3.Connection,
    incident_id: str,
    *,
    kind: str,
    source: str,
    external_id: str,
    detail: dict,
    service_event_id: str,
    now: float,
) -> dict:
    event_id = _append_event(
        conn,
        incident_id,
        kind=kind,
        source=source,
        external_id=external_id,
        detail=detail,
        now=now,
    )
    if not event_id:
        return _ok(
            duplicate=True,
            incident_id=incident_id,
            service_event_id=service_event_id,
        )
    _touch(conn, incident_id, now)
    return _ok(
        merged=True,
        incident_id=incident_id,
        service_event_id=service_event_id,
        event_id=event_id,
    )


def _event_detail(payload: dict, service_event_id: str) -> dict:
    return {"payload": payload, "service_event_id": service_event_id}


def _join_or_open(
    conn: sqlite3.Connection,
    *,
    service_id: str,
    environment: str,
    fingerprint: str,
    title: str,
    kind: str,
    source: str,
    external_id: str,
    payload: dict,
    service_event_id: str,
    now: float,
) -> dict:
    detail = _event_detail(payload, service_event_id)
    if not fingerprint:
        incident_id, created = _open(
            conn,
            service_id=service_id,
            environment=environment,
            fingerprint="",
            title=title,
            now=now,
        )
        if not created:
            raise RuntimeError("blank fingerprint collided with an active incident")
        event_id = _append_event(
            conn,
            incident_id,
            kind=kind,
            source=source,
            external_id=external_id,
            detail=detail,
            now=now,
        )
        return _ok(
            created=True,
            incident_id=incident_id,
            service_event_id=service_event_id,
            event_id=event_id,
        )

    found = _active(conn, service_id, environment, fingerprint)
    if found is None:
        incident_id, created = _open(
            conn,
            service_id=service_id,
            environment=environment,
            fingerprint=fingerprint,
            title=title,
            now=now,
        )
        if created:
            event_id = _append_event(
                conn,
                incident_id,
                kind=kind,
                source=source,
                external_id=external_id,
                detail=detail,
                now=now,
            )
            return _ok(
                created=True,
                incident_id=incident_id,
                service_event_id=service_event_id,
                event_id=event_id,
            )
        # Two events inserted the same active fingerprint together. The winner is
        # the row to join; do not raise IntegrityError.
        found = _active(conn, service_id, environment, fingerprint)
        if found is None:
            raise RuntimeError("active incident missing after fingerprint conflict")
    if _other_owner(conn, service_id, external_id, str(found["id"])):
        return _ambiguous(
            conn,
            found,
            service_id=service_id,
            environment=environment,
            fingerprint=fingerprint,
            title=title,
            kind=kind,
            source=source,
            external_id=external_id,
            payload=payload,
            service_event_id=service_event_id,
            now=now,
        )
    return _merge(
        conn,
        str(found["id"]),
        kind=kind,
        source=source,
        external_id=external_id,
        detail=detail,
        service_event_id=service_event_id,
        now=now,
    )


def record_event(
    conn: sqlite3.Connection,
    *,
    service_ref: str,
    kind: str,
    source: str,
    external_id: str = "",
    fingerprint: str = "",
    environment: str = "",
    title: str = "",
    payload: dict | None = None,
    occurred_at: float | None = None,
) -> dict:
    """Append one service event and join or open the incident it belongs to."""
    service = get_service(conn, service_ref)
    if service is None:
        return {"ok": False, "reason": "service_not_found"}
    now = time.time()
    occurred = now if occurred_at is None else float(occurred_at)
    body = dict(payload or {})
    label = title or kind
    with _transaction(conn):
        service_event_id = db.new_id()
        conn.execute(
            "INSERT INTO service_events"
            " (id, service_id, kind, source, external_id, payload, occurred_at, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                service_event_id,
                service["id"],
                kind,
                source,
                external_id,
                _dump(body),
                occurred,
                now,
            ),
        )
        return _join_or_open(
            conn,
            service_id=str(service["id"]),
            environment=environment,
            fingerprint=fingerprint,
            title=label,
            kind=kind,
            source=source,
            external_id=external_id,
            payload=body,
            service_event_id=service_event_id,
            now=now,
        )


def open_incident(
    conn: sqlite3.Connection,
    *,
    service_ref: str,
    environment: str = "",
    fingerprint: str = "",
    title: str = "",
) -> dict:
    """Open an incident by hand. An active fingerprint returns the existing row."""
    service = get_service(conn, service_ref)
    if service is None:
        return {"ok": False, "reason": "service_not_found"}
    now = time.time()
    with _transaction(conn):
        incident_id, created = _open(
            conn,
            service_id=str(service["id"]),
            environment=environment,
            fingerprint=fingerprint,
            title=title,
            now=now,
        )
    incident = get_incident(conn, incident_id)
    return {"ok": True, "created": created, "incident": incident}


def set_incident_ticket(conn: sqlite3.Connection, incident_id: str, ticket_id: str) -> str:
    """Point an incident at its root-cause ticket. ``""`` on success."""
    now = time.time()
    cursor = conn.execute(
        "UPDATE incidents SET ticket_id = ?, updated_at = ? WHERE id = ?",
        (ticket_id, now, incident_id),
    )
    if cursor.rowcount == 0:
        return "incident_not_found"
    return ""


def _legal(current: str, target: str) -> bool:
    if target == "closed":
        return current != "closed" and current in INCIDENT_STATES
    if target == "escalated":
        return current in ("open", "recovering", "escalated")
    if target == "recovering":
        return current == "open"
    if target == "recovered":
        return current == "recovering"
    return False


def transition(
    conn: sqlite3.Connection,
    incident_id: str,
    state: str,
    *,
    actor: str,
    note: str = "",
) -> str:
    """Move an incident. ``""`` on success; otherwise an error code.

    Legal moves: ``open → recovering``; ``recovering → recovered``;
    ``open`` / ``recovering`` / ``escalated → escalated``; any non-closed state
    ``→ closed``.
    """
    with _transaction(conn):
        row = conn.execute(
            "SELECT state FROM incidents WHERE id = ?",
            (incident_id,),
        ).fetchone()
        if row is None:
            return "incident_not_found"
        current = str(row["state"])
        if not _legal(current, state):
            return "invalid_transition"
        now = time.time()
        assignments = ["state = ?", "updated_at = ?"]
        params: list[object] = [state, now]
        if state == "recovered":
            assignments.append("recovered_at = ?")
            params.append(now)
        if state == "closed":
            assignments.append("closed_at = ?")
            params.append(now)
        params.append(incident_id)
        conn.execute(
            f"UPDATE incidents SET {', '.join(assignments)} WHERE id = ?",
            params,
        )
        _append_event(
            conn,
            incident_id,
            kind=f"incident.{state}",
            source=actor,
            external_id="",
            detail={"actor": actor, "note": note},
            now=now,
        )
    return ""


def list_incidents(
    conn: sqlite3.Connection, *, service_ref: str = "", state: str = ""
) -> list[dict]:
    clauses: list[str] = []
    params: list[object] = []
    if service_ref:
        service = get_service(conn, service_ref)
        if service is None:
            return []
        clauses.append("service_id = ?")
        params.append(service["id"])
    if state:
        clauses.append("state = ?")
        params.append(state)
    sql = "SELECT * FROM incidents"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY updated_at DESC, id DESC"
    return [_incident_dict(row) for row in conn.execute(sql, params).fetchall()]


def get_incident(conn: sqlite3.Connection, incident_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM incidents WHERE id = ?",
        (incident_id,),
    ).fetchone()
    if row is None:
        return None
    incident = _incident_dict(row)
    incident["events"] = _events(conn, incident_id)
    return incident


def forum_status(conn: sqlite3.Connection, ticket_id: str) -> str:
    """``release_confirmed``, ``merged``, ``proposed_fix``, or ``""``.

    A release service event wins over a merged pull request, which wins over a
    dispatch that was pushed or that carries a head SHA.
    """
    if conn.execute(
        "SELECT 1 FROM service_events WHERE kind = 'release' AND external_id = ? LIMIT 1",
        (ticket_id,),
    ).fetchone():
        return "release_confirmed"
    if conn.execute(
        "SELECT 1 FROM incident_events"
        " WHERE kind = 'pr.merged' AND external_id = ? LIMIT 1",
        (ticket_id,),
    ).fetchone():
        return "merged"
    if conn.execute(
        "SELECT 1 FROM dispatches"
        " WHERE ticket_id = ? AND (pushed = 1 OR head_sha <> '') LIMIT 1",
        (ticket_id,),
    ).fetchone():
        return "proposed_fix"
    return ""


__all__ = [
    "ACTIVE_STATES",
    "INCIDENT_STATES",
    "forum_status",
    "get_incident",
    "list_incidents",
    "open_incident",
    "record_event",
    "set_incident_ticket",
    "transition",
]
