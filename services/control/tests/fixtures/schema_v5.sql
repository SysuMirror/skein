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
