"""Persistence for the Super Agent core (SQLite by default, MySQL optional).

Fresh-only schema v2: project sessions, conversations (threads), their many-to-many links,
messages (chat projection), the single event stream (queue/fact stream), works, worker
sessions, subscriptions, the per-session inbox, reports, submissions, memories, and the
append-only decision/turn ledgers. All multi-row writes run in one short BEGIN IMMEDIATE
transaction; callers never hold a transaction while awaiting a model or a worker.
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

from skein import redact
from skein.agent import models
from skein.db import AGENT_TABLES, agent_mysql_schema, open_mysql, register_sqlite_functions

SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_sessions (
    id             TEXT PRIMARY KEY,
    code           TEXT NOT NULL UNIQUE,
    title          TEXT NOT NULL,
    goal           TEXT NOT NULL DEFAULT '',
    summary        TEXT NOT NULL DEFAULT '',
    summary_upto_at REAL NOT NULL DEFAULT 0,
    status         TEXT NOT NULL DEFAULT 'active'
                   CHECK (status IN ('active', 'archived')),
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL,
    last_active_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS threads (
    id                      TEXT PRIMARY KEY,
    channel                 TEXT NOT NULL,
    external_key            TEXT NOT NULL,
    title                   TEXT NOT NULL DEFAULT '',
    summary                 TEXT NOT NULL DEFAULT '',
    summary_upto_message_id TEXT NOT NULL DEFAULT '',
    archived_at             REAL NULL,
    created_at              REAL NOT NULL,
    updated_at              REAL NOT NULL,
    last_message_at         REAL NOT NULL,
    UNIQUE (channel, external_key)
);
CREATE INDEX IF NOT EXISTS idx_threads_last_message ON threads (last_message_at);
CREATE TABLE IF NOT EXISTS thread_sessions (
    thread_id  TEXT NOT NULL REFERENCES threads(id),
    session_id TEXT NOT NULL REFERENCES project_sessions(id),
    created_at REAL NOT NULL,
    UNIQUE (thread_id, session_id)
);
CREATE INDEX IF NOT EXISTS idx_thread_sessions_session ON thread_sessions (session_id, thread_id);
CREATE TABLE IF NOT EXISTS messages (
    id         TEXT PRIMARY KEY,
    thread_id  TEXT NOT NULL REFERENCES threads(id),
    role       TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    author     TEXT NOT NULL DEFAULT '',
    content    TEXT NOT NULL,
    channel    TEXT NOT NULL DEFAULT '',
    event_id   TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages (thread_id, created_at);
CREATE INDEX IF NOT EXISTS idx_messages_event ON messages (event_id);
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
CREATE INDEX IF NOT EXISTS idx_events_pending ON events (status, available_at);
CREATE INDEX IF NOT EXISTS idx_events_thread ON events (thread_id, created_at);
CREATE TABLE IF NOT EXISTS works (
    id              TEXT PRIMARY KEY,
    code            TEXT NOT NULL UNIQUE,
    session_id      TEXT NOT NULL REFERENCES project_sessions(id),
    thread_id       TEXT REFERENCES threads(id),
    title           TEXT NOT NULL,
    summary         TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open', 'queued', 'active', 'waiting', 'review', 'done', 'cancelled')),
    acceptance      TEXT NOT NULL DEFAULT '[]',
    scope           TEXT NOT NULL DEFAULT '{}',
    plan_first      INTEGER NOT NULL DEFAULT 0,
    origin_event_id TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_works_status ON works (status, updated_at);
CREATE INDEX IF NOT EXISTS idx_works_session ON works (session_id, status);
CREATE INDEX IF NOT EXISTS idx_works_thread ON works (thread_id, updated_at);
CREATE TABLE IF NOT EXISTS work_projects (
    work_id    TEXT PRIMARY KEY,
    project    TEXT NOT NULL DEFAULT '',
    repository TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_work_projects_project ON work_projects (project);
CREATE TABLE IF NOT EXISTS work_plan_approval (
    work_id    TEXT PRIMARY KEY,
    approver   TEXT NOT NULL DEFAULT 'router',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS worker_sessions (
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
CREATE INDEX IF NOT EXISTS idx_worker_history ON worker_sessions (work_id, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_worker_sessions_live
    ON worker_sessions (work_id) WHERE status IN ('active', 'waiting', 'submitted');
CREATE TABLE IF NOT EXISTS subscriptions (
    id         TEXT PRIMARY KEY,
    thread_id  TEXT NOT NULL REFERENCES threads(id),
    session_id TEXT NOT NULL REFERENCES worker_sessions(id),
    status     TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'released')),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_subscriptions_active
    ON subscriptions (thread_id, session_id) WHERE status = 'active';
CREATE TABLE IF NOT EXISTS session_inbox (
    id              TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL REFERENCES worker_sessions(id),
    source_event_id TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL DEFAULT 'steer' CHECK (kind IN ('steer', 'direct')),
    text            TEXT NOT NULL,
    created_at      REAL NOT NULL,
    delivered_at    REAL NULL
);
CREATE INDEX IF NOT EXISTS idx_session_inbox ON session_inbox (session_id, created_at);
CREATE TABLE IF NOT EXISTS reports (
    id            TEXT PRIMARY KEY,
    work_id       TEXT NOT NULL REFERENCES works(id),
    session_id    TEXT NOT NULL REFERENCES worker_sessions(id),
    kind          TEXT NOT NULL CHECK (kind IN ('plan', 'progress', 'concern', 'proposal', 'blocker')),
    summary       TEXT NOT NULL,
    proposal      TEXT NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'open'
                  CHECK (status IN ('open', 'approved', 'rejected', 'revising')),
    decision      TEXT NOT NULL DEFAULT '',
    decision_note TEXT NOT NULL DEFAULT '',
    decided_by    TEXT NOT NULL DEFAULT '',
    decided_at    REAL,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_reports_open_plan
    ON reports (work_id) WHERE kind = 'plan' AND status = 'open';
CREATE TABLE IF NOT EXISTS submissions (
    id              TEXT PRIMARY KEY,
    work_id         TEXT NOT NULL REFERENCES works(id),
    session_id      TEXT NOT NULL REFERENCES worker_sessions(id),
    branch          TEXT NOT NULL DEFAULT '',
    head_sha        TEXT NOT NULL DEFAULT '',
    base_sha        TEXT NOT NULL DEFAULT '',
    changed_files   TEXT NOT NULL DEFAULT '[]',
    verification    TEXT NOT NULL DEFAULT '{}',
    scope_check     TEXT NOT NULL DEFAULT '{}',
    architecture    TEXT NOT NULL DEFAULT '{}',
    summary         TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'revising', 'approved', 'rejected')),
    reviewed_by     TEXT NOT NULL DEFAULT '',
    review_note     TEXT NOT NULL DEFAULT '',
    review_override INTEGER NOT NULL DEFAULT 0,
    reviewed_at     REAL,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_submissions_pending
    ON submissions (work_id) WHERE status = 'pending';
CREATE TABLE IF NOT EXISTS submission_targets (
    submission_id     TEXT PRIMARY KEY,
    project           TEXT NOT NULL DEFAULT '',
    repository        TEXT NOT NULL DEFAULT '',
    delivery_required INTEGER NOT NULL DEFAULT 0,
    delivery_command  TEXT NOT NULL DEFAULT '[]',
    created_at        REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS memories (
    id         TEXT PRIMARY KEY,
    scope      TEXT NOT NULL CHECK (scope IN ('global', 'session', 'work')),
    scope_id   TEXT NOT NULL DEFAULT '',
    content    TEXT NOT NULL,
    tags       TEXT NOT NULL DEFAULT '[]',
    source     TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    pinned     INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_scope ON memories (scope, scope_id);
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
CREATE INDEX IF NOT EXISTS idx_decisions_work ON decisions (work_id, created_at);
CREATE TABLE IF NOT EXISTS turns (
    id                TEXT PRIMARY KEY,
    batch_id          TEXT NOT NULL,
    event_ids         TEXT NOT NULL DEFAULT '[]',
    model             TEXT NOT NULL DEFAULT '',
    status            TEXT NOT NULL DEFAULT 'running',
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    error             TEXT NOT NULL DEFAULT '',
    created_at        REAL NOT NULL,
    finished_at       REAL
);
CREATE TABLE IF NOT EXISTS watchdog_findings (
    id          TEXT PRIMARY KEY,
    key         TEXT NOT NULL UNIQUE,
    severity    TEXT NOT NULL DEFAULT 'info',
    status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    summary     TEXT NOT NULL,
    detail      TEXT NOT NULL DEFAULT '{}',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    resolved_at REAL NULL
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
    def __init__(self, conn: sqlite3.Connection | Any) -> None:
        self._conn = conn
        self.backend = getattr(conn, "dialect", "sqlite")
        self._table_prefix = getattr(conn, "_prefix", "") if self.backend == "mysql" else ""
        if self.backend == "sqlite":
            self._conn.row_factory = sqlite3.Row
            self._conn.isolation_level = None
            self._conn.execute("PRAGMA foreign_keys = ON")

    @classmethod
    def open(
        cls,
        path: str | Path,
        *,
        mysql: dict[str, Any] | None = None,
        table_prefix: str = "",
    ) -> AgentStore:
        if mysql:
            conn: sqlite3.Connection | Any = open_mysql(
                **mysql,
                tables=AGENT_TABLES,
                prefix=table_prefix or "agent_",
            )
        else:
            conn = sqlite3.connect(str(path), timeout=30.0, check_same_thread=False)
            register_sqlite_functions(conn)
            try:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA busy_timeout = 30000")
            except sqlite3.DatabaseError:
                pass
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
        # Fresh-only: a store written by another release is refused instead of altered in place.
        if self.backend == "mysql":
            has_meta = self._conn.table_exists("agent_meta")
            schema = agent_mysql_schema(self._table_prefix)
        else:
            has_meta = (
                self._conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'agent_meta'"
                ).fetchone()
                is not None
            )
            schema = _SCHEMA
        if has_meta:
            row = self._conn.execute(
                "SELECT value FROM agent_meta WHERE key = 'schema_version'"
            ).fetchone()
            if row is not None and str(row["value"]) != str(SCHEMA_VERSION):
                raise RuntimeError(
                    f"agent database schema {row['value']} is from another release;"
                    f" discard it (this release creates schema {SCHEMA_VERSION})"
                )
        self._conn.executescript(schema)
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
    def _project_session(row: sqlite3.Row) -> dict[str, Any]:
        data = {
            "id": str(row["id"]),
            "code": str(row["code"]),
            "title": str(row["title"]),
            "goal": str(row["goal"]),
            "summary": str(row["summary"]),
            "summary_upto_at": float(row["summary_upto_at"] or 0),
            "status": str(row["status"]),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
            "last_active_at": float(row["last_active_at"]),
        }
        for extra in ("works_count", "threads_count"):
            try:
                data[extra] = int(row[extra])
            except (IndexError, KeyError, TypeError, ValueError):
                pass
        return data

    @staticmethod
    def _thread(row: sqlite3.Row) -> dict[str, Any]:
        data = {
            "id": str(row["id"]),
            "channel": str(row["channel"]),
            "external_key": str(row["external_key"]),
            "title": str(row["title"]),
            "summary": str(row["summary"]),
            "summary_upto_message_id": str(row["summary_upto_message_id"]),
            "archived_at": row["archived_at"],
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
            "last_message_at": float(row["last_message_at"]),
        }
        try:
            data["message_count"] = int(row["message_count"])
        except (IndexError, KeyError, TypeError, ValueError):
            pass
        return data

    @staticmethod
    def _message(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "thread_id": str(row["thread_id"]),
            "role": str(row["role"]),
            "author": str(row["author"]),
            "content": str(row["content"]),
            "channel": str(row["channel"]),
            "event_id": str(row["event_id"]),
            "created_at": float(row["created_at"]),
        }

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

    def _plan_approver(self, work_id: str) -> str:
        try:
            row = self._conn.execute(
                "SELECT approver FROM work_plan_approval WHERE work_id = ?", (work_id,)
            ).fetchone()
        except sqlite3.Error:
            row = None
        return str(row["approver"] or "router") if row is not None else "router"

    def _work(
        self,
        row: sqlite3.Row,
        targets: dict[str, tuple[str, str]] | None = None,
        approvers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        work_id = str(row["id"])
        if targets is not None:
            project, repository = targets.get(work_id, ("", ""))
        else:
            try:
                target = self._conn.execute(
                    "SELECT project, repository FROM work_projects WHERE work_id = ?",
                    (work_id,),
                ).fetchone()
            except sqlite3.Error:
                target = None
            project = str(target["project"] or "") if target is not None else ""
            repository = str(target["repository"] or "") if target is not None else ""
        if approvers is not None:
            plan_approval = approvers.get(work_id, "router")
        else:
            plan_approval = self._plan_approver(work_id)
        return {
            "id": work_id,
            "code": str(row["code"]),
            "session_id": str(row["session_id"]),
            "thread_id": str(row["thread_id"] or ""),
            "title": str(row["title"]),
            "summary": str(row["summary"]),
            "status": str(row["status"]),
            "acceptance": [str(x) for x in _json_list(row["acceptance"])],
            "scope": _json_object(row["scope"]),
            "plan_first": bool(row["plan_first"]),
            "origin_event_id": str(row["origin_event_id"]),
            "project": project,
            "repository": repository,
            "plan_approval": plan_approval,
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def _work_list(self, rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
        ids = [str(row["id"]) for row in rows]
        targets: dict[str, tuple[str, str]] = {}
        approvers: dict[str, str] = {}
        if ids:
            marks = ",".join("?" for _ in ids)
            for item in self._conn.execute(
                f"SELECT work_id, project, repository FROM work_projects"
                f" WHERE work_id IN ({marks})",
                ids,
            ).fetchall():
                targets[str(item["work_id"])] = (
                    str(item["project"] or ""), str(item["repository"] or "")
                )
            for item in self._conn.execute(
                f"SELECT work_id, approver FROM work_plan_approval"
                f" WHERE work_id IN ({marks})",
                ids,
            ).fetchall():
                approvers[str(item["work_id"])] = str(item["approver"] or "router")
        return [self._work(row, targets, approvers) for row in rows]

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
            if data["kind"] == models.REPORT_PLAN and data["status"] == models.REPORT_OPEN:
                warning = models.plan_scope_warning(data["proposal"], _json_object(row["work_scope"]))
                if warning:
                    data["scope_warning"] = warning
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
            "base_sha": str(row["base_sha"]),
            "changed_files": [str(x) for x in _json_list(row["changed_files"])],
            "verification": _json_object(row["verification"]),
            "scope_check": _json_object(row["scope_check"]),
            "architecture": _json_object(row["architecture"]),
            "summary": str(row["summary"]),
            "status": str(row["status"]),
            "reviewed_by": str(row["reviewed_by"]),
            "review_note": str(row["review_note"]),
            "review_override": bool(row["review_override"]),
            "reviewed_at": row["reviewed_at"],
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    @staticmethod
    def _memory(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "scope": str(row["scope"]),
            "scope_id": str(row["scope_id"]),
            "content": str(row["content"]),
            "tags": [str(x) for x in _json_list(row["tags"])],
            "source": str(row["source"]),
            "created_by": str(row["created_by"]),
            "pinned": bool(row["pinned"]),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    @staticmethod
    def _decision(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data.pop("rowid", None)
        data["args"] = _json_object(row["args"])
        data["result"] = _json_object(row["result"])
        return data

    # ---------------- project sessions ----------------

    def create_project_session(
        self, *, title: str, goal: str = "", summary: str = ""
    ) -> dict[str, Any]:
        clean_title = " ".join(str(title or "").split())[:200]
        if not clean_title:
            raise ValueError("project session title is required")
        now = time.time()
        with self.tx() as tx:
            for _ in range(8):
                code = "S-" + uuid.uuid4().hex[:6].upper()
                if tx.execute(
                    "SELECT 1 FROM project_sessions WHERE code = ?", (code,)
                ).fetchone() is None:
                    break
            else:
                raise RuntimeError("could not allocate project session code")
            session_id = _new_id("ps")
            tx.execute(
                "INSERT INTO project_sessions"
                " (id, code, title, goal, summary, status, created_at, updated_at, last_active_at)"
                " VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                (session_id, code, clean_title, str(goal or "")[:4000], str(summary or "")[:4000], now, now, now),
            )
            row = tx.execute(
                "SELECT * FROM project_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return self._project_session(row)

    @staticmethod
    def _resolve_session_row(conn: sqlite3.Connection, ref: str) -> sqlite3.Row | None:
        value = str(ref or "").strip()
        if not value:
            return None
        row = conn.execute(
            "SELECT * FROM project_sessions WHERE id = ?", (value,)
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT * FROM project_sessions WHERE upper(code) = upper(?)", (value,)
            ).fetchone()
        return row

    def get_project_session(self, ref: str) -> dict[str, Any] | None:
        row = self._resolve_session_row(self._conn, ref)
        return self._project_session(row) if row is not None else None

    def list_project_sessions(
        self, *, limit: int = 50, status: str = "", thread_id: str = ""
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("s.status = ?")
            params.append(status)
        if thread_id:
            clauses.append(
                "EXISTS (SELECT 1 FROM thread_sessions ts WHERE ts.session_id = s.id AND ts.thread_id = ?)"
            )
            params.append(thread_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(models.bounded_limit(limit, 50, 200))
        rows = self._conn.execute(
            "SELECT s.*,"
            " (SELECT COUNT(*) FROM works w WHERE w.session_id = s.id) AS works_count,"
            " (SELECT COUNT(*) FROM thread_sessions ts WHERE ts.session_id = s.id) AS threads_count"
            " FROM project_sessions AS s" + where +
            " ORDER BY s.last_active_at DESC, s.rowid DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._project_session(row) for row in rows]

    def update_project_session(
        self,
        ref: str,
        *,
        title: str | None = None,
        goal: str | None = None,
        summary: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any] | None:
        row = self._resolve_session_row(self._conn, ref)
        if row is None:
            return None
        session_id = str(row["id"])
        fields: list[str] = []
        params: list[Any] = []
        if title is not None:
            clean = " ".join(str(title).split())[:200]
            if not clean:
                raise ValueError("project session title is required")
            fields.append("title = ?")
            params.append(clean)
        if goal is not None:
            fields.append("goal = ?")
            params.append(str(goal)[:4000])
        if summary is not None:
            fields.append("summary = ?")
            params.append(str(summary)[:4000])
        if status is not None:
            if status not in ("active", "archived"):
                raise ValueError("project session status must be active or archived")
            fields.append("status = ?")
            params.append(status)
        now = time.time()
        fields.append("updated_at = ?")
        params.append(now)
        if title is not None or goal is not None:
            fields.append("last_active_at = ?")
            params.append(now)
        params.append(session_id)
        with self.tx() as tx:
            tx.execute(
                "UPDATE project_sessions SET " + ", ".join(fields) + " WHERE id = ?", params
            )
            updated = tx.execute(
                "SELECT * FROM project_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return self._project_session(updated)

    def update_project_session_summary(
        self, session_id: str, summary: str, upto_at: float
    ) -> dict[str, Any] | None:
        now = time.time()
        with self.tx() as tx:
            cursor = tx.execute(
                "UPDATE project_sessions SET summary = ?, summary_upto_at = ?,"
                " updated_at = ?, last_active_at = ? WHERE id = ?",
                (str(summary)[:4000], float(upto_at), now, now, session_id),
            )
            if cursor.rowcount != 1:
                return None
            row = tx.execute(
                "SELECT * FROM project_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return self._project_session(row)

    def session_activity_since(
        self, session_id: str, since: float
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        works = [
            self._work(row)
            for row in self._conn.execute(
                "SELECT * FROM works WHERE session_id = ? AND updated_at > ?"
                " ORDER BY updated_at ASC, rowid ASC LIMIT 50",
                (session_id, float(since)),
            ).fetchall()
        ]
        decisions = [
            self._decision(row)
            for row in self._conn.execute(
                "SELECT d.* FROM decisions AS d JOIN works AS w ON w.id = d.work_id"
                " WHERE w.session_id = ? AND d.created_at > ?"
                " ORDER BY d.created_at ASC, d.rowid ASC LIMIT 80",
                (session_id, float(since)),
            ).fetchall()
        ]
        return works, decisions

    def merge_project_sessions(self, source_id: str, target_id: str) -> dict[str, Any] | None:
        if source_id == target_id:
            raise ValueError("cannot merge a session into itself")
        now = time.time()
        with self.tx() as tx:
            source = tx.execute(
                "SELECT * FROM project_sessions WHERE id = ?", (source_id,)
            ).fetchone()
            target = tx.execute(
                "SELECT * FROM project_sessions WHERE id = ?", (target_id,)
            ).fetchone()
            if source is None or target is None:
                return None
            if str(target["status"]) != "active":
                raise ConflictError("target_session_archived")
            works_moved = tx.execute(
                "UPDATE works SET session_id = ?, updated_at = ? WHERE session_id = ?",
                (target_id, now, source_id),
            ).rowcount
            tx.execute(
                "INSERT OR IGNORE INTO thread_sessions (thread_id, session_id, created_at)"
                " SELECT thread_id, ?, ? FROM thread_sessions WHERE session_id = ?",
                (target_id, now, source_id),
            )
            tx.execute("DELETE FROM thread_sessions WHERE session_id = ?", (source_id,))
            memories_moved = 0
            memories_deduped = 0
            existing_rows = tx.execute(
                "SELECT * FROM memories WHERE scope = 'session' AND scope_id = ?",
                (target_id,),
            ).fetchall()
            by_content = {str(row["content"]): row for row in existing_rows}
            source_rows = tx.execute(
                "SELECT * FROM memories WHERE scope = 'session' AND scope_id = ?"
                " ORDER BY created_at ASC, rowid ASC",
                (source_id,),
            ).fetchall()
            for row in source_rows:
                content = str(row["content"])
                existing = by_content.get(content)
                if existing is not None:
                    merged_tags = list(
                        dict.fromkeys(
                            [*_json_list(existing["tags"]), *_json_list(row["tags"])]
                        )
                    )[:10]
                    tx.execute(
                        "UPDATE memories SET tags = ?, pinned = ?, updated_at = ? WHERE id = ?",
                        (
                            json.dumps(merged_tags, ensure_ascii=False),
                            1 if (bool(existing["pinned"]) or bool(row["pinned"])) else 0,
                            now,
                            str(existing["id"]),
                        ),
                    )
                    tx.execute("DELETE FROM memories WHERE id = ?", (str(row["id"]),))
                    memories_deduped += 1
                else:
                    tx.execute(
                        "UPDATE memories SET scope_id = ?, updated_at = ? WHERE id = ?",
                        (target_id, now, str(row["id"])),
                    )
                    memories_moved += 1
            merged_summary = str(target["summary"] or "").strip()
            source_summary = str(source["summary"] or "").strip()
            if source_summary:
                addition = f"Merged from {source['code']}: {source_summary}"
                merged_summary = f"{merged_summary}\n{addition}".strip() if merged_summary else addition
            tx.execute(
                "UPDATE project_sessions SET summary = ?, updated_at = ?, last_active_at = ?"
                " WHERE id = ?",
                (merged_summary[:4000], now, now, target_id),
            )
            tx.execute(
                "UPDATE project_sessions SET status = 'archived', updated_at = ? WHERE id = ?",
                (now, source_id),
            )
            row = tx.execute(
                "SELECT * FROM project_sessions WHERE id = ?", (target_id,)
            ).fetchone()
        result = self._project_session(row)
        result["works_moved"] = int(works_moved)
        result["memories_moved"] = int(memories_moved)
        result["memories_deduped"] = int(memories_deduped)
        return result

    def move_works_to_session(
        self, source_id: str, target_id: str, work_ids: list[str]
    ) -> int:
        now = time.time()
        moved = 0
        with self.tx() as tx:
            for work_id in work_ids:
                row = tx.execute(
                    "SELECT * FROM works WHERE id = ? AND session_id = ?",
                    (work_id, source_id),
                ).fetchone()
                if row is None:
                    raise ValueError("work_not_in_source_session")
            for work_id in work_ids:
                row = tx.execute("SELECT * FROM works WHERE id = ?", (work_id,)).fetchone()
                tx.execute(
                    "UPDATE works SET session_id = ?, updated_at = ? WHERE id = ?",
                    (target_id, now, work_id),
                )
                thread_id = str(row["thread_id"] or "") if row is not None else ""
                if thread_id:
                    tx.execute(
                        "INSERT OR IGNORE INTO thread_sessions"
                        " (thread_id, session_id, created_at) VALUES (?, ?, ?)",
                        (thread_id, target_id, now),
                    )
                moved += 1
            tx.execute(
                "UPDATE project_sessions SET updated_at = ?, last_active_at = ? WHERE id = ?",
                (now, now, target_id),
            )
        return moved

    def touch_project_session(self, session_id: str) -> None:
        now = time.time()
        with self.tx() as tx:
            tx.execute(
                "UPDATE project_sessions SET last_active_at = ?, updated_at = ? WHERE id = ?",
                (now, now, session_id),
            )

    def attach_thread(self, session_ref: str, thread_id: str) -> dict[str, Any] | None:
        now = time.time()
        with self.tx() as tx:
            session = self._resolve_session_row(tx, session_ref)
            if session is None:
                return None
            thread = tx.execute(
                "SELECT * FROM threads WHERE id = ?", (thread_id,)
            ).fetchone()
            if thread is None:
                raise ValueError("thread_not_found")
            tx.execute(
                "INSERT OR IGNORE INTO thread_sessions (thread_id, session_id, created_at)"
                " VALUES (?, ?, ?)",
                (thread_id, str(session["id"]), now),
            )
            tx.execute(
                "UPDATE project_sessions SET last_active_at = ?, updated_at = ? WHERE id = ?",
                (now, now, str(session["id"])),
            )
            row = tx.execute(
                "SELECT * FROM project_sessions WHERE id = ?", (str(session["id"]),)
            ).fetchone()
        return self._project_session(row)

    def detach_thread(self, session_ref: str, thread_id: str) -> bool:
        with self.tx() as tx:
            session = self._resolve_session_row(tx, session_ref)
            if session is None:
                return False
            cursor = tx.execute(
                "DELETE FROM thread_sessions WHERE session_id = ? AND thread_id = ?",
                (str(session["id"]), thread_id),
            )
        return cursor.rowcount == 1

    def touch_project_sessions_for_thread(self, thread_id: str) -> None:
        now = time.time()
        with self.tx() as tx:
            tx.execute(
                "UPDATE project_sessions SET last_active_at = ?, updated_at = ?"
                " WHERE id IN (SELECT session_id FROM thread_sessions WHERE thread_id = ?)",
                (now, now, thread_id),
            )

    def list_project_sessions_for_thread(self, thread_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT s.* FROM project_sessions AS s"
            " JOIN thread_sessions AS ts ON ts.session_id = s.id"
            " WHERE ts.thread_id = ? ORDER BY s.last_active_at DESC, s.rowid DESC",
            (thread_id,),
        ).fetchall()
        return [self._project_session(row) for row in rows]

    def list_threads_for_session(self, session_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT t.* FROM threads AS t"
            " JOIN thread_sessions AS ts ON ts.thread_id = t.id"
            " WHERE ts.session_id = ? ORDER BY t.last_message_at DESC, t.rowid DESC",
            (session_id,),
        ).fetchall()
        return [self._thread(row) for row in rows]

    # ---------------- threads and messages ----------------

    @staticmethod
    def _insert_thread_tx(tx: sqlite3.Connection, channel: str, key: str, title: str, now: float) -> str:
        thread_id = _new_id("th")
        tx.execute(
            "INSERT INTO threads"
            " (id, channel, external_key, title, created_at, updated_at, last_message_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (thread_id, channel, key, title, now, now, now),
        )
        return thread_id

    def ensure_thread(self, channel: str, external_key: str, title: str = "") -> dict[str, Any]:
        ch = str(channel or "").strip()[:64] or "console"
        key = str(external_key or "").strip()[:200] or _new_id("th")
        now = time.time()
        clean_title = " ".join(str(title or "").split())[:200]
        with self.tx() as tx:
            existing = tx.execute(
                "SELECT * FROM threads WHERE channel = ? AND external_key = ?", (ch, key)
            ).fetchone()
            if existing is not None:
                tx.execute(
                    "UPDATE threads SET updated_at = ? WHERE id = ?", (now, str(existing["id"]))
                )
                if clean_title and not existing["title"]:
                    tx.execute(
                        "UPDATE threads SET title = ? WHERE id = ?",
                        (clean_title, str(existing["id"])),
                    )
                row = tx.execute(
                    "SELECT * FROM threads WHERE id = ?", (str(existing["id"]),)
                ).fetchone()
            else:
                thread_id = self._insert_thread_tx(tx, ch, key, clean_title, now)
                row = tx.execute(
                    "SELECT * FROM threads WHERE id = ?", (thread_id,)
                ).fetchone()
        return self._thread(row)

    def create_thread(self, *, title: str = "", channel: str = "console") -> dict[str, Any]:
        return self.ensure_thread(channel, _new_id("c"), title=title)

    def get_thread(self, thread_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM threads WHERE id = ?", (thread_id,)
        ).fetchone()
        return self._thread(row) if row is not None else None

    def list_threads(self, *, limit: int = 50, include_archived: bool = False) -> list[dict[str, Any]]:
        where = "" if include_archived else " WHERE t.archived_at IS NULL"
        rows = self._conn.execute(
            "SELECT t.*, (SELECT COUNT(*) FROM messages m WHERE m.thread_id = t.id) AS message_count"
            " FROM threads AS t" + where +
            " ORDER BY t.last_message_at DESC, t.rowid DESC LIMIT ?",
            (models.bounded_limit(limit, 50, 500),),
        ).fetchall()
        return [self._thread(row) for row in rows]

    def update_thread(
        self,
        thread_id: str,
        *,
        title: str | None = None,
        archived: bool | None = None,
    ) -> dict[str, Any] | None:
        row = self.get_thread(thread_id)
        if row is None:
            return None
        now = time.time()
        fields: list[str] = []
        params: list[Any] = []
        if title is not None:
            fields.append("title = ?")
            params.append(" ".join(str(title).split())[:200])
        if archived is not None:
            fields.append("archived_at = ?")
            params.append(now if archived else None)
        fields.append("updated_at = ?")
        params.append(now)
        params.append(thread_id)
        with self.tx() as tx:
            tx.execute("UPDATE threads SET " + ", ".join(fields) + " WHERE id = ?", params)
            updated = tx.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        return self._thread(updated)

    def set_thread_summary(self, thread_id: str, summary: str, upto_message_id: str) -> None:
        now = time.time()
        with self.tx() as tx:
            tx.execute(
                "UPDATE threads SET summary = ?, summary_upto_message_id = ?, updated_at = ?"
                " WHERE id = ?",
                (str(summary)[:4000], upto_message_id, now, thread_id),
            )

    def append_message(
        self,
        thread_id: str,
        role: str,
        content: str,
        *,
        author: str = "",
        channel: str = "",
        event_id: str = "",
    ) -> dict[str, Any]:
        if role not in ("user", "assistant", "system"):
            raise ValueError(f"invalid message role: {role}")
        now = time.time()
        message_id = _new_id("msg")
        with self.tx() as tx:
            if tx.execute("SELECT 1 FROM threads WHERE id = ?", (thread_id,)).fetchone() is None:
                raise ValueError("thread_not_found")
            tx.execute(
                "INSERT INTO messages"
                " (id, thread_id, role, author, content, channel, event_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (message_id, thread_id, role, author[:200], content[:16000], channel[:64], event_id, now),
            )
            tx.execute(
                "UPDATE threads SET last_message_at = ?, updated_at = ? WHERE id = ?",
                (now, now, thread_id),
            )
            row = tx.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        return self._message(row)

    def thread_messages(
        self,
        thread_id: str,
        *,
        limit: int = 100,
        after: str = "",
        before: str = "",
    ) -> list[dict[str, Any]]:
        limit = models.bounded_limit(limit, 100, 500)
        if after:
            anchor = self._conn.execute(
                "SELECT rowid FROM messages WHERE id = ? AND thread_id = ?", (after, thread_id)
            ).fetchone()
            if anchor is None:
                return []
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE thread_id = ? AND rowid > ?"
                " ORDER BY rowid ASC LIMIT ?",
                (thread_id, int(anchor["rowid"]), limit),
            ).fetchall()
            return [self._message(row) for row in rows]
        if before:
            anchor = self._conn.execute(
                "SELECT rowid FROM messages WHERE id = ? AND thread_id = ?", (before, thread_id)
            ).fetchone()
            if anchor is None:
                return []
            rows = self._conn.execute(
                "SELECT * FROM (SELECT *, rowid AS _rid FROM messages"
                " WHERE thread_id = ? AND rowid < ? ORDER BY rowid DESC LIMIT ?) AS recent"
                " ORDER BY _rid ASC",
                (thread_id, int(anchor["rowid"]), limit),
            ).fetchall()
            return [self._message(row) for row in rows]
        rows = self._conn.execute(
            "SELECT * FROM (SELECT *, rowid AS _rid FROM messages WHERE thread_id = ?"
            " ORDER BY rowid DESC LIMIT ?) AS recent ORDER BY _rid ASC",
            (thread_id, limit),
        ).fetchall()
        return [self._message(row) for row in rows]

    def model_history(
        self, thread_id: str, *, after: str = "", before: str = "", limit: int = 12,
    ) -> list[dict[str, Any]]:
        """Keep quoted forum evidence out of future tool-enabled turns and summaries."""
        messages = self.thread_messages(thread_id, after=after, before=before, limit=limit)
        for message in messages:
            if message["channel"] == models.FEEDBACK_SOURCE and message["role"] == "assistant":
                message["content"] = "已完成反馈的只读研判。后续操作需由用户另行指定。"
        return messages

    def recent_thread_messages(self, thread_id: str, limit: int = 12) -> list[dict[str, Any]]:
        return self.thread_messages(thread_id, limit=models.bounded_limit(limit, 12, 200))

    def messages_after(self, thread_id: str, after_message_id: str, limit: int = 500) -> list[dict[str, Any]]:
        if after_message_id:
            return self.thread_messages(thread_id, after=after_message_id, limit=limit)
        return self.thread_messages(thread_id, limit=limit)

    def message_count(self, thread_id: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS total FROM messages WHERE thread_id = ?", (thread_id,)
        ).fetchone()
        return int(row["total"])

    def reply_for_event(self, event_id: str) -> str:
        row = self._conn.execute(
            "SELECT content FROM messages WHERE event_id = ? AND role = 'assistant'"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (event_id,),
        ).fetchone()
        return str(row["content"]) if row is not None else ""

    def thread_pending_count(self, thread_id: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS total FROM events WHERE thread_id = ?"
            " AND status IN ('pending', 'processing')",
            (thread_id,),
        ).fetchone()
        return int(row["total"])

    # ---------------- events ----------------

    def _insert_event_tx(
        self,
        tx: sqlite3.Connection,
        *,
        source: str,
        external_id: str,
        event_type: str,
        thread_id: str,
        actor: str,
        text: str,
        payload: dict[str, Any] | None,
        status: str,
        now: float,
    ) -> str:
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
        return event_id

    def event_exists(self, source: str, external_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM events WHERE source = ? AND external_id = ?",
            (source, external_id),
        ).fetchone()
        return row is not None

    def record_feedback(
        self, *, external_id: str, thread_key: str, title: str, actor: str,
        notice: str, evidence: dict[str, str],
    ) -> tuple[str, str, bool]:
        """Atomically record a receipt, a safe chat notice and an audit entry."""
        source = models.FEEDBACK_SOURCE
        now = time.time()
        with self.tx() as tx:
            old = tx.execute(
                "SELECT id, thread_id FROM events WHERE source = ? AND external_id = ?",
                (source, external_id),
            ).fetchone()
            if old:
                return str(old["thread_id"]), str(old["id"]), False
            thread = tx.execute(
                "SELECT id FROM threads WHERE channel = ? AND external_key = ?", (source, thread_key),
            ).fetchone()
            thread_id = str(thread["id"]) if thread else self._insert_thread_tx(
                tx, source, thread_key, title[:200], now,
            )
            event_id = self._insert_event_tx(
                tx, source=source, external_id=external_id, event_type=models.EVENT_TRIGGER,
                thread_id=thread_id, actor=actor, text=notice, payload={"feedback": evidence},
                status=models.EVENT_DONE, now=now,
            )
            self._insert_message_tx(
                tx, thread_id=thread_id, role="system", content=notice,
                author=actor, channel=source, event_id=event_id, now=now,
            )
            self._decision_tx(
                tx, actor=actor, action="feedback_received", event_id=event_id,
                args={"project": evidence["project"], "external_id": external_id},
                result={"ok": True, "thread_id": thread_id}, now=now,
            )
            return thread_id, event_id, True

    def feedback_events(self, thread_id: str, ids: list[str]) -> dict[str, dict[str, Any]]:
        """Load the current conversation page's evidence only for HTTP rendering."""
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
        rows = self._conn.execute(
            f"SELECT * FROM events WHERE source = ? AND thread_id = ? AND id IN ({marks})",
            (models.FEEDBACK_SOURCE, thread_id, *ids),
        )
        return {str(row["id"]): self._event(row) for row in rows}

    def ingest_event(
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
        message_role: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any] | None, bool]:
        """Store one idempotent event; message/notice project into messages in the same tx."""
        now = time.time()
        if status not in models.EVENT_STATUSES:
            raise ValueError(f"invalid event status: {status}")
        with self.tx() as tx:
            existing = tx.execute(
                "SELECT * FROM events WHERE source = ? AND external_id = ?",
                (source, external_id),
            ).fetchone()
            if existing is not None:
                return self._event(existing), None, False
            event_payload = dict(payload or {})
            if message_role:
                if message_role not in ("user", "system"):
                    raise ValueError(f"invalid message role: {message_role}")
                event_id = _new_id("ev")
                message_id = _new_id("msg")
                event_payload.setdefault("message_id", message_id)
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
                        json.dumps(event_payload, ensure_ascii=False),
                        status,
                        now,
                        now,
                        now,
                    ),
                )
                tx.execute(
                    "INSERT INTO messages"
                    " (id, thread_id, role, author, content, channel, event_id, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        message_id,
                        thread_id,
                        message_role,
                        actor[:200],
                        text[:16000],
                        source[:64],
                        event_id,
                        now,
                    ),
                )
                tx.execute(
                    "UPDATE threads SET last_message_at = ?, updated_at = ? WHERE id = ?",
                    (now, now, thread_id),
                )
                row = tx.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
                message = tx.execute(
                    "SELECT * FROM messages WHERE id = ?", (message_id,)
                ).fetchone()
                return self._event(row), self._message(message), True
            event_id = self._insert_event_tx(
                tx,
                source=source,
                external_id=external_id,
                event_type=event_type,
                thread_id=thread_id,
                actor=actor,
                text=text,
                payload=event_payload,
                status=status,
                now=now,
            )
            row = tx.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return self._event(row), None, True

    def enqueue_action_failure_notice(
        self,
        *,
        turn_id: str,
        thread_id: str,
        failures: list[dict[str, Any]],
        successes: list[dict[str, Any]] | None = None,
    ) -> str | None:
        """Queue one system notice when Router actions failed, so the client is never misled."""
        if not failures or not thread_id:
            return None
        now = time.time()
        external = f"action-failed:{turn_id}"
        applied = [
            f"{item.get('action') or 'action'} {item.get('work_code') or ''}"
            f"{(' (' + str(item.get('project'))) + ')' if item.get('project') else ''}".strip()
            for item in (successes or [])[:5]
        ]
        summary = "; ".join(
            f"{item.get('action') or 'action'}: {str(item.get('error') or 'failed')[:200]}"
            for item in failures[:5]
        )[:600]
        applied_text = (" Already applied: " + "; ".join(applied)[:400] + ".") if applied else ""
        text = (
            f"One or more manager actions failed and were not applied ({summary})."
            f"{applied_text} Your previous reply was withheld. Tell the client plainly and "
            "separately what succeeded and what did not; correct failed items if safe, and "
            "never claim a failed action succeeded."
        )
        payload = {"turn_id": turn_id, "failures": failures[:5], "successes": (successes or [])[:5]}
        with self.tx() as tx:
            existing = tx.execute(
                "SELECT id FROM events WHERE source = 'system' AND external_id = ?",
                (external,),
            ).fetchone()
            if existing is not None:
                return None
            notice_id = _new_id("ev")
            tx.execute(
                "INSERT INTO events"
                " (id, source, external_id, type, thread_id, actor, text, payload,"
                "  status, attempts, available_at, batch_id, created_at, updated_at)"
                " VALUES (?, 'system', ?, 'notice', ?, 'system', ?, ?, 'pending', 0, ?, '', ?, ?)",
                (
                    notice_id,
                    external,
                    thread_id,
                    text,
                    json.dumps(payload, ensure_ascii=False),
                    now,
                    now,
                    now,
                ),
            )
            self._insert_message_tx(
                tx,
                thread_id=thread_id,
                role="system",
                content=(
                    "这些文件已有任务在处理，已拦下重复派工。"
                    if any("same_files_in_progress" in str(f.get("error")) for f in failures)
                    else "部分操作未能执行，详情可在调度记录中查看。"
                ),
                author="system",
                channel="system",
                event_id=notice_id,
                now=now,
            )
        return notice_id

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
            event_id = self._insert_event_tx(
                tx,
                source=source,
                external_id=external_id,
                event_type=event_type,
                thread_id=thread_id,
                actor=actor,
                text=text,
                payload=payload,
                status=status,
                now=now,
            )
            row = tx.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return self._event(row), True

    def get_event(self, event_id: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return self._event(row) if row is not None else None

    def recent_events(self, *, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM events ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (models.bounded_limit(limit, 50, 200),),
        ).fetchall()
        return [self._event(row) for row in rows]

    def pending_event_count(self, thread_id: str = "") -> int:
        if thread_id:
            row = self._conn.execute(
                "SELECT COUNT(*) AS total FROM events WHERE thread_id = ? AND status = 'pending'",
                (thread_id,),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) AS total FROM events WHERE status = 'pending'"
            ).fetchone()
        return int(row["total"])

    def pending_tick_count(self, thread_id: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS total FROM events WHERE thread_id = ? AND type = ?"
            " AND status IN ('pending', 'processing')",
            (thread_id, models.EVENT_TICK),
        ).fetchone()
        return int(row["total"])

    def failed_event_count(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS total FROM events WHERE status = 'failed'"
        ).fetchone()
        return int(row["total"])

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
            # An implicit action (e.g. create_session) belongs to one conversation.
            # Keep the oldest ready thread and leave the others pending for later turns.
            thread_id = rows[0]["thread_id"]
            event_ids = []
            for row in rows:
                if row["thread_id"] != thread_id:
                    continue
                # Isolate retries: their previous turn may already have created work.
                if row["attempts"] and not event_ids:
                    event_ids.append(str(row["id"]))
                    break
                if row["attempts"]:
                    break
                # A decision or restricted request owns its turn. Never widen
                # its authority by batching with an ordinary request.
                if row["type"] == models.EVENT_MESSAGE:
                    message = self._event(row)
                    if models.plan_answer(message):
                        event_ids = [str(row["id"])]
                        break
                    if models.request_mode(message) != "auto":
                        if not event_ids:
                            event_ids.append(str(row["id"]))
                        break
                event_ids.append(str(row["id"]))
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
                    f"DELETE FROM agent_meta WHERE key IN ({marks})",
                    tuple("dispatch:" + event_id for event_id in event_ids),
                )
            tx.execute(
                "UPDATE turns SET status = 'done', prompt_tokens = ?,"
                " completion_tokens = ?, finished_at = ? WHERE id = ?",
                (int(prompt_tokens), int(completion_tokens), now, turn_id),
            )

    def fail_turn(self, turn_id: str, event_ids: list[str], error: str) -> dict[str, Any]:
        now = time.time()
        failed: list[str] = []
        notices: list[str] = []
        with self.tx() as tx:
            for event_id in event_ids:
                row = tx.execute(
                    "SELECT * FROM events WHERE id = ? AND status = 'processing'", (event_id,)
                ).fetchone()
                if row is None:
                    continue
                attempts = int(row["attempts"])
                if row["type"] != models.EVENT_NOTICE and attempts >= models.MAX_EVENT_ATTEMPTS:
                    tx.execute(
                        "UPDATE events SET status = 'failed', batch_id = '', updated_at = ?"
                        " WHERE id = ?",
                        (now, event_id),
                    )
                    failed.append(event_id)
                    self._decision_tx(
                        tx,
                        actor="system",
                        action="event_failed",
                        args={"event_id": event_id, "type": str(row["type"]), "attempts": attempts},
                        result={"ok": False, "error": error[:500]},
                        event_id=event_id,
                        now=now,
                    )
                    if models.request_mode(self._event(row)) != "auto":
                        # A failed restricted request must not be replanned as an
                        # unrestricted notice. An explicit retry keeps its scope.
                        self._insert_message_tx(
                            tx, thread_id=str(row["thread_id"]), role="system", channel="system",
                            content="这次请求未能完成，未派工。可在运行记录中按原处理方式重试。",
                            author="system", event_id=event_id, now=now,
                        )
                        continue
                    notice_external = f"event-failed:{event_id}"
                    existing = tx.execute(
                        "SELECT id FROM events WHERE source = 'system' AND external_id = ?",
                        (notice_external,),
                    ).fetchone()
                    if existing is None:
                        notice_text = (
                            f"An event could not be processed after {attempts} attempts and was"
                            f" marked failed ({error[:200]}). Tell the client plainly and suggest"
                            " the next step; an operator can retry it from the activity view."
                        )
                        notice_id = _new_id("ev")
                        payload = {"failed_event_id": event_id, "error": error[:500]}
                        tx.execute(
                            "INSERT INTO events"
                            " (id, source, external_id, type, thread_id, actor, text, payload,"
                            "  status, attempts, available_at, batch_id, created_at, updated_at)"
                            " VALUES (?, 'system', ?, 'notice', ?, 'system', ?, ?, 'pending', 0, ?, '', ?, ?)",
                            (
                                notice_id,
                                notice_external,
                                str(row["thread_id"]),
                                notice_text,
                                json.dumps(payload, ensure_ascii=False),
                                now,
                                now,
                                now,
                            ),
                        )
                        self._insert_message_tx(
                            tx,
                            thread_id=str(row["thread_id"]),
                            role="system",
                            content=notice_text,
                            author="system",
                            channel="system",
                            event_id=notice_id,
                            now=now,
                        )
                        notices.append(notice_id)
                else:
                    backoff = min(60.0, float(2 ** min(attempts, 5)))
                    tx.execute(
                        "UPDATE events SET status = 'pending', batch_id = '',"
                        " available_at = ?, updated_at = ? WHERE id = ?",
                        (now + backoff, now, event_id),
                    )
            tx.execute(
                "UPDATE turns SET status = 'failed', error = ?, finished_at = ? WHERE id = ?",
                (error[:1000], now, turn_id),
            )
        return {"failed": failed, "notices": notices}

    def _insert_message_tx(
        self,
        tx: sqlite3.Connection,
        *,
        thread_id: str,
        role: str,
        content: str,
        author: str = "",
        channel: str = "",
        event_id: str = "",
        now: float,
    ) -> str:
        message_id = _new_id("msg")
        tx.execute(
            "INSERT INTO messages"
            " (id, thread_id, role, author, content, channel, event_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (message_id, thread_id, role, author[:200], content[:16000], channel[:64], event_id, now),
        )
        tx.execute(
            "UPDATE threads SET last_message_at = ?, updated_at = ? WHERE id = ?",
            (now, now, thread_id),
        )
        return message_id

    def retry_event(self, event_id: str, actor: str = "operator") -> dict[str, Any]:
        now = time.time()
        with self.tx() as tx:
            row = tx.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
            if row is None:
                raise ValueError("event_not_found")
            if str(row["status"]) != "failed":
                raise ConflictError(f"event_not_failed:{row['status']}")
            tx.execute(
                "UPDATE events SET status = 'pending', attempts = 0, available_at = ?,"
                " batch_id = '', updated_at = ? WHERE id = ?",
                (now, now, event_id),
            )
            tx.execute(
                "UPDATE events SET status = 'ignored', updated_at = ?"
                " WHERE source = 'system' AND external_id = ? AND status = 'pending'",
                (now, f"event-failed:{event_id}"),
            )
            self._decision_tx(
                tx,
                actor=actor,
                action="event_retried",
                args={"event_id": event_id},
                result={"ok": True},
                event_id=event_id,
                now=now,
            )
            updated = tx.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return self._event(updated)

    def requeue_processing_events(self) -> int:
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

    def mark_event_status(self, event_id: str, status: str) -> None:
        if status not in models.EVENT_STATUSES:
            raise ValueError(f"invalid event status: {status}")
        now = time.time()
        with self.tx() as tx:
            tx.execute(
                "UPDATE events SET status = ?, batch_id = '', processed_at = ?, updated_at = ?"
                " WHERE id = ?",
                (
                    status,
                    now if status in (models.EVENT_DONE, models.EVENT_IGNORED) else None,
                    now,
                    event_id,
                ),
            )

    # ---------------- works ----------------

    def create_work(
        self,
        *,
        session_id: str,
        thread_id: str = "",
        title: str,
        summary: str = "",
        acceptance: list[str] | None = None,
        scope: dict[str, Any] | None = None,
        plan_first: bool = False,
        origin_event_id: str = "",
        dispatch: bool = False,
        remaining: list[dict] | None = None,
        project: str = "",
        repository: str = "",
        plan_approval: str = "router",
    ) -> dict[str, Any]:
        clean_title = " ".join(str(title or "").split())[:200]
        clean_project = str(project or "").strip()[:64]
        clean_repository = str(repository or "").strip()[:200]
        approver = str(plan_approval or "router").strip().lower()
        if approver not in ("human", "router"):
            raise ValueError("invalid plan approval")
        if not clean_title:
            raise ValueError("work title is required")
        now = time.time()
        with self.tx() as tx:
            if tx.execute(
                "SELECT 1 FROM project_sessions WHERE id = ?", (session_id,)
            ).fetchone() is None:
                raise ValueError("session_not_found")
            if thread_id and tx.execute(
                "SELECT 1 FROM threads WHERE id = ?", (thread_id,)
            ).fetchone() is None:
                raise ValueError("thread_not_found")
            for _ in range(8):
                code = "W-" + uuid.uuid4().hex[:6].upper()
                if tx.execute("SELECT 1 FROM works WHERE code = ?", (code,)).fetchone() is None:
                    break
            else:
                raise RuntimeError("could not allocate work code")
            work_id = _new_id("wk")
            tx.execute(
                "INSERT INTO works"
                " (id, code, session_id, thread_id, title, summary, status, acceptance, scope,"
                "  plan_first, origin_event_id, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?)",
                (
                    work_id,
                    code,
                    session_id,
                    thread_id or None,
                    clean_title,
                    str(summary or "")[: models.MAX_SUMMARY_CHARS],
                    json.dumps(models.clean_acceptance(acceptance), ensure_ascii=False),
                    json.dumps(models.clean_scope(scope), ensure_ascii=False),
                    1 if plan_first else 0,
                    origin_event_id,
                    now,
                    now,
                ),
            )
            tx.execute(
                "INSERT INTO work_projects (work_id, project, repository, created_at)"
                " VALUES (?, ?, ?, ?)",
                (work_id, clean_project, clean_repository, now),
            )
            tx.execute(
                "INSERT INTO work_plan_approval (work_id, approver, created_at)"
                " VALUES (?, ?, ?)",
                (work_id, approver, now),
            )
            if origin_event_id and remaining is not None:
                # The work and the exact remaining fan-out share a commit. A crash
                # during goal comparison must not send the same request to a model again.
                checkpoint = {"work": work_id, "dispatch": dispatch, "remaining": remaining}
                tx.execute(
                    "INSERT OR REPLACE INTO agent_meta(key, value) VALUES (?, ?)",
                    ("dispatch:" + origin_event_id, json.dumps(checkpoint, ensure_ascii=False)),
                )
            row = tx.execute("SELECT * FROM works WHERE id = ?", (work_id,)).fetchone()
        return self._work(row, {work_id: (clean_project, clean_repository)}, {work_id: approver})

    def interrupted_dispatch(self, event_id: str) -> tuple[list[str], str, list[dict]] | None:
        """Find the last committed work. Never redispatch a run that already started."""
        rows = self._conn.execute(
            "SELECT id, code, status FROM works WHERE origin_event_id = ? ORDER BY rowid",
            (event_id,),
        ).fetchall()
        if not rows:
            return None
        checkpoint = self._conn.execute(
            "SELECT value FROM agent_meta WHERE key = ?", ("dispatch:" + event_id,),
        ).fetchone()
        # Corrections inherit origin_event_id for history, but only an original
        # create action owns the cursor for this request.
        saved = _json_object(checkpoint["value"]) if checkpoint else {}
        current = next((row for row in rows if row["id"] == saved.get("work")), None)
        resume = (
            current and saved.get("dispatch") and current["status"] == models.WORK_OPEN
            and not self.list_sessions(work_id=current["id"], limit=1)
        )
        pending = current["id"] if resume else ""
        return [row["code"] for row in rows], pending, saved.get("remaining", [])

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

    def thread_works(self, thread_id: str) -> list[dict[str, Any]]:
        """Compact trace index. Sharing a project alone does not link a task to a chat."""
        rows = self._conn.execute(
            """
            SELECT w.id, w.code, w.title, w.status, w.session_id, w.origin_event_id,
                   p.title AS project_title, p.code AS project_code,
                   COALESCE(wp.project, '') AS project,
                   COALESCE(wp.repository, '') AS repository,
                   ws.id AS run_id, ws.status AS run_status, ws.updated_at
            FROM works w
            JOIN project_sessions p ON p.id = w.session_id
            LEFT JOIN work_projects wp ON wp.work_id = w.id
            LEFT JOIN worker_sessions ws ON ws.work_id = w.id
            WHERE w.thread_id = ? OR w.id IN (
                SELECT r.work_id FROM subscriptions s
                JOIN worker_sessions r ON r.id = s.session_id
                JOIN thread_sessions t ON t.thread_id = s.thread_id
                WHERE s.thread_id = ? AND s.status = 'active' AND t.session_id = w.session_id
                AND r.status IN ('active', 'waiting', 'submitted')
            )
            ORDER BY w.updated_at DESC, w.rowid DESC, ws.created_at, ws.rowid
            """,
            (thread_id, thread_id),
        )
        works: dict[str, dict[str, Any]] = {}
        for row in rows:
            if row["id"] not in works:
                works[row["id"]] = {
                    **{key: row[key] for key in (
                        "id", "code", "title", "status", "session_id", "origin_event_id",
                        "project_title", "project_code", "project", "repository",
                    )},
                    "runs": [],
                }
            if row["run_id"]:
                works[row["id"]]["runs"].append({
                    "id": row["run_id"], "status": row["run_status"], "updated_at": row["updated_at"]
                })
        linked = list(works.values())
        self.attach_previews(linked)
        return linked

    def list_works(
        self,
        *,
        limit: int = 50,
        statuses: list[str] | None = None,
        session_id: str = "",
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if statuses:
            clauses.append("status IN (" + ",".join("?" for _ in statuses) + ")")
            params.extend(statuses)
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(models.bounded_limit(limit, 50, 200))
        rows = self._conn.execute(
            "SELECT * FROM works" + where + " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
            params,
        ).fetchall()
        return self._work_list(rows)

    def queued_works(
        self, *, limit: int = 50, projects: tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        """Apply capacity before pagination so a saturated project cannot hide other queues."""
        sql = "SELECT w.* FROM works w"
        if projects is not None:
            if not projects:
                return []
            sql += " LEFT JOIN work_projects p ON p.work_id = w.id"
        sql += " WHERE w.status = 'queued'"
        if projects:
            sql += " AND COALESCE(p.project, '') IN (" + ",".join("?" for _ in projects) + ")"
        rows = self._conn.execute(
            sql + " ORDER BY w.updated_at ASC, w.rowid ASC LIMIT ?",
            (*(projects or ()), models.bounded_limit(limit, 50, 100)),
        ).fetchall()
        return self._work_list(rows)

    def _peer_snapshot(
        self, targets: list[dict[str, Any]], *, include_open: bool = False,
    ) -> tuple[list[sqlite3.Row], dict[tuple[str, str], dict]]:
        """Share live candidates and their latest pairwise evidence across visible cards."""
        projects = {str(t.get("project") or "") for t in targets}
        repositories = {str(t.get("repository") or "").lower() for t in targets} - {""}
        predicates = ["p.project IN (" + ",".join("?" for _ in projects) + ")"]
        if repositories:
            predicates.append("LOWER(p.repository) IN (" + ",".join("?" for _ in repositories) + ")")
        rows = self._conn.execute(
            "SELECT w.id, w.code, w.title, w.status, w.updated_at, w.scope, w.summary,"
            " w.acceptance, s.changed_files, p.project, p.repository"
            " FROM works w JOIN work_projects p ON p.work_id = w.id"
            " LEFT JOIN submissions s ON s.work_id = w.id AND s.status = 'pending'"
            " WHERE (w.status IN ('active','waiting','review','queued')"
            + (" OR w.status = 'open'" if include_open else "")
            + ") AND (" + " OR ".join(predicates) + ") ORDER BY w.updated_at DESC, w.rowid DESC",
            (*projects, *repositories),
        ).fetchall()
        subjects = {t["id"] for t in targets}
        ids = subjects.union(row["id"] for row in rows)
        if len(ids) < 2:
            return [], {}
        # Rules are immutable: a correction has a new work ID. Reuse a comparison
        # in either direction, but only while the other work is still live.
        marks = ",".join("?" for _ in ids)
        checks = {}
        for decision in self._conn.execute(
            "SELECT work_id, result FROM decisions WHERE action = 'compare_goals' AND actor = 'system'"
            f" AND work_id IN ({marks}) ORDER BY created_at, rowid", tuple(ids),
        ):
            source = decision["work_id"]
            for other, check in _json_object(decision["result"]).get("checks", {}).items():
                if source in subjects and other in ids:
                    checks[source, other] = check
                if other in subjects:
                    if "current" in check and "peer" in check:
                        check = {**check, "current": check["peer"], "peer": check["current"]}
                    checks[other, source] = check
        return rows, checks

    def repository_peers(self, work: dict[str, Any], *, include_open: bool = False) -> list[dict[str, Any]]:
        """Private comparison inputs for this target across chats, goals and aliases."""
        if work["status"] in (models.WORK_DONE, models.WORK_CANCELLED):
            return []
        return self._peers_for(work, *self._peer_snapshot([work], include_open=include_open))

    def _peers_for(
        self, work: dict[str, Any], rows: list[sqlite3.Row], checks: dict[tuple[str, str], dict],
    ) -> list[dict[str, Any]]:
        repository = str(work.get("repository") or "").lower()
        project = str(work.get("project") or "")
        pending = self.pending_submission_for_work(work["id"]) if work["status"] == models.WORK_REVIEW else None
        peers = []
        for row in rows:
            if row["id"] == work["id"]:
                continue
            if repository and row["repository"]:
                if repository != row["repository"].lower():
                    continue
            elif project != row["project"]:
                continue
            scope = _json_object(row["scope"])
            if row["status"] == models.WORK_OPEN and not (scope and work["scope"]):
                continue
            shared = models.scope_intersection(
                work["scope"], scope, changed_first=pending and pending["changed_files"],
                changed_second=_json_list(row["changed_files"]),
            )
            peers.append({
                **{k: row[k] for k in ("id", "code", "title", "status", "updated_at", "summary")},
                "acceptance": _json_list(row["acceptance"]), "shared": shared,
                "check": checks.get((work["id"], row["id"])) if row["status"] != models.WORK_OPEN else None,
            })
        return peers

    def overlapping_works(self, work: dict[str, Any], *, include_open: bool = False) -> list[dict[str, Any]]:
        """Expose scope and intent warnings without exposing other chats' briefs."""
        return self._overlaps(work, self.repository_peers(work, include_open=include_open))

    @staticmethod
    def _overlaps(work: dict[str, Any], peers: list[dict[str, Any]]) -> list[dict[str, Any]]:
        overlaps = []
        for peer in peers:
            check = peer["check"] or {}
            reason = models.goal_reason(work, peer, check)
            if peer["shared"] is None and not reason:
                continue
            item = {k: peer[k] for k in ("id", "code", "title", "status", "updated_at")}
            if peer["shared"]:
                item["files"] = peer["shared"][:10]
            if reason:
                item.update(kind=check["kind"], reason=reason)
            overlaps.append(item)
        return sorted(overlaps, key=lambda item: (not item.get("files"), not item.get("reason")))

    def requires_plan_choice(self, work_id: str) -> bool:
        """A collision still needs an explicit choice after its counterpart closes."""
        return self._conn.execute(
            "SELECT 1 FROM decisions WHERE work_id = ? AND actor = 'system'"
            " AND action = 'require_plan_choice' LIMIT 1", (work_id,),
        ).fetchone() is not None

    def require_human_plan(self, work_id: str) -> None:
        """Make a collision decision durable before launching the worker."""
        with self.tx() as tx:
            tx.execute("UPDATE works SET plan_first = 1, updated_at = ? WHERE id = ?", (time.time(), work_id))
            tx.execute(
                "INSERT OR IGNORE INTO work_plan_approval (work_id, approver, created_at)"
                " VALUES (?, 'human', ?)", (work_id, time.time()),
            )
            tx.execute("UPDATE work_plan_approval SET approver = 'human' WHERE work_id = ?", (work_id,))
            self._decision_tx(tx, actor="system", action="require_plan_choice", work_id=work_id)

    def search_works(
        self, query: str, *, status: str = "", session_id: str = "", limit: int = 5
    ) -> list[dict[str, Any]]:
        terms = [" ".join(part.split()) for part in str(query or "").split() if part.strip()][:8]
        if status and status not in models.WORK_STATUSES:
            raise ValueError(f"invalid work status: {status}")
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        for term in terms:
            escaped = term.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_")
            clauses.append(
                "lower(CONCAT(code, ' ', title, ' ', summary, ' ', acceptance,"
                " ' ', scope)) LIKE ? ESCAPE '!'"
            )
            params.append(f"%{escaped}%")
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(models.bounded_limit(limit, 5, 20))
        rows = self._conn.execute(
            "SELECT * FROM works" + where + " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
            params,
        ).fetchall()
        return self._work_list(rows)

    def search_threads(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        terms = [" ".join(part.split()) for part in str(query or "").split() if part.strip()][:8]
        if not terms:
            return []
        clauses: list[str] = []
        params: list[Any] = []
        for term in terms:
            escaped = term.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_")
            clauses.append("lower(CONCAT(title, ' ', summary)) LIKE ? ESCAPE '!'")
            params.append(f"%{escaped}%")
        params.append(models.bounded_limit(limit, 5, 20))
        rows = self._conn.execute(
            "SELECT * FROM threads WHERE " + " AND ".join(clauses) +
            " ORDER BY last_message_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._thread(row) for row in rows]

    def work_counts(self) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT status, COUNT(*) AS total FROM works GROUP BY status"
        ).fetchall()
        return {str(row["status"]): int(row["total"]) for row in rows}

    def count_queued_works(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS total FROM works WHERE status = 'queued'"
        ).fetchone()
        return int(row["total"])

    def works_in_session(
        self, session_id: str, *, active_only: bool = False, limit: int = 100
    ) -> list[dict[str, Any]]:
        if active_only:
            rows = self._conn.execute(
                "SELECT * FROM works WHERE session_id = ? AND status IN ('queued','active','waiting','review')"
                " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                (session_id, models.bounded_limit(limit, 50, 200)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM works WHERE session_id = ? ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                (session_id, models.bounded_limit(limit, 50, 200)),
            ).fetchall()
        return self._work_list(rows)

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

    def update_work_rules(
        self,
        work_id: str,
        *,
        title: str,
        summary: str,
        acceptance: list[str],
        scope: dict[str, list[str]],
    ) -> dict[str, Any] | None:
        """Amend an open work item's rules in place; closed works are never rewritten."""
        now = time.time()
        with self.tx() as tx:
            tx.execute(
                "UPDATE works SET title = ?, summary = ?, acceptance = ?, scope = ?, updated_at = ?"
                " WHERE id = ? AND status NOT IN ('done', 'cancelled')",
                (
                    title,
                    summary,
                    json.dumps(acceptance, ensure_ascii=False),
                    json.dumps(scope, ensure_ascii=False),
                    now,
                    work_id,
                ),
            )
            row = tx.execute("SELECT * FROM works WHERE id = ?", (work_id,)).fetchone()
        return self._work(row) if row is not None else None

    # ---------------- worker sessions, subscriptions, inbox ----------------

    def start_session(self, work_id: str) -> dict[str, Any]:
        now = time.time()
        with self.tx() as tx:
            work = tx.execute("SELECT * FROM works WHERE id = ?", (work_id,)).fetchone()
            if work is None:
                raise ValueError("work_not_found")
            status = str(work["status"])
            if status not in (models.WORK_OPEN, models.WORK_QUEUED):
                raise ConflictError(f"work_not_open:{status}")
            if tx.execute(
                "SELECT 1 FROM worker_sessions WHERE work_id = ?"
                " AND status IN ('active', 'waiting', 'submitted')",
                (work_id,),
            ).fetchone() is not None:
                raise ConflictError("work_already_has_session")
            session_id = _new_id("ws")
            tx.execute(
                "INSERT INTO worker_sessions (id, work_id, status, created_at, updated_at)"
                " VALUES (?, ?, 'active', ?, ?)",
                (session_id, work_id, now, now),
            )
            cursor = tx.execute(
                "UPDATE works SET status = 'active', updated_at = ?"
                " WHERE id = ? AND status IN ('open', 'queued')",
                (now, work_id),
            )
            if cursor.rowcount != 1:
                raise ConflictError("work_not_open")
            row = tx.execute(
                "SELECT * FROM worker_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return self._session(row)

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM worker_sessions WHERE id = ?", (session_id,)
        ).fetchone()
        return self._session(row) if row is not None else None

    def live_session_for_work(self, work_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM worker_sessions WHERE work_id = ?"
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
        limit: int | None = 50,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if work_id:
            clauses.append("work_id = ?")
            params.append(work_id)
        if statuses:
            clauses.append("status IN (" + ",".join("?" for _ in statuses) + ")")
            params.extend(statuses)
        # Restart recovery and work history must not be truncated by UI page limits.
        no_limit = limit is None
        if not no_limit:
            params.append(models.bounded_limit(limit, 50, 500))
        rows = self._conn.execute(
            "SELECT * FROM worker_sessions"
            + (" WHERE " + " AND ".join(clauses) if clauses else "")
            + " ORDER BY created_at DESC, rowid DESC"
            + ("" if no_limit else " LIMIT ?"),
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
        return self._set_status("worker_sessions", session_id, to_state, from_states)

    def subscribe(self, thread_id: str, session_id: str) -> dict[str, Any] | None:
        now = time.time()
        with self.tx() as tx:
            existing = tx.execute(
                "SELECT * FROM subscriptions WHERE thread_id = ? AND session_id = ? AND status = 'active'",
                (thread_id, session_id),
            ).fetchone()
            if existing is not None:
                return dict(existing)
            sub_id = _new_id("sub")
            tx.execute(
                "INSERT INTO subscriptions (id, thread_id, session_id, status, created_at, updated_at)"
                " VALUES (?, ?, ?, 'active', ?, ?)",
                (sub_id, thread_id, session_id, now, now),
            )
            row = tx.execute("SELECT * FROM subscriptions WHERE id = ?", (sub_id,)).fetchone()
        return dict(row)

    def release_subscriptions(self, session_id: str) -> int:
        now = time.time()
        with self.tx() as tx:
            cursor = tx.execute(
                "UPDATE subscriptions SET status = 'released', updated_at = ?"
                " WHERE session_id = ? AND status = 'active'",
                (now, session_id),
            )
        return cursor.rowcount

    def release_subscription(self, session_id: str, thread_id: str) -> int:
        now = time.time()
        with self.tx() as tx:
            cursor = tx.execute(
                "UPDATE subscriptions SET status = 'released', updated_at = ?"
                " WHERE session_id = ? AND thread_id = ? AND status = 'active'",
                (now, session_id, thread_id),
            )
        return cursor.rowcount

    def active_subscriptions_for_thread(self, thread_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT s.id AS subscription_id, s.session_id, s.thread_id, ws.work_id,"
            " ws.status AS session_status, w.code AS work_code"
            " FROM subscriptions AS s"
            " JOIN worker_sessions AS ws ON ws.id = s.session_id"
            " JOIN works AS w ON w.id = ws.work_id"
            " WHERE s.thread_id = ? AND s.status = 'active' AND w.thread_id = s.thread_id"
            " AND ws.status IN ('active', 'waiting', 'submitted')"
            " ORDER BY s.created_at ASC",
            (thread_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_subscriptions(self, session_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM subscriptions WHERE session_id = ? ORDER BY created_at ASC",
            (session_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def enqueue_inbox(
        self,
        session_id: str,
        text: str,
        *,
        kind: str = "steer",
        source_event_id: str = "",
    ) -> dict[str, Any]:
        if kind not in ("steer", "direct"):
            raise ValueError(f"invalid inbox kind: {kind}")
        now = time.time()
        inbox_id = _new_id("inb")
        with self.tx() as tx:
            if tx.execute(
                "SELECT 1 FROM worker_sessions WHERE id = ?", (session_id,)
            ).fetchone() is None:
                raise ValueError("session_not_found")
            tx.execute(
                "INSERT INTO session_inbox"
                " (id, session_id, source_event_id, kind, text, created_at, delivered_at)"
                " VALUES (?, ?, ?, ?, ?, ?, NULL)",
                (inbox_id, session_id, source_event_id, kind, str(text)[:4000], now),
            )
            row = tx.execute("SELECT * FROM session_inbox WHERE id = ?", (inbox_id,)).fetchone()
        return dict(row)

    def runnable_inboxes(self) -> list[str]:
        """An idle worker may have received input while its project was full."""
        return [row["session_id"] for row in self._conn.execute(
            "SELECT DISTINCT i.session_id FROM session_inbox i"
            " JOIN worker_sessions s ON s.id = i.session_id"
            " WHERE i.delivered_at IS NULL AND s.status = 'active'"
        )]

    def followups_for_work(self, work_id: str) -> dict[str, Any]:
        """Bounded delivery receipt for the current worker, never a completion claim."""
        row = self._conn.execute(
            "SELECT i.text, i.created_at, i.delivered_at,"
            " count(*) OVER () AS total, count(*) OVER () - count(i.delivered_at) OVER () AS pending"
            " FROM session_inbox i JOIN worker_sessions s ON s.id = i.session_id"
            " WHERE s.work_id = ? AND s.status IN ('active', 'waiting', 'submitted')"
            " ORDER BY i.created_at DESC, i.rowid DESC LIMIT 1",
            (work_id,),
        ).fetchone()
        if row is None:
            return {}
        return {
            "total": row["total"],
            "pending": row["pending"],
            "latest": redact.redact_text(row["text"])[:240],
            "created_at": row["created_at"],
            "delivered_at": row["delivered_at"],
        }

    def due_previews(self, now: float) -> list[str]:
        rows = self._conn.execute(
            "SELECT key, value FROM agent_meta WHERE key LIKE 'delivery:%'"
        ).fetchall()
        due: list[str] = []
        ready_states = {"ready", "expiring", "expire_failed"}
        for row in rows:
            data = _json_object(row["value"])
            if str(data.get("state") or "") not in ready_states:
                continue
            expires_at = data.get("expires_at")
            if expires_at is None:
                continue
            try:
                expires = float(expires_at)
            except (TypeError, ValueError):
                continue
            if expires <= now:
                due.append(str(row["key"])[9:])
        return due

    def delivery_state(self, sid: str) -> dict | None:
        row = self._conn.execute(
            "SELECT value FROM agent_meta WHERE key = ?", ("delivery:" + sid,)
        ).fetchone()
        return _json_object(row["value"]) if row else None

    def delivery_records(self) -> list[dict[str, Any]]:
        """Every stored preview state paired with its submission id."""
        rows = self._conn.execute(
            "SELECT key, value FROM agent_meta WHERE key LIKE 'delivery:%'"
        ).fetchall()
        records = []
        for row in rows:
            records.append({
                **_json_object(row["value"]),
                "submission_id": str(row["key"])[9:],
            })
        return records

    def attach_previews(self, works: list[dict[str, Any]]) -> None:
        """Project the pending version onto already-scoped conversation/Router rows.

        Never share provider URLs, reviewer identities or adapter configuration here.
        Read each batch in one query even for conversations spanning many projects.
        """
        pending = {w["id"]: w for w in works if w["status"] == models.WORK_REVIEW}
        ids = list(pending)
        for start in range(0, len(ids), 400):
            batch = ids[start:start + 400]
            rows = self._conn.execute(
                "SELECT s.work_id, s.id, s.head_sha, m.value FROM submissions s"
                " JOIN agent_meta m ON m.key = CONCAT('delivery:', s.id)"
                " WHERE s.status = 'pending' AND s.work_id IN ("
                + ",".join("?" for _ in batch) + ")",
                tuple(batch),
            )
            for row in rows:
                data = _json_object(row["value"])
                if (data.get("submission_id") != row["id"]
                        or data.get("head_sha") != row["head_sha"]):
                    continue
                state = data.get("state")
                if state not in ("preparing", "ready", "preview_failed", "expired", "expiring",
                                 "expire_failed"):
                    continue
                if state == "ready" and models.preview_expired(data):
                    state = "expired"
                summary = {"state": state, "submission_id": row["id"], "head_sha": row["head_sha"]}
                if state == "preview_failed" and data.get("reason"):
                    summary["reason"] = str(data["reason"])[:300]
                if state == "ready" and "expires_at" in data:
                    summary["expires_at"] = data["expires_at"]
                pending[row["work_id"]]["preview"] = summary

    def save_delivery(self, sub: dict, actor: str, data: dict) -> None:
        with self.tx() as tx:
            tx.execute(
                "INSERT OR REPLACE INTO agent_meta(key, value) VALUES (?, ?)",
                ("delivery:" + sub["id"], json.dumps(data)),
            )
            self._decision_tx(
                tx, actor=actor, action="delivery", work_id=sub["work_id"],
                session_id=sub["session_id"], args={"submission_id": sub["id"]},
                result={k: data[k] for k in ("state", "head_sha", "target_sha") if k in data},
            )

    def case_plan(self, key: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT value FROM agent_meta WHERE key = ?", (key,)).fetchone()
        return _json_object(row["value"]) if row else None

    def freeze_case_plan(self, key: str, plan: dict, work: str, session: str, name: str) -> None:
        # Keep the input/expected pairs out of the worker brief and Router context.
        with self.tx() as tx:
            inserted = tx.execute(
                "INSERT OR IGNORE INTO agent_meta(key, value) VALUES (?, ?)",
                (key, json.dumps(plan, ensure_ascii=False)),
            )
            if inserted.rowcount:
                self._decision_tx(
                    tx, actor="reviewer", action="case_plan", work_id=work, session_id=session,
                    args={"name": name}, result={
                        "ok": "error" not in plan and len(plan["cases"]) >= 3, "count": len(plan["cases"]),
                        "disputed": len(plan["disputed"]),
                        "source": plan.get("source", "model"),
                        "corrected": len(plan.get("corrected", [])),
                        "skipped": plan.get("skipped", 0),
                    },
                )

    def integration_request(self, session_id: str) -> tuple[str, str] | None:
        """Closing a superseded preview replaces its state, but retains the delivery audit."""
        rows = self._conn.execute(
            "SELECT result FROM decisions WHERE session_id = ? AND action = 'delivery'"
            " ORDER BY created_at DESC, rowid DESC", (session_id,),
        )
        for row in rows:
            result = _json_object(row["result"])
            if result.get("state") in ("stale", "conflict"):
                return result["target_sha"], result["head_sha"]
        return None

    def acceptance_request(self, work: models.WorkSnapshot) -> str:
        """Use the full request only if it belongs to this target alone."""
        if not work.origin_event_id:
            return ""
        row = self._conn.execute(
            "SELECT e.text, m.value AS checkpoint FROM events e"
            " LEFT JOIN agent_meta m ON m.key = ? WHERE e.id = ? AND e.type = ?"
            " AND NOT EXISTS (SELECT 1 FROM works w JOIN work_projects p ON p.work_id = w.id"
            " WHERE w.origin_event_id = e.id AND p.project <> ?)",
            ("dispatch:" + work.origin_event_id, work.origin_event_id, models.EVENT_MESSAGE, work.project),
        ).fetchone()
        # The first worker can start preparing cases while the Router is still
        # dispatching siblings. The existing crash-recovery cursor covers that gap.
        if not row or _json_object(row["checkpoint"]).get("remaining"):
            return ""
        return str(row["text"])

    def acceptance_updates(self, session_id: str) -> list[str]:
        rows = self._conn.execute(
            "SELECT coalesce(nullif(e.text, ''), i.text) AS text, i.created_at AS at FROM session_inbox i"
            " LEFT JOIN events e ON e.id = i.source_event_id AND e.type = 'message'"
            " WHERE i.session_id = ? AND i.delivered_at IS NOT NULL"
            " UNION ALL SELECT decision_note, decided_at AS at FROM reports"
            " WHERE session_id = ? AND kind = 'plan' AND decision = 'request_changes'"
            " AND decision_note <> ''"
            " UNION ALL SELECT review_note, reviewed_at AS at FROM submissions"
            " WHERE session_id = ? AND status = 'revising' ORDER BY at DESC LIMIT 33",
            (session_id, session_id, session_id),
        )
        # Keep the newest corrections if the acceptance budget is exhausted.
        return [row["text"] for row in reversed(list(rows))]

    def repair_suites(self, session_id: str, *, pending_only: bool = False) -> list[dict]:
        """A repair that removes a changed path must still face its original tests."""
        row = self._conn.execute(
            "SELECT action, result FROM decisions WHERE session_id = ?"
            " AND (action = 'acceptance_repair' OR (? AND action = 'acceptance_review'))"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1", (session_id, pending_only),
        ).fetchone()
        if not row or row["action"] != "acceptance_repair":
            return []
        result = _json_object(row["result"])
        suites = result.get("independent", [])
        if pending_only and "quality" not in result:
            return [suite for suite in suites if suite.get("source") == "reference"]
        return suites

    def repair_heads(self, session_id: str) -> list[str]:
        rows = self._conn.execute(
            "SELECT args FROM decisions WHERE session_id = ? AND action = 'acceptance_repair'",
            (session_id,),
        )
        return [str(_json_object(row["args"]).get("head_sha", "")) for row in rows]

    def pending_inbox(self, session_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM session_inbox WHERE session_id = ? AND delivered_at IS NULL"
            " ORDER BY created_at ASC, rowid ASC",
            (session_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _consume_inbox_tx(tx: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
        rows = tx.execute(
            "SELECT * FROM session_inbox WHERE session_id = ? AND delivered_at IS NULL"
            " ORDER BY created_at ASC, rowid ASC",
            (session_id,),
        ).fetchall()
        if rows:
            ids = [str(row["id"]) for row in rows]
            marks = ",".join("?" for _ in ids)
            tx.execute(
                f"UPDATE session_inbox SET delivered_at = ? WHERE id IN ({marks})", (time.time(), *ids)
            )
        return [dict(row) for row in rows]

    def consume_inbox(self, session_id: str) -> list[dict[str, Any]]:
        with self.tx() as tx:
            return self._consume_inbox_tx(tx, session_id)

    def clear_inbox(self, session_id: str) -> int:
        with self.tx() as tx:
            cursor = tx.execute(
                "DELETE FROM session_inbox WHERE session_id = ? AND delivered_at IS NULL",
                (session_id,),
            )
        return cursor.rowcount

    # ---------------- reports and submissions ----------------

    def create_report(
        self,
        *,
        work_id: str,
        session_id: str,
        kind: str,
        summary: str,
        proposal: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if kind not in models.REPORT_KINDS:
            raise ValueError(f"invalid report kind: {kind}")
        clean_summary = " ".join(str(summary or "").split())[:1000]
        if not clean_summary:
            raise ValueError("report summary is required")
        now = time.time()
        with self.tx() as tx:
            session = tx.execute(
                "SELECT * FROM worker_sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if session is None:
                raise ValueError("session_not_found")
            if str(session["work_id"]) != work_id:
                raise ValueError("session_work_mismatch")
            if str(session["status"]) not in models.LIVE_SESSION_STATUSES:
                raise ConflictError(f"session_not_live:{session['status']}")
            work = tx.execute(
                "SELECT w.*, a.approver FROM works w LEFT JOIN work_plan_approval a"
                " ON a.work_id = w.id WHERE w.id = ?", (work_id,),
            ).fetchone()
            if work is None:
                raise ValueError("work_not_found")
            human_plan = kind == models.REPORT_PLAN and work["approver"] == "human"
            if kind == models.REPORT_PLAN:
                if tx.execute(
                    "SELECT 1 FROM reports WHERE work_id = ? AND kind = 'plan' AND status = 'open'",
                    (work_id,),
                ).fetchone() is not None:
                    raise ConflictError("plan_already_open")
                if str(session["status"]) != models.SESSION_ACTIVE:
                    raise ConflictError(f"session_not_active:{session['status']}")
                if str(work["status"]) != models.WORK_ACTIVE:
                    raise ConflictError(f"work_not_active:{work['status']}")
                tx.execute(
                    "UPDATE worker_sessions SET status = 'waiting', updated_at = ? WHERE id = ?",
                    (now, session_id),
                )
                tx.execute(
                    "UPDATE works SET status = 'waiting', updated_at = ? WHERE id = ?",
                    (now, work_id),
                )
            report_id = _new_id("rp")
            tx.execute(
                "INSERT INTO reports"
                " (id, work_id, session_id, kind, summary, proposal, status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?)",
                (
                    report_id,
                    work_id,
                    session_id,
                    kind,
                    clean_summary,
                    json.dumps(proposal or {}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            event_id = self._insert_event_tx(
                tx,
                source="worker",
                external_id=f"report:{report_id}",
                event_type="report",
                thread_id=str(work["thread_id"] or ""),
                actor=session_id,
                text=clean_summary,
                payload={
                    "report_id": report_id,
                    "work_id": work_id,
                    "work_code": str(work["code"]),
                    "session_id": session_id,
                    "kind": kind,
                },
                status=models.EVENT_DONE if human_plan else models.EVENT_PENDING,
                now=now,
            )
            # The live report already supplies its own decision card. A second
            # model turn could treat the worker's report as a request to approve.
            if human_plan and work["thread_id"]:
                self._insert_message_tx(
                    tx, thread_id=work["thread_id"], role="system", event_id=event_id,
                    content=f"{work['code']} · 方案已提交，请在方案卡或任务详情中确认。",
                    channel="system", author="system", now=now,
                )
            report = tx.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
            event_row = tx.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        return self._report(report), self._event(event_row)

    def get_report(self, report_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT r.*, w.code AS work_code, w.scope AS work_scope FROM reports AS r"
            " JOIN works AS w ON w.id = r.work_id WHERE r.id = ?",
            (report_id,),
        ).fetchone()
        return self._report(row) if row is not None else None

    def list_open_reports(self, *, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT r.*, w.code AS work_code, w.scope AS work_scope FROM reports AS r"
            " JOIN works AS w ON w.id = r.work_id"
            " WHERE r.status = 'open' ORDER BY r.created_at ASC, r.rowid ASC LIMIT ?",
            (models.bounded_limit(limit, 50, 200),),
        ).fetchall()
        return [self._report(row) for row in rows]

    def list_reports_for_work(self, work_id: str, *, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT r.*, w.code AS work_code, w.scope AS work_scope FROM reports AS r"
            " JOIN works AS w ON w.id = r.work_id"
            " WHERE r.work_id = ? ORDER BY r.created_at DESC, r.rowid DESC LIMIT ?",
            (work_id, models.bounded_limit(limit, 10, 50)),
        ).fetchall()
        return [self._report(row) for row in rows]

    @staticmethod
    def _transition_tx(
        tx: sqlite3.Connection, work_id: str, session_id: str, *,
        work_from: str, session_from: str, work_to: str, session_to: str, now: float,
    ) -> None:
        """Compare and move both subjects or roll back their decision as well."""
        changed = tx.execute(
            "UPDATE works SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
            (work_to, now, work_id, work_from),
        )
        if changed.rowcount != 1:
            raise ConflictError("work_state_changed")
        changed = tx.execute(
            "UPDATE worker_sessions SET status = ?, updated_at = ?"
            " WHERE id = ? AND work_id = ? AND status = ?",
            (session_to, now, session_id, work_id, session_from),
        )
        if changed.rowcount != 1:
            raise ConflictError("worker_state_changed")

    def stop_work(
        self, work_id: str, session_id: str, *, actor: str, note: str, failed: bool = False,
    ) -> None:
        """Close every outstanding decision in the same transaction as cancellation/failure."""
        now = time.time()
        with self.tx() as tx:
            work = tx.execute("SELECT status FROM works WHERE id = ?", (work_id,)).fetchone()
            if not work or work["status"] in (models.WORK_DONE, models.WORK_CANCELLED):
                raise ConflictError("work_already_closed")
            run = tx.execute(
                "SELECT id, status FROM worker_sessions WHERE work_id = ?"
                " AND status IN ('active','waiting','submitted')", (work_id,),
            ).fetchone()
            if (run["id"] if run else "") != session_id:
                raise ConflictError("worker_state_changed")
            if run:
                self._transition_tx(
                    tx, work_id, session_id, work_from=work["status"], session_from=run["status"],
                    work_to=models.WORK_OPEN if failed else models.WORK_CANCELLED,
                    session_to=models.SESSION_FAILED if failed else models.SESSION_RELEASED, now=now,
                )
            else:
                tx.execute("UPDATE works SET status = 'cancelled', updated_at = ? WHERE id = ?", (now, work_id))
            tx.execute(
                "UPDATE reports SET status = 'rejected', decision = 'reject', decision_note = ?,"
                " decided_by = ?, decided_at = ?, updated_at = ? WHERE work_id = ? AND status = 'open'",
                (note[:2000], actor[:200], now, now, work_id),
            )
            tx.execute(
                "UPDATE submissions SET status = 'rejected', reviewed_by = ?, review_note = ?,"
                " reviewed_at = ?, updated_at = ? WHERE work_id = ? AND status = 'pending'",
                (actor[:200], note[:2000], now, now, work_id),
            )

    def continue_queued(self, work_id: str, session_id: str) -> tuple[dict, dict, list[dict]]:
        """Claim a continuation using the original session and its durable verdict."""
        with self.tx() as tx:
            prior = tx.execute(
                "SELECT status FROM worker_sessions WHERE id = ? AND work_id = ?",
                (session_id, work_id),
            ).fetchone()
            if prior and prior["status"] == models.SESSION_WAITING:
                row = tx.execute(
                    "SELECT * FROM reports WHERE session_id = ? AND kind = 'plan'"
                    " ORDER BY created_at DESC, rowid DESC LIMIT 1", (session_id,),
                ).fetchone()
                if not row or row["status"] not in (models.REPORT_APPROVED, models.REPORT_REVISING):
                    raise ConflictError("plan_not_decided")
                verdict = self._report(row)
            elif prior and prior["status"] == models.SESSION_SUBMITTED:
                row = tx.execute(
                    "SELECT * FROM submissions WHERE session_id = ?"
                    " ORDER BY created_at DESC, rowid DESC LIMIT 1", (session_id,),
                ).fetchone()
                if not row or row["status"] != models.SUBMISSION_REVISING:
                    raise ConflictError("submission_not_revising")
                verdict = self._submission(row)
            else:
                raise ConflictError("worker_state_changed")
            self._transition_tx(
                tx, work_id, session_id, work_from=models.WORK_QUEUED, session_from=prior["status"],
                work_to=models.WORK_ACTIVE, session_to=models.SESSION_ACTIVE, now=time.time(),
            )
            session = tx.execute("SELECT * FROM worker_sessions WHERE id = ?", (session_id,)).fetchone()
            inbox = self._consume_inbox_tx(tx, session_id)
        return self._session(session), verdict, inbox

    def resolve_report(
        self,
        report_id: str,
        *,
        status: str,
        decision: str,
        actor: str,
        note: str = "",
    ) -> dict[str, Any] | None:
        if status not in (models.REPORT_APPROVED, models.REPORT_REJECTED, models.REPORT_REVISING):
            raise ValueError(f"invalid report status: {status}")
        now = time.time()
        with self.tx() as tx:
            cursor = tx.execute(
                "UPDATE reports SET status = ?, decision = ?, decision_note = ?,"
                " decided_by = ?, decided_at = ?, updated_at = ?"
                " WHERE id = ? AND status = 'open'",
                (status, decision[:32], note[:2000], actor[:200], now, now, report_id),
            )
            if cursor.rowcount != 1:
                return None
            row = tx.execute(
                "SELECT r.*, w.code AS work_code FROM reports AS r"
                " JOIN works AS w ON w.id = r.work_id WHERE r.id = ?",
                (report_id,),
            ).fetchone()
            if row["kind"] == models.REPORT_PLAN:
                rejected = status == models.REPORT_REJECTED
                self._transition_tx(
                    tx, row["work_id"], row["session_id"],
                    work_from=models.WORK_WAITING, session_from=models.SESSION_WAITING,
                    work_to=models.WORK_CANCELLED if rejected else models.WORK_QUEUED,
                    session_to=models.SESSION_RELEASED if rejected else models.SESSION_WAITING, now=now,
                )
        return self._report(row)

    def create_submission(
        self,
        *,
        work_id: str,
        session_id: str,
        branch: str = "",
        head_sha: str = "",
        base_sha: str = "",
        changed_files: list[str] | None = None,
        verification: dict[str, Any] | None = None,
        scope_check: dict[str, Any] | None = None,
        architecture: dict[str, Any] | None = None,
        summary: str = "",
        project: str = "",
        repository: str = "",
        delivery_required: bool = False,
        delivery_command: list[str] | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        with self.tx() as tx:
            session = tx.execute(
                "SELECT * FROM worker_sessions WHERE id = ?", (session_id,)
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
            # A driver must not turn a planning assignment into a submission.
            # An approval on a previous worker session does not apply here.
            if work["plan_first"] and tx.execute(
                "SELECT 1 FROM work_plan_approval a WHERE a.work_id = ? AND a.approver = 'human'"
                " AND NOT EXISTS (SELECT 1 FROM reports r WHERE r.work_id = a.work_id"
                " AND r.session_id = ? AND r.kind = 'plan' AND r.status = 'approved')",
                (work_id, session_id),
            ).fetchone() is not None:
                raise ConflictError("human_plan_approval_required")
            if tx.execute(
                "SELECT 1 FROM submissions WHERE work_id = ? AND status = 'pending'", (work_id,)
            ).fetchone() is not None:
                raise ConflictError("submission_already_pending")
            submission_id = _new_id("sub")
            tx.execute(
                "INSERT INTO submissions"
                " (id, work_id, session_id, branch, head_sha, base_sha, changed_files,"
                "  verification, scope_check, architecture, summary, status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                (
                    submission_id,
                    work_id,
                    session_id,
                    branch[:240],
                    head_sha[:128],
                    base_sha[:128],
                    json.dumps([str(x) for x in (changed_files or [])][:500], ensure_ascii=False),
                    json.dumps(verification or {}, ensure_ascii=False),
                    json.dumps(scope_check or {}, ensure_ascii=False),
                    json.dumps(architecture or {}, ensure_ascii=False),
                    str(summary or "")[: models.MAX_SUMMARY_CHARS],
                    now,
                    now,
                ),
            )
            tx.execute(
                "INSERT INTO submission_targets"
                " (submission_id, project, repository, delivery_required, delivery_command, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    submission_id,
                    str(project or "").strip()[:64],
                    str(repository or "").strip()[:200],
                    1 if delivery_required else 0,
                    json.dumps([str(x) for x in (delivery_command or [])], ensure_ascii=False),
                    now,
                ),
            )
            tx.execute(
                "UPDATE worker_sessions SET status = 'submitted', branch = ?, head_sha = ?,"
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

    def submission_target(self, submission_id: str) -> dict[str, Any] | None:
        try:
            row = self._conn.execute(
                "SELECT * FROM submission_targets WHERE submission_id = ?", (submission_id,)
            ).fetchone()
        except sqlite3.Error:
            row = None
        if row is None:
            return None
        raw_command = _json_list(row["delivery_command"])
        return {
            "submission_id": str(row["submission_id"]),
            "project": str(row["project"] or ""),
            "repository": str(row["repository"] or ""),
            "delivery_required": bool(row["delivery_required"]),
            "delivery_command": [str(item) for item in raw_command],
        }

    def latest_submission_for_work(self, work_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM submissions WHERE work_id = ?"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (work_id,),
        ).fetchone()
        return self._submission(row) if row is not None else None

    def list_submissions_for_work(
        self, work_id: str, *, limit: int = 50
    ) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM submissions WHERE work_id = ?"
            " ORDER BY created_at ASC, rowid ASC LIMIT ?",
            (work_id, models.bounded_limit(limit, 50, 100)),
        ).fetchall()
        return [self._submission(row) for row in rows]

    def events_for_work(self, work_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
        """Chronological events whose payload references this work (oldest first)."""
        limit = models.bounded_limit(limit, 200, 1000)
        # Narrow to candidates before applying the per-work limit. Other threads may
        # have emitted hundreds of events since this work last changed.
        rows = self._conn.execute(
            "SELECT * FROM events WHERE instr(payload, ?) > 0 ORDER BY created_at DESC, rowid DESC",
            (work_id,),
        )
        matched: list[dict[str, Any]] = []
        for row in rows:
            event = self._event(row)
            payload = event.get("payload") or {}
            if isinstance(payload, dict) and str(payload.get("work_id") or "") == work_id:
                matched.append(event)
                if len(matched) >= limit:
                    break
        matched.reverse()
        return matched

    def resolve_submission(
        self,
        submission_id: str,
        *,
        status: str,
        actor: str,
        note: str = "",
        override: bool = False,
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
                " review_override = ?, reviewed_at = ?, updated_at = ?"
                " WHERE id = ? AND status = 'pending'",
                (status, actor[:200], note[:2000], 1 if override else 0, now, now, submission_id),
            )
            if cursor.rowcount != 1:
                return None
            row = tx.execute(
                "SELECT * FROM submissions WHERE id = ?", (submission_id,)
            ).fetchone()
            targets = {
                models.SUBMISSION_APPROVED: models.WORK_DONE,
                models.SUBMISSION_REJECTED: models.WORK_CANCELLED,
                models.SUBMISSION_REVISING: models.WORK_QUEUED,
            }
            self._transition_tx(
                tx, row["work_id"], row["session_id"],
                work_from=models.WORK_REVIEW, session_from=models.SESSION_SUBMITTED,
                work_to=targets[status],
                session_to=(models.SESSION_SUBMITTED if status == models.SUBMISSION_REVISING
                            else models.SESSION_RELEASED),
                now=now,
            )
            if status == models.SUBMISSION_REVISING:
                work = tx.execute(
                    "SELECT code, thread_id FROM works WHERE id = ?", (row["work_id"],),
                ).fetchone()
                if work and work["thread_id"]:
                    # Keep the review and the chat in one transaction. This is
                    # history only, never a new request to dispatch or approve.
                    feedback = redact.redact_text(" ".join(row["review_note"].split()))
                    self._insert_message_tx(
                        tx, thread_id=work["thread_id"], role="system", channel="system",
                        author="system", now=now,
                        content=f"{work['code']} · 版本 {row['head_sha'][:8]} 已退回修改。"
                        f"验收意见「{feedback}」",
                    )
        return self._submission(row)

    def set_verification_rerun(
        self, submission_id: str, rerun: dict[str, Any]
    ) -> dict[str, Any] | None:
        now = time.time()
        with self.tx() as tx:
            row = tx.execute(
                "SELECT * FROM submissions WHERE id = ?", (submission_id,)
            ).fetchone()
            if row is None:
                return None
            verification = _json_object(row["verification"])
            verification["rerun"] = rerun
            tx.execute(
                "UPDATE submissions SET verification = ?, updated_at = ? WHERE id = ?",
                (json.dumps(verification, ensure_ascii=False), now, submission_id),
            )
            updated = tx.execute(
                "SELECT * FROM submissions WHERE id = ?", (submission_id,)
            ).fetchone()
        return self._submission(updated)

    # ---------------- decisions, turns, memories ----------------

    @staticmethod
    def _decision_tx(
        tx: sqlite3.Connection,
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
        now: float | None = None,
    ) -> str:
        decision_id = _new_id("dec")
        created = time.time() if now is None else now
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
                created,
            ),
        )
        return decision_id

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
        with self.tx() as tx:
            decision_id = self._decision_tx(
                tx,
                actor=actor,
                action=action,
                args=args,
                result=result,
                turn_id=turn_id,
                event_id=event_id,
                work_id=work_id,
                session_id=session_id,
                report_id=report_id,
            )
            row = tx.execute("SELECT * FROM decisions WHERE id = ?", (decision_id,)).fetchone()
        return self._decision(row)

    def list_decisions(self, *, work_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
        params: list[Any] = []
        where = ""
        if work_id:
            where = " WHERE work_id = ?"
            params.append(work_id)
        params.append(models.bounded_limit(limit, 50, models.MAX_DECISION_ROWS))
        rows = self._conn.execute(
            "SELECT * FROM (SELECT *, rowid AS _rid FROM decisions" + where +
            " ORDER BY created_at DESC, _rid DESC LIMIT ?) AS recent"
            " ORDER BY created_at ASC, _rid ASC",
            params,
        ).fetchall()
        return [self._decision(row) for row in rows]

    def recent_decisions(self, *, limit: int = 6) -> list[dict[str, Any]]:
        return self.list_decisions(limit=models.bounded_limit(limit, 6, 50))

    def todo_reports(self) -> list[dict[str, Any]]:
        """One row per open decision, without hydrating proposals or chat cards."""
        return [dict(row) for row in self._conn.execute(
            "SELECT r.id, r.kind, r.summary, r.created_at, w.id AS work_id, w.code AS work_code,"
            " w.thread_id, w.session_id, p.code AS session_code, p.title AS session_title"
            " FROM reports r JOIN works w ON w.id = r.work_id"
            " JOIN project_sessions p ON p.id = w.session_id"
            " WHERE r.status = 'open' AND r.kind <> 'progress' ORDER BY r.created_at, r.rowid"
        )]

    def todo_submissions(self) -> list[dict[str, Any]]:
        """Fetch the current review gates and outstanding follow-ups together."""
        rows = self._conn.execute(
            "SELECT s.id, s.verification, s.scope_check, s.created_at, w.title,"
            " w.id AS work_id, w.code AS work_code, w.thread_id, w.session_id,"
            " p.code AS session_code, p.title AS session_title,"
            " (SELECT COUNT(*) FROM session_inbox i JOIN worker_sessions ws ON ws.id = i.session_id"
            " WHERE ws.work_id = w.id AND ws.status IN ('active','waiting','submitted')"
            " AND i.delivered_at IS NULL) AS pending_followups"
            " FROM works w JOIN submissions s ON s.work_id = w.id AND s.status = 'pending'"
            " JOIN project_sessions p ON p.id = w.session_id"
            " WHERE w.status = 'review' ORDER BY w.updated_at DESC, w.rowid DESC LIMIT 200"
        )
        return [
            {**dict(row), "verification": _json_object(row["verification"]),
             "scope_check": _json_object(row["scope_check"])}
            for row in rows
        ]

    def open_plans(self, thread_id: str = "", *, report_id: str = "") -> list[dict[str, Any]]:
        """Use the original worker event and current waiting subjects as the authority."""
        rows = self._conn.execute(
            "SELECT r.id AS report_id, r.summary, r.proposal, r.created_at, e.id AS event_id, w.thread_id,"
            " w.id AS work_id, w.code AS work_code, w.title AS work_title,"
            " p.project, p.repository, a.approver, w.scope, w.summary AS work_summary, w.acceptance"
            " FROM reports r JOIN works w ON w.id = r.work_id"
            " JOIN worker_sessions s ON s.id = r.session_id AND s.work_id = w.id"
            " JOIN events e ON e.source = 'worker' AND e.external_id = CONCAT('report:', r.id)"
            " AND e.thread_id = w.thread_id AND e.type = 'report'"
            " JOIN work_projects p ON p.work_id = w.id"
            " JOIN work_plan_approval a ON a.work_id = w.id"
            " WHERE r.kind = 'plan' AND r.status = 'open' AND w.status = 'waiting' AND s.status = 'waiting'"
            + (" AND w.thread_id = ?" if thread_id else "")
            + (" AND r.id = ?" if report_id else "")
            + " ORDER BY r.created_at, r.rowid",
            tuple(value for value in (thread_id, report_id) if value),
        )
        return [dict(row) for row in rows]

    def _question_source(self, question_id: str) -> tuple[str, str] | None:
        """Resolve the one event whose aliases and pending votes must be checked."""
        prefix = models.plan_question_id("")
        if question_id.startswith(prefix):
            report_id = question_id[len(prefix):]
            row = self._conn.execute(
                "SELECT id FROM events WHERE source = 'worker' AND external_id = ? AND type = 'report'",
                (f"report:{report_id}",),
            ).fetchone()
            if row and report_id:
                return row["id"], report_id
        # Old cards and clarifications only store their random ID inside JSON.
        # Narrow the ledger on both SQL dialects, then compare the exact decoded field.
        rows = self._conn.execute(
            "SELECT id, event_id, report_id, result FROM decisions WHERE action = 'ask_user'"
            " AND (id = ? OR INSTR(result, ?) > 0) ORDER BY created_at, rowid",
            (question_id, json.dumps(question_id, ensure_ascii=False)),
        )
        for row in rows:
            result = _json_object(row["result"])
            if row["event_id"] and result.get("ok", True) and (result.get("question_id") or row["id"]) == question_id:
                return row["event_id"], row["report_id"]
        return None

    def question_for_answer(self, question_id: str) -> dict[str, Any] | None:
        if not question_id:
            return None
        return next(iter(self.list_questions(for_answer=question_id)), None)

    def _pending_plan_votes(
        self, plans: list[dict[str, Any]], aliases: dict[str, dict[str, dict]], answered: dict[str, str],
    ) -> set[str]:
        """An in-flight vote hides both the current card and any earlier aliases."""
        ids = list({
            answered[qid] for plan in plans
            for qid in (models.plan_question_id(plan["report_id"]), *aliases.get(plan["event_id"], {}))
            if answered.get(qid)
        })
        pending = set()
        for start in range(0, len(ids), 400):
            batch = ids[start:start + 400]
            marks = ",".join("?" for _ in batch)
            pending.update(row["id"] for row in self._conn.execute(
                f"SELECT id FROM events WHERE status IN ('pending', 'processing') AND id IN ({marks})",
                batch,
            ))
        return pending

    def list_questions(
        self, thread_id: str = "", *, for_answer: str = "", include_plans: bool = True,
    ) -> list[dict[str, Any]]:
        """Ordinary clarifications come from the ledger, human approvals from live plans.

        A plan can arrive without a model reply, with duplicate questions or in a
        batch with other plans. Its identity and choices always come from the report.
        Submission questions, including older cards, are audit history only.
        """
        event_id, target_report = "", ""
        if for_answer:
            source = self._question_source(for_answer)
            if not source:
                return []
            event_id, target_report = source
            include_plans = bool(target_report)
        rows = self._conn.execute(
            "SELECT d.id AS decision_id, d.action AS action, d.args AS args,"
            " d.result AS result, d.event_id AS event_id, d.created_at AS created_at,"
            " e.thread_id AS thread_id, d.report_id AS report_id"
            " FROM decisions d JOIN events e ON e.id = d.event_id"
            " WHERE d.action IN ('ask_user', 'answer_question')"
            " AND NOT (e.source = 'worker' AND e.type = 'submission')"
            + (" AND e.thread_id = ?" if thread_id else "")
            + (" AND d.event_id = ?" if event_id else "")
            + ("" if include_plans else " AND d.report_id = ''")
            + " ORDER BY d.created_at ASC, d.rowid ASC",
            tuple(value for value in (thread_id, event_id) if value),
        ).fetchall()
        answered: dict[str, str] = {}
        aliases: dict[str, dict[str, dict]] = {}
        for row in rows:
            if row["action"] == "answer_question":
                args = _json_object(row["args"])
                answered[str(args.get("question_id") or "")] = _json_object(row["result"]).get("event_id", "")
        items: list[dict[str, Any]] = []
        for row in rows:
            if row["action"] != "ask_user":
                continue
            args = _json_object(row["args"])
            result = _json_object(row["result"])
            question_id = str(result.get("question_id") or row["decision_id"])
            if not result.get("ok", True):
                continue
            if row["report_id"]:
                aliases.setdefault(row["event_id"], {})[question_id] = {
                    "report_id": row["report_id"], "options": args.get("options") or [],
                }
                continue
            if question_id in answered or (for_answer and question_id != for_answer):
                continue
            options = []
            for option in args.get("options") or []:
                if isinstance(option, dict) and str(option.get("label") or "").strip():
                    options.append({
                        "label": str(option["label"]).strip()[:80],
                        "description": str(option.get("description") or "").strip()[:200],
                        "recommended": bool(option.get("recommended")),
                    })
            items.append({
                "id": question_id,
                "report_id": "",
                "thread_id": str(row["thread_id"] or ""),
                "event_id": str(row["event_id"] or ""),
                "header": str(args.get("header") or "").strip()[:24],
                "question": str(args.get("question") or "").strip()[:500],
                "options": options,
                "multi_select": bool(args.get("multi_select")) and len(options) > 1,
                "allow_text": bool(args.get("allow_text", True)) or not options,
                "created_at": float(row["created_at"] or 0),
            })
        if not include_plans:
            return items
        plans = [
            plan for plan in self.open_plans(thread_id, report_id=target_report)
            if plan["approver"] == "human" or plan["event_id"] in aliases
        ]
        if not plans:
            return items
        pending = self._pending_plan_votes(plans, aliases, answered)
        # Answers validate choices and scope. Peer evidence is display-only.
        snapshot = None if for_answer else self._peer_snapshot([
            {"id": plan["work_id"], "project": plan["project"], "repository": plan["repository"]}
            for plan in plans
        ])
        for plan in plans:
            report_id = plan["report_id"]
            legacy = {
                qid: ref for qid, ref in aliases.get(plan["event_id"], {}).items()
                if ref["report_id"] == report_id
            }
            if plan.pop("approver") != "human" and not legacy:
                continue
            question_id = models.plan_question_id(report_id)
            if for_answer and for_answer != question_id and for_answer not in legacy:
                continue
            # Hide an in-flight answer. If it failed and the plan is still open,
            # keep a usable decision card instead of losing the approval entry.
            if any(answered.get(qid) in pending for qid in (question_id, *legacy)):
                continue
            # Project live warnings onto the card so closed peers disappear and
            # later arrivals show up without altering the worker's original report.
            work = {
                "id": plan["work_id"], "title": plan["work_title"], "status": models.WORK_WAITING,
                "project": plan["project"], "repository": plan["repository"],
                "summary": plan.pop("work_summary"), "acceptance": _json_list(plan.pop("acceptance")),
                "scope": _json_object(plan.pop("scope")),
            }
            overlaps = self._overlaps(work, self._peers_for(work, *snapshot)) if snapshot else []
            prefix = models.coordination_note(overlaps, evidence=True)
            warning = models.plan_scope_warning(_json_object(plan.pop("proposal")), work["scope"])
            prompt = " ".join(filter(None, [warning, prefix, plan.pop("summary")]))
            form = models.plan_question(plan["work_code"], prompt)
            if for_answer in legacy and for_answer != question_id:
                # A browser may still be showing an older, randomly named card.
                # Its original choices must pass the same validation on answer.
                question_id = for_answer
                options = legacy[for_answer]["options"]
                if not isinstance(options, list) or not all(
                    isinstance(opt, dict) and isinstance(opt.get("label"), str) for opt in options
                ):
                    raise ValueError("invalid_plan_answer")
                form["options"] = options
            if warning:
                form["options"] = [opt for opt in form["options"] if opt.get("decision") != "approve"]
            items.append({**plan, **form, "id": question_id})
        return sorted(items, key=lambda item: item["created_at"])

    def recent_decisions_since(self, since: float, *, action: str = "", limit: int = 200) -> list[dict[str, Any]]:
        clauses = ["created_at >= ?"]
        params: list[Any] = [since]
        if action:
            clauses.append("action = ?")
            params.append(action)
        params.append(models.bounded_limit(limit, 200, 1000))
        rows = self._conn.execute(
            "SELECT * FROM decisions WHERE " + " AND ".join(clauses) +
            " ORDER BY created_at DESC, rowid DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._decision(row) for row in rows]

    def consecutive_worker_failures(self, work_id: str) -> int:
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
        row = self._conn.execute(
            "SELECT id, created_at FROM events WHERE thread_id = ?"
            " AND type IN ('message', 'work_filed', 'trigger')"
            " AND NOT (type = 'trigger' AND source = ?)"
            " AND status != 'ignored' AND trim(text) != ''"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (thread_id, models.FEEDBACK_SOURCE),
        ).fetchone()
        if row is None:
            return "", 0.0
        return str(row["id"]), float(row["created_at"])

    def autonomous_launches(self, thread_id: str) -> int:
        _, since = self.human_activity(thread_id)
        rows = self._conn.execute(
            "SELECT d.action, d.args, d.result FROM decisions AS d"
            " JOIN works AS w ON w.id = d.work_id"
            " WHERE w.thread_id = ? AND d.actor IN ('router', 'reviewer') AND d.created_at > ?"
            " AND d.action IN ('create_work', 'dispatch_work', 'steer_worker', 'amend_work',"
            " 'decide_report', 'acceptance_repair')"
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
            elif action == "amend_work":
                count += 1 if result.get("steered") is True else 0
            elif action == "decide_report":
                count += 1 if result.get("resumed") is True else 0
            else:
                count += 1
        return count

    def reminded_keys_since(self, since: float) -> set[str]:
        keys: set[str] = set()
        for decision in self.recent_decisions_since(since, action="reminder", limit=1000):
            for key in _json_list(decision["args"].get("keys")):
                keys.add(str(key))
        return keys

    def last_worker_activity(self, session_id: str, work_id: str) -> float:
        row = self._conn.execute(
            "SELECT MAX(created_at) AS latest FROM decisions"
            " WHERE work_id = ? AND session_id = ?"
            " AND action IN ('worker_report', 'worker_submit')",
            (work_id, session_id),
        ).fetchone()
        return float(row["latest"]) if row and row["latest"] is not None else 0.0

    def _resolve_memory_scope(self, conn: sqlite3.Connection, scope: str, scope_id: str) -> str:
        target = str(scope_id or "").strip()
        if scope == "global":
            return ""
        if not target:
            raise ValueError("scope_id is required for session/work memories")
        if scope == "session":
            row = self._resolve_session_row(conn, target)
            if row is None:
                raise ValueError("session_not_found")
            return str(row["id"])
        if scope == "work":
            row = conn.execute(
                "SELECT id FROM works WHERE id = ? OR upper(code) = upper(?)", (target, target)
            ).fetchone()
            if row is None:
                raise ValueError("work_not_found")
            return str(row["id"])
        raise ValueError(f"invalid memory scope: {scope}")

    def remember(
        self,
        *,
        scope: str,
        content: str,
        scope_id: str = "",
        tags: list[str] | None = None,
        source: str = "",
        created_by: str = "",
        pinned: bool = False,
    ) -> dict[str, Any]:
        if scope not in models.MEMORY_SCOPES:
            raise ValueError(f"invalid memory scope: {scope}")
        clean = " ".join(str(content or "").split())[:4000]
        if not clean:
            raise ValueError("memory content is required")
        clean_tags = []
        for tag in tags or []:
            text = " ".join(str(tag).split())[:60]
            if text and text not in clean_tags:
                clean_tags.append(text)
        clean_tags = clean_tags[:10]
        now = time.time()
        with self.tx() as tx:
            target = self._resolve_memory_scope(tx, scope, scope_id)
            existing = tx.execute(
                "SELECT * FROM memories WHERE scope = ? AND scope_id = ? AND content = ?",
                (scope, target, clean),
            ).fetchone()
            if existing is not None:
                merged = list(dict.fromkeys([*_json_list(existing["tags"]), *clean_tags]))[:10]
                tx.execute(
                    "UPDATE memories SET tags = ?, pinned = ?, updated_at = ? WHERE id = ?",
                    (
                        json.dumps(merged, ensure_ascii=False),
                        1 if (pinned or bool(existing["pinned"])) else 0,
                        now,
                        str(existing["id"]),
                    ),
                )
                row = tx.execute(
                    "SELECT * FROM memories WHERE id = ?", (str(existing["id"]),)
                ).fetchone()
                memory = self._memory(row)
                memory["deduplicated"] = True
                return memory
            count_row = tx.execute(
                "SELECT COUNT(*) AS total FROM memories WHERE scope = ? AND scope_id = ?",
                (scope, target),
            ).fetchone()
            if int(count_row["total"]) >= models.MAX_MEMORY_ITEMS_PER_SCOPE:
                raise ValueError("memory_scope_full")
            memory_id = _new_id("mem")
            tx.execute(
                "INSERT INTO memories"
                " (id, scope, scope_id, content, tags, source, created_by, pinned, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    memory_id,
                    scope,
                    target,
                    clean,
                    json.dumps(clean_tags, ensure_ascii=False),
                    str(source or "")[:200],
                    str(created_by or "")[:200],
                    1 if pinned else 0,
                    now,
                    now,
                ),
            )
            row = tx.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return self._memory(row)

    def get_memory(self, memory_id: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return self._memory(row) if row is not None else None

    def update_memory(
        self,
        memory_id: str,
        *,
        content: str | None = None,
        tags: list[str] | None = None,
        pinned: bool | None = None,
    ) -> dict[str, Any] | None:
        existing = self.get_memory(memory_id)
        if existing is None:
            return None
        fields: list[str] = []
        params: list[Any] = []
        if content is not None:
            clean = " ".join(str(content).split())[:4000]
            if not clean:
                raise ValueError("memory content is required")
            fields.append("content = ?")
            params.append(clean)
        if tags is not None:
            clean_tags = []
            for tag in tags:
                text = " ".join(str(tag).split())[:60]
                if text and text not in clean_tags:
                    clean_tags.append(text)
            fields.append("tags = ?")
            params.append(json.dumps(clean_tags[:10], ensure_ascii=False))
        if pinned is not None:
            fields.append("pinned = ?")
            params.append(1 if pinned else 0)
        now = time.time()
        fields.append("updated_at = ?")
        params.append(now)
        params.append(memory_id)
        with self.tx() as tx:
            tx.execute("UPDATE memories SET " + ", ".join(fields) + " WHERE id = ?", params)
            row = tx.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return self._memory(row)

    def forget(self, memory_id: str) -> bool:
        with self.tx() as tx:
            cursor = tx.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        return cursor.rowcount == 1

    def recall_memories(
        self,
        query: str = "",
        *,
        scope: str = "",
        scope_id: str = "",
        visible: list[tuple[str, str]] | None = None,
        limit: int = 10,
        pinned: bool | None = None,
    ) -> list[dict[str, Any]]:
        if scope and scope not in models.MEMORY_SCOPES:
            raise ValueError(f"invalid memory scope: {scope}")
        limit = models.bounded_limit(limit, 10, 50)
        clauses: list[str] = []
        params: list[Any] = []
        if scope:
            clauses.append("scope = ?")
            params.append(scope)
        if scope_id:
            clauses.append("scope_id = ?")
            params.append(scope_id)
        if pinned is not None:
            clauses.append("pinned = ?")
            params.append(1 if pinned else 0)
        if visible is not None:
            visible_clauses: list[str] = []
            for vis_scope, vis_id in visible:
                if vis_scope == "global":
                    visible_clauses.append("(scope = 'global')")
                else:
                    visible_clauses.append("(scope = ? AND scope_id = ?)")
                    params.extend([vis_scope, vis_id])
            if not visible_clauses:
                return []
            clauses.append("(" + " OR ".join(visible_clauses) + ")")
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._conn.execute(
            "SELECT * FROM memories" + where + " ORDER BY updated_at DESC, rowid DESC LIMIT 500",
            params,
        ).fetchall()
        memories = [self._memory(row) for row in rows]
        terms = [part.strip().lower() for part in str(query or "").split() if part.strip()][:8]
        if terms:
            scored: list[tuple[int, int, float, dict[str, Any]]] = []
            for memory in memories:
                haystack = (memory["content"] + " " + " ".join(memory["tags"])).lower()
                score = sum(1 for term in terms if term in haystack)
                if score:
                    scored.append((1 if memory["pinned"] else 0, score, memory["updated_at"], memory))
            scored.sort(key=lambda item: (-item[0], -item[1], -item[2]))
            return [item[3] for item in scored[:limit]]
        memories.sort(key=lambda m: (1 if m["pinned"] else 0, m["updated_at"]), reverse=True)
        return memories[:limit]

    def list_memories(
        self, *, limit: int = 10, scope: str = "", scope_id: str = "", pinned: bool | None = None
    ) -> list[dict[str, Any]]:
        return self.recall_memories("", scope=scope, scope_id=scope_id, limit=limit, pinned=pinned)

    def metrics(self) -> dict[str, Any]:
        """Counts by state for operators; never any work content."""

        def by(table: str, column: str) -> dict[str, int]:
            rows = self._conn.execute(
                f"SELECT {column} AS key, COUNT(*) AS total FROM {table} GROUP BY {column}"
            ).fetchall()
            return {str(row["key"]): int(row["total"]) for row in rows}

        return {
            "works": self.work_counts(),
            "sessions": by("worker_sessions", "status"),
            "reports": by("reports", "status"),
            "submissions": by("submissions", "status"),
            "events": by("events", "type"),
            "events_pending": self.pending_event_count(),
            "events_processing": int(self._conn.execute(
                "SELECT COUNT(*) AS total FROM events WHERE status = 'processing'"
            ).fetchone()["total"]),
            "events_failed": self.failed_event_count(),
            "reports_open": int(
                self._conn.execute(
                    "SELECT COUNT(*) AS total FROM reports WHERE status = 'open'"
                ).fetchone()["total"]
            ),
            "queued_works": self.count_queued_works(),
            "turns": int(self._conn.execute("SELECT COUNT(*) AS total FROM turns").fetchone()["total"]),
        }

    # ---------------- watchdog findings (Phase 3) ----------------

    def upsert_finding(
        self, *, key: str, severity: str, summary: str, detail: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        now = time.time()
        with self.tx() as tx:
            existing = tx.execute(
                "SELECT * FROM watchdog_findings WHERE key = ?", (key,)
            ).fetchone()
            if existing is not None:
                tx.execute(
                    "UPDATE watchdog_findings SET severity = ?, summary = ?, detail = ?,"
                    " status = 'open', updated_at = ?, resolved_at = NULL WHERE id = ?",
                    (
                        severity[:32],
                        str(summary)[:1000],
                        json.dumps(detail or {}, ensure_ascii=False),
                        now,
                        str(existing["id"]),
                    ),
                )
                finding_id = str(existing["id"])
            else:
                finding_id = _new_id("wf")
                tx.execute(
                    "INSERT INTO watchdog_findings"
                    " (id, key, severity, status, summary, detail, created_at, updated_at)"
                    " VALUES (?, ?, ?, 'open', ?, ?, ?, ?)",
                    (
                        finding_id,
                        key[:200],
                        severity[:32],
                        str(summary)[:1000],
                        json.dumps(detail or {}, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
            row = tx.execute(
                "SELECT * FROM watchdog_findings WHERE id = ?", (finding_id,)
            ).fetchone()
        data = dict(row)
        data["detail"] = _json_object(row["detail"])
        return data

    def resolve_finding(self, finding_id: str, *, resolved: bool = True) -> dict[str, Any] | None:
        now = time.time()
        with self.tx() as tx:
            row = tx.execute(
                "SELECT * FROM watchdog_findings WHERE id = ? OR key = ?",
                (finding_id, finding_id),
            ).fetchone()
            if row is None:
                return None
            tx.execute(
                "UPDATE watchdog_findings SET status = ?, updated_at = ?, resolved_at = ? WHERE id = ?",
                ("resolved" if resolved else "open", now, now if resolved else None, str(row["id"])),
            )
            updated = tx.execute(
                "SELECT * FROM watchdog_findings WHERE id = ?", (str(row["id"]),)
            ).fetchone()
        data = dict(updated)
        data["detail"] = _json_object(updated["detail"])
        return data

    def list_findings(self, *, status: str = "", limit: int = 50) -> list[dict[str, Any]]:
        clauses = ""
        params: list[Any] = []
        if status:
            clauses = " WHERE status = ?"
            params.append(status)
        params.append(models.bounded_limit(limit, 50, 200))
        rows = self._conn.execute(
            "SELECT * FROM watchdog_findings" + clauses +
            " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
            params,
        ).fetchall()
        out = []
        for row in rows:
            data = dict(row)
            data["detail"] = _json_object(row["detail"])
            out.append(data)
        return out

    def open_finding_count(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS total FROM watchdog_findings WHERE status = 'open'"
        ).fetchone()
        return int(row["total"])


__all__ = ["SCHEMA_VERSION", "AgentStore", "ConflictError"]
