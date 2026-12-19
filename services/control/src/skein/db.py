"""Domain store: triggers, threads, tickets, workers, dispatches, router, outbox.

One process writes this SQLite database (WAL). Transcripts and evidence bytes live in the
content-addressed blob store, not here. Older databases are upgraded in place by additive,
idempotent migration steps recorded in ``schema_migrations``; each release has exactly one
owner for ``SCHEMA_VERSION`` (see docs/schema-migrations.md).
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

from skein import states

SCHEMA_VERSION = 17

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

# v8 tables are part of the fresh baseline and are also created by the v8 step with the
# same IF NOT EXISTS DDL, so a fresh database and an upgraded one converge.
_V8_TABLES = """
CREATE TABLE IF NOT EXISTS services (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    owner        TEXT NOT NULL DEFAULT '',
    environment  TEXT NOT NULL DEFAULT '',
    deploy_ref   TEXT NOT NULL DEFAULT '',
    repo_target  TEXT NOT NULL DEFAULT '',
    health_check TEXT NOT NULL DEFAULT '',
    dependencies TEXT NOT NULL DEFAULT '[]',
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL,
    UNIQUE (name)
);

CREATE TABLE IF NOT EXISTS service_events (
    id          TEXT PRIMARY KEY,
    service_id  TEXT NOT NULL REFERENCES services(id),
    kind        TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT '',
    external_id TEXT NOT NULL DEFAULT '',
    payload     TEXT NOT NULL DEFAULT '{}',
    occurred_at REAL NOT NULL,
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS incidents (
    id           TEXT PRIMARY KEY,
    service_id   TEXT NOT NULL REFERENCES services(id),
    environment  TEXT NOT NULL DEFAULT '',
    fingerprint  TEXT NOT NULL DEFAULT '',
    state        TEXT NOT NULL DEFAULT 'open',
    title        TEXT NOT NULL DEFAULT '',
    ticket_id    TEXT NOT NULL DEFAULT '',
    opened_at    REAL NOT NULL,
    updated_at   REAL NOT NULL,
    recovered_at REAL,
    closed_at    REAL
);
CREATE INDEX IF NOT EXISTS idx_incidents_service ON incidents (service_id, state);
CREATE UNIQUE INDEX IF NOT EXISTS idx_incidents_active_fingerprint
    ON incidents (service_id, environment, fingerprint)
    WHERE fingerprint <> '' AND state IN ('open','recovering','escalated');

CREATE TABLE IF NOT EXISTS incident_events (
    id          TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL REFERENCES incidents(id),
    kind        TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT '',
    external_id TEXT NOT NULL DEFAULT '',
    detail      TEXT NOT NULL DEFAULT '{}',
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_incident_events_incident
    ON incident_events (incident_id, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_incident_events_dedup
    ON incident_events (incident_id, kind, source, external_id)
    WHERE external_id <> '';

CREATE TABLE IF NOT EXISTS runbooks (
    id          TEXT PRIMARY KEY,
    service_id  TEXT NOT NULL DEFAULT '' REFERENCES services(id),
    environment TEXT NOT NULL DEFAULT '',
    title       TEXT NOT NULL,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS runbook_versions (
    runbook_id      TEXT NOT NULL REFERENCES runbooks(id),
    version         INTEGER NOT NULL,
    state           TEXT NOT NULL DEFAULT 'draft',
    preconditions   TEXT NOT NULL DEFAULT '[]',
    actions         TEXT NOT NULL DEFAULT '[]',
    rollback        TEXT NOT NULL DEFAULT '[]',
    escalation      TEXT NOT NULL DEFAULT '',
    approval        TEXT NOT NULL DEFAULT '',
    observe_window_s INTEGER NOT NULL DEFAULT 300,
    max_attempts    INTEGER NOT NULL DEFAULT 3,
    created_at      REAL NOT NULL,
    PRIMARY KEY (runbook_id, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_runbook_versions_one_enabled
    ON runbook_versions (runbook_id) WHERE state = 'enabled';

CREATE TABLE IF NOT EXISTS recovery_actions (
    id               TEXT PRIMARY KEY,
    incident_id      TEXT NOT NULL REFERENCES incidents(id),
    runbook_id       TEXT NOT NULL,
    runbook_version  INTEGER NOT NULL,
    action_kind      TEXT NOT NULL,
    action_name      TEXT NOT NULL DEFAULT '',
    target           TEXT NOT NULL,
    mode             TEXT NOT NULL,
    state            TEXT NOT NULL DEFAULT 'authorized',
    idempotency_key  TEXT NOT NULL,
    actor            TEXT NOT NULL DEFAULT '',
    attempts         INTEGER NOT NULL DEFAULT 0,
    observation_state TEXT NOT NULL DEFAULT '',
    observe_started_at REAL,
    created_at       REAL NOT NULL,
    updated_at       REAL NOT NULL,
    UNIQUE (idempotency_key)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_recovery_one_unsettled_per_target
    ON recovery_actions (target)
    WHERE state IN ('authorized','executing','unknown');
CREATE INDEX IF NOT EXISTS idx_recovery_actions_incident
    ON recovery_actions (incident_id, created_at);

CREATE TABLE IF NOT EXISTS recovery_attempts (
    id         TEXT PRIMARY KEY,
    action_id  TEXT NOT NULL REFERENCES recovery_actions(id),
    attempt    INTEGER NOT NULL,
    state      TEXT NOT NULL,
    output     TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_recovery_attempts_action
    ON recovery_attempts (action_id, attempt);

CREATE TABLE IF NOT EXISTS external_prs (
    id         TEXT PRIMARY KEY,
    repo_slug  TEXT NOT NULL,
    number     INTEGER NOT NULL,
    head_sha   TEXT NOT NULL DEFAULT '',
    state      TEXT NOT NULL DEFAULT 'open',
    title      TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (repo_slug, number)
);

CREATE TABLE IF NOT EXISTS pr_reviews (
    id             TEXT PRIMARY KEY,
    external_pr_id TEXT NOT NULL REFERENCES external_prs(id),
    head_sha       TEXT NOT NULL,
    verdict        TEXT NOT NULL,
    actor          TEXT NOT NULL,
    note           TEXT NOT NULL DEFAULT '',
    stale          INTEGER NOT NULL DEFAULT 0,
    created_at     REAL NOT NULL,
    UNIQUE (external_pr_id, head_sha)
);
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


# v6 additive columns: constants only, so existing rows are never rewritten.
_V6_COLUMNS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "triggers",
        (
            ("event_type", "ALTER TABLE triggers ADD COLUMN event_type TEXT NOT NULL DEFAULT ''"),
            ("audience", "ALTER TABLE triggers ADD COLUMN audience TEXT NOT NULL DEFAULT ''"),
            (
                "channel_message_id",
                "ALTER TABLE triggers ADD COLUMN channel_message_id TEXT NOT NULL DEFAULT ''",
            ),
            ("source_url", "ALTER TABLE triggers ADD COLUMN source_url TEXT NOT NULL DEFAULT ''"),
            ("verified_by", "ALTER TABLE triggers ADD COLUMN verified_by TEXT NOT NULL DEFAULT ''"),
            ("work_kind", "ALTER TABLE triggers ADD COLUMN work_kind TEXT NOT NULL DEFAULT ''"),
            ("work_id", "ALTER TABLE triggers ADD COLUMN work_id TEXT NOT NULL DEFAULT ''"),
            (
                "resume_attempts",
                "ALTER TABLE triggers ADD COLUMN resume_attempts INTEGER NOT NULL DEFAULT 0",
            ),
        ),
    ),
    (
        "tickets",
        (
            (
                "origin_trigger_id",
                "ALTER TABLE tickets ADD COLUMN origin_trigger_id TEXT NOT NULL DEFAULT ''",
            ),
        ),
    ),
    (
        "dispatches",
        (
            (
                "resume_decision_id",
                "ALTER TABLE dispatches ADD COLUMN resume_decision_id TEXT NOT NULL DEFAULT ''",
            ),
            (
                "resume_trigger_id",
                "ALTER TABLE dispatches ADD COLUMN resume_trigger_id TEXT NOT NULL DEFAULT ''",
            ),
            (
                "resume_context",
                "ALTER TABLE dispatches ADD COLUMN resume_context TEXT NOT NULL DEFAULT '{}'",
            ),
        ),
    ),
    (
        "audit",
        (
            ("ticket_id", "ALTER TABLE audit ADD COLUMN ticket_id TEXT NOT NULL DEFAULT ''"),
            ("work_kind", "ALTER TABLE audit ADD COLUMN work_kind TEXT NOT NULL DEFAULT ''"),
            ("work_id", "ALTER TABLE audit ADD COLUMN work_id TEXT NOT NULL DEFAULT ''"),
        ),
    ),
    (
        "router_turns",
        (
            (
                "client_message_id",
                "ALTER TABLE router_turns ADD COLUMN client_message_id TEXT NOT NULL DEFAULT ''",
            ),
        ),
    ),
)

# Unique/partial indexes that encode the v6 invariants. They are created only after the
# cleanup/backfill below: legacy rows can hold duplicates the indexes must reject.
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

# Ticket states that keep a Thread binding: anything still in flight or awaiting a person.
_ACTIVE_TICKET_STATES = states.ACTIVE_TICKET_STATES


def _apply_v6_bindings_and_ledgers(conn: sqlite3.Connection) -> None:
    """v6: bindings, decision ledgers, additive columns, invariants and backfill."""
    if _step_applied(conn, "v6.bindings_and_ledgers"):
        return
    for statement in _statements(V6_NEW_TABLES):
        conn.execute(statement)
    for table, columns in _V6_COLUMNS:
        # PRAGMA rows are positional: migrate() also runs on plain connections.
        existing = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        for column, ddl in columns:
            if column not in existing:
                conn.execute(ddl)
    diagnostics = _v6_cleanup_and_backfill(conn)
    for statement in _statements(V6_INDEXES):
        conn.execute(statement)
    _record_step(conn, "v6.bindings_and_ledgers", diagnostics)


def _apply_v7_outbox_updated(conn: sqlite3.Connection) -> None:
    """v7: outbox.updated_at, so the disclosure inbox orders by last change."""
    if _step_applied(conn, "v7.outbox_updated"):
        return
    # PRAGMA rows are positional: the step also runs through plain sqlite3 handles.
    existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(outbox)")}
    if "updated_at" not in existing:
        conn.execute("ALTER TABLE outbox ADD COLUMN updated_at REAL NOT NULL DEFAULT 0")
    backfilled = conn.execute(
        "UPDATE outbox SET updated_at = created_at WHERE updated_at = 0"
    ).rowcount
    _record_step(
        conn, "v7.outbox_updated", f"outbox updated_at ({backfilled} rows backfilled)"
    )


_V8_TICKET_COLUMNS = (
    ("service_id", "ALTER TABLE tickets ADD COLUMN service_id TEXT NOT NULL DEFAULT ''"),
    ("reproduction", "ALTER TABLE tickets ADD COLUMN reproduction TEXT NOT NULL DEFAULT ''"),
    ("acceptance", "ALTER TABLE tickets ADD COLUMN acceptance TEXT NOT NULL DEFAULT '[]'"),
)


def _apply_v8_p2_tables(conn: sqlite3.Connection) -> None:
    """v8: P2 tables and the ticket columns those features read."""
    if _step_applied(conn, "v8.p2_tables"):
        return
    for statement in _statements(_V8_TABLES):
        conn.execute(statement)
    # PRAGMA rows are positional: the step also runs through plain sqlite3 handles.
    existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(tickets)")}
    for column, ddl in _V8_TICKET_COLUMNS:
        if column not in existing:
            conn.execute(ddl)
    _record_step(
        conn,
        "v8.p2_tables",
        "P2 tables (services/incidents/runbooks/recovery/external-prs) + ticket columns",
    )


_V16_LEGACY_TABLES = (
    "pr_reviews",
    "external_prs",
    "recovery_attempts",
    "recovery_actions",
    "runbook_versions",
    "runbooks",
    "incident_events",
    "incidents",
    "service_events",
    "services",
)


def _apply_v16_drop_legacy_p2(conn: sqlite3.Connection) -> None:
    """v16: drop the P2 operations tables and ticket column left by the old core."""
    if _step_applied(conn, "v16.drop_legacy_p2"):
        return
    for table in _V16_LEGACY_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(tickets)")}
    if "service_id" in columns:
        conn.execute("ALTER TABLE tickets DROP COLUMN service_id")
    _record_step(
        conn,
        "v16.drop_legacy_p2",
        "drop legacy P2 operations tables and tickets.service_id",
    )


def _apply_v17_collapse_assigned(conn: sqlite3.Connection) -> None:
    """v17: ``assigned`` and ``running`` both meant "worker active"; keep only running."""
    if _step_applied(conn, "v17.collapse_assigned"):
        return
    conn.execute("UPDATE tickets SET status = 'running' WHERE status = 'assigned'")
    _record_step(conn, "v17.collapse_assigned", "merge assigned tickets into running")


_V9_COLUMNS = (
    (
        "tickets",
        (("scope", "ALTER TABLE tickets ADD COLUMN scope TEXT NOT NULL DEFAULT '{}'"),),
    ),
    (
        "triggers",
        (
            ("outcome", "ALTER TABLE triggers ADD COLUMN outcome TEXT NOT NULL DEFAULT ''"),
            (
                "outcome_note",
                "ALTER TABLE triggers ADD COLUMN outcome_note TEXT NOT NULL DEFAULT ''",
            ),
        ),
    ),
)


def _apply_v9_scope_and_followup(conn: sqlite3.Connection) -> None:
    """v9: ticket scope rules and per-follow-up outcomes on triggers."""
    if _step_applied(conn, "v9.scope_and_followup"):
        return
    for table, columns in _V9_COLUMNS:
        # PRAGMA rows are positional: the step also runs through plain sqlite3 handles.
        existing = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        for column, ddl in columns:
            if column not in existing:
                conn.execute(ddl)
    _record_step(
        conn,
        "v9.scope_and_followup",
        "ticket scope + trigger follow-up outcome columns",
    )


# v10 tables are part of the fresh baseline and are also created by the v10 step with the
# same IF NOT EXISTS DDL, so a fresh database and an upgraded one converge.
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

_V10_COLUMNS = (
    (
        "tickets",
        (
            (
                "execution",
                "ALTER TABLE tickets ADD COLUMN execution TEXT NOT NULL DEFAULT '{}'",
            ),
            (
                "parent_ticket_id",
                "ALTER TABLE tickets ADD COLUMN parent_ticket_id TEXT NOT NULL DEFAULT ''",
            ),
        ),
    ),
)

V10_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_tickets_parent ON tickets (parent_ticket_id);
"""


def _apply_v10_execution_and_baselines(conn: sqlite3.Connection) -> None:
    """v10: per-ticket execution overrides, split parents and repository baselines."""
    if _step_applied(conn, "v10.execution_and_baselines"):
        return
    for statement in _statements(V10_NEW_TABLES):
        conn.execute(statement)
    for table, columns in _V10_COLUMNS:
        # PRAGMA rows are positional: the step also runs through plain sqlite3 handles.
        existing = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        for column, ddl in columns:
            if column not in existing:
                conn.execute(ddl)
    for statement in _statements(V10_INDEXES):
        conn.execute(statement)
    _record_step(
        conn,
        "v10.execution_and_baselines",
        "ticket execution overrides, split parent and repo_baselines table",
    )


# v11 tables are part of the fresh baseline and are also created by the v11 step with the
# same IF NOT EXISTS DDL, so a fresh database and an upgraded one converge.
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


def _apply_v11_watchdog_findings(conn: sqlite3.Connection) -> None:
    """v11: durable findings reported by the external Watchdog agent."""
    if _step_applied(conn, "v11.watchdog_findings"):
        return
    for statement in _statements(V11_NEW_TABLES):
        conn.execute(statement)
    _record_step(conn, "v11.watchdog_findings", "watchdog_findings table")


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


def _apply_v12_memories(conn: sqlite3.Connection) -> None:
    """v12: durable Router memory entries with scope and soft delete."""
    if _step_applied(conn, "v12.memories"):
        return
    for statement in _statements(V12_NEW_TABLES):
        conn.execute(statement)
    _record_step(conn, "v12.memories", "memories table")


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


def _apply_v13_thread_observations(conn: sqlite3.Connection) -> None:
    """v13: durable observations recorded for tickets observing another Thread."""
    if _step_applied(conn, "v13.thread_observations"):
        return
    for statement in _statements(V13_NEW_TABLES):
        conn.execute(statement)
    _record_step(conn, "v13.thread_observations", "thread_observations table")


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


def _apply_v14_router_chat_jobs(conn: sqlite3.Connection) -> None:
    """v14: durable full-duplex Router chat jobs."""
    if _step_applied(conn, "v14.router_chat_jobs"):
        return
    for statement in _statements(V14_NEW_TABLES):
        conn.execute(statement)
    _record_step(conn, "v14.router_chat_jobs", "router_chat_jobs table")


V15_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_thread_bindings_worker
    ON thread_bindings (worker_id, state) WHERE worker_id <> '';
"""


def _apply_v15_unified_bindings(conn: sqlite3.Connection) -> None:
    """v15: fold worker write subscriptions into thread_bindings and drop subscriptions.

    thread_bindings becomes the single Thread ownership model: a write binding names the
    owning ticket (and its live worker in ``worker_id``), while observe bindings let other
    tickets follow a Thread without a worker. Legacy active write subscriptions are copied
    into the matching binding before the old table is dropped.
    """
    if _step_applied(conn, "v15.unified_bindings"):
        return
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(thread_bindings)")}
    if "worker_id" not in columns:
        conn.execute(
            "ALTER TABLE thread_bindings ADD COLUMN worker_id TEXT NOT NULL DEFAULT ''"
        )
    migrated = 0
    has_subscriptions = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'subscriptions'"
        ).fetchone()
        is not None
    )
    if has_subscriptions:
        conn.execute(
            "INSERT OR IGNORE INTO thread_bindings"
            " (thread_id, work_kind, work_id, mode, state, created_at, released_at,"
            "  worker_id)"
            " SELECT thread_id, 'ticket', ticket_id, 'write', 'active', created_at,"
            "        NULL, ''"
            " FROM subscriptions WHERE state = 'active' AND mode = 'write'"
            " ORDER BY created_at, rowid"
        )
        cursor = conn.execute(
            "UPDATE thread_bindings SET worker_id = COALESCE(("
            "  SELECT s.worker_id FROM subscriptions AS s"
            "   WHERE s.thread_id = thread_bindings.thread_id"
            "     AND s.ticket_id = thread_bindings.work_id"
            "     AND s.state = 'active' AND s.mode = 'write'"
            "   ORDER BY s.created_at DESC, s.rowid DESC LIMIT 1"
            "), '')"
            " WHERE state = 'active' AND mode = 'write' AND work_kind = 'ticket'"
        )
        migrated = max(cursor.rowcount, 0)
    conn.execute(
        "UPDATE thread_bindings SET worker_id = ''"
        " WHERE state <> 'active' OR mode <> 'write'"
    )
    if has_subscriptions:
        conn.execute("DROP TABLE subscriptions")
    for statement in _statements(V15_INDEXES):
        conn.execute(statement)
    _record_step(
        conn,
        "v15.unified_bindings",
        f"thread_bindings.worker_id; subscriptions dropped (bindings updated={migrated})",
    )


def _v6_cleanup_and_backfill(conn: sqlite3.Connection) -> str:
    """Make legacy rows satisfy the v6 invariants, then fill the new columns.

    Everything here works on positional rows: the step also runs through plain
    ``sqlite3.connect`` handles. The returned summary lands in schema_migrations.detail.
    """
    now = time.time()
    superseded, groups = _v6_supersede_ready_candidates(conn, now)
    subscriptions = _v6_release_duplicate_subscriptions(conn, now)
    bindings, binding_conflicts = _v6_backfill_thread_bindings(conn, now)
    triggers = _v6_backfill_trigger_work(conn)
    origins = _v6_backfill_ticket_origin(conn)
    audits, unparsed = _v6_backfill_audit(conn)
    decisions = _v6_backfill_authorization_decisions(conn)
    return (
        f"ready-candidates superseded={superseded} tickets={groups};"
        f" duplicate-subscriptions released={subscriptions};"
        f" ticket-bindings={bindings} conflicts={binding_conflicts};"
        f" trigger-work={triggers};"
        f" ticket-origins={origins}; audit-rows={audits} unparsed={unparsed};"
        f" authorization-decisions={decisions}"
    )


def _v6_supersede_ready_candidates(
    conn: sqlite3.Connection, now: float
) -> tuple[int, int]:
    groups = conn.execute(
        "SELECT ticket_id, COUNT(*) FROM candidates WHERE state = 'ready'"
        " GROUP BY ticket_id HAVING COUNT(*) > 1"
    ).fetchall()
    superseded = 0
    for (ticket_id, _count) in groups:
        rows = conn.execute(
            "SELECT id, head_sha FROM candidates WHERE ticket_id = ? AND state = 'ready'"
            " ORDER BY created_at DESC, rowid DESC",
            (ticket_id,),
        ).fetchall()
        keeper = str(rows[0][0])
        conn.execute(
            "UPDATE tickets SET current_candidate_id = ?, updated_at = ? WHERE id = ?",
            (keeper, now, ticket_id),
        )
        for candidate_id, head_sha in rows[1:]:
            conn.execute(
                "UPDATE candidates SET state = 'superseded', updated_at = ? WHERE id = ?",
                (now, candidate_id),
            )
            record_audit(
                conn,
                "skein",
                "migration.candidate_superseded",
                {
                    "ticket_id": ticket_id,
                    "candidate_id": candidate_id,
                    "kept_candidate_id": keeper,
                    "head_sha": str(head_sha or ""),
                },
            )
            superseded += 1
    return superseded, len(groups)


def _v6_release_duplicate_subscriptions(conn: sqlite3.Connection, now: float) -> int:
    """Keep at most one active write subscription per Thread and per Ticket.

    The survivor is the newest row whose worker is still idle/busy; a group without such
    a worker releases every row (none can be the live writer). Releasing is recorded so an
    operator can see what the migration took away.
    """
    if (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'subscriptions'"
        ).fetchone()
        is None
    ):
        return 0
    released = 0
    for key in ("thread_id", "ticket_id"):
        groups = conn.execute(
            f"SELECT {key} FROM subscriptions WHERE state = 'active' AND mode = 'write'"
            f" GROUP BY {key} HAVING COUNT(*) > 1"
        ).fetchall()
        for (value,) in groups:
            rows = conn.execute(
                "SELECT s.rowid, s.worker_id, s.thread_id, s.ticket_id, w.state"
                " FROM subscriptions AS s LEFT JOIN workers AS w ON w.id = s.worker_id"
                f" WHERE s.state = 'active' AND s.mode = 'write' AND s.{key} = ?"
                " ORDER BY CASE WHEN w.state IN ('idle', 'busy') THEN 0 ELSE 1 END,"
                " s.created_at DESC, s.worker_id",
                (value,),
            ).fetchall()
            survivor = rows[0][0] if rows and str(rows[0][4] or "") in ("idle", "busy") else None
            for rowid, worker_id, thread_id, ticket_id, _worker_state in rows:
                if survivor is not None and rowid == survivor:
                    continue
                conn.execute(
                    "UPDATE subscriptions SET state = 'released', released_at = ? WHERE rowid = ?",
                    (now, rowid),
                )
                record_audit(
                    conn,
                    "skein",
                    "migration.subscription_released",
                    {
                        "thread_id": thread_id,
                        "ticket_id": ticket_id,
                        "worker_id": worker_id,
                        "reason": "duplicate_active_writer",
                    },
                )
                released += 1
    return released


def _v6_backfill_thread_bindings(conn: sqlite3.Connection, now: float) -> tuple[int, int]:
    placeholders = ", ".join("?" for _ in _ACTIVE_TICKET_STATES)
    rows = conn.execute(
        "SELECT id, thread_id, created_at FROM tickets"
        f" WHERE status IN ({placeholders})"
        " ORDER BY thread_id, created_at DESC, rowid DESC",
        _ACTIVE_TICKET_STATES,
    ).fetchall()
    writers: dict[str, str] = {}
    inserted = 0
    conflicts = 0
    for ticket_id, thread_id, created_at in rows:
        # One active writer per Thread: the newest ticket writes, older ones observe. The
        # demotion is audited so an operator can see which ticket lost the Thread.
        keeper = writers.get(str(thread_id))
        mode = "observe" if keeper is not None else "write"
        if keeper is None:
            writers[str(thread_id)] = str(ticket_id)
        cursor = conn.execute(
            "INSERT OR IGNORE INTO thread_bindings"
            " (thread_id, work_kind, work_id, mode, state, created_at)"
            " VALUES (?, 'ticket', ?, ?, 'active', ?)",
            (thread_id, ticket_id, mode, created_at or now),
        )
        inserted += max(cursor.rowcount, 0)
        if keeper is not None and cursor.rowcount > 0:
            conflicts += 1
            record_audit(
                conn,
                "skein",
                "migration.binding_conflict",
                {
                    "thread_id": thread_id,
                    "work_kind": "ticket",
                    "work_id": ticket_id,
                    "kept_work_id": keeper,
                    "mode": "observe",
                    "reason": "duplicate_active_writer",
                },
            )
    return inserted, conflicts


def _v6_backfill_trigger_work(conn: sqlite3.Connection) -> int:
    cursor = conn.execute(
        "UPDATE triggers SET work_kind = 'ticket', work_id = ticket_id"
        " WHERE ticket_id IS NOT NULL AND ticket_id <> ''"
        " AND (work_kind = '' OR work_id = '')"
    )
    return max(cursor.rowcount, 0)


def _v6_backfill_ticket_origin(conn: sqlite3.Connection) -> int:
    cursor = conn.execute(
        "UPDATE tickets SET origin_trigger_id = ("
        "  SELECT t.id FROM triggers AS t WHERE t.ticket_id = tickets.id"
        "  ORDER BY t.created_at, t.rowid LIMIT 1)"
        " WHERE origin_trigger_id = '' AND EXISTS ("
        "  SELECT 1 FROM triggers AS t WHERE t.ticket_id = tickets.id)"
    )
    return max(cursor.rowcount, 0)


def _v6_backfill_audit(conn: sqlite3.Connection) -> tuple[int, int]:
    """Carry ticket_id from audit ``detail`` JSON into the indexed columns, in chunks."""
    last = 0
    updated = 0
    unparsed = 0
    while True:
        rows = conn.execute(
            "SELECT id, detail FROM audit WHERE id > ? AND ticket_id = ''"
            " ORDER BY id LIMIT 500",
            (last,),
        ).fetchall()
        if not rows:
            break
        for audit_id, detail in rows:
            last = audit_id
            try:
                parsed = json.loads(str(detail or "{}"))
            except (TypeError, ValueError):
                unparsed += 1
                continue
            ticket = str(parsed.get("ticket_id") or "") if isinstance(parsed, dict) else ""
            if not ticket:
                continue
            conn.execute(
                "UPDATE audit SET ticket_id = ?, work_kind = 'ticket', work_id = ? WHERE id = ?",
                (ticket, ticket, audit_id),
            )
            updated += 1
    return updated, unparsed


def _v6_backfill_authorization_decisions(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        "SELECT id, actor, detail, created_at FROM audit WHERE action = 'review'"
        " ORDER BY created_at, id"
    ).fetchall()
    versions: dict[str, int] = {}
    inserted = 0
    for audit_id, actor, detail, created_at in rows:
        try:
            parsed = json.loads(str(detail or "{}"))
        except (TypeError, ValueError):
            continue
        if not isinstance(parsed, dict):
            continue
        ticket = str(parsed.get("ticket_id") or "")
        decision = str(parsed.get("decision") or "")
        if not ticket or decision not in ("approve", "reject"):
            continue
        version = versions.get(ticket, 0) + 1
        versions[ticket] = version
        conn.execute(
            "INSERT OR IGNORE INTO authorization_decisions"
            " (id, work_kind, work_id, kind, decision, actor, actor_kind, source,"
            "  candidate_id, dispatch_id, head_sha, version, created_at)"
            " VALUES (?, 'ticket', ?, 'review', ?, ?, 'human', '', ?, ?, ?, ?, ?)",
            (
                f"dec-{audit_id}",
                ticket,
                decision,
                str(actor or ""),
                str(parsed.get("candidate_id") or ""),
                str(parsed.get("dispatch_id") or ""),
                str(parsed.get("head_sha") or ""),
                version,
                created_at,
            ),
        )
        inserted += 1
    return inserted


def migrate(conn: sqlite3.Connection, *, backup: bool = False) -> int:
    """Create or upgrade the database to the current schema version.

    A fresh database (``user_version`` 0) runs the whole baseline DDL. Versions 3 to 9 are
    upgraded in place: every statement is ``IF NOT EXISTS``/additive and each logical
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
    if current not in (0, *range(3, SCHEMA_VERSION + 1)):
        raise RuntimeError(
            "database schema is from an older release; start with a fresh data directory"
        )
    if current == SCHEMA_VERSION:
        return SCHEMA_VERSION
    if backup and 0 < current < SCHEMA_VERSION:
        _backup_before_upgrade(conn, current)
    with write_transaction(conn) as tx:
        for statement in _statements(SCHEMA):
            tx.execute(statement)
        tx.execute(SCHEMA_MIGRATIONS_TABLE)
        _apply_v5_dispatch_pr_retry(tx)
        _apply_v6_bindings_and_ledgers(tx)
        _apply_v7_outbox_updated(tx)
        _apply_v8_p2_tables(tx)
        _apply_v9_scope_and_followup(tx)
        _apply_v10_execution_and_baselines(tx)
        _apply_v11_watchdog_findings(tx)
        _apply_v12_memories(tx)
        _apply_v13_thread_observations(tx)
        _apply_v14_router_chat_jobs(tx)
        _apply_v15_unified_bindings(tx)
        _apply_v16_drop_legacy_p2(tx)
        _apply_v17_collapse_assigned(tx)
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
