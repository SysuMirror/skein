"""Data-access and parsing for Router decisions and chat commands.

All writes use the caller's connection and do not commit.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from typing import Any

from skein import db

DECISION_STATES: tuple[str, ...] = (
    "recorded",
    "running",
    "done",
    "failed",
    "rejected",
    "pending_human",
)

_TERMINAL_STATES = frozenset({"done", "failed", "rejected", "pending_human"})
_VALIDATED_STATES = frozenset({"rejected", "done"})


def input_digest(text: str) -> str:
    """Return the first 16 hex chars of the SHA-256 of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def excerpt(text: str, limit: int = 500) -> str:
    """Collapse whitespace, strip, and truncate to limit characters."""
    collapsed = " ".join(text.split())
    if limit <= 0:
        return ""
    return collapsed[:limit]


def record_decision(
    conn: sqlite3.Connection,
    *,
    action: str,
    scope: str = "",
    args: dict[str, Any] | None = None,
    reason: str = "",
    refs: list[str] | None = None,
    state: str = "recorded",
    replay_key: str = "",
    turn_id: str = "",
    session_id: str = "",
    trigger_id: str = "",
    thread_id: str = "",
    ticket_id: str = "",
    dispatch_id: str = "",
    source: str = "",
    actor: str = "",
    audience: str = "",
    mode: str = "",
    confidence: float = 0.0,
    input_text: str = "",
    model: str = "",
    validation_error: str = "",
) -> dict[str, Any]:
    """Insert one routing decision, or return the existing replay_key row."""
    if state not in DECISION_STATES:
        raise ValueError(f"invalid decision state: {state}")
    if not action.strip():
        raise ValueError("action must be non-empty")

    decision_id = db.new_id()
    now = time.time()
    validated_at = now if state in _VALIDATED_STATES else None
    finished_at = now if state in _TERMINAL_STATES else None
    conn.execute(
        """
        INSERT OR IGNORE INTO routing_decisions (
            id, turn_id, scope, session_id, trigger_id, thread_id,
            ticket_id, dispatch_id, source, actor, audience, mode,
            action, args, reason, confidence, input_digest, input_excerpt,
            refs, state, validation_error, result, model, replay_key,
            created_at, validated_at, finished_at
        ) VALUES (
            ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?, ?,
            ?, ?, ?, '{}', ?, ?,
            ?, ?, ?
        )
        """,
        (
            decision_id,
            turn_id,
            scope,
            session_id,
            trigger_id,
            thread_id,
            ticket_id,
            dispatch_id,
            source,
            actor,
            audience,
            mode,
            action,
            json.dumps(args or {}, ensure_ascii=False),
            reason,
            confidence,
            input_digest(input_text),
            excerpt(input_text, 500),
            json.dumps(refs or [], ensure_ascii=False),
            state,
            validation_error,
            model,
            replay_key,
            now,
            validated_at,
            finished_at,
        ),
    )
    if replay_key:
        row = conn.execute(
            "SELECT * FROM routing_decisions WHERE replay_key = ?",
            (replay_key,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM routing_decisions WHERE id = ?",
            (decision_id,),
        ).fetchone()
    if row is None:
        raise RuntimeError("routing decision was not stored")
    return {
        "decision": _decision_from_row(row),
        "duplicate": bool(replay_key) and row["id"] != decision_id,
    }


def finish_decision(
    conn: sqlite3.Connection,
    decision_id: str,
    *,
    state: str,
    validation_error: str = "",
    result: dict[str, Any] | None = None,
) -> bool:
    """Move a non-terminal decision to state. False if missing or terminal."""
    if state not in DECISION_STATES:
        raise ValueError(f"invalid decision state: {state}")
    current = conn.execute(
        "SELECT state FROM routing_decisions WHERE id = ?",
        (decision_id,),
    ).fetchone()
    if current is None or current["state"] in _TERMINAL_STATES:
        return False
    now = time.time()
    validated_at = now if state in _VALIDATED_STATES else None
    finished_at = now if state in _TERMINAL_STATES else None
    result_json = json.dumps(
        {} if result is None else result,
        ensure_ascii=False,
    )
    if validation_error:
        conn.execute(
            """
            UPDATE routing_decisions
               SET state = ?,
                   validated_at = ?,
                   finished_at = ?,
                   validation_error = ?,
                   result = ?
             WHERE id = ?
            """,
            (
                state,
                validated_at,
                finished_at,
                validation_error,
                result_json,
                decision_id,
            ),
        )
    else:
        conn.execute(
            """
            UPDATE routing_decisions
               SET state = ?,
                   validated_at = ?,
                   finished_at = ?,
                   result = ?
             WHERE id = ?
            """,
            (state, validated_at, finished_at, result_json, decision_id),
        )
    return True


def get_decision(
    conn: sqlite3.Connection,
    decision_id: str,
) -> dict[str, Any] | None:
    """Return one decision row, or None when the id is unknown."""
    row = conn.execute(
        "SELECT * FROM routing_decisions WHERE id = ?",
        (decision_id,),
    ).fetchone()
    if row is None:
        return None
    return _decision_from_row(row)


def decisions(
    conn: sqlite3.Connection,
    *,
    state: str = "",
    session_id: str = "",
    ticket_id: str = "",
    trigger_id: str = "",
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Return newest decisions first. Empty filters are not applied."""
    if limit < 1:
        limit = 1
    elif limit > 500:
        limit = 500
    clauses: list[str] = []
    params: list[Any] = []
    if state:
        clauses.append("state = ?")
        params.append(state)
    if session_id:
        clauses.append("session_id = ?")
        params.append(session_id)
    if ticket_id:
        clauses.append("ticket_id = ?")
        params.append(ticket_id)
    if trigger_id:
        clauses.append("trigger_id = ?")
        params.append(trigger_id)
    where = ""
    if clauses:
        where = " WHERE " + " AND ".join(clauses)
    params.append(limit)
    rows = conn.execute(
        "SELECT * FROM routing_decisions"
        + where
        + " ORDER BY created_at DESC, rowid DESC LIMIT ?",
        params,
    ).fetchall()
    return [_decision_from_row(row) for row in rows]


def pending_count(conn: sqlite3.Connection) -> int:
    """Count decisions waiting on a human."""
    row = conn.execute(
        "SELECT COUNT(*) FROM routing_decisions WHERE state = 'pending_human'",
    ).fetchone()
    return int(row[0])


def resolve_pending(
    conn: sqlite3.Connection,
    *,
    replay_key: str,
    note: str = "",
) -> bool:
    """Mark pending_human rows with replay_key as done. True if any changed."""
    now = time.time()
    if note:
        conn.execute(
            """
            UPDATE routing_decisions
               SET state = 'done',
                   finished_at = ?,
                   result = ?
             WHERE state = 'pending_human' AND replay_key = ?
            """,
            (
                now,
                json.dumps({"cleared": note}, ensure_ascii=False),
                replay_key,
            ),
        )
    else:
        conn.execute(
            """
            UPDATE routing_decisions
               SET state = 'done',
                   finished_at = ?
             WHERE state = 'pending_human' AND replay_key = ?
            """,
            (now, replay_key),
        )
    changed = conn.execute("SELECT changes()").fetchone()
    return int(changed[0]) > 0


def resolve_ticket_holds(
    conn: sqlite3.Connection,
    ticket_id: str,
    *,
    note: str = "",
) -> int:
    """Clear pending_human decisions for a ticket; returns how many changed."""
    now = time.time()
    if note:
        cursor = conn.execute(
            "UPDATE routing_decisions SET state = 'done', finished_at = ?, result = ?"
            " WHERE state = 'pending_human' AND ticket_id = ?",
            (now, json.dumps({"cleared": note}, ensure_ascii=False), ticket_id),
        )
    else:
        cursor = conn.execute(
            "UPDATE routing_decisions SET state = 'done', finished_at = ?"
            " WHERE state = 'pending_human' AND ticket_id = ?",
            (now, ticket_id),
        )
    return int(cursor.rowcount or 0)


_REPORT_PROPOSAL_FIELDS = ("scope", "execution", "acceptance", "acceptance_gaps")


def _clean_acceptance_gaps(raw: object) -> list[str]:
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    gaps: list[str] = []
    for item in raw:
        text = str(item or "").strip()[:500]
        if text and text not in gaps:
            gaps.append(text)
        if len(gaps) >= 20:
            break
    return gaps


def _report_proposal(report: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Normalize a report proposal, accepting JSON strings and top-level fields."""
    raw = report.get("proposal")
    proposal: dict[str, Any] = {}
    if isinstance(raw, dict):
        proposal = dict(raw)
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            proposal = dict(parsed)
        else:
            proposal = {"summary": raw.strip()[:1000]}
    for field in _REPORT_PROPOSAL_FIELDS:
        if field in report and field not in proposal:
            proposal[field] = report[field]
    nested_decision = proposal.get("needs_decision") is True
    proposal.pop("needs_decision", None)
    gaps = _clean_acceptance_gaps(proposal.get("acceptance_gaps"))
    if gaps:
        proposal["acceptance_gaps"] = gaps
    elif "acceptance_gaps" in proposal:
        proposal.pop("acceptance_gaps", None)
    if len(json.dumps(proposal, ensure_ascii=False)) > 4000:
        proposal = {"summary": json.dumps(proposal, ensure_ascii=False)[:3900]}
        if gaps:
            proposal["acceptance_gaps"] = gaps
    return proposal, nested_decision or bool(gaps)


def record_worker_report(
    conn: sqlite3.Connection,
    *,
    ticket_id: str,
    worker_id: str,
    dispatch_id: str = "",
    report: object,
) -> dict[str, Any] | None:
    """Store one employee report from a worker in the routing decision ledger.

    Structured proposal fields are accepted directly, inside a JSON-string proposal,
    or at the report top level; non-empty ``acceptance_gaps`` always request a decision.
    """
    if not isinstance(report, dict):
        return None
    kind = str(report.get("kind") or "concern").strip().lower()[:32] or "concern"
    if kind not in ("concern", "proposal", "blocker", "handoff"):
        kind = "concern"
    severity = str(report.get("severity") or "warning").strip().lower()[:16] or "warning"
    if severity not in ("info", "warning", "critical"):
        severity = "warning"
    summary = str(report.get("summary") or "").strip()[:1000]
    if not summary:
        return None
    proposal, proposal_needs_decision = _report_proposal(report)
    needs_decision = bool(report.get("needs_decision")) or proposal_needs_decision
    gaps = _clean_acceptance_gaps(proposal.get("acceptance_gaps"))
    if gaps:
        severity = "warning" if severity == "info" else severity
    digest = input_digest(summary + json.dumps(proposal, ensure_ascii=False, sort_keys=True))
    replay_key = f"worker_report:{dispatch_id or worker_id}:{digest}"
    args = {
        "worker_id": worker_id,
        "kind": kind,
        "severity": severity,
        "summary": summary,
        "proposal": proposal,
        "needs_decision": needs_decision,
    }
    if gaps:
        args["acceptance_gaps"] = gaps
    return record_decision(
        conn,
        action="worker_report",
        scope="worker",
        args=args,
        state="pending_human" if needs_decision else "recorded",
        replay_key=replay_key,
        reason=summary,
        ticket_id=ticket_id,
        dispatch_id=dispatch_id,
        source="worker",
        actor=worker_id,
        refs=[ticket_id, worker_id],
        input_text=summary,
    )


def worker_report(conn: sqlite3.Connection, report_id: str) -> dict[str, Any] | None:
    """Read one worker_report decision row with parsed args/resolution."""
    row = conn.execute(
        "SELECT * FROM routing_decisions WHERE id = ? AND action = 'worker_report'",
        (report_id,),
    ).fetchone()
    if row is None:
        return None
    return _worker_report_view(row)


def _worker_report_view(row: sqlite3.Row) -> dict[str, Any]:
    args = db.json_object(row["args"])
    resolution = args.get("resolution") if isinstance(args.get("resolution"), dict) else {}
    return {
        "id": str(row["id"]),
        "ticket_id": str(row["ticket_id"] or ""),
        "dispatch_id": str(row["dispatch_id"] or ""),
        "worker_id": str(row["actor"] or args.get("worker_id") or ""),
        "kind": str(args.get("kind") or "concern"),
        "severity": str(args.get("severity") or "warning"),
        "summary": str(args.get("summary") or row["reason"] or ""),
        "proposal": args.get("proposal") if isinstance(args.get("proposal"), dict) else {},
        "acceptance_gaps": _clean_acceptance_gaps(args.get("acceptance_gaps")),
        "needs_decision": bool(args.get("needs_decision")),
        "state": str(row["state"] or ""),
        "resolution": resolution,
        "created_at": float(row["created_at"] or 0),
    }


def _report_with_ticket(
    conn: sqlite3.Connection, view: dict[str, Any], *, with_status: bool = False
) -> dict[str, Any]:
    ticket = conn.execute(
        "SELECT code, title, status FROM tickets WHERE id = ?",
        (view["ticket_id"],),
    ).fetchone()
    view["ticket_code"] = str(ticket["code"] or "") if ticket is not None else ""
    view["ticket_title"] = str(ticket["title"] or "") if ticket is not None else ""
    if with_status:
        view["ticket_status"] = str(ticket["status"] or "") if ticket is not None else ""
    return view


def list_worker_reports(
    conn: sqlite3.Connection,
    *,
    state: str = "",
    ticket_id: str = "",
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List worker reports newest first, optionally filtered by state/ticket."""
    clauses = ["action = 'worker_report'"]
    params: list[Any] = []
    if state:
        clauses.append("state = ?")
        params.append(state)
    if ticket_id:
        clauses.append("ticket_id = ?")
        params.append(ticket_id)
    size = max(1, min(int(limit or 50), 200))
    rows = conn.execute(
        f"SELECT * FROM routing_decisions WHERE {' AND '.join(clauses)}"
        " ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (*params, size),
    ).fetchall()
    return [
        _report_with_ticket(conn, _worker_report_view(row)) for row in rows
    ]


def open_worker_reports(
    conn: sqlite3.Connection, *, limit: int = 10
) -> list[dict[str, Any]]:
    """Unresolved worker reports, oldest first, joined with current ticket state."""
    rows = conn.execute(
        "SELECT * FROM routing_decisions WHERE action = 'worker_report'"
        " AND state IN ('recorded', 'pending_human')"
        " ORDER BY created_at ASC, rowid ASC LIMIT 100"
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        view = _worker_report_view(row)
        if view["resolution"]:
            continue
        out.append(_report_with_ticket(conn, view, with_status=True))
        if len(out) >= limit:
            break
    return out


def resolve_worker_report(
    conn: sqlite3.Connection,
    report_id: str,
    *,
    decision: str,
    actor: str,
    note: str = "",
    recommendation: str = "",
    instruction: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Attach a triage/human resolution to one worker report and update its state."""
    row = conn.execute(
        "SELECT * FROM routing_decisions WHERE id = ? AND action = 'worker_report'",
        (report_id,),
    ).fetchone()
    if row is None:
        return None
    args = db.json_object(row["args"])
    resolution = {
        "decision": decision,
        "actor": actor,
        "note": note[:1000],
        "recommendation": recommendation[:1000],
        "instruction": instruction[:2000],
        "at": time.time(),
    }
    if extra:
        resolution.update(extra)
    args["resolution"] = resolution
    now = time.time()
    if decision == "escalate":
        state = "pending_human"
        finished_at = None
        summary = str(args.get("summary") or row["reason"] or "")
        reason = (
            f"{summary} | manager: {recommendation[:400]}"
            if recommendation
            else str(row["reason"] or "")
        )[:1000]
    else:
        state = "done"
        finished_at = now
        reason = str(row["reason"] or "")
    conn.execute(
        "UPDATE routing_decisions SET args = ?, state = ?, reason = ?, finished_at = ?,"
        " result = ? WHERE id = ?",
        (
            json.dumps(args, ensure_ascii=False),
            state,
            reason,
            finished_at,
            json.dumps(resolution, ensure_ascii=False),
            report_id,
        ),
    )
    if decision in ("approve", "reject") and row["ticket_id"]:
        ticket_id = str(row["ticket_id"])
        ticket = conn.execute(
            "SELECT code FROM tickets WHERE id = ?", (ticket_id,)
        ).fetchone()
        if ticket is not None:
            kind = str(args.get("kind") or "concern")
            summary = str(args.get("summary") or "").strip()
            tail = instruction or note or recommendation
            content = (
                f"Report decision on {ticket['code']} ({kind}): {summary}. "
                f"{decision.capitalize()} by {actor}."
            )
            if tail:
                content += f" {tail}"
            try:
                from skein import memory as memory_store

                memory_store.remember(
                    conn,
                    content[:4000],
                    scope="ticket",
                    scope_id=ticket_id,
                    key=f"report-decision:{report_id}",
                    tags=["report-decision", decision],
                    refs={"ticket_id": ticket_id, "report_id": report_id},
                    source="report",
                    actor=actor,
                )
            except (TypeError, ValueError):
                pass
    return worker_report(conn, report_id)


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
    """Record a conflict between tickets as one deduplicated pending human decision.

    The staged tickets at conflict time are remembered so the hold can clear when a
    person moves one of them out of ``staged`` (dispatch, cancel or reject).
    """
    ordered = sorted(tickets, key=lambda item: str(item.get("id") or ""))
    ids = [str(item.get("id") or "") for item in ordered]
    codes = [str(item.get("code") or "") for item in ordered]
    staged_ids = [
        str(item["id"])
        for item in ordered
        if str(item.get("status") or "") == "staged"
    ]
    key = "conflict:" + ":".join(ids)
    clean_reason = (reason or "conflicting requirements").strip()[:500]
    args = {
        "tickets": codes,
        "ticket_ids": ids,
        "staged_ids": staged_ids,
        "reason": clean_reason,
    }
    recorded = record_decision(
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
            "SELECT * FROM routing_decisions WHERE replay_key = ?", (key,)
        ).fetchone()
        if row is not None:
            recorded = {"decision": _decision_from_row(row), "duplicate": True}
    return recorded


def resolve_conflicts_for_ticket(
    conn: sqlite3.Connection, ticket_id: str, *, note: str = ""
) -> int:
    """Clear open conflict holds that reference one ticket; returns how many changed."""
    rows = conn.execute(
        "SELECT replay_key, args FROM routing_decisions"
        " WHERE state = 'pending_human' AND replay_key LIKE 'conflict:%'"
    ).fetchall()
    changed = 0
    for row in rows:
        args = db.json_object(row["args"])
        referenced = {
            str(item)
            for item in [*(args.get("ticket_ids") or []), *(args.get("staged_ids") or [])]
        }
        if ticket_id in referenced and resolve_pending(
            conn, replay_key=str(row["replay_key"]), note=note
        ):
            changed += 1
    return changed


def conflict_held_tickets(conn: sqlite3.Connection) -> set[str]:
    """Staged ticket ids currently held by an open conflict decision."""
    rows = conn.execute(
        "SELECT args FROM routing_decisions"
        " WHERE state = 'pending_human' AND replay_key LIKE 'conflict:%'"
    ).fetchall()
    held: set[str] = set()
    for row in rows:
        args = db.json_object(row["args"])
        for item in args.get("staged_ids") or []:
            held.add(str(item))
    return held


def sweep_stale_turns(
    conn: sqlite3.Connection,
    *,
    stale_s: float,
    now: float | None = None,
) -> list[str]:
    """Fail running turns that started at or before now - stale_s."""
    if not stale_s > 0:
        raise ValueError("stale_s must be > 0")
    if now is None:
        now = time.time()
    cutoff = now - stale_s
    rows = conn.execute(
        """
        SELECT id FROM router_turns
         WHERE state = 'running' AND started_at <= ?
         ORDER BY started_at ASC, rowid ASC
        """,
        (cutoff,),
    ).fetchall()
    ids = [str(row["id"]) for row in rows]
    if not ids:
        return []
    conn.execute(
        """
        UPDATE router_turns
           SET state = 'failed', error = 'stale', finished_at = ?
         WHERE state = 'running' AND started_at <= ?
        """,
        (now, cutoff),
    )
    return ids


def find_turn_by_client_message(
    conn: sqlite3.Connection,
    session_id: str,
    client_message_id: str,
) -> dict[str, Any] | None:
    """Return the turn for a session and client message, or None."""
    if not session_id or not client_message_id:
        return None
    row = conn.execute(
        """
        SELECT * FROM router_turns
         WHERE session_id = ? AND client_message_id = ?
        """,
        (session_id, client_message_id),
    ).fetchone()
    if row is None:
        return None
    return _turn_from_row(row)


def parse_command(message: str) -> dict[str, Any]:
    """Parse one chat command. Unknown shapes return kind None."""
    raw = message.strip()
    body = raw.removeprefix("/")
    tokens = body.split()
    kind: dict[str, Any] = {"kind": None, "raw": raw}
    if not tokens:
        return kind
    command = tokens[0].lower()
    args = tokens[1:]
    if command in {"status", "pending", "help"} and not args:
        return {"kind": command, "raw": raw}
    if command == "ticket" and len(args) == 1:
        return {"kind": "ticket", "ref": args[0], "raw": raw}
    if command == "dispatch" and len(args) in {1, 2}:
        target = args[1] if len(args) == 2 else ""
        if args[0].lower() == "all":
            return {
                "kind": "dispatch_all",
                "repo_target": target,
                "raw": raw,
            }
        return {
            "kind": "dispatch",
            "ref": args[0],
            "repo_target": target,
            "raw": raw,
        }
    if command == "cancel" and len(args) == 1:
        return {"kind": "cancel", "ref": args[0], "raw": raw}
    return kind


def _decision_from_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["args"] = db.json_object(data["args"])
    data["refs"] = db.json_list(data["refs"])
    data["result"] = db.json_object(data["result"])
    return data


def _turn_from_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["trigger_ids"] = db.json_list(data["trigger_ids"])
    data["tool_calls"] = db.json_list(data["tool_calls"])
    return data


def thread_messages(conn: sqlite3.Connection, session_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT role, content, created_at FROM router_messages"
        " WHERE session_id = ? ORDER BY rowid",
        (session_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def chat_sessions(conn: sqlite3.Connection, limit: int = 30) -> list[dict]:
    rows = conn.execute(
        "SELECT s.id, s.summary, s.created_at, s.updated_at,"
        " (SELECT m.content FROM router_messages m"
        "  WHERE m.session_id = s.id AND m.role = 'user'"
        "  ORDER BY m.rowid LIMIT 1) AS first_user,"
        " (SELECT COUNT(*) FROM router_messages m WHERE m.session_id = s.id)"
        "  AS message_count"
        " FROM router_sessions s"
        " WHERE EXISTS (SELECT 1 FROM router_messages m WHERE m.session_id = s.id)"
        " ORDER BY s.updated_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [dict(row) for row in rows]
