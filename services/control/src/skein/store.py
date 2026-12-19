"""Domain reads and writes for threads and tickets.

A ticket is the human-visible unit of work; a thread is the conversation key several
triggers and tickets share. Ownership and review invariants live in this module; delivery
and observation modules reuse its helpers rather than re-implementing those transitions.
"""

from __future__ import annotations

import json
import sqlite3
import time

from skein import db, routing
from skein import execution as change_execution
from skein import scope as change_scope

ACTIVE_TICKET_STATES = ("staged", "assigned", "running", "review", "revising")
CLOSED_TICKET_STATES = ("done", "rejected", "split")


def kv_get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def kv_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO kv (key, value) VALUES (?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def ensure_thread(conn: sqlite3.Connection, source: str, thread_key: str) -> str:
    now = time.time()
    conn.execute(
        "INSERT INTO threads (id, source, thread_key, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(source, thread_key) DO UPDATE SET updated_at = excluded.updated_at",
        (db.new_id(), source, thread_key, now, now),
    )
    row = conn.execute(
        "SELECT id FROM threads WHERE source = ? AND thread_key = ?",
        (source, thread_key),
    ).fetchone()
    return str(row["id"]) if row else ""


def upsert_thread_link(
    conn: sqlite3.Connection,
    *,
    thread_id: str,
    source: str,
    repo: str,
    kind: str,
    number: int,
    url: str,
    audience: str,
    now: float | None = None,
    update_audience: bool = True,
) -> None:
    """Insert or refresh the external identity link for one Thread."""
    stamp = now if now is not None else time.time()
    updates = "url = excluded.url, updated_at = excluded.updated_at"
    if update_audience:
        updates = "url = excluded.url, audience = excluded.audience, updated_at = excluded.updated_at"
    conn.execute(
        "INSERT INTO thread_links"
        " (id, thread_id, source, repo, kind, number, url, audience,"
        "  created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(source, repo, kind, number) DO UPDATE SET " + updates,
        (
            f"gl-{repo}-{kind}-{number}",
            thread_id,
            source,
            repo,
            kind,
            number,
            url,
            audience,
            stamp,
            stamp,
        ),
    )


def reply_target(conn: sqlite3.Connection, thread_id: str) -> sqlite3.Row | None:
    """The external object a reply should land on for this Thread.

    Status updates go to the pull request when the Thread has one, otherwise to the
    source issue; the newest link of each kind wins.
    """
    return conn.execute(
        "SELECT * FROM thread_links WHERE thread_id = ?"
        " ORDER BY CASE kind WHEN 'pull_request' THEN 0 ELSE 1 END,"
        " updated_at DESC, rowid DESC LIMIT 1",
        (thread_id,),
    ).fetchone()


def create_ticket(
    conn: sqlite3.Connection,
    *,
    title: str,
    thread_id: str,
    source: str,
    external_id: str,
    summary: str = "",
    requester: str = "",
    connector_id: str = "",
) -> str:
    ticket_id = db.new_id()
    code = "SK-" + ticket_id[:8].upper()
    now = time.time()
    conn.execute(
        "INSERT INTO tickets"
        " (id, code, thread_id, connector_id, title, summary, source, external_id, requester,"
        "  status, public_status, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'staged', 'received', ?, ?)",
        (
            ticket_id,
            code,
            thread_id,
            connector_id,
            title,
            summary,
            source,
            external_id,
            requester,
            now,
            now,
        ),
    )
    return ticket_id


ACCEPTANCE_MAX_ITEMS = 20
ACCEPTANCE_ITEM_CHARS = 500


def clean_acceptance(items: object) -> list[str]:
    """Trimmed, bounded acceptance criteria from a model or an API list."""
    if not isinstance(items, (list, tuple)):
        return []
    cleaned: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        text = item.strip()[:ACCEPTANCE_ITEM_CHARS]
        if text:
            cleaned.append(text)
        if len(cleaned) >= ACCEPTANCE_MAX_ITEMS:
            break
    return cleaned


def set_ticket_acceptance(
    conn: sqlite3.Connection, ticket_id: str, items: object
) -> list[str]:
    """Replace a ticket's structured acceptance criteria; returns what was stored."""
    cleaned = clean_acceptance(items)
    conn.execute(
        "UPDATE tickets SET acceptance = ?, updated_at = ? WHERE id = ?",
        (json.dumps(cleaned, ensure_ascii=False), time.time(), ticket_id),
    )
    return cleaned


def set_ticket_scope(conn: sqlite3.Connection, ticket_id: str, rules: object) -> dict:
    """Replace a ticket's scope rules; returns the normalized rules."""
    normalized = change_scope.normalize(rules)
    conn.execute(
        "UPDATE tickets SET scope = ?, updated_at = ? WHERE id = ?",
        (json.dumps(normalized, ensure_ascii=False), time.time(), ticket_id),
    )
    return normalized


def set_ticket_execution(
    conn: sqlite3.Connection, ticket_id: str, raw: object
) -> dict:
    """Replace a ticket's execution overrides; returns the normalized rules."""
    normalized = change_execution.normalize(raw)
    conn.execute(
        "UPDATE tickets SET execution = ?, updated_at = ? WHERE id = ?",
        (json.dumps(normalized, ensure_ascii=False), time.time(), ticket_id),
    )
    return normalized


def set_ticket_parent(conn: sqlite3.Connection, ticket_id: str, parent_ticket_id: str) -> None:
    """Link a ticket to the ticket it was split from."""
    conn.execute(
        "UPDATE tickets SET parent_ticket_id = ?, updated_at = ? WHERE id = ?",
        (str(parent_ticket_id or ""), time.time(), ticket_id),
    )


def active_ticket_for_thread(
    conn: sqlite3.Connection, thread_id: str
) -> sqlite3.Row | None:
    marks = ",".join("?" for _ in ACTIVE_TICKET_STATES)
    return conn.execute(
        f"SELECT * FROM tickets WHERE thread_id = ? AND status IN ({marks})"
        " ORDER BY created_at DESC LIMIT 1",
        (thread_id, *ACTIVE_TICKET_STATES),
    ).fetchone()


def ticket_ref(conn: sqlite3.Connection, ref: str) -> sqlite3.Row | None:
    value = str(ref or "").strip().lstrip("#").strip()
    if not value:
        return None
    row = conn.execute("SELECT * FROM tickets WHERE id = ?", (value,)).fetchone()
    if row is not None:
        return row
    return conn.execute(
        "SELECT * FROM tickets WHERE upper(code) = upper(?)"
        " ORDER BY created_at DESC LIMIT 1",
        (value,),
    ).fetchone()


def transition_ticket(
    conn: sqlite3.Connection,
    ticket_id: str,
    from_states: tuple[str, ...],
    to_state: str,
) -> bool:
    """Move a ticket only if it is still in one of ``from_states``.

    Returns False when another writer already moved it; the caller must not overwrite a
    terminal state. This is the state guard that prevents a late worker result from reviving
    a cancelled or accepted ticket.
    """
    if not from_states:
        return False
    marks = ",".join("?" for _ in from_states)
    cursor = conn.execute(
        f"UPDATE tickets SET status = ?, updated_at = ? WHERE id = ? AND status IN ({marks})",
        (to_state, time.time(), ticket_id, *from_states),
    )
    return cursor.rowcount == 1


def current_candidate(conn: sqlite3.Connection, ticket_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT c.* FROM candidates AS c"
        " JOIN tickets AS t ON t.current_candidate_id = c.id"
        " WHERE t.id = ?",
        (ticket_id,),
    ).fetchone()


def create_candidate(
    conn: sqlite3.Connection,
    *,
    ticket_id: str,
    dispatch_id: str,
    worker_id: str,
    repo_target: str,
    base_sha: str,
    head_sha: str,
    branch: str,
) -> tuple[str, str]:
    """Make a delivered head the ticket's current candidate.

    A ticket can accumulate candidates as people change their mind. Exactly one is
    ``ready`` at a time; the previous one becomes ``superseded`` but is never deleted, so
    an approval aimed at that older head can be rejected rather than silently accepted.
    """
    head = str(head_sha or "").strip()
    if not head:
        return "", ""
    now = time.time()
    previous = conn.execute(
        "SELECT id, head_sha FROM candidates"
        " WHERE ticket_id = ? AND state = 'ready'"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    previous_head = str(previous["head_sha"]) if previous is not None else ""
    if previous is not None:
        conn.execute(
            "UPDATE candidates SET state = 'superseded', updated_at = ? WHERE id = ?",
            (now, previous["id"]),
        )
    candidate_id = "c-" + db.new_id()[:12]
    conn.execute(
        "INSERT INTO candidates"
        " (id, ticket_id, dispatch_id, worker_id, repo_target, base_sha, head_sha,"
        "  branch, previous_head_sha, state, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?)",
        (
            candidate_id,
            ticket_id,
            dispatch_id,
            worker_id,
            repo_target,
            str(base_sha or ""),
            head,
            str(branch or ""),
            previous_head,
            now,
            now,
        ),
    )
    conn.execute(
        "UPDATE tickets SET current_candidate_id = ?, updated_at = ? WHERE id = ?",
        (candidate_id, now, ticket_id),
    )
    db.record_audit(
        conn,
        "skein",
        "candidate.ready",
        {
            "ticket_id": ticket_id,
            "candidate_id": candidate_id,
            "dispatch_id": dispatch_id,
            "head_sha": head,
            "previous_head_sha": previous_head,
        },
    )
    return candidate_id, previous_head


def control_verification(
    conn: sqlite3.Connection,
    ticket_id: str,
    dispatch_id: str,
    head_sha: str,
) -> sqlite3.Row | None:
    """The control plane's own observation of this candidate head, if one exists."""
    if not dispatch_id or not head_sha:
        return None
    return conn.execute(
        "SELECT * FROM control_verifications WHERE dispatch_id = ? AND ticket_id = ?"
        " AND head_sha = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (dispatch_id, ticket_id, head_sha),
    ).fetchone()


def review_evidence(conn: sqlite3.Connection, ticket_id: str) -> dict:
    """The current candidate for a ticket and the verification that can approve it.

    The candidate is the durable anchor. It survives a worker being released or replaced
    and it is what the review decision compares against, instead of the most recently
    updated dispatch row. Tickets created before candidates existed fall back to the newest
    dispatch so a partially upgraded local database still renders.
    """
    candidate = current_candidate(conn, ticket_id)
    if candidate is not None:
        dispatch = conn.execute(
            "SELECT * FROM dispatches WHERE id = ? AND ticket_id = ?",
            (candidate["dispatch_id"], ticket_id),
        ).fetchone()
        head_sha = str(candidate["head_sha"] or "")
        verification = None
        control = None
        if dispatch is not None and head_sha:
            verification = conn.execute(
                "SELECT * FROM verifications WHERE dispatch_id = ? AND ticket_id = ?"
                " AND head_sha = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (dispatch["id"], ticket_id, head_sha),
            ).fetchone()
            control = control_verification(conn, ticket_id, str(dispatch["id"]), head_sha)
        return {
            "dispatch": dispatch,
            "verification": verification,
            "control_verification": control,
            "head_sha": head_sha,
            "state": str(verification["state"]) if verification is not None else "missing",
            "control_state": str(control["state"]) if control is not None else "missing",
            "candidate": candidate,
        }

    dispatch = conn.execute(
        "SELECT * FROM dispatches WHERE ticket_id = ?"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    if dispatch is None:
        return {
            "dispatch": None,
            "verification": None,
            "control_verification": None,
            "head_sha": "",
            "state": "missing",
            "control_state": "missing",
            "candidate": None,
        }
    head_sha = str(dispatch["head_sha"] or "")
    verification = None
    control = None
    if head_sha:
        verification = conn.execute(
            "SELECT * FROM verifications WHERE dispatch_id = ? AND ticket_id = ?"
            " AND head_sha = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (dispatch["id"], ticket_id, head_sha),
        ).fetchone()
        control = control_verification(conn, ticket_id, str(dispatch["id"]), head_sha)
    return {
        "dispatch": dispatch,
        "verification": verification,
        "control_verification": control,
        "head_sha": head_sha,
        "state": str(verification["state"]) if verification is not None else "missing",
        "control_state": str(control["state"]) if control is not None else "missing",
        "candidate": None,
    }


def active_subscription(
    conn: sqlite3.Connection, ticket_id: str, *, live_only: bool = False
) -> sqlite3.Row | None:
    """The active write binding and its attached worker for this ticket, if any."""
    sql = (
        "SELECT b.worker_id, b.work_id AS ticket_id, b.thread_id, b.mode, b.state,"
        " w.state AS worker_state"
        " FROM thread_bindings AS b JOIN workers AS w ON w.id = b.worker_id"
        " WHERE b.work_kind = 'ticket' AND b.work_id = ?"
        "   AND b.state = 'active' AND b.mode = 'write' AND b.worker_id <> ''"
    )
    if live_only:
        sql += " AND w.state IN ('idle', 'busy')"
    sql += " ORDER BY b.created_at DESC, b.thread_id LIMIT 1"
    return conn.execute(sql, (ticket_id,)).fetchone()


def active_writer_ids(conn: sqlite3.Connection, ticket_id: str) -> list[str]:
    """Worker ids currently attached to this ticket's active write binding."""
    return [
        str(row[0])
        for row in conn.execute(
            "SELECT DISTINCT worker_id FROM thread_bindings"
            " WHERE work_kind = 'ticket' AND work_id = ?"
            "   AND state = 'active' AND mode = 'write' AND worker_id <> ''",
            (ticket_id,),
        ).fetchall()
        if str(row[0] or "")
    ]


def claim_writer(
    conn: sqlite3.Connection,
    *,
    thread_id: str,
    ticket_id: str,
    worker_id: str,
) -> bool:
    """Attach a live worker to the ticket's active write binding (caller-owned transaction)."""
    cursor = conn.execute(
        "UPDATE thread_bindings SET worker_id = ?"
        " WHERE thread_id = ? AND work_kind = 'ticket' AND work_id = ?"
        "   AND state = 'active' AND mode = 'write'",
        (worker_id, thread_id, ticket_id),
    )
    return cursor.rowcount == 1


def release_writer(
    conn: sqlite3.Connection,
    *,
    worker_id: str = "",
    ticket_id: str = "",
    thread_id: str = "",
    exclude_worker_id: str = "",
    any_of: bool = False,
) -> int:
    """Detach a live writer from active write bindings; the binding itself stays.

    At least one of ``worker_id``/``ticket_id``/``thread_id`` is required; multiple scopes
    are ANDed by default, or ORed with ``any_of=True``.
    """
    clauses = [
        "state = 'active'",
        "mode = 'write'",
        "worker_id <> ''",
    ]
    params: list[object] = []
    scopes: list[str] = []
    if worker_id:
        scopes.append("worker_id = ?")
        params.append(worker_id)
    if ticket_id:
        scopes.append("work_kind = 'ticket' AND work_id = ?")
        params.append(ticket_id)
    if thread_id:
        scopes.append("thread_id = ?")
        params.append(thread_id)
    if not scopes:
        raise ValueError("release_writer needs a worker, ticket or thread")
    clauses.append("(" + (" OR " if any_of else " AND ").join(scopes) + ")")
    if exclude_worker_id:
        clauses.append("worker_id <> ?")
        params.append(exclude_worker_id)
    cursor = conn.execute(
        "UPDATE thread_bindings SET worker_id = '' WHERE " + " AND ".join(clauses),
        tuple(params),
    )
    return max(cursor.rowcount, 0)


def review_followup_pending(conn: sqlite3.Connection, ticket_id: str) -> bool:
    """True while this exact ticket has a follow-up in flight to its own worker.

    Approving now would release the worker underneath that delivery and could accept a
    head the follow-up is about to replace. The trigger must name the ticket and the live
    worker attached to its active write binding; a follow-up for another ticket or worker
    cannot block this review.
    """
    row = conn.execute(
        "SELECT 1 FROM triggers AS t"
        " JOIN thread_bindings AS b"
        "   ON b.work_kind = 'ticket' AND b.work_id = t.ticket_id"
        "   AND b.state = 'active' AND b.mode = 'write'"
        "   AND b.worker_id <> '' AND b.worker_id = t.worker_id"
        " WHERE t.ticket_id = ? AND t.state = 'delivering'"
        " LIMIT 1",
        (ticket_id,),
    ).fetchone()
    return row is not None


def active_binding(conn: sqlite3.Connection, thread_id: str) -> sqlite3.Row | None:
    """The work record that currently owns this Thread's write slot."""
    return conn.execute(
        "SELECT thread_id, work_kind, work_id, mode, state, created_at, released_at,"
        " worker_id"
        " FROM thread_bindings"
        " WHERE thread_id = ? AND state = 'active' AND mode = 'write'",
        (thread_id,),
    ).fetchone()


def active_writer_for_ticket(
    conn: sqlite3.Connection, ticket_id: str
) -> sqlite3.Row | None:
    """The live worker attached to this ticket's active write binding."""
    return active_subscription(conn, ticket_id, live_only=True)


def _bind_thread_rows(
    conn: sqlite3.Connection,
    thread_id: str,
    work_kind: str,
    work_id: str,
    *,
    actor: str,
    demote_conflicts: bool,
) -> dict:
    """Bind inside a caller-owned transaction (ingest, _open_pr); see bind_thread."""
    current = active_binding(conn, thread_id)
    conflict = None
    if current is not None and str(current["work_id"]) != work_id:
        if not demote_conflicts:
            detail = {
                "thread_id": thread_id,
                "work_kind": work_kind,
                "work_id": work_id,
                "kept_work_kind": str(current["work_kind"]),
                "kept_work_id": str(current["work_id"]),
                "action": "kept_existing",
            }
            db.record_audit(conn, actor, "binding.conflict", detail)
            # ``audit`` lets a caller that rolls the transaction back (bind_thread)
            # re-record the refusal outside it.
            return {
                "ok": False,
                "reason": "conflict",
                "binding": dict(current),
                "audit": detail,
            }
        conflict = str(current["work_id"])
        conn.execute(
            "UPDATE thread_bindings SET mode = 'observe', released_at = NULL,"
            " worker_id = '' WHERE thread_id = ? AND work_kind = ? AND work_id = ?",
            (thread_id, str(current["work_kind"]), conflict),
        )
    conn.execute(
        "INSERT INTO thread_bindings"
        " (thread_id, work_kind, work_id, mode, state, created_at)"
        " VALUES (?, ?, ?, 'write', 'active', ?)"
        " ON CONFLICT(thread_id, work_kind, work_id) DO UPDATE SET"
        " mode = 'write', state = 'active', released_at = NULL",
        (thread_id, work_kind, work_id, time.time()),
    )
    detail: dict = {
        "thread_id": thread_id,
        "work_kind": work_kind,
        "work_id": work_id,
        "mode": "write",
    }
    if conflict is not None:
        detail["demoted_work_id"] = conflict
    db.record_audit(
        conn,
        actor,
        "binding.conflict" if conflict is not None else "binding.create",
        detail,
    )
    return {"ok": True, "reason": "", "binding": None, "conflict": conflict}


def bind_thread(
    conn: sqlite3.Connection,
    thread_id: str,
    work_kind: str,
    work_id: str,
    *,
    actor: str = "skein",
    demote_conflicts: bool = False,
) -> dict:
    """Bind a Thread to a work record. One active write binding per Thread is the law.

    With ``demote_conflicts`` the previous active write binding is demoted to ``observe``
    (a newer ticket takes over the Thread, the migration's rule); otherwise an existing
    different binding is a conflict that is never preempted — the caller reports it and a
    person decides. Either way the outcome is audited.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = _bind_thread_rows(
            conn, thread_id, work_kind, work_id,
            actor=actor, demote_conflicts=demote_conflicts,
        )
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    if not result["ok"]:
        conn.execute("ROLLBACK")
        if result.get("audit") is not None:
            # The refusal is an outcome worth keeping even though nothing changed.
            db.record_audit(conn, actor, "binding.conflict", dict(result["audit"]))
        return result
    conn.execute("COMMIT")
    return result


def release_thread(
    conn: sqlite3.Connection,
    thread_id: str,
    work_kind: str,
    work_id: str,
    *,
    actor: str = "skein",
) -> bool:
    """Release one binding of a Thread. Returns False when there was nothing to release."""
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        cursor = conn.execute(
            "UPDATE thread_bindings SET state = 'released', released_at = ?,"
            " worker_id = ''"
            " WHERE thread_id = ? AND work_kind = ? AND work_id = ? AND state = 'active'",
            (now, thread_id, work_kind, work_id),
        )
        released = cursor.rowcount > 0
        if released:
            db.record_audit(
                conn,
                actor,
                "binding.release",
                {"thread_id": thread_id, "work_kind": work_kind, "work_id": work_id},
            )
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return released


# ---------------- authorization decisions (WP-5) -----------------------------


def record_authorization(
    conn: sqlite3.Connection,
    *,
    work_kind: str,
    work_id: str,
    kind: str,
    decision: str,
    actor: str = "",
    actor_kind: str = "human",
    source: str = "",
    source_trigger_id: str | None = None,
    candidate_id: str = "",
    dispatch_id: str = "",
    head_sha: str = "",
    scope: str = "",
    reason: str = "",
    evidence: dict | None = None,
    policy_version: str = "",
    decision_id: str = "",
) -> dict:
    """Append one versioned authorization decision. Records only — it never grants.

    Version numbers are per (work_kind, work_id), one per row, bumped inside the
    caller's transaction. ``decision_id`` lets a caller make the append idempotent:
    when a row with that id already exists it is returned untouched.
    """
    if decision_id:
        existing = conn.execute(
            "SELECT * FROM authorization_decisions WHERE id = ?", (decision_id,)
        ).fetchone()
        if existing is not None:
            return dict(existing)
    version = int(
        conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM authorization_decisions"
            " WHERE work_kind = ? AND work_id = ?",
            (work_kind, work_id),
        ).fetchone()[0]
    )
    now = time.time()
    conn.execute(
        "INSERT INTO authorization_decisions"
        " (id, work_kind, work_id, kind, decision, actor, actor_kind, source,"
        "  source_trigger_id, candidate_id, dispatch_id, head_sha, scope, reason,"
        "  evidence, policy_version, version, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            decision_id or db.new_id(),
            work_kind,
            work_id,
            kind,
            decision,
            actor,
            actor_kind,
            source,
            source_trigger_id,
            candidate_id,
            dispatch_id,
            head_sha,
            scope,
            reason,
            json.dumps(evidence or {}, ensure_ascii=False),
            policy_version,
            version,
            now,
        ),
    )
    row = conn.execute(
        "SELECT * FROM authorization_decisions WHERE work_kind = ? AND work_id = ?"
        " AND version = ?",
        (work_kind, work_id, version),
    ).fetchone()
    return dict(row)


def decisions_for_work(
    conn: sqlite3.Connection, work_kind: str, work_id: str, limit: int = 50
) -> list[dict]:
    """The decision timeline for a work record, newest first (limit capped 1..500)."""
    rows = conn.execute(
        "SELECT * FROM authorization_decisions WHERE work_kind = ? AND work_id = ?"
        " ORDER BY version DESC LIMIT ?",
        (work_kind, work_id, max(1, min(int(limit), 500))),
    ).fetchall()
    return [dict(row) for row in rows]


def record_followup_verdict(
    conn: sqlite3.Connection,
    ticket_id: str,
    trigger_id: str,
    decision: str,
    *,
    actor: str = "human",
    note: str = "",
) -> tuple[str, dict | None]:
    """Record a person's accept/reject verdict on one completed follow-up.

    Returns ``("", decision_row)`` on success, else an error code: ``bad_decision``,
    ``not_found`` (no such follow-up on this ticket) or ``not_applied`` (the follow-up
    never reached the worker). The verdict is an append-only authorization decision
    bound to the trigger and to the candidate head it was judged against.
    """
    if decision not in ("accepted", "rejected"):
        return "bad_decision", None
    trigger = conn.execute("SELECT * FROM triggers WHERE id = ?", (trigger_id,)).fetchone()
    if trigger is None or str(trigger["ticket_id"] or "") != ticket_id:
        return "not_found", None
    if str(trigger["state"]) != "done":
        return "not_applied", None
    evidence = review_evidence(conn, ticket_id)
    candidate = evidence["candidate"]
    dispatch = evidence["dispatch"]
    row = record_authorization(
        conn,
        work_kind="ticket",
        work_id=ticket_id,
        kind="followup",
        decision=decision,
        actor=actor,
        source=str(trigger["source"] or ""),
        source_trigger_id=trigger_id,
        candidate_id=str(candidate["id"]) if candidate is not None else "",
        dispatch_id=str(dispatch["id"]) if dispatch is not None else "",
        head_sha=str(evidence["head_sha"] or ""),
        scope="ticket.followup",
        reason=note.strip()[:1000],
        evidence={"trigger_id": trigger_id, "outcome": str(trigger["outcome"] or "")},
    )
    db.record_audit(
        conn,
        actor,
        "followup.verdict",
        {"ticket_id": ticket_id, "trigger_id": trigger_id, "decision": decision},
    )
    return "", row


def apply_review(
    conn: sqlite3.Connection,
    ticket_id: str,
    decision: str,
    *,
    require_verification: bool,
    require_delivery: bool = False,
    require_pr: bool = False,
    require_control_verification: bool = False,
    actor: str = "human",
    dispatch_id: str | None = None,
    head_sha: str | None = None,
    candidate_id: str | None = None,
    decision_id: str = "",
    reason: str = "",
) -> str:
    """Enforce review policy, audit the decision and move the ticket in one transaction.

    Returns an empty string on success, otherwise the conflict reason. Decisions are
    ``approve`` (ticket → done), ``reject`` (ticket → rejected) and ``request_changes``
    (ticket → revising: the delivery is not accepted and the comment in ``reason`` is the
    change request; approving waits for a new candidate). ``reject`` also closes a
    ``staged`` ticket without running it (for duplicates or tickets no longer wanted).
    ``dispatch_id``,
    ``head_sha`` and ``candidate_id`` are optional so older clients keep working; when
    present, even as an empty string, they must match the current candidate for either
    decision. A ticket in ``revising`` may be rejected against its last ready candidate, but
    approval waits until the new candidate lands. ``require_control_verification`` requires
    the control plane's own observation of the same head, not only the node's report. A
    restricted ticket scope refuses approval unless the reported changed files stay within
    it (``scope_violation`` / ``scope_unverified``).

    ``decision_id`` is an optional idempotency key: when a decision row with that id
    already exists the review is a replay and succeeds without touching anything. A
    successful review also appends one row to the ``authorization_decisions`` ledger in
    the same transaction.

    The transaction runs on a private connection when the database is file-backed: the
    process connection is shared with background threads and a ``BEGIN IMMEDIATE`` on it can
    collide with their writes. In-memory databases keep using the caller's connection.
    """
    if decision not in ("approve", "reject", "request_changes"):
        raise ValueError(f"unknown review decision: {decision}")
    with db.write_connection(conn) as review_conn:
        review_conn.execute("BEGIN IMMEDIATE")
        try:
            if decision_id and review_conn.execute(
                "SELECT 1 FROM authorization_decisions WHERE id = ?", (decision_id,)
            ).fetchone():
                review_conn.execute("ROLLBACK")
                return ""
            ticket = review_conn.execute(
                "SELECT status, scope FROM tickets WHERE id = ?", (ticket_id,)
            ).fetchone()
            allowed_statuses = (
                ("review", "revising", "staged")
                if decision == "reject"
                else ("review", "revising")
            )
            if ticket is None or str(ticket["status"]) not in allowed_statuses:
                review_conn.execute("ROLLBACK")
                return "ticket_not_in_review"
            current_status = str(ticket["status"])
            if current_status == "revising" and decision in ("approve", "request_changes"):
                review_conn.execute("ROLLBACK")
                return "followup_pending"
            evidence = review_evidence(review_conn, ticket_id)
            current = evidence["dispatch"]
            current_id = str(current["id"]) if current is not None else ""
            current_head = str(evidence["head_sha"])
            current_candidate = evidence["candidate"]
            current_candidate_id = (
                str(current_candidate["id"]) if current_candidate is not None else ""
            )
            if candidate_id is not None and candidate_id != current_candidate_id:
                review_conn.execute("ROLLBACK")
                return "review_changed"
            if (dispatch_id is not None and dispatch_id != current_id) or (
                head_sha is not None and head_sha != current_head
            ):
                review_conn.execute("ROLLBACK")
                return "review_changed"
            if decision == "approve":
                if require_verification and evidence["state"] != "passed":
                    review_conn.execute("ROLLBACK")
                    return "verification_required"
                if (
                    require_control_verification
                    and evidence["control_state"] != "passed"
                ):
                    review_conn.execute("ROLLBACK")
                    return "control_verification_required"
                if require_delivery:
                    dispatch = evidence["dispatch"]
                    if dispatch is None or not int(dispatch["pushed"] or 0):
                        review_conn.execute("ROLLBACK")
                        return "delivery_required"
                    if require_pr and not str(dispatch["pr_url"] or ""):
                        review_conn.execute("ROLLBACK")
                        return "pr_required"
                if review_followup_pending(review_conn, ticket_id):
                    review_conn.execute("ROLLBACK")
                    return "followup_pending"
                scope_rules = change_scope.load(ticket["scope"])
                if change_scope.restricted(scope_rules):
                    dispatch = evidence["dispatch"]
                    result: dict = (
                        db.json_object(dispatch["result"]) if dispatch is not None else {}
                    )
                    view = change_scope.evaluate(
                        scope_rules,
                        result.get("changed_files") if isinstance(result, dict) else None,
                    )
                    if view["unverified"]:
                        review_conn.execute("ROLLBACK")
                        return "scope_unverified"
                    if not view["ok"]:
                        review_conn.execute("ROLLBACK")
                        return "scope_violation"
            to_state = {"approve": "done", "reject": "rejected"}.get(
                decision, "revising"
            )
            from_states = {
                "approve": ("review", "revising"),
                "reject": ("review", "revising", "staged"),
                "request_changes": ("review",),
            }[decision]
            if not transition_ticket(review_conn, ticket_id, from_states, to_state):
                review_conn.execute("ROLLBACK")
                return "ticket_not_in_review"
            db.record_audit(
                review_conn,
                actor,
                "review",
                {
                    "ticket_id": ticket_id,
                    "decision": decision,
                    "candidate_id": current_candidate_id,
                    "dispatch_id": current_id,
                    "head_sha": current_head,
                    "verification_state": evidence["state"],
                    "require_verification": bool(require_verification),
                    "control_verification_state": evidence["control_state"],
                    "require_control_verification": bool(require_control_verification),
                    "status": to_state,
                },
            )
            # The review outcome is an authorization decision: same transaction,
            # versioned, queryable by work record and head.
            record_authorization(
                review_conn,
                work_kind="ticket",
                work_id=ticket_id,
                kind="review",
                decision=decision,
                actor=actor,
                candidate_id=current_candidate_id,
                dispatch_id=current_id,
                head_sha=current_head,
                scope="ticket.review",
                reason=reason.strip()[:4000],
                evidence={
                    "verification_state": evidence["state"],
                    "control_verification_state": evidence["control_state"],
                    "status": to_state,
                },
                decision_id=decision_id,
            )
            if decision in ("approve", "reject"):
                routing.resolve_ticket_holds(
                    review_conn, ticket_id, note=f"ticket {to_state}"
                )
            review_conn.execute("COMMIT")
            return ""
        except Exception:
            review_conn.execute("ROLLBACK")
            raise


def close_staged_ticket(
    conn: sqlite3.Connection, ticket_id: str, *, actor: str = "human"
) -> str:
    """Reject a staged ticket with no dispatch or candidate; returns a conflict or ''."""
    return apply_review(
        conn,
        ticket_id,
        "reject",
        require_verification=False,
        require_delivery=False,
        require_pr=False,
        require_control_verification=False,
        actor=actor,
    )
