"""Domain store: triggers, threads, tickets, workers, dispatches, router, outbox.

One process writes this SQLite database (WAL). Transcripts and evidence bytes live in the
content-addressed blob store, not here. Older databases are upgraded in place by additive,
idempotent migration steps recorded in ``schema_migrations``; each release has exactly one
owner for ``SCHEMA_VERSION`` (see docs/schema-migrations.md when it lands).
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

SCHEMA_VERSION = 5

SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    id          TEXT PRIMARY KEY,
    source      TEXT NOT NULL,
    thread_key  TEXT NOT NULL,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    UNIQUE (source, thread_key)
);

CREATE TABLE IF NOT EXISTS triggers (
    id          TEXT PRIMARY KEY,
    source      TEXT NOT NULL,
    external_id TEXT NOT NULL,
    connector_id TEXT NOT NULL DEFAULT '',
    thread_id   TEXT NOT NULL REFERENCES threads(id),
    actor       TEXT NOT NULL DEFAULT '',
    text        TEXT NOT NULL DEFAULT '',
    mentioned   INTEGER NOT NULL DEFAULT 0,
    payload     TEXT NOT NULL DEFAULT '{}',
    state       TEXT NOT NULL DEFAULT 'queued',
    reason      TEXT NOT NULL DEFAULT '',
    ticket_id   TEXT,
    worker_id   TEXT,
    batch_id    TEXT,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    UNIQUE (source, external_id)
);
CREATE INDEX IF NOT EXISTS idx_triggers_state ON triggers (state, created_at);
CREATE INDEX IF NOT EXISTS idx_triggers_thread ON triggers (thread_id, created_at);

CREATE TABLE IF NOT EXISTS tickets (
    id          TEXT PRIMARY KEY,
    code        TEXT NOT NULL UNIQUE,
    thread_id   TEXT NOT NULL REFERENCES threads(id),
    connector_id TEXT NOT NULL DEFAULT '',
    title       TEXT NOT NULL,
    summary     TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL,
    external_id TEXT NOT NULL,
    requester   TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'staged',
    public_status TEXT NOT NULL DEFAULT 'received',
    current_candidate_id TEXT,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    UNIQUE (source, external_id)
);
CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets (status);
CREATE INDEX IF NOT EXISTS idx_tickets_thread ON tickets (thread_id);

CREATE TABLE IF NOT EXISTS workers (
    id               TEXT PRIMARY KEY,
    node_id          TEXT NOT NULL,
    repo_target      TEXT NOT NULL,
    ticket_id        TEXT,
    thread_id        TEXT,
    agent_session_id TEXT NOT NULL DEFAULT '',
    branch           TEXT NOT NULL DEFAULT '',
    head_sha         TEXT NOT NULL DEFAULT '',
    worktree         TEXT NOT NULL DEFAULT '',
    state            TEXT NOT NULL DEFAULT 'idle',
    last_seen        REAL NOT NULL,
    created_at       REAL NOT NULL,
    updated_at       REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_workers_state ON workers (state, last_seen);
CREATE INDEX IF NOT EXISTS idx_workers_thread ON workers (thread_id, state);

CREATE TABLE IF NOT EXISTS dispatches (
    id          TEXT PRIMARY KEY,
    ticket_id   TEXT NOT NULL REFERENCES tickets(id),
    node_id     TEXT NOT NULL,
    worker_id   TEXT NOT NULL,
    repo_target TEXT NOT NULL,
    state       TEXT NOT NULL DEFAULT 'pending',
    attempt     INTEGER NOT NULL DEFAULT 1,
    detail      TEXT NOT NULL DEFAULT '',
    progress    TEXT NOT NULL DEFAULT '{}',
    result      TEXT NOT NULL DEFAULT '{}',
    session_id  TEXT NOT NULL DEFAULT '',
    head_sha    TEXT NOT NULL DEFAULT '',
    pushed      INTEGER NOT NULL DEFAULT 0,
    push_error  TEXT NOT NULL DEFAULT '',
    pr_url      TEXT NOT NULL DEFAULT '',
    pr_base     TEXT NOT NULL DEFAULT '',
    pr_error    TEXT NOT NULL DEFAULT '',
    pr_retry_count INTEGER NOT NULL DEFAULT 0,
    pr_next_attempt_at REAL NOT NULL DEFAULT 0,
    resume_head_sha TEXT NOT NULL DEFAULT '',
    resume_branch   TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dispatches_ticket ON dispatches (ticket_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_dispatches_node ON dispatches (node_id, state);
CREATE INDEX IF NOT EXISTS idx_dispatches_worker ON dispatches (worker_id, updated_at);

CREATE TABLE IF NOT EXISTS candidates (
    id              TEXT PRIMARY KEY,
    ticket_id       TEXT NOT NULL REFERENCES tickets(id),
    dispatch_id     TEXT NOT NULL REFERENCES dispatches(id),
    worker_id       TEXT NOT NULL DEFAULT '',
    repo_target     TEXT NOT NULL DEFAULT '',
    base_sha        TEXT NOT NULL DEFAULT '',
    head_sha        TEXT NOT NULL,
    branch          TEXT NOT NULL DEFAULT '',
    previous_head_sha TEXT NOT NULL DEFAULT '',
    state           TEXT NOT NULL DEFAULT 'ready',
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_candidates_ticket ON candidates (ticket_id, created_at);
CREATE INDEX IF NOT EXISTS idx_candidates_dispatch ON candidates (dispatch_id);

CREATE TABLE IF NOT EXISTS subscriptions (
    thread_id   TEXT NOT NULL REFERENCES threads(id),
    worker_id   TEXT NOT NULL REFERENCES workers(id),
    ticket_id   TEXT NOT NULL REFERENCES tickets(id),
    mode        TEXT NOT NULL DEFAULT 'write',
    state       TEXT NOT NULL DEFAULT 'active',
    created_at  REAL NOT NULL,
    released_at REAL,
    PRIMARY KEY (thread_id, worker_id)
);
CREATE INDEX IF NOT EXISTS idx_subscriptions_thread ON subscriptions (thread_id, state);

CREATE TABLE IF NOT EXISTS verifications (
    id          TEXT PRIMARY KEY,
    ticket_id   TEXT NOT NULL REFERENCES tickets(id),
    dispatch_id TEXT NOT NULL REFERENCES dispatches(id),
    head_sha    TEXT NOT NULL DEFAULT '',
    state       TEXT NOT NULL DEFAULT 'pending',
    command     TEXT NOT NULL DEFAULT '',
    exit_code   INTEGER,
    log_tail    TEXT NOT NULL DEFAULT '',
    started_at  REAL,
    finished_at REAL,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_verifications_ticket ON verifications (ticket_id, created_at);

CREATE TABLE IF NOT EXISTS control_verifications (
    id          TEXT PRIMARY KEY,
    ticket_id   TEXT NOT NULL REFERENCES tickets(id),
    dispatch_id TEXT NOT NULL REFERENCES dispatches(id),
    repo_target TEXT NOT NULL DEFAULT '',
    head_sha    TEXT NOT NULL DEFAULT '',
    node_state  TEXT NOT NULL DEFAULT '',
    state       TEXT NOT NULL DEFAULT 'pending',
    command     TEXT NOT NULL DEFAULT '',
    exit_code   INTEGER,
    log_tail    TEXT NOT NULL DEFAULT '',
    reason      TEXT NOT NULL DEFAULT '',
    mismatch    INTEGER NOT NULL DEFAULT 0,
    started_at  REAL,
    finished_at REAL,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_control_verifications_ticket
    ON control_verifications (ticket_id, created_at);
CREATE INDEX IF NOT EXISTS idx_control_verifications_dispatch
    ON control_verifications (dispatch_id, head_sha);

CREATE TABLE IF NOT EXISTS router_sessions (
    id          TEXT PRIMARY KEY,
    summary     TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS router_messages (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL REFERENCES router_sessions(id),
    role        TEXT NOT NULL,
    content     TEXT NOT NULL,
    trigger_id  TEXT,
    turn_id     TEXT,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_router_messages ON router_messages (session_id, created_at);

CREATE TABLE IF NOT EXISTS router_turns (
    id                TEXT PRIMARY KEY,
    session_id        TEXT NOT NULL REFERENCES router_sessions(id),
    state             TEXT NOT NULL DEFAULT 'running',
    batch_size        INTEGER NOT NULL DEFAULT 0,
    trigger_ids       TEXT NOT NULL DEFAULT '[]',
    tool_calls        TEXT NOT NULL DEFAULT '[]',
    model             TEXT NOT NULL DEFAULT '',
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms        INTEGER NOT NULL DEFAULT 0,
    error             TEXT NOT NULL DEFAULT '',
    started_at        REAL NOT NULL,
    finished_at       REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_router_one_running
    ON router_turns (session_id) WHERE state = 'running';

CREATE TABLE IF NOT EXISTS outbox (
    id              TEXT PRIMARY KEY,
    kind            TEXT NOT NULL,
    dedup_key       TEXT NOT NULL,
    payload         TEXT NOT NULL,
    state           TEXT NOT NULL DEFAULT 'pending',
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL,
    last_error      TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL,
    UNIQUE (kind, dedup_key)
);
CREATE INDEX IF NOT EXISTS idx_outbox_due ON outbox (state, next_attempt_at);

CREATE TABLE IF NOT EXISTS audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    actor       TEXT NOT NULL,
    action      TEXT NOT NULL,
    detail      TEXT NOT NULL DEFAULT '{}',
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit (created_at);

CREATE TABLE IF NOT EXISTS kv (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nodes (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL DEFAULT '',
    host          TEXT NOT NULL DEFAULT '',
    repo_targets  TEXT NOT NULL DEFAULT '[]',
    capabilities  TEXT NOT NULL DEFAULT '[]',
    status        TEXT NOT NULL DEFAULT 'online',
    max_workers   INTEGER NOT NULL DEFAULT 3,
    last_seen     REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS node_tokens (
    id          TEXT PRIMARY KEY,
    node_id     TEXT NOT NULL,
    token_hash  TEXT NOT NULL UNIQUE,
    created_at  REAL NOT NULL,
    revoked_at  REAL
);

CREATE TABLE IF NOT EXISTS llm_calls (
    id                TEXT PRIMARY KEY,
    session_id        TEXT NOT NULL DEFAULT '',
    actor             TEXT NOT NULL DEFAULT '',
    source            TEXT NOT NULL DEFAULT '',
    model             TEXT NOT NULL DEFAULT '',
    prompt            TEXT NOT NULL DEFAULT '',
    response          TEXT NOT NULL DEFAULT '',
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms        INTEGER NOT NULL DEFAULT 0,
    status            TEXT NOT NULL DEFAULT 'ok',
    error             TEXT NOT NULL DEFAULT '',
    created_at        REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_llm_calls_session ON llm_calls (session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_llm_calls_created ON llm_calls (created_at);

CREATE TABLE IF NOT EXISTS transcript_turns (
    worker_id   TEXT NOT NULL REFERENCES workers(id),
    ticket_id   TEXT NOT NULL REFERENCES tickets(id),
    turn_index  INTEGER NOT NULL,
    sha256      TEXT NOT NULL,
    bytes       INTEGER NOT NULL,
    head_sha    TEXT,
    branch      TEXT,
    created_at  REAL NOT NULL,
    PRIMARY KEY (worker_id, turn_index)
);

CREATE TABLE IF NOT EXISTS connectors (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL UNIQUE,
    purpose         TEXT NOT NULL DEFAULT '',
    key_hash        TEXT NOT NULL,
    callback_url    TEXT NOT NULL DEFAULT '',
    callback_secret TEXT NOT NULL DEFAULT '',
    source          TEXT NOT NULL DEFAULT '*',
    created_via     TEXT NOT NULL DEFAULT 'api',
    created_by      TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL,
    last_used_at    REAL,
    revoked_at      REAL,
    revoked_by      TEXT NOT NULL DEFAULT '',
    rotated_at      REAL
);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def database_path(conn: sqlite3.Connection) -> str:
    """The file backing the main database, or ``""`` for an in-memory database.

    PRAGMA rows are read positionally: ``migrate()`` and ``write_connection()`` also
    run on plain ``sqlite3.connect`` handles without a row factory.
    """
    for row in conn.execute("PRAGMA database_list"):
        if str(row[1]) == "main":
            return str(row[2] or "")
    return ""


@contextmanager
def write_connection(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Yield a connection for one short write transaction.

    The process connection is shared with background threads. A file-backed database gets
    its own connection, whose transaction cannot collide with them; an in-memory database
    has only the caller's connection and keeps using it.
    """
    path = database_path(conn)
    if not path:
        yield conn
        return
    with closing(connect(path)) as private:
        yield private


@contextmanager
def read_snapshot(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Give a multi-query read one SQLite snapshot independent of the process connection."""
    path = database_path(conn)
    with closing(connect(path or ":memory:")) as reader:
        if not path:
            # An unnamed in-memory DB cannot be opened by a second connection.
            conn.backup(reader)
        reader.execute("BEGIN")
        yield reader


SCHEMA_MIGRATIONS_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    name       TEXT PRIMARY KEY,
    applied_at REAL NOT NULL,
    detail     TEXT NOT NULL DEFAULT ''
)
"""

# Each release appends its additive steps here. A step is idempotent by name and by the
# state it touches: it checks schema_migrations first, then the objects themselves, so a
# database created by the current baseline (which already has the objects) is a no-op.
_V5_DISPATCH_PR_COLUMNS = (
    (
        "pr_error",
        "ALTER TABLE dispatches ADD COLUMN pr_error TEXT NOT NULL DEFAULT ''",
    ),
    (
        "pr_retry_count",
        "ALTER TABLE dispatches ADD COLUMN pr_retry_count INTEGER NOT NULL DEFAULT 0",
    ),
    (
        "pr_next_attempt_at",
        "ALTER TABLE dispatches ADD COLUMN pr_next_attempt_at REAL NOT NULL DEFAULT 0",
    ),
)


def _statements(ddl: str) -> list[str]:
    """Split a DDL script into whole statements.

    ``executescript`` commits any open transaction before running, so migrations execute
    statement by statement inside one explicit transaction instead.
    """
    out: list[str] = []
    buffer: list[str] = []
    for line in ddl.splitlines():
        if not line.strip() and not buffer:
            continue
        buffer.append(line)
        candidate = "\n".join(buffer)
        if sqlite3.complete_statement(candidate):
            out.append(candidate)
            buffer = []
    tail = "\n".join(buffer).strip()
    if tail:
        raise ValueError(f"incomplete SQL statement in schema DDL: {tail!r}")
    return out


@contextmanager
def _transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        # SQLite rolls the transaction back itself on some failures (and a bare
        # ROLLBACK would then mask the original error with "no transaction is active").
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def _backup_before_upgrade(conn: sqlite3.Connection, from_version: int) -> str:
    """Copy a file-backed database to ``<db>.pre-v<N>-<ts>.bak`` before changing it."""
    path = database_path(conn)
    if not path:
        raise RuntimeError("migration backup requires a file-backed database")
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    target = f"{path}.pre-v{SCHEMA_VERSION}-{stamp}.bak"
    suffix = 0
    while Path(target).exists():
        suffix += 1
        target = f"{path}.pre-v{SCHEMA_VERSION}-{stamp}-{suffix}.bak"
    dest = sqlite3.connect(target)
    try:
        conn.backup(dest)
    except BaseException:
        # A half-written .bak must not masquerade as a usable rollback point.
        dest.close()
        Path(target).unlink(missing_ok=True)
        raise
    dest.close()
    return target


def _step_applied(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (name,)).fetchone()
        is not None
    )


def _record_step(conn: sqlite3.Connection, name: str, detail: str = "") -> None:
    conn.execute(
        "INSERT OR REPLACE INTO schema_migrations (name, applied_at, detail) VALUES (?, ?, ?)",
        (name, now(), detail),
    )


def _apply_v5_dispatch_pr_retry(conn: sqlite3.Connection) -> None:
    """v5: durable draft-PR retry state, so a failed forge call survives a restart."""
    if _step_applied(conn, "v5.dispatch_pr_retry"):
        return
    # PRAGMA table_info is read positionally: migrate() also runs on plain
    # sqlite3 connections without a row factory.
    existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(dispatches)")}
    for column, ddl in _V5_DISPATCH_PR_COLUMNS:
        if column not in existing:
            conn.execute(ddl)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_dispatches_pr_pending"
        " ON dispatches (pr_next_attempt_at)"
        " WHERE state = 'done' AND pushed = 1 AND pr_url = ''"
    )
    _record_step(conn, "v5.dispatch_pr_retry", "dispatches PR retry state + pending index")


def migrate(conn: sqlite3.Connection, *, backup: bool = False) -> int:
    """Create or upgrade the database to the current schema version.

    A fresh database (``user_version`` 0) runs the whole baseline DDL. Versions 3 and 4
    are upgraded in place: every statement is ``IF NOT EXISTS``/additive and each logical
    change is an idempotent step recorded in ``schema_migrations``. A database written by
    a newer release is rejected — restoring the pre-upgrade backup is the rollback path.

    With ``backup`` set, an existing file-backed database is copied to
    ``<db>.pre-v<N>-<ts>.bak`` before the first change; the copy is a consistent SQLite
    backup, not a filesystem race. Creating a fresh database makes no backup — there is
    nothing to roll back to.
    """
    current = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            "database schema is from a newer release; restore a backup made before the"
            " upgrade or run the newer control plane"
        )
    if current not in (0, 3, 4, SCHEMA_VERSION):
        raise RuntimeError(
            "database schema is from an older release; start with a fresh data directory"
        )
    if current == SCHEMA_VERSION:
        return SCHEMA_VERSION
    if backup and current in (3, 4):
        _backup_before_upgrade(conn, current)
    with _transaction(conn):
        for statement in _statements(SCHEMA):
            conn.execute(statement)
        conn.execute(SCHEMA_MIGRATIONS_TABLE)
        _apply_v5_dispatch_pr_retry(conn)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return SCHEMA_VERSION


def now() -> float:
    return time.time()


def new_id() -> str:
    return uuid.uuid4().hex


def record_audit(conn: sqlite3.Connection, actor: str, action: str, detail: dict) -> None:
    conn.execute(
        "INSERT INTO audit (actor, action, detail, created_at) VALUES (?, ?, ?, ?)",
        (actor, action, json.dumps(detail, ensure_ascii=False), now()),
    )
