"""Operator attention state stored as pending_human routing decisions.

All waiting states that are not worker reports live in ``routing_decisions`` with
``state='pending_human'`` and a namespaced ``replay_key``. This module owns those
namespaces, the parking/resolution helpers and the stale-hold sweep so the Router and its
action executor do not parse prefix strings by hand.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from skein import db, routing

STAGED = "staged"
LIVE_DISPATCH_TICKET_STATES = ("staged", "assigned", "running")

_PREFIX_MODEL = "model_unavailable:"
_PREFIX_ASK_HUMAN = "ask_human:"
_PREFIX_LOW_CONFIDENCE = "low_confidence:"
_PREFIX_BLOCKED = "dispatch_blocked:"
_PREFIX_CONFLICT = "conflict:"
_PREFIX_STALL = "tick_stalled:"


def model_key(session_id: str) -> str:
    return f"{_PREFIX_MODEL}{session_id}"


def ask_human_key(reason: str) -> str:
    return f"{_PREFIX_ASK_HUMAN}{reason}"


def low_confidence_key(session_id: str, target: str) -> str:
    return f"{_PREFIX_LOW_CONFIDENCE}{session_id}:{target}"


def confirm_key(action: str, ticket_id: str) -> str:
    return f"{action}_confirm:{ticket_id}"


def blocked_key(ticket_id: str) -> str:
    return f"{_PREFIX_BLOCKED}{ticket_id}"


def conflict_key(ticket_ids: list[str]) -> str:
    return _PREFIX_CONFLICT + ":".join(sorted(str(item) for item in ticket_ids))


def stall_key(ticket_ids: list[str]) -> str:
    return _PREFIX_STALL + ":".join(sorted(str(item) for item in ticket_ids))


def record_model_unavailable(
    conn: sqlite3.Connection,
    *,
    action: str,
    scope: str,
    key_token: str,
    session_id: str = "",
    turn_id: str = "",
    refs: list[str] | None = None,
    input_text: str = "",
    mode: str = "",
) -> dict[str, Any]:
    return routing.record_decision(
        conn,
        action=action,
        scope=scope,
        session_id=session_id if scope == "chat" else "",
        turn_id=turn_id,
        state="pending_human",
        replay_key=model_key(key_token),
        reason="model_unavailable",
        mode=mode,
        refs=refs or [],
        input_text=input_text,
    )


def resolve_model_unavailable(
    conn: sqlite3.Connection, key_token: str, *, note: str = "model call succeeded"
) -> bool:
    return routing.resolve_pending(conn, replay_key=model_key(key_token), note=note)


def record_ask_human(
    conn: sqlite3.Connection,
    *,
    reason: str,
    refs: list[str] | None = None,
    mode: str = "",
) -> dict[str, Any]:
    return routing.record_decision(
        conn,
        action="ask_human",
        scope="tick",
        state="pending_human",
        replay_key=ask_human_key(reason),
        reason=reason,
        refs=refs or [],
        mode=mode,
    )


def resolve_ask_human(conn: sqlite3.Connection, reason: str, *, note: str) -> bool:
    return routing.resolve_pending(conn, replay_key=ask_human_key(reason), note=note)


def record_low_confidence(
    conn: sqlite3.Connection,
    *,
    action: str,
    session_id: str,
    target: str,
    scope: str,
    args: dict[str, Any] | None = None,
    refs: list[str] | None = None,
    turn_id: str = "",
    ticket_id: str = "",
    mode: str = "",
    confidence: float = 0.0,
    input_text: str = "",
) -> dict[str, Any]:
    return routing.record_decision(
        conn,
        action=action,
        scope=scope,
        args=args,
        refs=refs,
        session_id=session_id,
        turn_id=turn_id,
        ticket_id=ticket_id,
        mode=mode,
        confidence=confidence,
        input_text=input_text,
        state="pending_human",
        replay_key=low_confidence_key(session_id, target),
        reason="below_min_confidence",
    )


def record_confirmation(
    conn: sqlite3.Connection,
    *,
    action: str,
    ticket: sqlite3.Row,
    session_id: str,
    args: dict[str, Any] | None = None,
    refs: list[str] | None = None,
    turn_id: str = "",
    mode: str = "",
    confidence: float = 0.0,
    input_text: str = "",
) -> dict[str, Any]:
    return routing.record_decision(
        conn,
        action=action,
        scope="chat",
        args=args,
        refs=refs,
        session_id=session_id,
        turn_id=turn_id,
        ticket_id=str(ticket["id"]),
        mode=mode,
        confidence=confidence,
        input_text=input_text,
        state="pending_human",
        replay_key=confirm_key(action, str(ticket["id"])),
        reason="ticket_not_named",
    )


def confirmation_pending(
    conn: sqlite3.Connection, action: str, ticket_id: str, session_id: str
) -> bool:
    row = conn.execute(
        "SELECT 1 FROM routing_decisions WHERE state = 'pending_human'"
        " AND replay_key = ? AND session_id = ? LIMIT 1",
        (confirm_key(action, ticket_id), session_id),
    ).fetchone()
    return row is not None


def resolve_action_holds(conn: sqlite3.Connection, ticket_id: str, action: str) -> int:
    """Clear the confirmations and failure holds a successful action satisfies."""
    keys = [confirm_key(action, ticket_id)]
    if action in ("dispatch", "cancel"):
        keys.append(blocked_key(ticket_id))
    changed = sum(
        1
        for key in keys
        if routing.resolve_pending(conn, replay_key=key, note="ticket acted on")
    )
    changed += resolve_conflicts_for_ticket(conn, ticket_id, note="ticket acted on")
    return changed


def record_dispatch_blocked(
    conn: sqlite3.Connection,
    *,
    ticket_id: str,
    ticket_code: str,
    failures: int,
    last_error: str = "",
    last_dispatch_id: str = "",
    mode: str = "",
) -> dict[str, Any]:
    key = blocked_key(ticket_id)
    args = {
        "ticket": ticket_code,
        "failures": failures,
        "last_error": last_error[:300],
        "last_dispatch_id": last_dispatch_id,
    }
    recorded = routing.record_decision(
        conn,
        action="dispatch",
        scope="tick",
        args=args,
        state="pending_human",
        replay_key=key,
        ticket_id=ticket_id,
        reason="repeated_dispatch_failures",
        refs=[ticket_id],
        mode=mode,
    )
    if recorded["duplicate"]:
        conn.execute(
            "UPDATE routing_decisions SET args = ?, state = 'pending_human',"
            " finished_at = NULL WHERE replay_key = ?",
            (json.dumps(args, ensure_ascii=False), key),
        )
        row = conn.execute(
            "SELECT id FROM routing_decisions WHERE replay_key = ?", (key,)
        ).fetchone()
        if row is not None:
            decision = routing.get_decision(conn, str(row["id"]))
            if decision is not None:
                recorded = {"decision": decision, "duplicate": True}
    return recorded


def record_conflict(
    conn: sqlite3.Connection,
    tickets: list[dict[str, Any]],
    reason: str,
    *,
    scope: str = "",
    session_id: str = "",
    turn_id: str = "",
    mode: str = "",
) -> dict[str, Any]:
    """Record a conflict between tickets as one deduplicated pending human decision."""
    ordered = sorted(tickets, key=lambda item: str(item.get("id") or ""))
    ids = [str(item.get("id") or "") for item in ordered]
    codes = [str(item.get("code") or "") for item in ordered]
    staged_ids = [
        str(item["id"])
        for item in ordered
        if str(item.get("status") or "") == STAGED
    ]
    key = conflict_key(ids)
    clean_reason = (reason or "conflicting requirements").strip()[:500]
    args = {
        "tickets": codes,
        "ticket_ids": ids,
        "staged_ids": staged_ids,
        "reason": clean_reason,
    }
    recorded = routing.record_decision(
        conn,
        action="flag_conflict",
        scope=scope,
        args=args,
        state="pending_human",
        replay_key=key,
        reason=clean_reason,
        refs=[*codes, *ids],
        ticket_id=ids[0] if ids else "",
        session_id=session_id if scope == "chat" else "",
        turn_id=turn_id,
        mode=mode,
        input_text=clean_reason,
    )
    if recorded["duplicate"]:
        conn.execute(
            "UPDATE routing_decisions SET args = ?, reason = ?, state = 'pending_human',"
            " finished_at = NULL WHERE replay_key = ?",
            (json.dumps(args, ensure_ascii=False), clean_reason, key),
        )
        row = conn.execute(
            "SELECT id FROM routing_decisions WHERE replay_key = ?", (key,)
        ).fetchone()
        if row is not None:
            decision = routing.get_decision(conn, str(row["id"]))
            if decision is not None:
                recorded = {"decision": decision, "duplicate": True}
    return recorded


def resolve_conflicts_for_ticket(
    conn: sqlite3.Connection, ticket_id: str, *, note: str = ""
) -> int:
    rows = conn.execute(
        "SELECT replay_key, args FROM routing_decisions"
        " WHERE state = 'pending_human' AND replay_key LIKE ?",
        (_PREFIX_CONFLICT + "%",),
    ).fetchall()
    changed = 0
    for row in rows:
        args = db.json_object(row["args"])
        referenced = {
            str(item)
            for item in [*(args.get("ticket_ids") or []), *(args.get("staged_ids") or [])]
        }
        if ticket_id in referenced and routing.resolve_pending(
            conn, replay_key=str(row["replay_key"]), note=note
        ):
            changed += 1
    return changed


def conflict_held_tickets(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT args FROM routing_decisions"
        " WHERE state = 'pending_human' AND replay_key LIKE ?",
        (_PREFIX_CONFLICT + "%",),
    ).fetchall()
    held: set[str] = set()
    for row in rows:
        args = db.json_object(row["args"])
        for item in args.get("staged_ids") or []:
            held.add(str(item))
    return held


def record_tick_stall(
    conn: sqlite3.Connection,
    staged: list[dict[str, Any]],
    reply: object,
    actions: list[object],
    *,
    mode: str = "",
) -> None:
    ordered = sorted(staged, key=lambda item: str(item.get("id") or ""))
    ids = [str(item.get("id") or "") for item in ordered]
    codes = [str(item.get("code") or "") for item in ordered]
    note = str(reply or "").strip()[:500]
    reason = "model_no_action" + (f": {note}" if note else "")
    ignored = []
    for action in actions[:8]:
        if not isinstance(action, dict):
            continue
        name = str(action.get("tool") or action.get("name") or "")
        if name and name not in ("dispatch", "cancel", "flag_conflict"):
            ignored.append(name)
    args = {
        "ticket_ids": ids,
        "tickets": codes,
        "reply": note,
        "ignored_tools": ignored,
    }
    key = stall_key(ids)
    recorded = routing.record_decision(
        conn,
        action="tick_stalled",
        scope="tick",
        args=args,
        state="pending_human",
        replay_key=key,
        reason=reason[:500],
        refs=[*codes, *ids],
        ticket_id=ids[0] if ids else "",
        mode=mode,
        input_text=note,
    )
    if recorded["duplicate"]:
        conn.execute(
            "UPDATE routing_decisions SET args = ?, reason = ?, state = 'pending_human',"
            " finished_at = NULL WHERE replay_key = ?",
            (json.dumps(args, ensure_ascii=False), reason[:500], key),
        )


def resolve_stall_holds(conn: sqlite3.Connection, ticket_ids: set[str]) -> None:
    rows = conn.execute(
        "SELECT replay_key, args FROM routing_decisions"
        " WHERE state = 'pending_human' AND replay_key LIKE ?",
        (_PREFIX_STALL + "%",),
    ).fetchall()
    for row in rows:
        args = db.json_object(row["args"])
        referenced = {str(item) for item in args.get("ticket_ids") or []}
        if referenced & ticket_ids:
            routing.resolve_pending(
                conn,
                replay_key=str(row["replay_key"]),
                note="router acted on staged tickets",
            )


def sweep_stale_holds(conn: sqlite3.Connection) -> int:
    """Resolve holds whose subject has moved on; returns the number cleared."""
    rows = conn.execute(
        "SELECT replay_key, ticket_id, args FROM routing_decisions"
        " WHERE state = 'pending_human' AND ("
        " replay_key LIKE ? OR replay_key LIKE '%_confirm:%'"
        " OR replay_key LIKE ? OR replay_key LIKE ?)",
        (
            _PREFIX_BLOCKED + "%",
            _PREFIX_CONFLICT + "%",
            _PREFIX_STALL + "%",
        ),
    ).fetchall()
    cleared = 0
    for row in rows:
        key = str(row["replay_key"])
        args = db.json_object(row["args"])
        if key.startswith(_PREFIX_CONFLICT):
            staged_ids = [str(item) for item in args.get("staged_ids") or []]
            if not staged_ids:
                continue
            still_staged = _still_staged(conn, staged_ids)
            if len(still_staged) < len(staged_ids):
                cleared += int(
                    routing.resolve_pending(
                        conn, replay_key=key, note="conflict resolved"
                    )
                )
            continue
        if key.startswith(_PREFIX_STALL):
            ids = [str(item) for item in args.get("ticket_ids") or []]
            if not ids or not _still_staged(conn, ids):
                cleared += int(
                    routing.resolve_pending(
                        conn, replay_key=key, note="no staged ticket remains"
                    )
                )
            continue
        ticket = conn.execute(
            "SELECT status FROM tickets WHERE id = ?", (str(row["ticket_id"]),)
        ).fetchone()
        status = str(ticket["status"]) if ticket is not None else ""
        if key.startswith(
            (_PREFIX_BLOCKED, "dispatch_confirm:", "split_ticket_confirm:")
        ):
            stale = ticket is None or status != STAGED
            note = "ticket left staged"
        elif key.startswith("cancel_confirm:"):
            stale = ticket is None or status not in LIVE_DISPATCH_TICKET_STATES
            note = "ticket has no live dispatch"
        else:
            stale = False
            note = ""
        if stale:
            cleared += int(routing.resolve_pending(conn, replay_key=key, note=note))
    return cleared


def _still_staged(conn: sqlite3.Connection, ticket_ids: list[str]) -> list[str]:
    if not ticket_ids:
        return []
    out: list[str] = []
    for ticket_id in ticket_ids:
        row = conn.execute(
            "SELECT status FROM tickets WHERE id = ?", (ticket_id,)
        ).fetchone()
        if row is not None and str(row["status"]) == STAGED:
            out.append(ticket_id)
    return out


__all__ = [
    "ask_human_key",
    "blocked_key",
    "confirm_key",
    "confirmation_pending",
    "conflict_held_tickets",
    "conflict_key",
    "low_confidence_key",
    "model_key",
    "record_ask_human",
    "record_confirmation",
    "record_conflict",
    "record_dispatch_blocked",
    "record_low_confidence",
    "record_model_unavailable",
    "record_tick_stall",
    "resolve_action_holds",
    "resolve_ask_human",
    "resolve_conflicts_for_ticket",
    "resolve_model_unavailable",
    "resolve_stall_holds",
    "stall_key",
    "sweep_stale_holds",
]
