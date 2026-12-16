"""Trigger ingest: the single front door for external events.

A trigger is an idempotent event from a source. It is either ignored, recorded, delivered to
an existing worker subscription (direct-through), or turned into a ticket. The deterministic
admission rules run before any model is asked.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field

from skein import admission, db, store

_SOURCE = re.compile(r"[a-z0-9][a-z0-9_.:-]{0,63}")
_EVENT_TYPE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


class TriggerConflict(RuntimeError):
    """The same (source, external_id) arrived with different content."""


@dataclass(frozen=True)
class TriggerIn:
    source: str
    external_id: str
    connector_id: str = ""
    thread_key: str = ""
    title: str = ""
    actor: str = ""
    text: str = ""
    mentioned: bool = False
    payload: dict = field(default_factory=dict)
    event_type: str = ""  # "issue_comment.created" style; lowercase slug
    audience: str = ""  # "" | "public" | "private"
    source_url: str = ""  # http(s) URL of the external object
    channel_message_id: str = ""  # stable id of the message inside the channel
    verified_by: str = ""  # how authenticity was verified, e.g. "hmac"
    work_kind: str = ""  # "ticket"; callers leave empty, ingest fills it
    work_id: str = ""  # ticket id; callers leave empty, ingest fills it
    # Trusted callers only (the console follow-up route): resolve the thread under this
    # source instead of the trigger source, so the trigger joins the ticket's existing
    # thread instead of minting a fresh one under "console".
    thread_source: str = ""
    # Internal adapters only (the signed webhook sets it for untrusted authors): the
    # event is stored as evidence and can never reach the PROCESS verdict.
    record_only: bool = False


@dataclass(frozen=True)
class IngestResult:
    trigger_id: str
    created: bool
    state: str
    reason: str
    ticket_id: str = ""
    worker_id: str = ""
    direct: bool = False


def normalize(envelope: TriggerIn) -> TriggerIn:
    source = envelope.source.strip().lower()
    if _SOURCE.fullmatch(source) is None:
        raise ValueError("source must be a lowercase slug of 1-64 characters")
    external_id = envelope.external_id.strip()
    if not external_id or len(external_id) > 256:
        raise ValueError("external_id is required and at most 256 characters")
    thread_key = envelope.thread_key.strip() or external_id
    if len(thread_key) > 256:
        raise ValueError("thread_key is at most 256 characters")
    event_type = envelope.event_type.strip().lower()
    if event_type and _EVENT_TYPE.fullmatch(event_type) is None:
        raise ValueError("event_type must be a lowercase slug of 1-64 characters")
    audience = envelope.audience.strip().lower()
    if audience not in ("", "public", "private"):
        raise ValueError("audience must be public or private")
    source_url = envelope.source_url.strip()
    if source_url and (
        not source_url.startswith(("http://", "https://")) or len(source_url) > 512
    ):
        raise ValueError("source_url must be an http(s) URL of at most 512 characters")
    return TriggerIn(
        source=source,
        external_id=external_id,
        connector_id=envelope.connector_id.strip()[:64],
        thread_key=thread_key,
        title=envelope.title.strip()[:200],
        actor=envelope.actor.strip()[:256],
        text=envelope.text[:20_000],
        mentioned=bool(envelope.mentioned),
        payload=envelope.payload if isinstance(envelope.payload, dict) else {},
        event_type=event_type,
        audience=audience,
        source_url=source_url,
        channel_message_id=envelope.channel_message_id.strip()[:128],
        verified_by=envelope.verified_by.strip()[:64],
        work_kind=envelope.work_kind.strip()[:32],
        work_id=envelope.work_id.strip()[:64],
        thread_source=envelope.thread_source.strip()[:32],
        record_only=bool(envelope.record_only),
    )


def _existing(conn: sqlite3.Connection, source: str, external_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM triggers WHERE source = ? AND external_id = ?",
        (source, external_id),
    ).fetchone()


def _result(row: sqlite3.Row, created: bool) -> IngestResult:
    return IngestResult(
        trigger_id=str(row["id"]),
        created=created,
        state=str(row["state"]),
        reason=str(row["reason"]),
        ticket_id=str(row["ticket_id"] or ""),
        worker_id=str(row["worker_id"] or ""),
        direct=str(row["state"]) == "delivering",
    )


def _work_columns(envelope: TriggerIn, ticket_id: str) -> tuple[str, str]:
    """Work columns stored for this envelope once the ticket id is known.

    Callers leave both empty and ingest fills ``ticket`` / ticket id. A replay of
    that same envelope must match the fill, or the resubmit looks like new content.
    """
    if ticket_id and not envelope.work_kind and not envelope.work_id:
        return "ticket", ticket_id
    return envelope.work_kind, envelope.work_id


def _check_replay(row: sqlite3.Row, envelope: TriggerIn) -> None:
    try:
        payload = json.loads(row["payload"] or "{}")
    except json.JSONDecodeError:
        payload = {}
    work_kind, work_id = _work_columns(envelope, str(row["ticket_id"] or ""))
    changed = (
        str(row["text"]) != envelope.text
        or payload != envelope.payload
        or str(row["event_type"]) != envelope.event_type
        or str(row["audience"]) != envelope.audience
        or str(row["source_url"]) != envelope.source_url
        or str(row["channel_message_id"]) != envelope.channel_message_id
        or str(row["verified_by"]) != envelope.verified_by
        or str(row["work_kind"]) != work_kind
        or str(row["work_id"]) != work_id
    )
    if changed:
        raise TriggerConflict(
            f"trigger {envelope.source}/{envelope.external_id} already exists with other content"
        )


def ingest(conn: sqlite3.Connection, envelope: TriggerIn) -> IngestResult:
    """Store a trigger and apply the deterministic fast path.

    The caller delivers a ``direct`` result to the worker with ``worker_id``; a routed result
    already has a ``ticket_id``. The trigger row is the idempotency record; submitting the
    same ``(source, external_id)`` again returns it unchanged, while a different body is a
    conflict.
    """
    envelope = normalize(envelope)
    existing = _existing(conn, envelope.source, envelope.external_id)
    if existing is not None:
        _check_replay(existing, envelope)
        return _result(existing, created=False)

    policy = admission.policy_for(conn, envelope.source)
    event = admission.Event(
        source=envelope.source,
        origin_id=envelope.external_id,
        text=envelope.text,
        actor=envelope.actor or None,
        mentioned=envelope.mentioned,
        in_allowlist=policy.allowlist,
        replies_to_agent=bool(envelope.payload.get("replies_to_agent")),
        parent_id=envelope.thread_key,
        record_only=envelope.record_only,
    )
    decision = admission.decide(event, policy)

    trigger_id = db.new_id()
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = _existing(conn, envelope.source, envelope.external_id)
        if existing is not None:
            _check_replay(existing, envelope)
            conn.execute("COMMIT")
            return _result(existing, created=False)

        thread_id = store.ensure_thread(
            conn, envelope.thread_source or envelope.source, envelope.thread_key
        )
        state = "ignored" if decision.verdict is admission.Verdict.IGNORE else "recorded"
        reason = decision.reason
        ticket_id = ""
        worker_id = ""
        if decision.verdict is admission.Verdict.PROCESS:
            # Direct-through is ticket-level: the Thread's write binding names the owning
            # ticket (a PR thread resolves to the same ticket), and only that ticket's
            # live write subscription receives the event.
            bound_ticket = ""
            binding = store.active_binding(conn, thread_id)
            if binding is not None and str(binding["work_kind"]) == "ticket":
                bound_ticket = str(binding["work_id"])
            writer = (
                store.active_writer_for_ticket(conn, bound_ticket)
                if bound_ticket
                else None
            )
            if writer is not None:
                state = "delivering"
                worker_id = str(writer["worker_id"])
                ticket_id = bound_ticket
            else:
                active = (
                    conn.execute(
                        "SELECT id, status FROM tickets WHERE id = ?", (bound_ticket,)
                    ).fetchone()
                    if bound_ticket
                    else store.active_ticket_for_thread(conn, thread_id)
                )
                if active is not None:
                    ticket_id = str(active["id"])
                    addition = f"\n\n[followup] {envelope.text.strip()[:2000]}"
                    conn.execute(
                        "UPDATE tickets SET summary = substr(summary || ?, -16000),"
                        " updated_at = ? WHERE id = ?",
                        (addition, now, ticket_id),
                    )
                    candidate = store.current_candidate(conn, ticket_id)
                    if (
                        str(active["status"]) in ("review", "revising")
                        and candidate is not None
                        and str(candidate["head_sha"] or "")
                    ):
                        state = "resume"
                        reason = "resume_requested"
                    else:
                        state = "routed"
                else:
                    ticket_id = store.create_ticket(
                        conn,
                        title=_title(envelope),
                        thread_id=thread_id,
                        source=envelope.source,
                        external_id=envelope.external_id,
                        summary=envelope.text.strip(),
                        requester=envelope.actor,
                        connector_id=envelope.connector_id,
                    )
                    # The newest ticket owns the Thread's write slot; an older active
                    # binding is demoted to observe and audited, never silently kept.
                    store._bind_thread_rows(
                        conn,
                        thread_id,
                        "ticket",
                        ticket_id,
                        actor="skein",
                        demote_conflicts=True,
                    )
                state = state if state == "resume" else "routed"

        work_kind, work_id = _work_columns(envelope, ticket_id)
        conn.execute(
            "INSERT INTO triggers"
            " (id, source, external_id, connector_id, thread_id, actor, text, mentioned,"
            "  payload, state, reason, ticket_id, worker_id, created_at, updated_at,"
            "  event_type, audience, channel_message_id, source_url, verified_by,"
            "  work_kind, work_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
            "  ?, ?, ?, ?, ?, ?, ?)",
            (
                trigger_id,
                envelope.source,
                envelope.external_id,
                envelope.connector_id,
                thread_id,
                envelope.actor,
                envelope.text,
                int(envelope.mentioned),
                json.dumps(envelope.payload, ensure_ascii=False),
                state,
                reason,
                ticket_id or None,
                worker_id or None,
                now,
                now,
                envelope.event_type,
                envelope.audience,
                envelope.channel_message_id,
                envelope.source_url,
                envelope.verified_by,
                work_kind,
                work_id,
            ),
        )
        db.record_audit(
            conn,
            "trigger",
            "trigger.accept",
            {
                "trigger_id": trigger_id,
                "source": envelope.source,
                "external_id": envelope.external_id,
                "state": state,
                "reason": reason,
                "ticket_id": ticket_id,
                "worker_id": worker_id,
            },
        )
        conn.execute("COMMIT")
    except sqlite3.IntegrityError:
        conn.execute("ROLLBACK")
        existing = _existing(conn, envelope.source, envelope.external_id)
        if existing is None:
            raise
        return _result(existing, created=False)
    except Exception:
        conn.execute("ROLLBACK")
        raise

    row = _existing(conn, envelope.source, envelope.external_id)
    if row is None:
        raise RuntimeError("trigger insert did not persist")
    return _result(row, created=True)


def fallback_followup(conn: sqlite3.Connection, trigger_id: str, text: str) -> bool:
    """The direct-through delivery failed: keep the message on the ticket.

    If the ticket is waiting for review and already owns a candidate, the message becomes
    a resume request rather than a dead ``routed`` row. The caller can then start a new
    worker from that candidate instead of silently leaving the follow-up in the summary.
    """
    row = conn.execute(
        "SELECT state, ticket_id, text FROM triggers WHERE id = ?", (trigger_id,)
    ).fetchone()
    if row is None or str(row["state"]) != "delivering":
        return False
    now = time.time()
    ticket_id = str(row["ticket_id"] or "")
    ticket = (
        conn.execute(
            "SELECT status, current_candidate_id FROM tickets WHERE id = ?",
            (ticket_id,),
        ).fetchone()
        if ticket_id
        else None
    )
    resume = (
        ticket is not None
        and str(ticket["status"]) == "review"
        and bool(ticket["current_candidate_id"])
    )
    state = "resume" if resume else "routed"
    reason = "resume_requested" if resume else "steer_unavailable"
    conn.execute(
        "UPDATE triggers SET state = ?, reason = ?, updated_at = ?"
        " WHERE id = ?",
        (state, reason, now, trigger_id),
    )
    if ticket_id and text.strip():
        addition = f"\n\n[followup] {text.strip()[:2000]}"
        conn.execute(
            "UPDATE tickets SET summary = substr(summary || ?, -16000), updated_at = ?"
            " WHERE id = ?",
            (addition, now, ticket_id),
        )
    db.record_audit(
        conn,
        "skein",
        "trigger.resume_requested" if resume else "trigger.steer_unavailable",
        {"trigger_id": trigger_id, "ticket_id": ticket_id},
    )
    return True


def _title(envelope: TriggerIn) -> str:
    if envelope.title:
        return envelope.title
    text = " ".join(envelope.text.split())
    return (text[:120] or f"Trigger {envelope.external_id}")[:200]
