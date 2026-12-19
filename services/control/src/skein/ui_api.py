"""Console read API: tickets, triggers, workers, nodes, receipts and the live snapshot.

Read-only except the SSE stream. Every route is behind the console's ``read`` permission.
JSON columns are parsed when possible; timestamps stay Unix seconds.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.params import Depends as DependsParam
from fastapi.responses import StreamingResponse

from skein import context, db, inbox, store, watchdog
from skein import scope as change_scope
from skein.session_store import blob_path
from skein.summary import summary as build_summary

log = logging.getLogger("skein.ui_api")

_TICKET_FIELDS = (
    "id, code, thread_id, title, summary, source, external_id, requester, status,"
    " public_status, current_candidate_id, service_id, reproduction, acceptance, scope,"
    " execution, parent_ticket_id, created_at, updated_at"
)
_TRIGGER_FIELDS = (
    "id, source, external_id, connector_id, thread_id, actor, text, mentioned, state,"
    " reason, ticket_id, worker_id, event_type, audience, source_url, channel_message_id,"
    " verified_by, work_kind, work_id, outcome, outcome_note, created_at, updated_at"
)
_DISPATCH_FIELDS = (
    "id, ticket_id, node_id, worker_id, repo_target, state, attempt, detail, progress,"
    " result, session_id, head_sha, pushed, push_error, pr_url, pr_base, pr_error,"
    " pr_retry_count, pr_next_attempt_at, resume_head_sha, resume_branch,"
    " resume_decision_id, resume_trigger_id, resume_context, created_at, updated_at"
)
_WORKER_FIELDS = (
    "id, node_id, repo_target, ticket_id, thread_id, agent_session_id, branch, head_sha,"
    " state, last_seen, created_at, updated_at"
)
_VERIFICATION_FIELDS = (
    "id, ticket_id, dispatch_id, head_sha, state, command, exit_code, log_tail,"
    " started_at, finished_at, created_at"
)
_CONTROL_VERIFICATION_FIELDS = (
    "id, ticket_id, dispatch_id, repo_target, head_sha, node_state, state, command,"
    " exit_code, log_tail, reason, mismatch, started_at, finished_at, created_at"
)
_NODE_FIELDS = (
    "id, name, host, repo_targets, capabilities, status, max_workers, last_seen"
)
_THREAD_FIELDS = "id, source, thread_key, created_at, updated_at"
_LINK_FIELDS = (
    "id, thread_id, source, repo, kind, number, url, audience, created_at, updated_at"
)

_BINDING_FIELDS = (
    "thread_id, work_kind, work_id, mode, state, worker_id, created_at, released_at"
)
_BASELINE_FIELDS = (
    "repo_target, node_id, base_commit, verify_state, verify_command, verify_exit_code,"
    " verify_log_tail, verify_duration_ms, full_state, full_command, full_exit_code,"
    " full_log_tail, full_duration_ms, probed_at"
)

_JSON_FIELDS = frozenset(
    {
        "progress",
        "result",
        "payload",
        "repo_targets",
        "capabilities",
        "acceptance",
        "scope",
        "execution",
    }
)

_STREAM_INTERVAL = 2.0
_STREAM_PING = 15.0
_STREAM_TICKETS = 100
_STREAM_TRIGGERS = 20
_STREAM_INBOX = 50


def _parse_json(value: object) -> object:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _pick(row: sqlite3.Row, fields: str) -> dict:
    out: dict[str, Any] = {}
    for name in fields.split(","):
        key = name.strip()
        value = row[key]
        out[key] = _parse_json(value) if key in _JSON_FIELDS else value
    return out


def _rows(conn: sqlite3.Connection, sql: str, params: tuple, fields: str) -> list[dict]:
    return [_pick(row, fields) for row in conn.execute(sql, params)]


def _first(conn: sqlite3.Connection, sql: str, params: tuple, fields: str) -> dict | None:
    row = conn.execute(sql, params).fetchone()
    return _pick(row, fields) if row is not None else None


def _cap(limit: int, maximum: int) -> int:
    return min(max(0, int(limit)), maximum)


def ticket_rows(
    conn: sqlite3.Connection, status: str | None = None, limit: int = 100
) -> list[dict]:
    sql = f"SELECT {_TICKET_FIELDS} FROM tickets"
    params: list[object] = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(_cap(limit, 500))
    return _rows(conn, sql, tuple(params), _TICKET_FIELDS)


def repo_baseline_rows(conn: sqlite3.Connection) -> list[dict]:
    return _rows(
        conn,
        f"SELECT {_BASELINE_FIELDS} FROM repo_baselines ORDER BY repo_target",
        (),
        _BASELINE_FIELDS,
    )


def trigger_rows(
    conn: sqlite3.Connection,
    *,
    state: str | None = None,
    source: str | None = None,
    limit: int = 200,
) -> list[dict]:
    sql = f"SELECT {_TRIGGER_FIELDS} FROM triggers"
    clauses: list[str] = []
    params: list[object] = []
    if state:
        clauses.append("state = ?")
        params.append(state)
    if source:
        clauses.append("source = ?")
        params.append(source)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(_cap(limit, 1000))
    return _rows(conn, sql, tuple(params), _TRIGGER_FIELDS)


def worker_rows(
    conn: sqlite3.Connection,
    *,
    state: str | None = None,
    ticket_id: str | None = None,
    limit: int = 200,
) -> list[dict]:
    sql = f"SELECT {_WORKER_FIELDS} FROM workers"
    clauses: list[str] = []
    params: list[object] = []
    if state:
        clauses.append("state = ?")
        params.append(state)
    if ticket_id:
        clauses.append("ticket_id = ?")
        params.append(ticket_id)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY updated_at DESC, id DESC LIMIT ?"
    params.append(_cap(limit, 1000))
    return _rows(conn, sql, tuple(params), _WORKER_FIELDS)


def _receipt_from_evidence(evidence: dict, ticket_scope: object = None) -> dict | None:
    dispatch = evidence["dispatch"]
    if dispatch is None:
        return None
    verification = evidence["verification"]
    candidate = evidence.get("candidate")
    result = _parse_json(dispatch["result"])
    if not isinstance(result, dict):
        result = {}
    scope_view = change_scope.evaluate(ticket_scope, result.get("changed_files"))
    return {
        "ticket_id": dispatch["ticket_id"],
        "dispatch_id": dispatch["id"],
        "candidate_id": candidate["id"] if candidate is not None else "",
        "candidate_state": candidate["state"] if candidate is not None else "",
        "state": evidence["state"],
        "reported_by": "node" if verification is not None else "",
        "control_state": evidence["control_state"],
        "control_reported_by": (
            "control" if evidence.get("control_verification") is not None else ""
        ),
        "command": verification["command"] if verification is not None else "",
        "exit_code": verification["exit_code"] if verification is not None else None,
        "log_tail": verification["log_tail"] if verification is not None else "",
        "head_sha": evidence["head_sha"],
        "branch": result.get("branch", ""),
        "base_commit": result.get("base_commit", ""),
        "commits": result.get("commits", ""),
        "diffstat": result.get("diffstat", ""),
        "changed_files": list(result.get("changed_files") or []),
        "tokens_used": int(result.get("tokens_used") or 0),
        "scope": scope_view,
        "pushed": bool(dispatch["pushed"]),
        "push_error": dispatch["push_error"],
        # True when the node rebuilt this receipt from work it had already committed
        # before an interrupted turn, instead of running the agent again.
        "recovered": bool(result.get("recovered")),
        # The PR can still point at an earlier push on this retained worker's branch.
        "pr_url": dispatch["pr_url"] if dispatch["pushed"] else "",
        "pr_base": dispatch["pr_base"] if dispatch["pushed"] else "",
        # Durable draft-PR retry state: what failed, how often, when it retries next.
        "pr_error": dispatch["pr_error"] if dispatch["pushed"] else "",
        "pr_retry_count": int(dispatch["pr_retry_count"] or 0) if dispatch["pushed"] else 0,
        "pr_next_attempt_at": (
            float(dispatch["pr_next_attempt_at"] or 0) if dispatch["pushed"] else 0
        ),
    }


def ticket_detail(
    conn: sqlite3.Connection,
    ticket_id: str,
    *,
    require_verification: bool = True,
    require_control_verification: bool = False,
) -> dict:
    with db.read_snapshot(conn) as reader:
        return _read_ticket_detail(
            reader,
            ticket_id,
            require_verification,
            require_control_verification,
        )


def _read_ticket_detail(
    conn: sqlite3.Connection,
    ticket_id: str,
    require_verification: bool,
    require_control_verification: bool,
) -> dict:
    ticket = _first(
        conn,
        f"SELECT {_TICKET_FIELDS} FROM tickets WHERE id = ?",
        (ticket_id,),
        _TICKET_FIELDS,
    )
    if ticket is None:
        raise HTTPException(status_code=404, detail="ticket not found")
    thread = _first(
        conn,
        f"SELECT {_THREAD_FIELDS} FROM threads WHERE id = ?",
        (ticket["thread_id"],),
        _THREAD_FIELDS,
    )
    dispatches = _rows(
        conn,
        f"SELECT {_DISPATCH_FIELDS} FROM dispatches WHERE ticket_id = ?"
        " ORDER BY created_at DESC, rowid DESC",
        (ticket_id,),
        _DISPATCH_FIELDS,
    )
    workers = worker_rows(conn, ticket_id=ticket_id)
    verifications = _rows(
        conn,
        f"SELECT {_VERIFICATION_FIELDS} FROM verifications WHERE ticket_id = ?"
        " ORDER BY created_at DESC, rowid DESC",
        (ticket_id,),
        _VERIFICATION_FIELDS,
    )
    control_verifications = _rows(
        conn,
        f"SELECT {_CONTROL_VERIFICATION_FIELDS} FROM control_verifications"
        " WHERE ticket_id = ? ORDER BY created_at DESC, rowid DESC",
        (ticket_id,),
        _CONTROL_VERIFICATION_FIELDS,
    )
    triggers = _rows(
        conn,
        f"SELECT {_TRIGGER_FIELDS} FROM triggers WHERE ticket_id = ?"
        " ORDER BY created_at, id",
        (ticket_id,),
        _TRIGGER_FIELDS,
    )
    links = _rows(
        conn,
        f"SELECT {_LINK_FIELDS} FROM thread_links WHERE thread_id = ?"
        " ORDER BY created_at, id",
        (ticket["thread_id"],),
        _LINK_FIELDS,
    )
    bindings = _rows(
        conn,
        f"SELECT {_BINDING_FIELDS} FROM thread_bindings"
        " WHERE work_kind = 'ticket' AND work_id = ?"
        " ORDER BY created_at DESC",
        (ticket_id,),
        _BINDING_FIELDS,
    )
    decisions = store.decisions_for_work(conn, "ticket", ticket_id)
    # The dossier: the Thread's own story, not only this ticket's slice.
    thread_tickets = _rows(
        conn,
        "SELECT id, code, title, status, created_at, updated_at FROM tickets"
        " WHERE thread_id = ? AND id != ? ORDER BY created_at DESC LIMIT 20",
        (ticket["thread_id"], ticket_id),
        "id, code, title, status, created_at, updated_at",
    )
    thread_triggers = _rows(
        conn,
        f"SELECT {_TRIGGER_FIELDS} FROM triggers WHERE thread_id = ?"
        " ORDER BY created_at DESC, rowid DESC LIMIT 50",
        (ticket["thread_id"],),
        _TRIGGER_FIELDS,
    )
    # The receipt and the reviewed candidate are two views of the same evidence selection.
    evidence = store.review_evidence(conn, ticket_id)
    receipt = _receipt_from_evidence(evidence, ticket.get("scope"))
    split_parent = None
    parent_id = str(ticket["parent_ticket_id"] or "")
    if parent_id:
        split_parent = _first(
            conn,
            "SELECT id, code, title, status FROM tickets WHERE id = ?",
            (parent_id,),
            "id, code, title, status",
        )
    split_children = _rows(
        conn,
        "SELECT id, code, title, status, created_at, updated_at FROM tickets"
        " WHERE parent_ticket_id = ? ORDER BY created_at, id",
        (ticket_id,),
        "id, code, title, status, created_at, updated_at",
    )
    return {
        "ticket": ticket,
        "thread": thread,
        "triggers": triggers,
        "links": links,
        "bindings": bindings,
        "decisions": decisions,
        "thread_context": {
            "tickets": thread_tickets,
            "triggers": thread_triggers,
        },
        "dispatches": dispatches,
        "workers": workers,
        "verifications": verifications,
        "control_verifications": control_verifications,
        "receipt": receipt,
        "review": {
            "require_verification": bool(require_verification),
            "require_control_verification": bool(require_control_verification),
            "pending_followup": (
                store.review_followup_pending(conn, ticket_id)
                or str(ticket["status"]) == "revising"
            ),
            "verification_state": evidence["state"],
            "control_verification_state": evidence["control_state"],
            "candidate": (
                None
                if receipt is None
                else {
                    "ticket_id": receipt["ticket_id"],
                    "candidate_id": receipt["candidate_id"],
                    "dispatch_id": receipt["dispatch_id"],
                    "head_sha": receipt["head_sha"],
                }
            ),
        },
        "split": {"parent": split_parent, "children": split_children},
        "repo_baselines": repo_baseline_rows(conn),
    }


def worker_detail(conn: sqlite3.Connection, blob_root: str | Path, worker_id: str) -> dict:
    worker = _first(
        conn,
        f"SELECT {_WORKER_FIELDS} FROM workers WHERE id = ?",
        (worker_id,),
        _WORKER_FIELDS,
    )
    if worker is None:
        raise HTTPException(status_code=404, detail="worker not found")
    turns = []
    for row in conn.execute(
        "SELECT turn_index, sha256, bytes, head_sha, branch, created_at"
        " FROM transcript_turns WHERE worker_id = ? ORDER BY turn_index",
        (worker_id,),
    ):
        item = dict(row)
        try:
            item["text"] = blob_path(Path(blob_root), row["sha256"]).read_text(
                encoding="utf-8", errors="replace"
            )[:20000]
        except OSError:
            item["text"] = ""
        turns.append(item)
    dispatch = _first(
        conn,
        f"SELECT {_DISPATCH_FIELDS} FROM dispatches WHERE worker_id = ?"
        " ORDER BY updated_at DESC LIMIT 1",
        (worker_id,),
        _DISPATCH_FIELDS,
    )
    return {"worker": worker, "dispatch": dispatch, "turns": turns}


def _topology_view(conn: sqlite3.Connection) -> dict:
    return {
        "nodes": _rows(
            conn,
            f"SELECT {_NODE_FIELDS} FROM nodes ORDER BY id",
            (),
            _NODE_FIELDS,
        ),
        "tickets": ticket_rows(conn, limit=200),
        "dispatches": _rows(
            conn,
            f"SELECT {_DISPATCH_FIELDS} FROM dispatches ORDER BY updated_at DESC, id DESC"
            " LIMIT 500",
            (),
            _DISPATCH_FIELDS,
        ),
        "workers": worker_rows(conn, limit=500),
    }


def snapshot(conn: sqlite3.Connection) -> dict:
    return {
        "summary": build_summary(conn),
        "signals": watchdog.signals(conn),
        "tickets": ticket_rows(conn, limit=_STREAM_TICKETS),
        "topology": _topology_view(conn),
        "triggers": trigger_rows(conn, limit=_STREAM_TRIGGERS),
        "inbox": inbox.build(conn, limit=_STREAM_INBOX),
    }


def _digest_source(snap: dict) -> str:
    stable = dict(snap)
    stable["signals"] = [
        {key: value for key, value in item.items() if key != "age_s"}
        for item in snap.get("signals", [])
    ]
    return json.dumps(stable, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class StreamState:
    def __init__(self, interval: float = _STREAM_INTERVAL, ping_after: float = _STREAM_PING) -> None:
        self.interval = interval
        self.ping_after = ping_after
        self.digest = ""
        self.last_sent = 0.0

    def frame(self, snap: dict, now: float) -> str:
        body = json.dumps(snap, ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(_digest_source(snap).encode()).hexdigest()
        return self.frame_prepared(digest, body, now)

    def frame_prepared(self, digest: str, body: str, now: float) -> str:
        if digest != self.digest:
            self.digest = digest
            self.last_sent = now
            return f"event: snapshot\ndata: {body}\n\n"
        if now - self.last_sent >= self.ping_after:
            self.last_sent = now
            return f"event: ping\ndata: {int(now)}\n\n"
        return ""


class SnapshotFeed:
    """One snapshot poller shared by every SSE subscriber.

    Each subscriber keeps its own digest/ping state, but the database snapshot is read and
    serialized once per interval regardless of the number of connected consoles.
    """

    def __init__(self, conn: sqlite3.Connection, interval: float = _STREAM_INTERVAL) -> None:
        self._conn = conn
        self._interval = interval
        self._condition = asyncio.Condition()
        self._subscribers = 0
        self._task: asyncio.Task[None] | None = None
        self._version = 0
        self._digest = ""
        self._body = ""

    async def subscribe(self) -> None:
        async with self._condition:
            self._subscribers += 1
            if self._task is None or self._task.done():
                self._task = asyncio.create_task(
                    self._run(), name="skein-snapshot-feed"
                )

    async def unsubscribe(self) -> None:
        task: asyncio.Task[None] | None = None
        async with self._condition:
            self._subscribers = max(0, self._subscribers - 1)
            if self._subscribers == 0 and self._task is not None:
                task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _run(self) -> None:
        while True:
            try:
                snap = await asyncio.to_thread(snapshot, self._conn)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("snapshot feed failed")
                await asyncio.sleep(self._interval)
                continue
            body = json.dumps(snap, ensure_ascii=False, separators=(",", ":"))
            digest = hashlib.sha256(_digest_source(snap).encode()).hexdigest()
            async with self._condition:
                self._body = body
                self._digest = digest
                self._version += 1
                self._condition.notify_all()
            await asyncio.sleep(self._interval)

    async def wait(
        self, seen_version: int, timeout: float
    ) -> tuple[int, str, str]:
        async with self._condition:
            if self._version == seen_version:
                try:
                    await asyncio.wait_for(
                        self._condition.wait_for(lambda: self._version != seen_version),
                        max(0.0, timeout),
                    )
                except asyncio.TimeoutError:
                    pass
            return self._version, self._digest, self._body


async def stream_frames(
    conn: sqlite3.Connection,
    *,
    feed: SnapshotFeed | None = None,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    interval: float = _STREAM_INTERVAL,
    ping_after: float = _STREAM_PING,
) -> AsyncIterator[str]:
    if feed is None:
        feed = SnapshotFeed(conn, interval=interval)
    state = StreamState(interval=interval, ping_after=ping_after)
    await feed.subscribe()
    try:
        yield "retry: 3000\n\n"
        seen = 0
        while True:
            if is_disconnected is not None and await is_disconnected():
                return
            now = time.time()
            timeout = (
                max(0.05, state.ping_after - (now - state.last_sent))
                if state.last_sent
                else state.ping_after
            )
            version, digest, body = await feed.wait(seen, timeout)
            if not digest:
                continue
            seen = version
            frame = state.frame_prepared(digest, body, time.time())
            if frame:
                yield frame
    finally:
        await feed.unsubscribe()


def create_ui_router(
    conn: sqlite3.Connection,
    blob_root: str | Path,
    read: Any,
    *,
    require_verification: bool = True,
    require_control_verification: bool = False,
) -> APIRouter:
    router = APIRouter(
        dependencies=[read if isinstance(read, DependsParam) else Depends(read)]
    )
    feed = SnapshotFeed(conn)

    @router.get("/internal/tickets/{ticket_id}")
    def get_ticket(ticket_id: str) -> dict:
        return ticket_detail(
            conn,
            ticket_id,
            require_verification=require_verification,
            require_control_verification=require_control_verification,
        )

    @router.get("/internal/tickets/{ticket_id}/context")
    def get_ticket_context(
        ticket_id: str,
        max_items: int = context.DEFAULT_MAX_ITEMS,
        max_chars: int = context.DEFAULT_MAX_CHARS,
    ) -> dict:
        bundle = context.build_ticket_context(
            conn,
            ticket_id,
            max_items=max(1, _cap(max_items, context.MAX_ITEMS_LIMIT)),
            max_chars=max(1, _cap(max_chars, context.MAX_CHARS_LIMIT)),
        )
        if bundle is None:
            raise HTTPException(status_code=404, detail="ticket not found")
        return bundle

    @router.get("/internal/triggers")
    def list_triggers(
        state: str = "", source: str = "", limit: int = 200
    ) -> dict:
        return {
            "triggers": trigger_rows(
                conn,
                state=state or None,
                source=source or None,
                limit=_cap(limit, 1000),
            )
        }

    @router.get("/internal/threads/{thread_id}")
    def get_thread(thread_id: str) -> dict:
        thread = _first(
            conn,
            f"SELECT {_THREAD_FIELDS} FROM threads WHERE id = ?",
            (thread_id,),
            _THREAD_FIELDS,
        )
        if thread is None:
            raise HTTPException(status_code=404, detail="thread not found")
        tickets = _rows(
            conn,
            f"SELECT {_TICKET_FIELDS} FROM tickets WHERE thread_id = ?"
            " ORDER BY created_at, id",
            (thread_id,),
            _TICKET_FIELDS,
        )
        triggers = _rows(
            conn,
            f"SELECT {_TRIGGER_FIELDS} FROM triggers WHERE thread_id = ?"
            " ORDER BY created_at, id",
            (thread_id,),
            _TRIGGER_FIELDS,
        )
        links = _rows(
            conn,
            f"SELECT {_LINK_FIELDS} FROM thread_links WHERE thread_id = ?"
            " ORDER BY created_at, id",
            (thread_id,),
            _LINK_FIELDS,
        )
        return {"thread": thread, "tickets": tickets, "triggers": triggers, "links": links}

    @router.get("/internal/workers")
    def list_workers(state: str = "", ticket_id: str = "", limit: int = 200) -> dict:
        return {
            "workers": worker_rows(
                conn,
                state=state or None,
                ticket_id=ticket_id or None,
                limit=_cap(limit, 1000),
            )
        }

    @router.get("/internal/workers/{worker_id}")
    def get_worker(worker_id: str) -> dict:
        return worker_detail(conn, blob_root, worker_id)

    @router.get("/internal/verifications")
    def list_verifications(ticket_id: str = "", limit: int = 200) -> dict:
        sql = f"SELECT {_VERIFICATION_FIELDS} FROM verifications"
        params: list[object] = []
        if ticket_id:
            sql += " WHERE ticket_id = ?"
            params.append(ticket_id)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(_cap(limit, 1000))
        return {"verifications": _rows(conn, sql, tuple(params), _VERIFICATION_FIELDS)}

    @router.get("/internal/topology")
    def topology() -> dict:
        return _topology_view(conn)

    @router.get("/internal/snapshot")
    def snapshot_view() -> dict:
        return snapshot(conn)

    @router.get("/internal/stream")
    async def stream() -> StreamingResponse:
        return StreamingResponse(
            stream_frames(conn, feed=feed),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return router
