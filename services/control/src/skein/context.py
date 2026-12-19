"""Context bundles: bounded, sourced, read-only context from durable records.

Skein does not keep a second copy of the conversation. A context bundle is assembled on
demand for one ticket from the authoritative tables (ticket brief, authorization and
routing decisions, current candidate and delivery evidence, linked service and incidents,
thread links, recent discussion). Every slice names its source and revision, secret-shaped
strings are redacted, and a fixed item/character budget keeps the result bounded. The
bundle is internal-audience only: the Router and the console read the same projection
instead of scraping raw rows.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from skein import db, memory, observations, store
from skein import execution as change_execution
from skein import scope as change_scope
from skein.text import escape_like, redact

BUNDLE_VERSION = 1
DEFAULT_MAX_ITEMS = 24
DEFAULT_MAX_CHARS = 6000
MAX_ITEMS_LIMIT = 100
MAX_CHARS_LIMIT = 50_000
AUDIENCE = "internal"

def _clip(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit == 1:
        return "…"
    return text[: limit - 1] + "…"


def _line(text: object, limit: int) -> str:
    return _clip(" ".join(redact(text).split()), limit)


def _slice(
    kind: str,
    slice_id: object,
    source: str,
    version: object,
    text: str,
    refs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "id": str(slice_id),
        "source": source,
        "version": version,
        "audience": AUDIENCE,
        "text": text,
        "refs": refs or {},
    }


def _brief(conn: sqlite3.Connection, ticket: sqlite3.Row) -> list[dict[str, Any]]:
    parts = [f"{ticket['code']} [{ticket['status']}] {ticket['title']}"]
    summary = str(ticket["summary"] or "").strip()
    if summary:
        parts.append("Summary: " + _line(summary, 900))
    reproduction = str(ticket["reproduction"] or "").strip()
    if reproduction:
        parts.append("Reproduction: " + _line(reproduction, 500))
    acceptance = [
        _line(item, 200) for item in db.json_list(ticket["acceptance"]) if str(item).strip()
    ]
    if acceptance:
        parts.append("Acceptance: " + "; ".join(item for item in acceptance if item))
    scope_text = change_scope.describe(ticket["scope"])
    if scope_text:
        parts.append("Scope: " + _line(scope_text, 300))
    execution_text = change_execution.describe(ticket["execution"])
    if execution_text:
        parts.append("Execution: " + _line(execution_text, 300))
    parent_id = str(ticket["parent_ticket_id"] or "")
    if parent_id:
        parent = conn.execute(
            "SELECT code, title FROM tickets WHERE id = ?", (parent_id,)
        ).fetchone()
        if parent is not None:
            parts.append(
                f"Part of: {parent['code']} — {_line(parent['title'], 120)}"
            )
    children = conn.execute(
        "SELECT code, title, status FROM tickets WHERE parent_ticket_id = ?"
        " ORDER BY created_at, rowid LIMIT 10",
        (str(ticket["id"]),),
    ).fetchall()
    if children:
        parts.append(
            "Split into: "
            + "; ".join(
                f"{row['code']} [{row['status']}] {_line(row['title'], 80)}"
                for row in children
            )
        )
    return [
        _slice(
            "brief",
            f"ticket:{ticket['id']}",
            "tickets",
            float(ticket["updated_at"] or 0),
            "\n".join(parts),
            {
                "ticket_id": str(ticket["id"]),
                "thread_id": str(ticket["thread_id"]),
                "service_id": str(ticket["service_id"] or ""),
            },
        )
    ]


def _decisions(conn: sqlite3.Connection, ticket_id: str) -> list[dict[str, Any]]:
    out = []
    for row in store.decisions_for_work(conn, "ticket", ticket_id, limit=5):
        actor = str(row.get("actor") or row.get("actor_kind") or "unknown")
        head = str(row.get("head_sha") or "")
        text = (
            f"{row.get('decision')} by {actor} (v{row.get('version')}, {row.get('kind')})"
            f" at {head[:12] or '-'}"
        )
        reason = str(row.get("reason") or "").strip()
        if reason:
            text += " — " + _line(reason, 200)
        out.append(
            _slice(
                "decision",
                row["id"],
                "authorization_decisions",
                int(row.get("version") or 0),
                text,
                {
                    "decision_id": str(row["id"]),
                    "candidate_id": str(row.get("candidate_id") or ""),
                    "dispatch_id": str(row.get("dispatch_id") or ""),
                    "head_sha": head,
                },
            )
        )
    return out


def _delivery(
    conn: sqlite3.Connection, ticket_id: str, scope_value: object = None
) -> list[dict[str, Any]]:
    evidence = store.review_evidence(conn, ticket_id)
    candidate = evidence["candidate"]
    dispatch = evidence["dispatch"]
    if candidate is None and dispatch is None:
        return []
    parts = []
    refs: dict[str, Any] = {"head_sha": str(evidence["head_sha"] or "")}
    slice_id = ""
    version = 0.0
    if candidate is not None:
        head = str(candidate["head_sha"] or "")
        slice_id = str(candidate["id"])
        version = float(candidate["updated_at"] or 0)
        parts.append(
            f"candidate {candidate['id']} head={head[:12]}"
            f" branch={candidate['branch'] or '-'} state={candidate['state']}"
        )
        refs.update(
            {
                "candidate_id": str(candidate["id"]),
                "dispatch_id": str(candidate["dispatch_id"]),
                "head_sha": head,
                "branch": str(candidate["branch"] or ""),
            }
        )
    if dispatch is not None:
        if not slice_id:
            slice_id = str(dispatch["id"])
            version = float(dispatch["updated_at"] or 0)
        parts.append(
            f"dispatch {dispatch['id']} node={dispatch['node_id']}"
            f" target={dispatch['repo_target']} state={dispatch['state']}"
            f" pushed={'yes' if int(dispatch['pushed'] or 0) else 'no'}"
        )
        refs["dispatch_id"] = str(dispatch["id"])
        if dispatch["pr_url"]:
            parts.append(f"draft PR {dispatch['pr_url']} base={dispatch['pr_base'] or '-'}")
            refs["pr_url"] = str(dispatch["pr_url"])
    parts.append(f"node verification={evidence['state']}")
    parts.append(f"control verification={evidence['control_state']}")
    scope_rules = change_scope.load(scope_value)
    if change_scope.restricted(scope_rules):
        result = db.json_object(dispatch["result"]) if dispatch is not None else {}
        files = result.get("changed_files") if isinstance(result, dict) else None
        view = change_scope.evaluate(scope_rules, files)
        if view["unverified"]:
            parts.append("scope=unverified")
        elif view["ok"]:
            parts.append("scope=ok")
        else:
            parts.append("scope violations: " + ", ".join(view["violations"]))
        refs["scope_ok"] = bool(view["ok"])
    return [
        _slice(
            "delivery",
            slice_id,
            "candidates",
            version,
            "; ".join(parts),
            refs,
        )
    ]


def _service_and_incidents(
    conn: sqlite3.Connection, service_id: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not service_id:
        return [], []
    service = conn.execute("SELECT * FROM services WHERE id = ?", (service_id,)).fetchone()
    if service is None:
        return [], []
    service_slices = [
        _slice(
            "service",
            service["id"],
            "services",
            float(service["updated_at"] or 0),
            (
                f"Service {service['name']} owner={service['owner'] or '-'}"
                f" environment={service['environment'] or '-'}"
                f" repo_target={service['repo_target'] or '-'}"
                f" health_check={_line(service['health_check'], 120) or '-'}"
            ),
            {"service_id": str(service["id"]), "name": str(service["name"])},
        )
    ]
    incidents = conn.execute(
        "SELECT * FROM incidents WHERE service_id = ?"
        " ORDER BY CASE WHEN state IN ('open','recovering','escalated') THEN 0 ELSE 1 END,"
        " updated_at DESC, id LIMIT 3",
        (service_id,),
    ).fetchall()
    incident_slices = []
    for incident in incidents:
        text = (
            f"Incident {incident['id']} [{incident['state']}]"
            f" {_line(incident['title'], 160) or '(untitled)'}"
            f" environment={incident['environment'] or '-'}"
        )
        incident_slices.append(
            _slice(
                "incident",
                incident["id"],
                "incidents",
                float(incident["updated_at"] or 0),
                text,
                {
                    "incident_id": str(incident["id"]),
                    "service_id": str(incident["service_id"]),
                    "state": str(incident["state"]),
                    "ticket_id": str(incident["ticket_id"] or ""),
                },
            )
        )
    return service_slices, incident_slices


def _links(conn: sqlite3.Connection, thread_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM thread_links WHERE thread_id = ? ORDER BY created_at, id LIMIT 10",
        (thread_id,),
    ).fetchall()
    return [
        _slice(
            "link",
            row["id"],
            "thread_links",
            float(row["updated_at"] or 0),
            _line(
                f"{row['kind']} {row['repo']}#{row['number']} {row['url']}".strip(), 200
            ),
            {
                "thread_id": str(row["thread_id"]),
                "source": str(row["source"]),
                "repo": str(row["repo"]),
                "kind": str(row["kind"]),
                "number": int(row["number"]),
                "url": str(row["url"]),
            },
        )
        for row in rows
    ]


def _agent_reports(conn: sqlite3.Connection, ticket_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, args, state, actor, dispatch_id, created_at FROM routing_decisions"
        " WHERE action = 'worker_report' AND ticket_id = ?"
        " ORDER BY created_at DESC, rowid DESC LIMIT 5",
        (ticket_id,),
    ).fetchall()
    out = []
    for row in rows:
        args = db.json_object(row["args"])
        kind = str(args.get("kind") or "concern")
        severity = str(args.get("severity") or "warning")
        summary = _line(args.get("summary") or "", 400)
        proposal = args.get("proposal")
        text = f"[worker_report {kind}/{severity}] {summary}"
        if isinstance(proposal, dict) and proposal:
            text += " — proposal: " + _line(
                json.dumps(proposal, ensure_ascii=False, sort_keys=True), 500
            )
        gaps = args.get("acceptance_gaps")
        if isinstance(gaps, list) and gaps:
            text += " — acceptance gaps: " + _line(
                "; ".join(str(item) for item in gaps[:5]), 400
            )
        resolution = args.get("resolution")
        if isinstance(resolution, dict) and resolution:
            decision = str(resolution.get("decision") or "")
            tail = str(
                resolution.get("instruction")
                or resolution.get("recommendation")
                or resolution.get("note")
                or ""
            )
            text += f" → {decision or 'resolved'}"
            if resolution.get("actor"):
                text += f" by {_line(resolution['actor'], 60)}"
            if tail:
                text += ": " + _line(tail, 400)
        text += f" (state={row['state']})"
        out.append(
            _slice(
                "report",
                row["id"],
                "routing_decisions",
                float(row["created_at"] or 0),
                text,
                {
                    "decision_id": str(row["id"]),
                    "worker_id": str(row["actor"] or args.get("worker_id") or ""),
                    "dispatch_id": str(row["dispatch_id"] or ""),
                    "kind": kind,
                    "state": str(row["state"] or ""),
                },
            )
        )
    return out


def _routing(
    conn: sqlite3.Connection, ticket_id: str, origin_trigger_id: str = ""
) -> list[dict[str, Any]]:
    clauses = ["ticket_id = ?"]
    params: list[Any] = [ticket_id]
    if origin_trigger_id:
        clauses.append("trigger_id = ?")
        params.append(origin_trigger_id)
    rows = conn.execute(
        "SELECT id, action, state, reason, validation_error, actor, created_at,"
        " ticket_id, dispatch_id, trigger_id FROM routing_decisions"
        f" WHERE {' OR '.join(clauses)} ORDER BY created_at DESC, rowid DESC LIMIT 5",
        params,
    ).fetchall()
    out = []
    for row in rows:
        note = str(row["reason"] or row["validation_error"] or "").strip()
        text = f"{row['action']} → {row['state']}"
        if row["actor"]:
            text += f" by {_line(row['actor'], 60)}"
        if note:
            text += " — " + _line(note, 160)
        out.append(
            _slice(
                "routing",
                row["id"],
                "routing_decisions",
                float(row["created_at"] or 0),
                text,
                {
                    "decision_id": str(row["id"]),
                    "ticket_id": str(row["ticket_id"] or ""),
                    "dispatch_id": str(row["dispatch_id"] or ""),
                    "trigger_id": str(row["trigger_id"] or ""),
                },
            )
        )
    return out


def _discussion(conn: sqlite3.Connection, ticket: sqlite3.Row) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM triggers WHERE thread_id = ? ORDER BY created_at DESC, rowid DESC"
        " LIMIT 20",
        (str(ticket["thread_id"]),),
    ).fetchall()
    origin = str(ticket["origin_trigger_id"] or "")
    ordered = list(rows)
    if origin:
        ordered.sort(key=lambda row: 0 if str(row["id"]) == origin else 1)
    out = []
    for row in ordered:
        body = str(row["text"] or "").strip() or "(no text)"
        outcome = str(row["outcome"] or "")
        state_label = f"{row['state']}/{outcome}" if outcome else str(row["state"])
        text = (
            f"[{row['source']}/{state_label}]"
            f" {_line(row['actor'], 60) or 'unknown'}: {_line(body, 400)}"
        )
        if row["outcome_note"]:
            text += f" — {_line(row['outcome_note'], 200)}"
        if row["source_url"]:
            text += f" ({row['source_url']})"
        out.append(
            _slice(
                "discussion",
                row["id"],
                "triggers",
                float(row["updated_at"] or 0),
                text,
                {
                    "trigger_id": str(row["id"]),
                    "source": str(row["source"]),
                    "external_id": str(row["external_id"]),
                    "thread_id": str(row["thread_id"]),
                    "state": str(row["state"]),
                    "outcome": outcome,
                    "source_url": str(row["source_url"] or ""),
                },
            )
        )
    return out


def _repos(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM repo_baselines ORDER BY repo_target LIMIT 5"
    ).fetchall()
    out = []
    for row in rows:
        text = (
            f"repo {row['repo_target']} baseline {(row['base_commit'] or '-')[:12]}"
            f" verify={row['verify_state']} ({int(row['verify_duration_ms'] or 0)}ms)"
            f" full={row['full_state']} ({int(row['full_duration_ms'] or 0)}ms)"
        )
        if row["full_command"]:
            text += " full_command=" + _line(row["full_command"], 120)
        out.append(
            _slice(
                "repo",
                row["repo_target"],
                "repo_baselines",
                float(row["probed_at"] or 0),
                text,
                {
                    "repo_target": str(row["repo_target"]),
                    "base_commit": str(row["base_commit"] or ""),
                    "verify_state": str(row["verify_state"] or ""),
                    "full_state": str(row["full_state"] or ""),
                },
            )
        )
    return out


def build_ticket_context(
    conn: sqlite3.Connection,
    ticket_ref: str,
    *,
    max_items: int = DEFAULT_MAX_ITEMS,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> dict[str, Any] | None:
    """Build the bounded context bundle for one ticket (id or ``SK-`` code)."""
    ticket = store.ticket_ref(conn, ticket_ref)
    if ticket is None:
        return None
    ticket_id = str(ticket["id"])
    thread = conn.execute(
        "SELECT * FROM threads WHERE id = ?", (str(ticket["thread_id"]),)
    ).fetchone()
    max_items = max(1, min(int(max_items or DEFAULT_MAX_ITEMS), MAX_ITEMS_LIMIT))
    max_chars = max(1, min(int(max_chars or DEFAULT_MAX_CHARS), MAX_CHARS_LIMIT))

    service_slices, incident_slices = _service_and_incidents(
        conn, str(ticket["service_id"] or "")
    )
    groups: list[tuple[str, list[dict[str, Any]]]] = [
        ("brief", _brief(conn, ticket)),
        ("repo", _repos(conn)),
        ("memory", _memories(conn, ticket)),
        ("decision", _decisions(conn, ticket_id)),
        ("delivery", _delivery(conn, ticket_id, ticket["scope"])),
        ("service", service_slices),
        ("incident", incident_slices),
        ("link", _links(conn, str(ticket["thread_id"]))),
        ("report", _agent_reports(conn, ticket_id)),
        ("routing", _routing(conn, ticket_id, str(ticket["origin_trigger_id"] or ""))),
        ("observation", _observations(conn, ticket)),
        ("discussion", _discussion(conn, ticket)),
    ]
    by_kind = {kind: len(items) for kind, items in groups}
    prepared = sum(by_kind.values())

    slices: list[dict[str, Any]] = []
    included_by_kind: dict[str, int] = {kind: 0 for kind in by_kind}
    remaining_items = max_items
    remaining_chars = max_chars
    truncated = False
    for kind, items in groups:
        for item in items:
            if remaining_items <= 0 or remaining_chars <= 0:
                truncated = True
                continue
            text = item["text"]
            if len(text) > remaining_chars:
                item = {**item, "text": _clip(text, remaining_chars)}
                truncated = True
            slices.append(item)
            included_by_kind[kind] += 1
            remaining_items -= 1
            remaining_chars -= len(item["text"])
    if len(slices) < prepared:
        truncated = True

    return {
        "bundle_version": BUNDLE_VERSION,
        "audience": AUDIENCE,
        "ticket": {
            "id": ticket_id,
            "code": str(ticket["code"]),
            "title": redact(ticket["title"]),
            "status": str(ticket["status"]),
            "thread_id": str(ticket["thread_id"]),
            "service_id": str(ticket["service_id"] or ""),
        },
        "thread": (
            {
                "id": str(thread["id"]),
                "source": str(thread["source"]),
                "thread_key": str(thread["thread_key"]),
            }
            if thread is not None
            else None
        ),
        "slices": slices,
        "counts": {
            "available": prepared,
            "included": len(slices),
            "by_kind": by_kind,
            "included_by_kind": included_by_kind,
        },
        "budget": {"max_items": max_items, "max_chars": max_chars},
        "truncated": truncated,
    }


def _observations(conn: sqlite3.Connection, ticket: sqlite3.Row) -> list[dict[str, Any]]:
    rows = observations.list_observations(conn, str(ticket["id"]), limit=5)
    out: list[dict[str, Any]] = []
    for row in rows:
        where = row.get("thread_key") or row.get("thread_id") or ""
        label = f"Observed in {where} ({row.get('source') or 'thread'}"
        if row.get("actor"):
            label += f", {row['actor']}"
        label += ")"
        text = f"{label}: {row.get('title') or ''}".strip()
        if row.get("text"):
            text += f" — {row['text']}"
        out.append(
            _slice(
                "observation",
                f"observation:{row['id']}",
                "thread_observations",
                row["created_at"],
                _line(text, 600),
                {
                    "observation_id": row["id"],
                    "trigger_id": row["trigger_id"],
                    "thread_id": row["thread_id"],
                    "source": row.get("source") or "",
                    **{k: v for k, v in (row.get("refs") or {}).items() if k not in ("trigger_id", "thread_id")},
                },
            )
        )
    return out


def _memories(conn: sqlite3.Connection, ticket: sqlite3.Row) -> list[dict[str, Any]]:
    items = memory.for_ticket(
        conn,
        str(ticket["id"]),
        str(ticket["thread_id"] or ""),
        limit=5,
    )
    out: list[dict[str, Any]] = []
    for item in items:
        scope = str(item["scope"])
        where = scope + (f":{item['scope_id']}" if item.get("scope_id") else "")
        label = f"[{where}]"
        if item.get("key"):
            label += f" {item['key']}"
        refs = {
            "memory_id": item["id"],
            "scope": scope,
            "scope_id": str(item.get("scope_id") or ""),
        }
        for key, value in (item.get("refs") or {}).items():
            refs.setdefault(str(key), value)
        out.append(
            _slice(
                "memory",
                f"memory:{item['id']}",
                "memories",
                item["updated_at"],
                f"Memory {label}: {item.get('snippet') or item.get('content', '')}",
                refs,
            )
        )
    return out


def search_directory(
    conn: sqlite3.Connection,
    query: str,
    *,
    status: str = "",
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Router directory search: compact ticket entries across threads and trigger text."""
    text = " ".join(str(query or "").split())[:200]
    clauses: list[str] = []
    params: list[object] = []
    if status:
        clauses.append("t.status = ?")
        params.append(status)
    if text:
        # Every word must match somewhere, so "seer stale" finds a ticket whose title
        # has both words without requiring them to be adjacent.
        for token in text.split()[:6]:
            like = f"%{escape_like(token)}%"
            clauses.append(
                "("
                "t.code LIKE ? ESCAPE '\\' OR t.title LIKE ? ESCAPE '\\'"
                " OR t.summary LIKE ? ESCAPE '\\'"
                " OR th.thread_key LIKE ? ESCAPE '\\'"
                " OR EXISTS (SELECT 1 FROM triggers tr WHERE tr.ticket_id = t.id"
                "   AND (tr.text LIKE ? ESCAPE '\\' OR tr.payload LIKE ? ESCAPE '\\'))"
                ")"
            )
            params.extend([like, like, like, like, like, like])
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    size = max(1, min(int(limit), 10))
    rows = conn.execute(
        "SELECT t.id, t.code, t.title, t.status, t.source, t.requester,"
        " t.thread_id, th.thread_key, t.updated_at,"
        " substr(t.summary, 1, 240) AS summary_excerpt,"
        " (SELECT COUNT(*) FROM tickets t2 WHERE t2.thread_id = t.thread_id)"
        "   AS thread_ticket_count,"
        " (SELECT COUNT(*) FROM triggers tr WHERE tr.ticket_id = t.id)"
        "   AS trigger_count,"
        " (SELECT group_concat(t2.code, ',') FROM tickets t2"
        "   WHERE t2.thread_id = t.thread_id AND t2.id != t.id)"
        "   AS related_codes"
        " FROM tickets t LEFT JOIN threads th ON th.id = t.thread_id"
        + where
        + " ORDER BY t.updated_at DESC, t.rowid DESC LIMIT ?",
        (*params, size),
    ).fetchall()
    results: list[dict[str, Any]] = []
    for row in rows:
        related = [code for code in str(row["related_codes"] or "").split(",") if code]
        results.append(
            {
                "id": str(row["id"]),
                "code": str(row["code"]),
                "title": redact(str(row["title"])),
                "status": str(row["status"]),
                "source": str(row["source"]),
                "requester": str(row["requester"] or ""),
                "thread_id": str(row["thread_id"]),
                "thread_key": str(row["thread_key"] or ""),
                "updated_at": row["updated_at"],
                "summary_excerpt": redact(str(row["summary_excerpt"] or "")),
                "thread_ticket_count": int(row["thread_ticket_count"] or 0),
                "trigger_count": int(row["trigger_count"] or 0),
                "related_tickets": related[:10],
                "refs": {"ticket": str(row["code"]), "thread": str(row["thread_id"])},
            }
        )
    return results


def render_text(bundle: dict[str, Any]) -> str:
    """A compact plain-text rendering for prompts and logs."""
    ticket = bundle.get("ticket") or {}
    lines = [
        (
            f"Context bundle v{bundle.get('bundle_version')} for"
            f" {ticket.get('code')} [{ticket.get('status')}]"
        )
    ]
    for item in bundle.get("slices", []):
        lines.append(f"- [{item.get('kind')}] {item.get('text')}")
    if bundle.get("truncated"):
        lines.append("(truncated by budget)")
    return "\n".join(lines)
