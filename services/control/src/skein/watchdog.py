"""Watchdog facts: signals derived only from rows that already exist.

Every signal points at a concrete dispatch or node so a person can inspect it. The watchdog
process is separate and may file tickets through the HTTP API; it must not write the domain
database.
"""

from __future__ import annotations

import json
import sqlite3
import time

from skein import db, routing, states
from skein.text import redact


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
    progress = db.json_object(raw)
    parts = [str(progress.get(key) or "").strip() for key in ("step", "message")]
    return " · ".join(part for part in parts if part)[:160]


SEVERITIES = ("info", "warning", "critical")
TARGET_KINDS = ("dispatch", "ticket", "node", "signal", "thread", "service")


def _finding_row(row: sqlite3.Row) -> dict:
    detail = db.json_object(row["detail"])
    return {
        "id": str(row["id"]),
        "run_id": str(row["run_id"] or ""),
        "dedup_key": str(row["dedup_key"] or ""),
        "severity": str(row["severity"]),
        "target_kind": str(row["target_kind"]),
        "target_id": str(row["target_id"] or ""),
        "ticket_id": str(row["ticket_id"] or ""),
        "dispatch_id": str(row["dispatch_id"] or ""),
        "node_id": str(row["node_id"] or ""),
        "signal_kind": str(row["signal_kind"] or ""),
        "summary": str(row["summary"]),
        "detail": detail,
        "source": str(row["source"]),
        "state": str(row["state"]),
        "action": str(row["action"] or ""),
        "model": str(row["model"] or ""),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "resolved_at": row["resolved_at"],
        "resolved_by": str(row["resolved_by"] or ""),
    }


def brief(
    conn: sqlite3.Connection, *, now: float | None = None, limit: int = 20
) -> dict:
    """A bounded, redacted snapshot of what the Watchdog agent should judge.

    Facts are read from existing rows only: deterministic signals, active dispatches with
    their last reported progress, recent failed dispatches and open findings.
    """
    now = now if now is not None else time.time()
    size = max(1, min(int(limit), 100))
    active: list[dict] = []
    for row in conn.execute(
        "SELECT d.id, d.ticket_id, d.node_id, d.worker_id, d.repo_target, d.state,"
        " d.detail, d.progress, d.created_at, d.updated_at,"
        " t.code AS ticket_code, t.title AS ticket_title, t.status AS ticket_status,"
        " n.status AS node_status, n.last_seen AS node_last_seen"
        " FROM dispatches AS d"
        " LEFT JOIN tickets AS t ON t.id = d.ticket_id"
        " LEFT JOIN nodes AS n ON n.id = d.node_id"
        f" WHERE d.state IN {states.ACTIVE_DISPATCH_SQL}"
        " ORDER BY d.updated_at ASC, d.rowid ASC LIMIT ?",
        (size,),
    ):
        progress = db.json_object(row["progress"])
        active.append(
            {
                "dispatch_id": str(row["id"]),
                "ticket_id": str(row["ticket_id"] or ""),
                "ticket_code": str(row["ticket_code"] or ""),
                "ticket_title": redact(row["ticket_title"] or "")[:160],
                "ticket_status": str(row["ticket_status"] or ""),
                "node_id": str(row["node_id"] or ""),
                "node_status": str(row["node_status"] or ""),
                "worker_id": str(row["worker_id"] or ""),
                "repo_target": str(row["repo_target"] or ""),
                "state": str(row["state"]),
                "age_s": int(now - float(row["updated_at"] or now)),
                "progress": {
                    "step": redact(progress.get("step") or "")[:80],
                    "message": redact(progress.get("message") or "")[:300],
                    "percent": progress.get("percent"),
                },
                "detail": redact(row["detail"] or "")[:300],
            }
        )
    since = now - 86400
    failed: list[dict] = []
    for row in conn.execute(
        "SELECT d.id, d.ticket_id, d.node_id, d.worker_id, d.repo_target, d.detail,"
        " d.updated_at, t.code AS ticket_code, t.title AS ticket_title"
        " FROM dispatches AS d LEFT JOIN tickets AS t ON t.id = d.ticket_id"
        " WHERE d.state = 'failed' AND d.updated_at >= ?"
        " ORDER BY d.updated_at DESC, d.rowid DESC LIMIT ?",
        (since, min(size, 10)),
    ):
        failed.append(
            {
                "dispatch_id": str(row["id"]),
                "ticket_id": str(row["ticket_id"] or ""),
                "ticket_code": str(row["ticket_code"] or ""),
                "ticket_title": redact(row["ticket_title"] or "")[:160],
                "node_id": str(row["node_id"] or ""),
                "worker_id": str(row["worker_id"] or ""),
                "repo_target": str(row["repo_target"] or ""),
                "detail": redact(row["detail"] or "")[:300],
                "failed_at": row["updated_at"],
            }
        )
    reports: list[dict] = []
    for item in routing.open_worker_reports(conn, limit=min(size, 10)):
        proposal = item.get("proposal")
        reports.append(
            {
                "id": str(item["id"]),
                "ticket_id": str(item.get("ticket_id") or ""),
                "ticket_code": str(item.get("ticket_code") or ""),
                "worker_id": str(item.get("worker_id") or ""),
                "kind": str(item.get("kind") or ""),
                "severity": str(item.get("severity") or ""),
                "summary": redact(item.get("summary") or "")[:300],
                "proposal": redact(json.dumps(proposal, ensure_ascii=False, sort_keys=True))[:400]
                if isinstance(proposal, dict) and proposal
                else "",
                "acceptance_gaps": [
                    redact(str(gap))[:200] for gap in (item.get("acceptance_gaps") or [])[:5]
                ],
                "needs_decision": bool(item.get("needs_decision")),
                "state": str(item.get("state") or ""),
                "age_s": int(now - float(item.get("created_at") or now)),
            }
        )
    return {
        "generated_at": now,
        "signals": signals(conn, now=now),
        "active_dispatches": active,
        "recent_failed": failed,
        "open_worker_reports": reports,
        "open_findings": list_findings(conn, state="open", limit=size),
    }


def list_findings(
    conn: sqlite3.Connection,
    *,
    state: str = "open",
    target_id: str = "",
    limit: int = 50,
) -> list[dict]:
    clauses: list[str] = []
    params: list[object] = []
    if state:
        clauses.append("state = ?")
        params.append(state)
    if target_id:
        clauses.append("(target_id = ? OR ticket_id = ? OR dispatch_id = ?)")
        params.extend([target_id, target_id, target_id])
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    size = max(1, min(int(limit), 200))
    rows = conn.execute(
        "SELECT * FROM watchdog_findings" + where + " ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (*params, size),
    ).fetchall()
    return [_finding_row(row) for row in rows]


def create_finding(
    conn: sqlite3.Connection,
    *,
    summary: str,
    detail: object = None,
    severity: str = "info",
    target_kind: str = "dispatch",
    target_id: str = "",
    ticket_id: str = "",
    dispatch_id: str = "",
    node_id: str = "",
    signal_kind: str = "",
    source: str = "rules",
    action: str = "note",
    model: str = "",
    dedup_key: str = "",
    run_id: str = "",
    actor: str = "watchdog",
) -> tuple[dict, bool]:
    """Store one finding, idempotent while an identical open finding exists."""
    clean_summary = " ".join(redact(summary).split())[:400]
    if not clean_summary:
        raise ValueError("summary is required")
    if severity not in SEVERITIES:
        raise ValueError(f"severity must be one of {', '.join(SEVERITIES)}")
    if target_kind not in TARGET_KINDS:
        raise ValueError(f"target_kind must be one of {', '.join(TARGET_KINDS)}")
    key = dedup_key.strip()[:200]
    detail_obj = detail if isinstance(detail, dict) else {"text": str(detail or "")}
    clean_detail = json.loads(redact(json.dumps(detail_obj, ensure_ascii=False))) if detail_obj else {}
    if not isinstance(clean_detail, dict):
        clean_detail = {}
    now = time.time()
    with db.write_transaction(conn) as tx:
        if key:
            existing = tx.execute(
                "SELECT * FROM watchdog_findings WHERE state = 'open' AND dedup_key = ?",
                (key,),
            ).fetchone()
            if existing is not None:
                return _finding_row(existing), False
        finding_id = db.new_id()
        tx.execute(
            "INSERT INTO watchdog_findings"
            " (id, run_id, dedup_key, severity, target_kind, target_id, ticket_id,"
            "  dispatch_id, node_id, signal_kind, summary, detail, source, state, action,"
            "  model, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)",
            (
                finding_id,
                run_id.strip()[:64],
                key,
                severity,
                target_kind,
                target_id.strip()[:64],
                ticket_id.strip()[:64],
                dispatch_id.strip()[:64],
                node_id.strip()[:64],
                signal_kind.strip()[:64],
                clean_summary,
                json.dumps(clean_detail, ensure_ascii=False),
                source.strip()[:32] or "rules",
                action.strip()[:64] or "note",
                model.strip()[:80],
                now,
                now,
            ),
        )
        db.record_audit(
            tx,
            actor,
            "watchdog.finding",
            {
                "finding_id": finding_id,
                "severity": severity,
                "target_kind": target_kind,
                "target_id": target_id,
                "ticket_id": ticket_id,
                "action": action,
                "source": source,
            },
        )
    row = conn.execute(
        "SELECT * FROM watchdog_findings WHERE id = ?", (finding_id,)
    ).fetchone()
    return _finding_row(row), True


def resolve_finding(
    conn: sqlite3.Connection,
    finding_id: str,
    *,
    state: str = "resolved",
    resolved_by: str = "",
    note: str = "",
) -> dict | None:
    """Close one open finding as resolved or ignored; None when it is not open."""
    if state not in ("resolved", "ignored"):
        raise ValueError("state must be resolved or ignored")
    now = time.time()
    with db.write_transaction(conn) as tx:
        row = tx.execute(
            "SELECT * FROM watchdog_findings WHERE id = ? AND state = 'open'",
            (finding_id,),
        ).fetchone()
        if row is None:
            return None
        detail = db.json_object(row["detail"])
        if note.strip():
            detail["resolution_note"] = redact(note.strip())[:500]
        tx.execute(
            "UPDATE watchdog_findings SET state = ?, detail = ?, updated_at = ?,"
            " resolved_at = ?, resolved_by = ? WHERE id = ?",
            (
                state,
                json.dumps(detail, ensure_ascii=False),
                now,
                now,
                resolved_by.strip()[:120],
                finding_id,
            ),
        )
        db.record_audit(
            tx,
            resolved_by.strip()[:120] or "watchdog",
            "watchdog.finding_" + state,
            {"finding_id": finding_id, "note": note.strip()[:500]},
        )
    updated = conn.execute(
        "SELECT * FROM watchdog_findings WHERE id = ?", (finding_id,)
    ).fetchone()
    return _finding_row(updated) if updated is not None else None
