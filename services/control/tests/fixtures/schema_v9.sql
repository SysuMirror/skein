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
    service_id  TEXT NOT NULL DEFAULT '',
    reproduction TEXT NOT NULL DEFAULT '',
    acceptance  TEXT NOT NULL DEFAULT '[]',
    scope       TEXT NOT NULL DEFAULT '{}',
    UNIQUE (source, external_id)
);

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

CREATE TABLE IF NOT EXISTS incident_events (
    id          TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL REFERENCES incidents(id),
    kind        TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT '',
    external_id TEXT NOT NULL DEFAULT '',
    detail      TEXT NOT NULL DEFAULT '{}',
    created_at  REAL NOT NULL
);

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

CREATE TABLE IF NOT EXISTS recovery_attempts (
    id         TEXT PRIMARY KEY,
    action_id  TEXT NOT NULL REFERENCES recovery_actions(id),
    attempt    INTEGER NOT NULL,
    state      TEXT NOT NULL,
    output     TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL,
    finished_at REAL
);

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

CREATE TABLE IF NOT EXISTS schema_migrations (
    name       TEXT PRIMARY KEY,
    applied_at REAL NOT NULL,
    detail     TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_triggers_state ON triggers (state, created_at);

CREATE INDEX IF NOT EXISTS idx_triggers_thread ON triggers (thread_id, created_at);

CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets (status);

CREATE INDEX IF NOT EXISTS idx_tickets_thread ON tickets (thread_id);

CREATE INDEX IF NOT EXISTS idx_workers_state ON workers (state, last_seen);

CREATE INDEX IF NOT EXISTS idx_workers_thread ON workers (thread_id, state);

CREATE INDEX IF NOT EXISTS idx_dispatches_ticket ON dispatches (ticket_id, updated_at);

CREATE INDEX IF NOT EXISTS idx_dispatches_node ON dispatches (node_id, state);

CREATE INDEX IF NOT EXISTS idx_dispatches_worker ON dispatches (worker_id, updated_at);

CREATE INDEX IF NOT EXISTS idx_candidates_ticket ON candidates (ticket_id, created_at);

CREATE INDEX IF NOT EXISTS idx_candidates_dispatch ON candidates (dispatch_id);

CREATE INDEX IF NOT EXISTS idx_subscriptions_thread ON subscriptions (thread_id, state);

CREATE INDEX IF NOT EXISTS idx_verifications_ticket ON verifications (ticket_id, created_at);

CREATE INDEX IF NOT EXISTS idx_control_verifications_ticket
    ON control_verifications (ticket_id, created_at);

CREATE INDEX IF NOT EXISTS idx_control_verifications_dispatch
    ON control_verifications (dispatch_id, head_sha);

CREATE INDEX IF NOT EXISTS idx_router_messages ON router_messages (session_id, created_at);

CREATE UNIQUE INDEX idx_router_one_running
    ON router_turns (session_id) WHERE state = 'running';

CREATE INDEX IF NOT EXISTS idx_outbox_due ON outbox (state, next_attempt_at);

CREATE INDEX IF NOT EXISTS idx_incidents_service ON incidents (service_id, state);

CREATE UNIQUE INDEX idx_incidents_active_fingerprint
    ON incidents (service_id, environment, fingerprint)
    WHERE fingerprint <> '' AND state IN ('open','recovering','escalated');

CREATE INDEX IF NOT EXISTS idx_incident_events_incident
    ON incident_events (incident_id, created_at);

CREATE UNIQUE INDEX idx_incident_events_dedup
    ON incident_events (incident_id, kind, source, external_id)
    WHERE external_id <> '';

CREATE UNIQUE INDEX idx_runbook_versions_one_enabled
    ON runbook_versions (runbook_id) WHERE state = 'enabled';

CREATE UNIQUE INDEX idx_recovery_one_unsettled_per_target
    ON recovery_actions (target)
    WHERE state IN ('authorized','executing','unknown');

CREATE INDEX IF NOT EXISTS idx_recovery_actions_incident
    ON recovery_actions (incident_id, created_at);

CREATE INDEX IF NOT EXISTS idx_recovery_attempts_action
    ON recovery_attempts (action_id, attempt);

CREATE INDEX IF NOT EXISTS idx_audit_created ON audit (created_at);

CREATE INDEX IF NOT EXISTS idx_llm_calls_session ON llm_calls (session_id, created_at);

CREATE INDEX IF NOT EXISTS idx_llm_calls_created ON llm_calls (created_at);

CREATE INDEX IF NOT EXISTS idx_thread_links_thread ON thread_links (thread_id);

CREATE INDEX IF NOT EXISTS idx_thread_bindings_work
    ON thread_bindings (work_kind, work_id, state);

CREATE INDEX IF NOT EXISTS idx_authorization_decisions_work
    ON authorization_decisions (work_kind, work_id, created_at);

CREATE INDEX IF NOT EXISTS idx_authorization_decisions_actor
    ON authorization_decisions (actor, created_at);

CREATE INDEX IF NOT EXISTS idx_routing_decisions_session
    ON routing_decisions (session_id, created_at);

CREATE INDEX IF NOT EXISTS idx_routing_decisions_ticket
    ON routing_decisions (ticket_id, created_at);

CREATE INDEX IF NOT EXISTS idx_routing_decisions_trigger
    ON routing_decisions (trigger_id, created_at);

CREATE INDEX IF NOT EXISTS idx_routing_decisions_state
    ON routing_decisions (state, created_at);

CREATE INDEX IF NOT EXISTS idx_dispatches_pr_pending ON dispatches (pr_next_attempt_at) WHERE state = 'done' AND pushed = 1 AND pr_url = '';

CREATE UNIQUE INDEX idx_candidates_one_ready
    ON candidates (ticket_id) WHERE state = 'ready';

CREATE UNIQUE INDEX idx_subscriptions_one_writer_ticket
    ON subscriptions (ticket_id) WHERE state = 'active' AND mode = 'write';

CREATE UNIQUE INDEX idx_subscriptions_one_writer_thread
    ON subscriptions (thread_id) WHERE state = 'active' AND mode = 'write';

CREATE UNIQUE INDEX idx_thread_bindings_one_active_write
    ON thread_bindings (thread_id) WHERE state = 'active' AND mode = 'write';

CREATE UNIQUE INDEX idx_routing_decisions_replay
    ON routing_decisions (replay_key) WHERE replay_key <> '';

CREATE UNIQUE INDEX idx_router_turns_client_message
    ON router_turns (session_id, client_message_id) WHERE client_message_id <> '';
