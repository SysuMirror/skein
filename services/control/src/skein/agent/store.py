"""SQLite persistence for the Super Agent core.

One small schema with a single idempotent event stream, a minimal work/session
lifecycle, upward reports/plans, submissions, messages, memories and append-only
turn/decision ledgers. All multi-row writes go through short BEGIN IMMEDIATE
transactions; callers never hold a transaction while awaiting a model or worker.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from skein.agent import models

SCHEMA_VERSION = 3

_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS threads (
    id           TEXT PRIMARY KEY,
    channel      TEXT NOT NULL,
    external_key TEXT NOT NULL,
    title        TEXT NOT NULL DEFAULT '',
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL,
    UNIQUE (channel, external_key)
);
CREATE TABLE IF NOT EXISTS events (
    id           TEXT PRIMARY KEY,
    source       TEXT NOT NULL,
    external_id  TEXT NOT NULL,
    type         TEXT NOT NULL DEFAULT 'message',
    thread_id    TEXT NOT NULL REFERENCES threads(id),
    actor        TEXT NOT NULL DEFAULT '',
    text         TEXT NOT NULL DEFAULT '',
    payload      TEXT NOT NULL DEFAULT '{}',
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'processing', 'done', 'ignored', 'failed')),
    attempts     INTEGER NOT NULL DEFAULT 0,
    available_at REAL NOT NULL,
    batch_id     TEXT NOT NULL DEFAULT '',
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL,
    processed_at REAL,
    UNIQUE (source, external_id)
);
CREATE INDEX IF NOT EXISTS idx_agent_events_pending ON events (status, available_at);
CREATE INDEX IF NOT EXISTS idx_agent_events_thread ON events (thread_id, created_at);
CREATE TABLE IF NOT EXISTS works (
    id             TEXT PRIMARY KEY,
    code           TEXT NOT NULL UNIQUE,
    thread_id      TEXT NOT NULL REFERENCES threads(id),
    title          TEXT NOT NULL,
    summary        TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'open'
                   CHECK (status IN ('open', 'active', 'waiting', 'review', 'done', 'cancelled')),
    acceptance     TEXT NOT NULL DEFAULT '[]',
    scope          TEXT NOT NULL DEFAULT '{}',
    plan_first     INTEGER NOT NULL DEFAULT 0,
    origin_event_id TEXT NOT NULL DEFAULT '',
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_works_status ON works (status, updated_at);
CREATE TABLE IF NOT EXISTS sessions (
    id         TEXT PRIMARY KEY,
    work_id    TEXT NOT NULL REFERENCES works(id),
    status     TEXT NOT NULL DEFAULT 'active'
               CHECK (status IN ('active', 'waiting', 'submitted', 'released', 'failed')),
    branch     TEXT NOT NULL DEFAULT '',
    head_sha   TEXT NOT NULL DEFAULT '',
    summary    TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_sessions_live
    ON sessions (work_id) WHERE status IN ('active', 'waiting', 'submitted');
CREATE TABLE IF NOT EXISTS reports (
    id            TEXT PRIMARY KEY,
    work_id       TEXT NOT NULL REFERENCES works(id),
    session_id    TEXT NOT NULL REFERENCES sessions(id),
    kind          TEXT NOT NULL
                  CHECK (kind IN ('plan', 'concern', 'proposal', 'blocker')),
    summary       TEXT NOT NULL,
    proposal      TEXT NOT NULL DEFAULT '{}',
    needs_decision INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'open'
                  CHECK (status IN ('open', 'approved', 'rejected', 'revising')),
    decision      TEXT NOT NULL DEFAULT '',
    decision_note TEXT NOT NULL DEFAULT '',
    decided_by    TEXT NOT NULL DEFAULT '',
    decided_at    REAL,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_reports_open_plan
    ON reports (work_id) WHERE kind = 'plan' AND status = 'open';
CREATE TABLE IF NOT EXISTS submissions (
    id            TEXT PRIMARY KEY,
    work_id       TEXT NOT NULL REFERENCES works(id),
    session_id    TEXT NOT NULL REFERENCES sessions(id),
    branch        TEXT NOT NULL DEFAULT '',
    head_sha      TEXT NOT NULL DEFAULT '',
    changed_files TEXT NOT NULL DEFAULT '[]',
    verification  TEXT NOT NULL DEFAULT '{}',
    summary       TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'revising', 'approved', 'rejected')),
    reviewed_by   TEXT NOT NULL DEFAULT '',
    review_note   TEXT NOT NULL DEFAULT '',
    reviewed_at   REAL,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_submissions_pending
    ON submissions (work_id) WHERE status = 'pending';
CREATE TABLE IF NOT EXISTS messages (
    id         TEXT PRIMARY KEY,
    thread_id  TEXT NOT NULL REFERENCES threads(id),
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    channel    TEXT NOT NULL DEFAULT '',
    event_id   TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_messages_thread ON messages (thread_id, created_at);
CREATE INDEX IF NOT EXISTS idx_agent_messages_event ON messages (event_id);
CREATE TABLE IF NOT EXISTS decisions (
    id         TEXT PRIMARY KEY,
    turn_id    TEXT NOT NULL DEFAULT '',
    event_id   TEXT NOT NULL DEFAULT '',
    work_id    TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    report_id  TEXT NOT NULL DEFAULT '',
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL,
    args       TEXT NOT NULL DEFAULT '{}',
    result     TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_decisions_work ON decisions (work_id, created_at);
CREATE TABLE IF NOT EXISTS turns (
    id               TEXT PRIMARY KEY,
    batch_id         TEXT NOT NULL,
    event_ids        TEXT NOT NULL DEFAULT '[]',
    model            TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'running',
    prompt_tokens    INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    error            TEXT NOT NULL DEFAULT '',
    created_at       REAL NOT NULL,
    finished_at      REAL
);
CREATE TABLE IF NOT EXISTS memories (
    id         TEXT PRIMARY KEY,
    scope      TEXT NOT NULL CHECK (scope IN ('global', 'thread', 'work')),
    scope_id   TEXT NOT NULL DEFAULT '',
    content    TEXT NOT NULL,
    tags       TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
"""


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _json_object(raw: object) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(str(raw or "{}"))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _json_list(raw: object) -> list[Any]:
    if isinstance(raw, list):
        return raw
    try:
        value = json.loads(str(raw or "[]"))
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


class ConflictError(ValueError):
    """The domain state does not permit the requested transition."""


class AgentStore:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._conn.row_factory = sqlite3.Row
        self._conn.isolation_level = None
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA foreign_keys = ON")

    @classmethod
    def open(cls, path: str | Path) -> AgentStore:
        conn = sqlite3.connect(str(path), timeout=30.0, check_same_thread=False)
        store = cls(conn)
        try:
            store.migrate()
        except Exception:
            conn.close()
            raise
        return store

    def close(self) -> None:
        self._conn.close()

    def migrate(self) -> None:
        # Fresh-only, like the control plane's own database: a file written by another
        # release is refused instead of being altered in place.
        has_meta = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'agent_meta'"
        ).fetchone()
        if has_meta is not None:
            row = self._conn.execute(
                "SELECT value FROM agent_meta WHERE key = 'schema_version'"
            ).fetchone()
            if row is not None and str(row["value"]) != str(SCHEMA_VERSION):
                raise RuntimeError(
                    f"agent database schema {row['value']} is from another release;"
                    f" discard it (this release creates schema {SCHEMA_VERSION})"
                )
        # executescript commits implicitly, so keep it outside the explicit transaction.
        self._conn.executescript(_SCHEMA)
        with self.tx() as tx:
            tx.execute(
                "INSERT INTO agent_meta (key, value) VALUES ('schema_version', ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(SCHEMA_VERSION),),
            )

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        if self._conn.in_transaction:
            raise RuntimeError("nested agent transaction")
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
        except Exception:
            self._conn.execute("ROLLBACK")
            raise
        else:
            self._conn.execute("COMMIT")

    # ---------------- row shapes ----------------

    @staticmethod
    def _event(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "source": str(row["source"]),
            "external_id": str(row["external_id"]),
            "type": str(row["type"]),
            "thread_id": str(row["thread_id"]),
            "actor": str(row["actor"]),
            "text": str(row["text"]),
            "payload": _json_object(row["payload"]),
            "status": str(row["status"]),
            "attempts": int(row["attempts"]),
            "available_at": float(row["available_at"]),
            "batch_id": str(row["batch_id"]),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
            "processed_at": row["processed_at"],
        }

    @staticmethod
    def _work(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "code": str(row["code"]),
            "thread_id": str(row["thread_id"]),
            "title": str(row["title"]),
            "summary": str(row["summary"]),
            "status": str(row["status"]),
            "acceptance": [str(x) for x in _json_list(row["acceptance"])],
            "scope": _json_object(row["scope"]),
            "plan_first": bool(row["plan_first"]),
            "origin_event_id": str(row["origin_event_id"]),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    @staticmethod
    def _session(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "work_id": str(row["work_id"]),
            "status": str(row["status"]),
            "branch": str(row["branch"]),
            "head_sha": str(row["head_sha"]),
            "summary": str(row["summary"]),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    @staticmethod
    def _report(row: sqlite3.Row) -> dict[str, Any]:
        data = {
            "id": str(row["id"]),
            "work_id": str(row["work_id"]),
            "session_id": str(row["session_id"]),
            "kind": str(row["kind"]),
            "summary": str(row["summary"]),
            "proposal": _json_object(row["proposal"]),
            "needs_decision": bool(row["needs_decision"]),
            "status": str(row["status"]),
            "decision": str(row["decision"]),
            "decision_note": str(row["decision_note"]),
            "decided_by": str(row["decided_by"]),
            "decided_at": row["decided_at"],
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }
        try:
            data["work_code"] = str(row["work_code"] or "")
        except (IndexError, KeyError):
            pass
        return data

    @staticmethod
    def _submission(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "work_id": str(row["work_id"]),
            "session_id": str(row["session_id"]),
            "branch": str(row["branch"]),
            "head_sha": str(row["head_sha"]),
            "changed_files": [str(x) for x in _json_list(row["changed_files"])],
            "verification": _json_object(row["verification"]),
            "summary": str(row["summary"]),
            "status": str(row["status"]),
            "reviewed_by": str(row["reviewed_by"]),
            "review_note": str(row["review_note"]),
            "reviewed_at": row["reviewed_at"],
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    @staticmethod
    def _message(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "thread_id": str(row["thread_id"]),
            "role": str(row["role"]),
            "content": str(row["content"]),
            "channel": str(row["channel"]),
            "event_id": str(row["event_id"]),
            "created_at": float(row["created_at"]),
        }

    # ---------------- threads, events, messages ----------------

    def ensure_thread(self, channel: str, external_key: str, title: str = "") -> dict[str, Any]:
        now = time.time()
        with self.tx() as tx:
            tx.execute(
                "INSERT INTO threads (id, channel, external_key, title, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(channel, external_key) DO UPDATE SET updated_at = excluded.updated_at",
                (_new_id("th"), channel, external_key, title[:200], now, now),
            )
            row = tx.execute(
                "SELECT * FROM threads WHERE channel = ? AND external_key = ?",
                (channel, external_key),
            ).fetchone()
        return dict(row)

    def get_thread(self, thread_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM threads WHERE id = ?", (thread_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def list_threads(self, *, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT t.*, (SELECT COUNT(*) FROM messages m WHERE m.thread_id = t.id) AS message_count"
            " FROM threads AS t ORDER BY t.updated_at DESC, t.rowid DESC LIMIT ?",
            (models.bounded_limit(limit, 50, 200),),
        ).fetchall()
        return [
            {
                "id": str(row["id"]),
                "channel": str(row["channel"]),
                "external_key": str(row["external_key"]),
                "title": str(row["title"]),
                "message_count": int(row["message_count"]),
                "created_at": float(row["created_at"]),
                "updated_at": float(row["updated_at"]),
            }
            for row in rows
        ]

    def enqueue_event(
        self,
        *,
        source: str,
        external_id: str,
        event_type: str,
        thread_id: str,
        actor: str = "",
        text: str = "",
        payload: dict[str, Any] | None = None,
        status: str = models.EVENT_PENDING,
    ) -> tuple[dict[str, Any], bool]:
        now = time.time()
        if status not in models.EVENT_STATUSES:
            raise ValueError(f"invalid event status: {status}")
        with self.tx() as tx:
            existing = tx.execute(
                "SELECT * FROM events WHERE source = ? AND external_id = ?",
                (source, external_id),
            ).fetchone()
            if existing is not None:
                return self._event(existing), False
            event_id = _new_id("ev")
            tx.execute(
                "INSERT INTO events"
                " (id, source, external_id, type, thread_id, actor, text, payload,"
                "  status, attempts, available_at, batch_id, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, '', ?, ?)",
                (
                    event_id,
                    source,
                    external_id,
                    event_type[:64],
                    thread_id,
                    actor[:200],
                    text,
                    json.dumps(payload or {}, ensure_ascii=False),
                    status,
                    now,
                    now,
                    now,
                ),
            )
            row = tx.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return self._event(row), True

    def get_event(self, event_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM events WHERE id = ?", (event_id,)
        ).fetchone()
        return self._event(row) if row is not None else None

    def claim_events(
        self, *, limit: int = 8, model: str = ""
    ) -> tuple[str, list[dict[str, Any]]] | None:
        now = time.time()
        with self.tx() as tx:
            rows = tx.execute(
                "SELECT * FROM events WHERE status = 'pending' AND available_at <= ?"
                " ORDER BY created_at ASC, rowid ASC LIMIT ?",
                (now, max(1, int(limit))),
            ).fetchall()
            if not rows:
                return None
            event_ids = [str(row["id"]) for row in rows]
            batch_id = _new_id("batch")
            turn_id = _new_id("turn")
            marks = ",".join("?" for _ in event_ids)
            tx.execute(
                f"UPDATE events SET status = 'processing', batch_id = ?,"
                f" attempts = attempts + 1, updated_at = ? WHERE id IN ({marks})",
                (batch_id, now, *event_ids),
            )
            tx.execute(
                "INSERT INTO turns (id, batch_id, event_ids, model, status, created_at)"
                " VALUES (?, ?, ?, ?, 'running', ?)",
                (turn_id, batch_id, json.dumps(event_ids), model[:120], now),
            )
            updated = tx.execute(
                f"SELECT * FROM events WHERE id IN ({marks})"
                " ORDER BY created_at ASC, rowid ASC",
                event_ids,
            ).fetchall()
        return turn_id, [self._event(row) for row in updated]

    def fail_turn(
        self, turn_id: str, event_ids: list[str], error: str
    ) -> list[dict[str, Any]]:
        """Return a failed turn's events to the queue; events past the attempt cap fail.

        Returns the events that became permanently ``failed`` so the caller can escalate
        them. System notices are never abandoned: they keep retrying so the Router can
        still explain the failure once the model recovers.
        """
        now = time.time()
        abandoned_ids: list[str] = []
        with self.tx() as tx:
            for event_id in event_ids:
                row = tx.execute(
                    "SELECT type, attempts FROM events WHERE id = ? AND status = 'processing'",
                    (event_id,),
                ).fetchone()
                if row is None:
                    continue
                attempts = int(row["attempts"])
                if (
                    attempts >= models.MAX_EVENT_ATTEMPTS
                    and str(row["type"]) != models.EVENT_NOTICE
                ):
                    tx.execute(
                        "UPDATE events SET status = 'failed', batch_id = '',"
                        " processed_at = ?, updated_at = ? WHERE id = ?",
                        (now, now, event_id),
                    )
                    abandoned_ids.append(event_id)
                    continue
                backoff = min(60.0, float(2 ** min(attempts, 5)))
                tx.execute(
                    "UPDATE events SET status = 'pending', batch_id = '',"
                    " available_at = ?, updated_at = ? WHERE id = ?",
                    (now + backoff, now, event_id),
                )
            tx.execute(
                "UPDATE turns SET status = 'failed', error = ?, finished_at = ?"
                " WHERE id = ?",
                (error[:1000], now, turn_id),
            )
            abandoned: list[dict[str, Any]] = []
            for event_id in abandoned_ids:
                row = tx.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
                if row is not None:
                    abandoned.append(self._event(row))
        return abandoned

    def requeue_failed_event(self, event_id: str) -> dict[str, Any] | None:
        """Return a permanently failed event to the queue; ignores its pending failure notice."""
        now = time.time()
        with self.tx() as tx:
            cursor = tx.execute(
                "UPDATE events SET status = 'pending', batch_id = '', attempts = 0,"
                " available_at = ?, processed_at = NULL, updated_at = ?"
                " WHERE id = ? AND status = 'failed'",
                (now, now, event_id),
            )
            if cursor.rowcount != 1:
                return None
            tx.execute(
                "UPDATE events SET status = 'ignored', updated_at = ?"
                " WHERE source = 'system' AND external_id = ? AND status = 'pending'",
                (now, f"event-failed:{event_id}"),
            )
            row = tx.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return self._event(row)

    def finish_turn(
        self,
        turn_id: str,
        event_ids: list[str],
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        now = time.time()
        with self.tx() as tx:
            if event_ids:
                marks = ",".join("?" for _ in event_ids)
                tx.execute(
                    f"UPDATE events SET status = 'done', batch_id = '',"
                    f" processed_at = ?, updated_at = ? WHERE id IN ({marks})"
                    " AND status = 'processing'",
                    (now, now, *event_ids),
                )
            tx.execute(
                "UPDATE turns SET status = 'done', prompt_tokens = ?,"
                " completion_tokens = ?, finished_at = ? WHERE id = ?",
                (int(prompt_tokens), int(completion_tokens), now, turn_id),
            )

    def pending_event_count(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM events WHERE status = 'pending'"
        ).fetchone()
        return int(row[0])

    def failed_event_count(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM events WHERE status = 'failed'"
        ).fetchone()
        return int(row[0])

    def recent_events(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """The newest events first, for operators watching the stream."""
        rows = self._conn.execute(
            "SELECT * FROM events ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (models.bounded_limit(limit, 50, 200),),
        ).fetchall()
        return [self._event(row) for row in rows]

    def requeue_processing_events(self) -> int:
        """Return events claimed by a turn that never finished (a crash); startup only."""
        now = time.time()
        with self.tx() as tx:
            cursor = tx.execute(
                "UPDATE events SET status = 'pending', batch_id = '', updated_at = ?"
                " WHERE status = 'processing'",
                (now,),
            )
            count = cursor.rowcount
            tx.execute(
                "UPDATE turns SET status = 'failed', error = 'interrupted by a restart',"
                " finished_at = ? WHERE status = 'running'",
                (now,),
            )
        return count

    def append_message(
        self,
        thread_id: str,
        role: str,
        content: str,
        *,
        channel: str = "",
        event_id: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        message_id = _new_id("msg")
        with self.tx() as tx:
            tx.execute(
                "INSERT INTO messages"
                " (id, thread_id, role, content, channel, event_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    message_id,
                    thread_id,
                    role[:32],
                    content[:16000],
                    channel[:64],
                    event_id,
                    now,
                ),
            )
            row = tx.execute(
                "SELECT * FROM messages WHERE id = ?", (message_id,)
            ).fetchone()
        return self._message(row)

    def recent_messages(self, *, limit: int = 12) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM (SELECT rowid AS _rid, * FROM messages"
            " ORDER BY created_at DESC, rowid DESC LIMIT ?)"
            " ORDER BY created_at ASC, _rid ASC",
            (max(1, int(limit)),),
        ).fetchall()
        return [self._message(row) for row in rows]

    def reply_for_event(self, event_id: str) -> str:
        row = self._conn.execute(
            "SELECT content FROM messages WHERE event_id = ? AND role = 'assistant'"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (event_id,),
        ).fetchone()
        return str(row["content"]) if row is not None else ""

    def thread_messages(self, thread_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        """One thread's conversation, oldest first."""
        rows = self._conn.execute(
            "SELECT * FROM (SELECT rowid AS _rid, * FROM messages WHERE thread_id = ?"
            " ORDER BY created_at DESC, rowid DESC LIMIT ?)"
            " ORDER BY created_at ASC, _rid ASC",
            (thread_id, models.bounded_limit(limit, 100, 500)),
        ).fetchall()
        return [self._message(row) for row in rows]

    # ---------------- works and sessions ----------------

    def create_work(
        self,
        *,
        thread_id: str,
        title: str,
        summary: str = "",
        acceptance: list[str] | None = None,
        scope: dict[str, Any] | None = None,
        plan_first: bool = False,
        origin_event_id: str = "",
    ) -> dict[str, Any]:
        clean_title = " ".join(str(title or "").split())[:200]
        if not clean_title:
            raise ValueError("work title is required")
        now = time.time()
        with self.tx() as tx:
            if tx.execute(
                "SELECT 1 FROM threads WHERE id = ?", (thread_id,)
            ).fetchone() is None:
                raise ValueError("thread_not_found")
            for _ in range(8):
                code = "W-" + uuid.uuid4().hex[:6].upper()
                if tx.execute(
                    "SELECT 1 FROM works WHERE code = ?", (code,)
                ).fetchone() is None:
                    break
            else:
                raise RuntimeError("could not allocate work code")
            work_id = _new_id("wk")
            tx.execute(
                "INSERT INTO works"
                " (id, code, thread_id, title, summary, status, acceptance, scope,"
                "  plan_first, origin_event_id, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?)",
                (
                    work_id,
                    code,
                    thread_id,
                    clean_title,
                    str(summary or "")[:models.MAX_SUMMARY_CHARS],
                    json.dumps(models.clean_acceptance(acceptance), ensure_ascii=False),
                    json.dumps(models.clean_scope(scope), ensure_ascii=False),
                    1 if plan_first else 0,
                    origin_event_id,
                    now,
                    now,
                ),
            )
            row = tx.execute("SELECT * FROM works WHERE id = ?", (work_id,)).fetchone()
        return self._work(row)

    def get_work(self, ref: str) -> dict[str, Any] | None:
        value = str(ref or "").strip().lstrip("#")
        if not value:
            return None
        row = self._conn.execute("SELECT * FROM works WHERE id = ?", (value,)).fetchone()
        if row is None:
            row = self._conn.execute(
                "SELECT * FROM works WHERE upper(code) = upper(?)", (value,)
            ).fetchone()
        return self._work(row) if row is not None else None

    def list_works(
        self, *, limit: int = 12, statuses: list[str] | None = None
    ) -> list[dict[str, Any]]:
        params: list[Any] = []
        where = ""
        if statuses:
            marks = ",".join("?" for _ in statuses)
            where = f" WHERE status IN ({marks})"
            params.extend(statuses)
        params.append(models.bounded_limit(limit, 12, 100))
        rows = self._conn.execute(
            "SELECT * FROM works" + where + " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._work(row) for row in rows]

    def search_works(
        self, query: str, *, status: str = "", limit: int = 5
    ) -> list[dict[str, Any]]:
        terms = [" ".join(part.split()) for part in str(query or "").split() if part.strip()][:8]
        if status and status not in models.WORK_STATUSES:
            raise ValueError(f"invalid work status: {status}")
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        for term in terms:
            escaped = term.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append(
                "lower(code || ' ' || title || ' ' || summary || ' ' || acceptance"
                " || ' ' || scope) LIKE ? ESCAPE '\\'"
            )
            params.append(f"%{escaped}%")
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(models.bounded_limit(limit, 5, 20))
        rows = self._conn.execute(
            "SELECT * FROM works" + where + " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._work(row) for row in rows]

    def open_report_count(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS total FROM reports WHERE status = 'open'"
        ).fetchone()
        return int(row["total"])

    def work_counts(self) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT status, COUNT(*) AS total FROM works GROUP BY status"
        ).fetchall()
        return {str(row["status"]): int(row["total"]) for row in rows}

    def metrics(self) -> dict[str, Any]:
        """Counts by state for operators; never any work content."""

        def by(table: str, column: str) -> dict[str, int]:
            rows = self._conn.execute(
                f"SELECT {column} AS key, COUNT(*) AS total FROM {table} GROUP BY {column}"
            ).fetchall()
            return {str(row["key"]): int(row["total"]) for row in rows}

        return {
            "works": self.work_counts(),
            "sessions": by("sessions", "status"),
            "reports": by("reports", "status"),
            "submissions": by("submissions", "status"),
            "events": by("events", "type"),
            "events_pending": self.pending_event_count(),
            "events_failed": self.failed_event_count(),
            "reports_open": self.open_report_count(),
            "turns": int(
                self._conn.execute("SELECT COUNT(*) AS total FROM turns").fetchone()["total"]
            ),
        }

    def _set_status(
        self,
        table: str,
        row_id: str,
        to_state: str,
        from_states: tuple[str, ...] | None,
    ) -> bool:
        now = time.time()
        with self.tx() as tx:
            if from_states:
                marks = ",".join("?" for _ in from_states)
                cursor = tx.execute(
                    f"UPDATE {table} SET status = ?, updated_at = ?"
                    f" WHERE id = ? AND status IN ({marks})",
                    (to_state, now, row_id, *from_states),
                )
            else:
                cursor = tx.execute(
                    f"UPDATE {table} SET status = ?, updated_at = ? WHERE id = ?",
                    (to_state, now, row_id),
                )
        return cursor.rowcount == 1

    def update_work_status(
        self,
        work_id: str,
        to_state: str,
        *,
        from_states: tuple[str, ...] | None = None,
    ) -> bool:
        if to_state not in models.WORK_STATUSES:
            raise ValueError(f"invalid work status: {to_state}")
        return self._set_status("works", work_id, to_state, from_states)

    def start_session(self, work_id: str) -> dict[str, Any]:
        now = time.time()
        with self.tx() as tx:
            work = tx.execute("SELECT * FROM works WHERE id = ?", (work_id,)).fetchone()
            if work is None:
                raise ValueError("work_not_found")
            if str(work["status"]) != models.WORK_OPEN:
                raise ConflictError(f"work_not_open:{work['status']}")
            if tx.execute(
                "SELECT 1 FROM sessions WHERE work_id = ?"
                " AND status IN ('active', 'waiting', 'submitted')",
                (work_id,),
            ).fetchone() is not None:
                raise ConflictError("work_already_has_session")
            session_id = _new_id("ws")
            tx.execute(
                "INSERT INTO sessions"
                " (id, work_id, status, created_at, updated_at)"
                " VALUES (?, ?, 'active', ?, ?)",
                (session_id, work_id, now, now),
            )
            cursor = tx.execute(
                "UPDATE works SET status = 'active', updated_at = ?"
                " WHERE id = ? AND status = 'open'",
                (now, work_id),
            )
            if cursor.rowcount != 1:
                raise ConflictError("work_not_open")
            row = tx.execute(
                "SELECT * FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return self._session(row)

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        return self._session(row) if row is not None else None

    def live_session_for_work(self, work_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM sessions WHERE work_id = ?"
            " AND status IN ('active', 'waiting', 'submitted')"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (work_id,),
        ).fetchone()
        return self._session(row) if row is not None else None

    def list_sessions(
        self,
        *,
        work_id: str = "",
        statuses: tuple[str, ...] = (),
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if work_id:
            clauses.append("work_id = ?")
            params.append(work_id)
        if statuses:
            clauses.append("status IN (" + ",".join("?" for _ in statuses) + ")")
            params.extend(statuses)
        params.append(models.bounded_limit(limit, 50, 500))
        rows = self._conn.execute(
            "SELECT * FROM sessions"
            + (" WHERE " + " AND ".join(clauses) if clauses else "")
            + " ORDER BY created_at DESC, rowid DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._session(row) for row in rows]

    def update_session_status(
        self,
        session_id: str,
        to_state: str,
        *,
        from_states: tuple[str, ...] | None = None,
    ) -> bool:
        if to_state not in models.SESSION_STATUSES:
            raise ValueError(f"invalid session status: {to_state}")
        return self._set_status("sessions", session_id, to_state, from_states)

    # ---------------- reports and submissions ----------------

    def create_report(
        self,
        *,
        work_id: str,
        session_id: str,
        kind: str,
        summary: str,
        proposal: dict[str, Any] | None = None,
        needs_decision: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if kind not in models.REPORT_KINDS:
            raise ValueError(f"invalid report kind: {kind}")
        clean_summary = " ".join(str(summary or "").split())[:1000]
        if not clean_summary:
            raise ValueError("report summary is required")
        if kind == models.REPORT_PLAN:
            needs_decision = True
        now = time.time()
        with self.tx() as tx:
            session = tx.execute(
                "SELECT * FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if session is None:
                raise ValueError("session_not_found")
            if str(session["work_id"]) != work_id:
                raise ValueError("session_work_mismatch")
            if str(session["status"]) not in models.LIVE_SESSION_STATUSES:
                raise ConflictError(f"session_not_live:{session['status']}")
            work = tx.execute("SELECT * FROM works WHERE id = ?", (work_id,)).fetchone()
            if work is None:
                raise ValueError("work_not_found")
            if kind == models.REPORT_PLAN:
                if tx.execute(
                    "SELECT 1 FROM reports WHERE work_id = ? AND kind = 'plan'"
                    " AND status = 'open'",
                    (work_id,),
                ).fetchone() is not None:
                    raise ConflictError("plan_already_open")
                if str(session["status"]) != models.SESSION_ACTIVE:
                    raise ConflictError(f"session_not_active:{session['status']}")
                if str(work["status"]) != models.WORK_ACTIVE:
                    raise ConflictError(f"work_not_active:{work['status']}")
                tx.execute(
                    "UPDATE sessions SET status = 'waiting', updated_at = ? WHERE id = ?",
                    (now, session_id),
                )
                tx.execute(
                    "UPDATE works SET status = 'waiting', updated_at = ? WHERE id = ?",
                    (now, work_id),
                )
            report_id = _new_id("rp")
            tx.execute(
                "INSERT INTO reports"
                " (id, work_id, session_id, kind, summary, proposal, needs_decision,"
                "  status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
                (
                    report_id,
                    work_id,
                    session_id,
                    kind,
                    clean_summary,
                    json.dumps(proposal or {}, ensure_ascii=False),
                    1 if needs_decision else 0,
                    now,
                    now,
                ),
            )
            event_id = _new_id("ev")
            tx.execute(
                "INSERT INTO events"
                " (id, source, external_id, type, thread_id, actor, text, payload,"
                "  status, attempts, available_at, batch_id, created_at, updated_at)"
                " VALUES (?, 'worker', ?, 'report', ?, ?, ?, ?, 'pending', 0, ?, '', ?, ?)",
                (
                    event_id,
                    f"report:{report_id}",
                    str(work["thread_id"]),
                    session_id,
                    clean_summary,
                    json.dumps(
                        {
                            "report_id": report_id,
                            "work_id": work_id,
                            "session_id": session_id,
                            "kind": kind,
                            "needs_decision": needs_decision,
                        },
                        ensure_ascii=False,
                    ),
                    now,
                    now,
                    now,
                ),
            )
            report = tx.execute(
                "SELECT * FROM reports WHERE id = ?", (report_id,)
            ).fetchone()
            event = tx.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return self._report(report), self._event(event)

    def get_report(self, report_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT r.*, w.code AS work_code FROM reports AS r"
            " JOIN works AS w ON w.id = r.work_id WHERE r.id = ?",
            (report_id,),
        ).fetchone()
        return self._report(row) if row is not None else None

    def list_open_reports(self, *, limit: int = 8) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT r.*, w.code AS work_code FROM reports AS r"
            " JOIN works AS w ON w.id = r.work_id"
            " WHERE r.status = 'open' ORDER BY r.created_at ASC, r.rowid ASC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
        return [self._report(row) for row in rows]

    def list_reports_for_work(
        self, work_id: str, *, limit: int = 10
    ) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT r.*, w.code AS work_code FROM reports AS r"
            " JOIN works AS w ON w.id = r.work_id"
            " WHERE r.work_id = ? ORDER BY r.created_at DESC, r.rowid DESC LIMIT ?",
            (work_id, models.bounded_limit(limit, 10, 50)),
        ).fetchall()
        return [self._report(row) for row in rows]

    def resolve_report(
        self,
        report_id: str,
        *,
        status: str,
        decision: str,
        actor: str,
        note: str = "",
    ) -> dict[str, Any] | None:
        if status not in (
            models.REPORT_APPROVED,
            models.REPORT_REJECTED,
            models.REPORT_REVISING,
        ):
            raise ValueError(f"invalid report status: {status}")
        now = time.time()
        with self.tx() as tx:
            cursor = tx.execute(
                "UPDATE reports SET status = ?, decision = ?, decision_note = ?,"
                " decided_by = ?, decided_at = ?, updated_at = ?"
                " WHERE id = ? AND status = 'open'",
                (
                    status,
                    decision[:32],
                    note[:2000],
                    actor[:200],
                    now,
                    now,
                    report_id,
                ),
            )
            if cursor.rowcount != 1:
                return None
            row = tx.execute(
                "SELECT r.*, w.code AS work_code FROM reports AS r"
                " JOIN works AS w ON w.id = r.work_id WHERE r.id = ?",
                (report_id,),
            ).fetchone()
        return self._report(row)

    def create_submission(
        self,
        *,
        work_id: str,
        session_id: str,
        branch: str = "",
        head_sha: str = "",
        changed_files: list[str] | None = None,
        verification: dict[str, Any] | None = None,
        summary: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        with self.tx() as tx:
            session = tx.execute(
                "SELECT * FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if session is None:
                raise ValueError("session_not_found")
            if str(session["work_id"]) != work_id:
                raise ValueError("session_work_mismatch")
            if str(session["status"]) != models.SESSION_ACTIVE:
                raise ConflictError(f"session_not_active:{session['status']}")
            work = tx.execute("SELECT * FROM works WHERE id = ?", (work_id,)).fetchone()
            if work is None:
                raise ValueError("work_not_found")
            if str(work["status"]) != models.WORK_ACTIVE:
                raise ConflictError(f"work_not_active:{work['status']}")
            if tx.execute(
                "SELECT 1 FROM submissions WHERE work_id = ? AND status = 'pending'",
                (work_id,),
            ).fetchone() is not None:
                raise ConflictError("submission_already_pending")
            submission_id = _new_id("sub")
            tx.execute(
                "INSERT INTO submissions"
                " (id, work_id, session_id, branch, head_sha, changed_files,"
                "  verification, summary, status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                (
                    submission_id,
                    work_id,
                    session_id,
                    branch[:240],
                    head_sha[:128],
                    json.dumps([str(x) for x in (changed_files or [])][:500], ensure_ascii=False),
                    json.dumps(verification or {}, ensure_ascii=False),
                    str(summary or "")[:models.MAX_SUMMARY_CHARS],
                    now,
                    now,
                ),
            )
            tx.execute(
                "UPDATE sessions SET status = 'submitted', branch = ?, head_sha = ?,"
                " summary = ?, updated_at = ? WHERE id = ?",
                (branch[:240], head_sha[:128], str(summary or "")[:4000], now, session_id),
            )
            cursor = tx.execute(
                "UPDATE works SET status = 'review', updated_at = ?"
                " WHERE id = ? AND status = 'active'",
                (now, work_id),
            )
            if cursor.rowcount != 1:
                raise ConflictError("work_not_active")
            row = tx.execute(
                "SELECT * FROM submissions WHERE id = ?", (submission_id,)
            ).fetchone()
        return self._submission(row)

    def pending_submission_for_work(self, work_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM submissions WHERE work_id = ? AND status = 'pending'"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (work_id,),
        ).fetchone()
        return self._submission(row) if row is not None else None

    def get_submission(self, submission_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM submissions WHERE id = ?", (submission_id,)
        ).fetchone()
        return self._submission(row) if row is not None else None

    def latest_submission_for_work(self, work_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM submissions WHERE work_id = ?"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (work_id,),
        ).fetchone()
        return self._submission(row) if row is not None else None

    def record_submission_rerun(
        self, submission_id: str, rerun: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Attach a fresh verification run beside the node-reported one, while pending."""
        now = time.time()
        with self.tx() as tx:
            row = tx.execute(
                "SELECT verification FROM submissions WHERE id = ? AND status = 'pending'",
                (submission_id,),
            ).fetchone()
            if row is None:
                return None
            verification = _json_object(row["verification"])
            verification["rerun"] = rerun
            cursor = tx.execute(
                "UPDATE submissions SET verification = ?, updated_at = ?"
                " WHERE id = ? AND status = 'pending'",
                (json.dumps(verification, ensure_ascii=False), now, submission_id),
            )
            if cursor.rowcount != 1:
                return None
            updated = tx.execute(
                "SELECT * FROM submissions WHERE id = ?", (submission_id,)
            ).fetchone()
        return self._submission(updated)

    def resolve_submission(
        self,
        submission_id: str,
        *,
        status: str,
        actor: str,
        note: str = "",
    ) -> dict[str, Any] | None:
        if status not in (
            models.SUBMISSION_APPROVED,
            models.SUBMISSION_REJECTED,
            models.SUBMISSION_REVISING,
        ):
            raise ValueError(f"invalid submission status: {status}")
        now = time.time()
        with self.tx() as tx:
            cursor = tx.execute(
                "UPDATE submissions SET status = ?, reviewed_by = ?, review_note = ?,"
                " reviewed_at = ?, updated_at = ? WHERE id = ? AND status = 'pending'",
                (status, actor[:200], note[:2000], now, now, submission_id),
            )
            if cursor.rowcount != 1:
                return None
            row = tx.execute(
                "SELECT * FROM submissions WHERE id = ?", (submission_id,)
            ).fetchone()
        return self._submission(row)

    # ---------------- decisions, turns, memories ----------------

    def record_decision(
        self,
        *,
        actor: str,
        action: str,
        args: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
        turn_id: str = "",
        event_id: str = "",
        work_id: str = "",
        session_id: str = "",
        report_id: str = "",
    ) -> dict[str, Any]:
        decision_id = _new_id("dec")
        now = time.time()
        with self.tx() as tx:
            tx.execute(
                "INSERT INTO decisions"
                " (id, turn_id, event_id, work_id, session_id, report_id, actor, action,"
                "  args, result, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    decision_id,
                    turn_id,
                    event_id,
                    work_id,
                    session_id,
                    report_id,
                    actor[:200],
                    action[:64],
                    json.dumps(args or {}, ensure_ascii=False),
                    json.dumps(result or {}, ensure_ascii=False),
                    now,
                ),
            )
            row = tx.execute(
                "SELECT * FROM decisions WHERE id = ?", (decision_id,)
            ).fetchone()
        data = dict(row)
        data["args"] = _json_object(row["args"])
        data["result"] = _json_object(row["result"])
        return data

    def list_decisions(
        self, *, work_id: str = "", limit: int = 50
    ) -> list[dict[str, Any]]:
        params: list[Any] = []
        where = ""
        if work_id:
            where = " WHERE work_id = ?"
            params.append(work_id)
        params.append(models.bounded_limit(limit, 50, 500))
        rows = self._conn.execute(
            "SELECT * FROM decisions" + where + " ORDER BY created_at ASC, rowid ASC LIMIT ?",
            params,
        ).fetchall()
        out = []
        for row in rows:
            data = dict(row)
            data["args"] = _json_object(row["args"])
            data["result"] = _json_object(row["result"])
            out.append(data)
        return out

    def recent_decisions(self, *, limit: int = 6) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM (SELECT rowid AS _rid, * FROM decisions"
            " ORDER BY created_at DESC, rowid DESC LIMIT ?)"
            " ORDER BY created_at ASC, _rid ASC",
            (max(1, int(limit)),),
        ).fetchall()
        out = []
        for row in rows:
            data = dict(row)
            data["args"] = _json_object(row["args"])
            data["result"] = _json_object(row["result"])
            out.append(data)
        return out

    def consecutive_worker_failures(self, work_id: str) -> int:
        """Failures since the work's last worker report or submission."""
        rows = self._conn.execute(
            "SELECT action FROM decisions WHERE work_id = ?"
            " AND action IN ('worker_failed', 'worker_report', 'worker_submit')"
            " ORDER BY created_at DESC, rowid DESC",
            (work_id,),
        ).fetchall()
        count = 0
        for row in rows:
            if str(row["action"]) != "worker_failed":
                break
            count += 1
        return count

    def human_activity(self, thread_id: str) -> tuple[str, float]:
        """The newest person-originated event of a thread: (id, created_at); ("", 0.0) if none."""
        row = self._conn.execute(
            "SELECT id, created_at FROM events WHERE thread_id = ?"
            " AND type IN ('message', 'work_filed')"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (thread_id,),
        ).fetchone()
        if row is None:
            return "", 0.0
        return str(row["id"]), float(row["created_at"])

    def autonomous_launches(self, thread_id: str) -> int:
        """Worker launches the Router started in this thread since the last person event."""
        _, since = self.human_activity(thread_id)
        rows = self._conn.execute(
            "SELECT d.action, d.args, d.result FROM decisions AS d"
            " JOIN works AS w ON w.id = d.work_id"
            " WHERE w.thread_id = ? AND d.actor = 'router' AND d.created_at > ?"
            " AND d.action IN ('create_work', 'dispatch_work', 'steer_worker', 'decide_report')"
            " ORDER BY d.created_at ASC, d.rowid ASC",
            (thread_id, since),
        ).fetchall()
        count = 0
        for row in rows:
            result = _json_object(row["result"])
            if not result.get("ok"):
                continue
            action = str(row["action"])
            if action == "create_work":
                count += 1 if _json_object(row["args"]).get("dispatch") is True else 0
            elif action == "decide_report":
                count += 1 if result.get("resumed") is True else 0
            else:
                count += 1
        return count

    def get_turn(self, turn_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM turns WHERE id = ?", (turn_id,)
        ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["event_ids"] = _json_list(row["event_ids"])
        return data

    def remember(
        self,
        *,
        scope: str,
        content: str,
        scope_id: str = "",
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        if scope not in models.MEMORY_SCOPES:
            raise ValueError(f"invalid memory scope: {scope}")
        clean = " ".join(str(content or "").split())[:4000]
        if not clean:
            raise ValueError("memory content is required")
        target = str(scope_id or "").strip()
        if scope != "global" and not target:
            raise ValueError("scope_id is required for thread/work memories")
        with self.tx() as tx:
            if scope == "thread" and tx.execute(
                "SELECT 1 FROM threads WHERE id = ?", (target,)
            ).fetchone() is None:
                raise ValueError("thread_not_found")
            if scope == "work":
                work = tx.execute(
                    "SELECT id FROM works WHERE id = ? OR upper(code) = upper(?)",
                    (target, target),
                ).fetchone()
                if work is None:
                    raise ValueError("work_not_found")
                target = str(work["id"])
            memory_id = _new_id("mem")
            now = time.time()
            tx.execute(
                "INSERT INTO memories (id, scope, scope_id, content, tags, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    memory_id,
                    scope,
                    target if scope != "global" else "",
                    clean,
                    json.dumps([str(t)[:60] for t in (tags or [])][:10], ensure_ascii=False),
                    now,
                    now,
                ),
            )
            row = tx.execute(
                "SELECT * FROM memories WHERE id = ?", (memory_id,)
            ).fetchone()
        return self._memory(row)

    @staticmethod
    def _memory(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "scope": str(row["scope"]),
            "scope_id": str(row["scope_id"]),
            "content": str(row["content"]),
            "tags": [str(x) for x in _json_list(row["tags"])],
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def forget(self, memory_id: str) -> bool:
        with self.tx() as tx:
            cursor = tx.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        return cursor.rowcount == 1

    def recall_memories(
        self, query: str, *, scope: str = "", limit: int = 5
    ) -> list[dict[str, Any]]:
        if scope and scope not in models.MEMORY_SCOPES:
            raise ValueError(f"invalid memory scope: {scope}")
        terms = [part.strip().lower() for part in str(query or "").split() if part.strip()][:8]
        limit = models.bounded_limit(limit, 5, 20)
        if not terms:
            if scope:
                rows = self._conn.execute(
                    "SELECT * FROM memories WHERE scope = ?"
                    " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                    (scope, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM memories ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._memory(row) for row in rows]
        if scope:
            rows = self._conn.execute(
                "SELECT * FROM memories WHERE scope = ?"
                " ORDER BY updated_at DESC, rowid DESC LIMIT 200",
                (scope,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM memories ORDER BY updated_at DESC, rowid DESC LIMIT 200"
            ).fetchall()
        memories = [self._memory(row) for row in rows]
        scored: list[tuple[int, float, dict[str, Any]]] = []
        for memory in memories:
            haystack = (memory["content"] + " " + " ".join(memory["tags"])).lower()
            score = sum(1 for term in terms if term in haystack)
            if score:
                scored.append((score, memory["updated_at"], memory))
        scored.sort(key=lambda item: (-item[0], -item[1]))
        return [item[2] for item in scored[:limit]]

    def list_memories(self, *, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM (SELECT rowid AS _rid, * FROM memories"
            " ORDER BY updated_at DESC, rowid DESC LIMIT ?)"
            " ORDER BY updated_at ASC, _rid ASC",
            (max(1, int(limit)),),
        ).fetchall()
        return [self._memory(row) for row in rows]


__all__ = ["SCHEMA_VERSION", "AgentStore", "ConflictError"]
