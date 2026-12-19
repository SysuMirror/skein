"""Domain store: triggers, threads, tickets, workers, dispatches, router, outbox.

One process writes this SQLite database (WAL). Transcripts and evidence bytes live in the
content-addressed blob store, not here. This build creates the current schema only: an
existing database from another release is refused, and old data directories are discarded
instead of upgraded in place.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

SCHEMA_VERSION = 1

# v6 tables are part of the fresh baseline and are also created by the v6 step with the
# same IF NOT EXISTS DDL, so a fresh database and an upgraded one converge.
V6_NEW_TABLES = """
CREATE TABLE IF NOT EXISTS thread_links (
    id          TEXT PRIMARY KEY,
    thread_id   TEXT NOT NULL REFERENCES threads(id),
    source      TEXT NOT NULL,
    repo        TEXT NOT NULL DEFAULT '',
    kind        TEXT NOT NULL CHECK (kind IN ('issue', 'pull_request')),
    number      INTEGER NOT NULL CHECK (number > 0),
    url         TEXT NOT NULL DEFAULT '',
    audience    TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    UNIQUE (source, repo, kind, number)
);
CREATE INDEX IF NOT EXISTS idx_thread_links_thread ON thread_links (thread_id);

CREATE TABLE IF NOT EXISTS thread_bindings (
    thread_id   TEXT NOT NULL REFERENCES threads(id),
    work_kind   TEXT NOT NULL DEFAULT 'ticket',
    work_id     TEXT NOT NULL,
    mode        TEXT NOT NULL DEFAULT 'write' CHECK (mode IN ('observe', 'write')),
    state       TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'released')),
    worker_id   TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    released_at REAL,
    PRIMARY KEY (thread_id, work_kind, work_id)
);
CREATE INDEX IF NOT EXISTS idx_thread_bindings_work
    ON thread_bindings (work_kind, work_id, state);

CREATE TABLE IF NOT EXISTS authorization_decisions (
    id                TEXT PRIMARY KEY,
    work_kind         TEXT NOT NULL,
    work_id           TEXT NOT NULL,
    kind              TEXT NOT NULL,
    decision          TEXT NOT NULL,
    actor             TEXT NOT NULL DEFAULT '',
    actor_kind        TEXT NOT NULL DEFAULT 'human',
    source            TEXT NOT NULL DEFAULT '',
    source_trigger_id TEXT,
    candidate_id      TEXT NOT NULL DEFAULT '',
    dispatch_id       TEXT NOT NULL DEFAULT '',
    head_sha          TEXT NOT NULL DEFAULT '',
    scope             TEXT NOT NULL DEFAULT '',
    reason            TEXT NOT NULL DEFAULT '',
    evidence          TEXT NOT NULL DEFAULT '{}',
    policy_version    TEXT NOT NULL DEFAULT '',
    version           INTEGER NOT NULL,
    created_at        REAL NOT NULL,
    UNIQUE (work_kind, work_id, version)
);
CREATE INDEX IF NOT EXISTS idx_authorization_decisions_work
    ON authorization_decisions (work_kind, work_id, created_at);
CREATE INDEX IF NOT EXISTS idx_authorization_decisions_actor
    ON authorization_decisions (actor, created_at);

CREATE TABLE IF NOT EXISTS routing_decisions (
    id               TEXT PRIMARY KEY,
    turn_id          TEXT,
    scope            TEXT NOT NULL DEFAULT '',
    session_id       TEXT NOT NULL DEFAULT '',
    trigger_id       TEXT,
    thread_id        TEXT,
    ticket_id        TEXT,
    dispatch_id      TEXT,
    source           TEXT NOT NULL DEFAULT '',
    actor            TEXT NOT NULL DEFAULT '',
    audience         TEXT NOT NULL DEFAULT '',
    mode             TEXT NOT NULL DEFAULT '',
    action           TEXT NOT NULL DEFAULT '',
    args             TEXT NOT NULL DEFAULT '{}',
    reason           TEXT NOT NULL DEFAULT '',
    confidence       REAL NOT NULL DEFAULT 0,
    input_digest     TEXT NOT NULL DEFAULT '',
    input_excerpt    TEXT NOT NULL DEFAULT '',
    refs             TEXT NOT NULL DEFAULT '[]',
    state            TEXT NOT NULL,
    validation_error TEXT NOT NULL DEFAULT '',
    result           TEXT NOT NULL DEFAULT '{}',
    model            TEXT NOT NULL DEFAULT '',
    replay_key       TEXT NOT NULL DEFAULT '',
    created_at       REAL NOT NULL,
    validated_at     REAL,
    finished_at      REAL
);
CREATE INDEX IF NOT EXISTS idx_routing_decisions_session
    ON routing_decisions (session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_routing_decisions_ticket
    ON routing_decisions (ticket_id, created_at);
CREATE INDEX IF NOT EXISTS idx_routing_decisions_trigger
    ON routing_decisions (trigger_id, created_at);
CREATE INDEX IF NOT EXISTS idx_routing_decisions_state
    ON routing_decisions (state, created_at);
"""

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
    event_type  TEXT NOT NULL DEFAULT '',
    audience    TEXT NOT NULL DEFAULT '',
    channel_message_id TEXT NOT NULL DEFAULT '',
    source_url  TEXT NOT NULL DEFAULT '',
    verified_by TEXT NOT NULL DEFAULT '',
    work_kind   TEXT NOT NULL DEFAULT '',
    work_id     TEXT NOT NULL DEFAULT '',
    outcome     TEXT NOT NULL DEFAULT '',
    outcome_note TEXT NOT NULL DEFAULT '',
    resume_attempts INTEGER NOT NULL DEFAULT 0,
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
    origin_trigger_id TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    reproduction TEXT NOT NULL DEFAULT '',
    acceptance  TEXT NOT NULL DEFAULT '[]',
    scope       TEXT NOT NULL DEFAULT '{}',
    execution   TEXT NOT NULL DEFAULT '{}',
    parent_ticket_id TEXT NOT NULL DEFAULT '',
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
    resume_decision_id TEXT NOT NULL DEFAULT '',
    resume_trigger_id  TEXT NOT NULL DEFAULT '',
    resume_context     TEXT NOT NULL DEFAULT '{}',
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
    finished_at       REAL,
    client_message_id TEXT NOT NULL DEFAULT ''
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
    updated_at      REAL NOT NULL DEFAULT 0,
    UNIQUE (kind, dedup_key)
);
CREATE INDEX IF NOT EXISTS idx_outbox_due ON outbox (state, next_attempt_at);

CREATE TABLE IF NOT EXISTS audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    actor       TEXT NOT NULL,
    action      TEXT NOT NULL,
    detail      TEXT NOT NULL DEFAULT '{}',
    ticket_id   TEXT NOT NULL DEFAULT '',
    work_kind   TEXT NOT NULL DEFAULT '',
    work_id     TEXT NOT NULL DEFAULT '',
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
""" + V6_NEW_TABLES


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


_DATABASE_PATH_LOCK = threading.Lock()


def database_path(conn: sqlite3.Connection) -> str:
    """The file backing the main database, or ``""`` for an in-memory database.

    PRAGMA rows are read positionally: ``migrate()`` and ``write_transaction()`` also
    run on plain ``sqlite3.connect`` handles without a row factory. The shared process
    connection can be queried by several threads at once, and SQLite's PRAGMA cursor
    stepping on one connection is not safe to interleave, so this lookup is serialized.
    """
    with _DATABASE_PATH_LOCK:
        rows = list(conn.execute("PRAGMA database_list"))
    for row in rows:
        if str(row[1]) == "main":
            return str(row[2] or "")
    return ""


_MEMORY_WRITE_LOCK = threading.RLock()


@contextmanager
def write_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Yield a connection inside one ``BEGIN IMMEDIATE`` transaction.

    File-backed databases get a fresh short-lived connection, so concurrent route and
    background writes never share transaction state. In-memory databases keep the shared
    connection and serialize writers with a process lock.
    """
    path = database_path(conn)
    with (closing(connect(path)) if path else nullcontext(conn)) as target:
        guard = nullcontext() if path else _MEMORY_WRITE_LOCK
        with guard:
            target.execute("BEGIN IMMEDIATE")
            try:
                yield target
            except BaseException:
                if target.in_transaction:
                    target.execute("ROLLBACK")
                raise
            else:
                target.execute("COMMIT")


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


def json_object(value: object) -> dict:
    """Parse a JSON object column/value; invalid or non-object input becomes ``{}``."""
    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or not value:
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def json_list(value: object) -> list:
    """Parse a JSON list column/value; invalid or non-list input becomes ``[]``."""
    if isinstance(value, list):
        return value
    if not isinstance(value, str) or not value:
        return []
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return []
    return parsed if isinstance(parsed, list) else []


def safe_int(value: object) -> int:
    """Return value when it is a real int (not a bool), otherwise 0."""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value



V5_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_dispatches_pr_pending
    ON dispatches (pr_next_attempt_at)
    WHERE state = 'done' AND pushed = 1 AND pr_url = '';
"""

V6_INDEXES = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_candidates_one_ready
    ON candidates (ticket_id) WHERE state = 'ready';
CREATE UNIQUE INDEX IF NOT EXISTS idx_thread_bindings_one_active_write
    ON thread_bindings (thread_id) WHERE state = 'active' AND mode = 'write';
CREATE UNIQUE INDEX IF NOT EXISTS idx_routing_decisions_replay
    ON routing_decisions (replay_key) WHERE replay_key <> '';
CREATE UNIQUE INDEX IF NOT EXISTS idx_router_turns_client_message
    ON router_turns (session_id, client_message_id) WHERE client_message_id <> '';
"""

V10_NEW_TABLES = """
CREATE TABLE IF NOT EXISTS repo_baselines (
    repo_target        TEXT PRIMARY KEY,
    node_id            TEXT NOT NULL DEFAULT '',
    base_commit        TEXT NOT NULL DEFAULT '',
    verify_state       TEXT NOT NULL DEFAULT 'skipped',
    verify_command     TEXT NOT NULL DEFAULT '',
    verify_exit_code   INTEGER,
    verify_log_tail    TEXT NOT NULL DEFAULT '',
    verify_duration_ms INTEGER NOT NULL DEFAULT 0,
    full_state         TEXT NOT NULL DEFAULT 'skipped',
    full_command       TEXT NOT NULL DEFAULT '',
    full_exit_code     INTEGER,
    full_log_tail      TEXT NOT NULL DEFAULT '',
    full_duration_ms   INTEGER NOT NULL DEFAULT 0,
    probed_at          REAL NOT NULL,
    created_at         REAL NOT NULL,
    updated_at         REAL NOT NULL
);
"""

V10_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_tickets_parent ON tickets (parent_ticket_id);
"""

V11_NEW_TABLES = """
CREATE TABLE IF NOT EXISTS watchdog_findings (
    id            TEXT PRIMARY KEY,
    run_id        TEXT NOT NULL DEFAULT '',
    dedup_key     TEXT NOT NULL DEFAULT '',
    severity      TEXT NOT NULL DEFAULT 'info'
                  CHECK (severity IN ('info', 'warning', 'critical')),
    target_kind   TEXT NOT NULL DEFAULT 'dispatch',
    target_id     TEXT NOT NULL DEFAULT '',
    ticket_id     TEXT NOT NULL DEFAULT '',
    dispatch_id   TEXT NOT NULL DEFAULT '',
    node_id       TEXT NOT NULL DEFAULT '',
    signal_kind   TEXT NOT NULL DEFAULT '',
    summary       TEXT NOT NULL DEFAULT '',
    detail        TEXT NOT NULL DEFAULT '{}',
    source        TEXT NOT NULL DEFAULT 'rules',
    state         TEXT NOT NULL DEFAULT 'open'
                  CHECK (state IN ('open', 'resolved', 'ignored')),
    action        TEXT NOT NULL DEFAULT '',
    model         TEXT NOT NULL DEFAULT '',
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    resolved_at   REAL,
    resolved_by   TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_watchdog_findings_open_dedup
    ON watchdog_findings (dedup_key) WHERE state = 'open' AND dedup_key <> '';
CREATE INDEX IF NOT EXISTS idx_watchdog_findings_state
    ON watchdog_findings (state, created_at);
CREATE INDEX IF NOT EXISTS idx_watchdog_findings_target
    ON watchdog_findings (target_kind, target_id);
"""

V12_NEW_TABLES = """
CREATE TABLE IF NOT EXISTS memories (
    id          TEXT PRIMARY KEY,
    scope       TEXT NOT NULL DEFAULT 'global'
                CHECK (scope IN ('global', 'thread', 'ticket')),
    scope_id    TEXT NOT NULL DEFAULT '',
    key         TEXT NOT NULL DEFAULT '',
    content     TEXT NOT NULL,
    tags        TEXT NOT NULL DEFAULT '[]',
    refs        TEXT NOT NULL DEFAULT '{}',
    source      TEXT NOT NULL DEFAULT 'router',
    confidence  REAL NOT NULL DEFAULT 1.0,
    created_by  TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    expires_at  REAL,
    deleted_at  REAL,
    deleted_by  TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_memories_active_key
    ON memories (scope, scope_id, key) WHERE deleted_at IS NULL AND key <> '';
CREATE INDEX IF NOT EXISTS idx_memories_scope
    ON memories (scope, scope_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_memories_updated
    ON memories (updated_at);
"""

V13_NEW_TABLES = """
CREATE TABLE IF NOT EXISTS thread_observations (
    id          TEXT PRIMARY KEY,
    trigger_id  TEXT NOT NULL REFERENCES triggers(id),
    thread_id   TEXT NOT NULL REFERENCES threads(id),
    ticket_id   TEXT NOT NULL REFERENCES tickets(id),
    state       TEXT NOT NULL DEFAULT 'recorded',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    UNIQUE (trigger_id, ticket_id)
);
CREATE INDEX IF NOT EXISTS idx_thread_observations_ticket
    ON thread_observations (ticket_id, created_at);
CREATE INDEX IF NOT EXISTS idx_thread_observations_thread
    ON thread_observations (thread_id, created_at);
"""

V14_NEW_TABLES = """
CREATE TABLE IF NOT EXISTS router_chat_jobs (
    id                TEXT PRIMARY KEY,
    session_id        TEXT NOT NULL,
    principal         TEXT NOT NULL DEFAULT '{}',
    message           TEXT NOT NULL,
    client_message_id TEXT NOT NULL DEFAULT '',
    state             TEXT NOT NULL DEFAULT 'queued'
                      CHECK (state IN ('queued', 'running', 'done', 'failed', 'cancelled')),
    reply             TEXT NOT NULL DEFAULT '',
    actions           TEXT NOT NULL DEFAULT '[]',
    tools             TEXT NOT NULL DEFAULT '[]',
    error             TEXT NOT NULL DEFAULT '',
    cancel_requested  INTEGER NOT NULL DEFAULT 0,
    created_at        REAL NOT NULL,
    started_at        REAL,
    finished_at       REAL,
    updated_at        REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_router_chat_jobs_state
    ON router_chat_jobs (state, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_router_chat_jobs_client
    ON router_chat_jobs (session_id, client_message_id)
    WHERE client_message_id <> '';
"""

V15_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_thread_bindings_worker
    ON thread_bindings (worker_id, state) WHERE worker_id <> '';
"""
CURRENT_SCHEMA = (
    SCHEMA
    + V5_INDEXES
    + V6_INDEXES
    + V10_NEW_TABLES
    + V10_INDEXES
    + V11_NEW_TABLES
    + V12_NEW_TABLES
    + V13_NEW_TABLES
    + V14_NEW_TABLES
    + V15_INDEXES
)


def migrate(conn: sqlite3.Connection) -> int:
    """Create the current schema in a fresh database; refuse anything else."""
    current = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if current == SCHEMA_VERSION:
        return SCHEMA_VERSION
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            "database schema is from a newer release; start with a fresh data directory"
        )
    if current != 0:
        raise RuntimeError(
            "existing database is from another release; start with a fresh data directory"
            " (old data can be discarded)"
        )
    with write_transaction(conn) as tx:
        for statement in _statements(CURRENT_SCHEMA):
            tx.execute(statement)
        tx.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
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
