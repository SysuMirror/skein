"""Read model for /internal/inbox: work that needs a human, in four card groups.

Cards carry only stable timestamps, so an SSE snapshot of this payload does not churn.
"""

from __future__ import annotations

import json
import sqlite3

from skein import db, states, store

INBOX_GROUPS = ("review", "changes", "decision", "blocked", "disclosure")

_BRAKE_KEY = "router:blocked"
_MIN_LIMIT = 1
_MAX_LIMIT = 200


def build(conn: sqlite3.Connection, *, limit: int = 50) -> dict:
    """The four card groups. Each group is {"count": int, "cards": list[dict]}.

    ``count`` is the FULL untruncated count for the group; ``cards`` holds at most
    ``limit`` (clamped to 1..200) newest-first entries.
    """
    capped = _clamp_limit(limit)
    grouped = {
        "review": _review_group(conn, capped),
        "changes": _changes_group(conn, capped),
        "decision": _decision_group(conn, capped),
        "blocked": _blocked_group(conn, capped),
        "disclosure": _disclosure_group(conn, capped),
    }
    return {name: grouped[name] for name in INBOX_GROUPS}


def _clamp_limit(limit: int) -> int:
    if limit < _MIN_LIMIT:
        return _MIN_LIMIT
    if limit > _MAX_LIMIT:
        return _MAX_LIMIT
    return limit


def _count(conn: sqlite3.Connection, sql: str) -> int:
    row = conn.execute(sql).fetchone()
    return int(row[0] if row is not None else 0)


def _review_group(conn: sqlite3.Connection, limit: int) -> dict[str, object]:
    total = _count(conn, "SELECT COUNT(*) FROM tickets WHERE status = 'review'")
    rows = conn.execute(
        "SELECT id, code, title, updated_at FROM tickets WHERE status = 'review'"
        " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
        (limit,),
    ).fetchall()
    cards: list[dict[str, object]] = []
    for row in rows:
        ticket_id = str(row["id"])
        evidence = store.review_evidence(conn, ticket_id)
        candidate = evidence["candidate"]
        dispatch = evidence["dispatch"]
        head_sha = ""
        if candidate is not None:
            head_sha = str(candidate["head_sha"] or "")
        pr_url = ""
        if dispatch is not None:
            pr_url = str(dispatch["pr_url"] or "")
        cards.append(
            {
                "ticket_id": ticket_id,
                "code": str(row["code"] or ""),
                "title": str(row["title"] or ""),
                "head_sha": head_sha,
                "verification_state": str(evidence["state"] or ""),
                "control_verification_state": str(evidence["control_state"] or ""),
                "pr_url": pr_url,
                "updated_at": float(row["updated_at"]),
            }
        )
    return {"count": total, "cards": cards}


def _changes_group(conn: sqlite3.Connection, limit: int) -> dict[str, object]:
    """Tickets in ``revising``: changes requested or a follow-up is being worked on."""
    total = _count(conn, "SELECT COUNT(*) FROM tickets WHERE status = 'revising'")
    rows = conn.execute(
        "SELECT id, code, title, updated_at FROM tickets WHERE status = 'revising'"
        " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
        (limit,),
    ).fetchall()
    cards: list[dict[str, object]] = []
    for row in rows:
        ticket_id = str(row["id"])
        candidate = store.current_candidate(conn, ticket_id)
        request = conn.execute(
            "SELECT actor, reason FROM authorization_decisions"
            " WHERE work_kind = 'ticket' AND work_id = ? AND decision = 'request_changes'"
            " ORDER BY version DESC LIMIT 1",
            (ticket_id,),
        ).fetchone()
        cards.append(
            {
                "ticket_id": ticket_id,
                "code": str(row["code"] or ""),
                "title": str(row["title"] or ""),
                "head_sha": (
                    str(candidate["head_sha"] or "") if candidate is not None else ""
                ),
                "requested_by": str(request["actor"] or "") if request is not None else "",
                "reason": str(request["reason"] or "") if request is not None else "",
                "active": _revision_active(conn, ticket_id),
                "updated_at": float(row["updated_at"]),
            }
        )
    return {"count": total, "cards": cards}


def _revision_active(conn: sqlite3.Connection, ticket_id: str) -> bool:
    """True while a worker or a resume dispatch is working on the requested change."""
    dispatch = conn.execute(
        "SELECT 1 FROM dispatches WHERE ticket_id = ?"
        f" AND state IN {states.ACTIVE_DISPATCH_SQL} LIMIT 1",
        (ticket_id,),
    ).fetchone()
    if dispatch is not None:
        return True
    trigger = conn.execute(
        "SELECT 1 FROM triggers WHERE ticket_id = ? AND state = 'delivering' LIMIT 1",
        (ticket_id,),
    ).fetchone()
    return trigger is not None


def _decision_group(conn: sqlite3.Connection, limit: int) -> dict[str, object]:
    total = _count(
        conn, "SELECT COUNT(*) FROM routing_decisions WHERE state = 'pending_human'"
    )
    rows = conn.execute(
        "SELECT d.id, d.action, d.scope, d.reason, d.ticket_id, d.session_id, d.created_at,"
        " d.args, t.code AS ticket_code"
        " FROM routing_decisions AS d LEFT JOIN tickets AS t ON t.id = d.ticket_id"
        " WHERE d.state = 'pending_human'"
        " ORDER BY d.created_at DESC, d.rowid DESC LIMIT ?",
        (limit,),
    ).fetchall()
    cards: list[dict[str, object]] = [
        {
            "id": str(row["id"]),
            "action": str(row["action"] or ""),
            "scope": str(row["scope"] or ""),
            "reason": str(row["reason"] or ""),
            "ticket_id": str(row["ticket_id"] or ""),
            "ticket_code": str(row["ticket_code"] or ""),
            "session_id": str(row["session_id"] or ""),
            "args": db.json_object(row["args"]),
            "created_at": float(row["created_at"]),
        }
        for row in rows
    ]
    return {"count": total, "cards": cards}


def _blocked_group(conn: sqlite3.Connection, limit: int) -> dict[str, object]:
    ranked: list[tuple[float, dict[str, object]]] = []
    brake = _router_brake(conn)
    if brake is not None:
        ranked.append((float(brake["at"]), brake))
    rows = conn.execute(
        "SELECT id, ticket_id, updated_at FROM triggers"
        " WHERE state = 'routed' AND reason = 'resume_unavailable'"
        " ORDER BY updated_at DESC, rowid DESC"
    ).fetchall()
    for row in rows:
        stamp = float(row["updated_at"])
        ranked.append(
            (
                stamp,
                {
                    "kind": "resume_unavailable",
                    "trigger_id": str(row["id"]),
                    "ticket_id": str(row["ticket_id"] or ""),
                    "at": stamp,
                },
            )
        )
    # Equal timestamps keep insertion order: the brake, then newer triggers.
    ranked.sort(key=lambda item: item[0], reverse=True)
    cards = [card for _stamp, card in ranked]
    return {"count": len(cards), "cards": cards[:limit]}


def _router_brake(conn: sqlite3.Connection) -> dict[str, object] | None:
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (_BRAKE_KEY,)).fetchone()
    if row is None:
        return None
    return _brake_card(str(row["value"] or ""))


def _brake_card(raw: str) -> dict[str, object] | None:
    """One router brake card, or None when the value is empty or not a JSON object."""
    if not raw.strip():
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    try:
        at = float(payload["at"]) if "at" in payload else 0.0
    except (TypeError, ValueError):
        return None
    reason = payload.get("reason", "")
    source = payload.get("source", "")
    return {
        "kind": "router_blocked",
        "reason": "" if reason is None else str(reason),
        "source": "" if source is None else str(source),
        "at": at,
    }


def _disclosure_group(conn: sqlite3.Connection, limit: int) -> dict[str, object]:
    total = _count(conn, "SELECT COUNT(*) FROM outbox WHERE state = 'failed'")
    rows = conn.execute(
        "SELECT id, kind, dedup_key, last_error, attempts, created_at, updated_at"
        " FROM outbox WHERE state = 'failed'"
        " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
        (limit,),
    ).fetchall()
    cards: list[dict[str, object]] = [
        {
            "id": str(row["id"]),
            "kind": str(row["kind"] or ""),
            "dedup_key": str(row["dedup_key"] or ""),
            "last_error": str(row["last_error"] or ""),
            "attempts": int(row["attempts"] or 0),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }
        for row in rows
    ]
    return {"count": total, "cards": cards}
