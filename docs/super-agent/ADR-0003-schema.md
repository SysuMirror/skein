# ADR-0003: Schema v5 — Conversation, Context Bundle, Memory, Sandbox

- Status: **Proposed**
- Date: 2026-12-05
- Related: [README](README.md), [ADR-0001](ADR-0001-layers.md), [ADR-0002](ADR-0002-memory-and-routing.md)
- Baseline: schema v4 (`services/control/src/skein/db.py`)

## Context

目标模型新增了四个持久概念：Conversation、Context Bundle、Memory Block、Sandbox。
现有 schema 已经有 `threads`、`tickets`、`workers`、`dispatches`、`subscriptions`、
`router_sessions`、`candidates`、`verifications`、`nodes` 等表，但：

- 没有 Conversation；Ticket 同时承担上下文/执行/验收；
- 没有 Context Bundle；跨会话只能靠直接读 transcript；
- 没有 Memory 版本和人工修正审计；
- `workers` 是节点执行记录，没有 `conversation_id` / `sandbox_id` / `context_bundle_id`；
- `subscriptions` 绑在 worker/ticket 上，不是 Conversation ↔ Thread。

本 ADR 给出 v5 的目标表、约束和 v4 → v5 迁移方案。**不重命名现有表**，降低迁移风险；
`workers` 保留表名，但语义改为逻辑 Worker；`nodes` 继续表示 Execution Host。

## Decision

### 0. 关系总览

```text
conversations 1 ── N conversation_messages
conversations 1 ── N conversation_threads N ── 1 threads
conversations 1 ── N workers 1 ── 1 sandboxes
workers       N ── 1 context_bundles 1 ── N context_bundle_items
conversations 1 ── N memory_blocks 1 ── N memory_versions
conversations 1 ── N tickets
conversations 1 ── N artifacts
conversations N ── N conversations        (conversation_edges)
```

`workers` 是逻辑执行记录；`dispatches` 仍然是节点通道上的租约/尝试。`nodes` 是
Execution Host；`sandboxes` 是它创建的环境。

### 1. 新表

以下 SQL 是 SQLite 目标定义（与现有 `db.py` 风格一致）。

```sql
-- A conversation is the durable context container. It is not an execution.
CREATE TABLE IF NOT EXISTS conversations (
    id              TEXT PRIMARY KEY,
    title           TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL DEFAULT 'task',      -- task|thread|feedback|router
    status          TEXT NOT NULL DEFAULT 'active',    -- active|idle|archived
    channel         TEXT NOT NULL DEFAULT '',          -- console|github|feedback|...
    owner           TEXT NOT NULL DEFAULT '',
    visibility      TEXT NOT NULL DEFAULT 'team',      -- private|team|public
    summary         TEXT NOT NULL DEFAULT '',
    current_focus   TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conversations_status
    ON conversations (status, updated_at);
CREATE INDEX IF NOT EXISTS idx_conversations_owner
    ON conversations (owner, updated_at);
CREATE INDEX IF NOT EXISTS idx_conversations_channel
    ON conversations (channel, updated_at);

-- Messages are the raw conversation record; memory blocks are curated.
CREATE TABLE IF NOT EXISTS conversation_messages (
    id              TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    role            TEXT NOT NULL,                     -- user|router|worker|system|tool
    channel         TEXT NOT NULL DEFAULT '',
    actor           TEXT NOT NULL DEFAULT '',
    content         TEXT NOT NULL DEFAULT '',
    trigger_id      TEXT,
    worker_id       TEXT,
    turn_id         TEXT,
    metadata        TEXT NOT NULL DEFAULT '{}',
    created_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conversation_messages
    ON conversation_messages (conversation_id, created_at);

CREATE TABLE IF NOT EXISTS conversation_participants (
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    principal       TEXT NOT NULL,
    role            TEXT NOT NULL DEFAULT 'member',
    channel         TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL,
    PRIMARY KEY (conversation_id, principal, channel)
);

-- The durable Thread subscription lives on the Conversation, not the Worker.
CREATE TABLE IF NOT EXISTS conversation_threads (
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    thread_id       TEXT NOT NULL REFERENCES threads(id),
    mode            TEXT NOT NULL DEFAULT 'write',     -- observe|write
    state           TEXT NOT NULL DEFAULT 'active',    -- active|paused
    created_at      REAL NOT NULL,
    released_at     REAL,
    PRIMARY KEY (conversation_id, thread_id)
);
CREATE INDEX IF NOT EXISTS idx_conversation_threads_thread
    ON conversation_threads (thread_id, state);
CREATE INDEX IF NOT EXISTS idx_conversation_threads_conversation
    ON conversation_threads (conversation_id, state);

-- Conversation graph: derived_from|related_to|supersedes|forked_from|merged_into
CREATE TABLE IF NOT EXISTS conversation_edges (
    id          TEXT PRIMARY KEY,
    from_id     TEXT NOT NULL REFERENCES conversations(id),
    to_id       TEXT NOT NULL REFERENCES conversations(id),
    kind        TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    UNIQUE (from_id, to_id, kind),
    CHECK (from_id <> to_id)
);
CREATE INDEX IF NOT EXISTS idx_conversation_edges_from
    ON conversation_edges (from_id, kind);
CREATE INDEX IF NOT EXISTS idx_conversation_edges_to
    ON conversation_edges (to_id, kind);

-- One bundle is one bounded context view for one worker execution.
CREATE TABLE IF NOT EXISTS context_bundles (
    id              TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    purpose         TEXT NOT NULL DEFAULT '',
    token_budget    INTEGER NOT NULL DEFAULT 0,
    state           TEXT NOT NULL DEFAULT 'building',  -- building|ready|consumed
    manifest        TEXT NOT NULL DEFAULT '{}',
    created_by      TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_context_bundles_conversation
    ON context_bundles (conversation_id, created_at);

CREATE TABLE IF NOT EXISTS context_bundle_items (
    id                    TEXT PRIMARY KEY,
    bundle_id             TEXT NOT NULL REFERENCES context_bundles(id),
    source_type           TEXT NOT NULL,               -- message|memory|artifact|ticket|pr|thread
    source_id             TEXT NOT NULL,
    source_conversation_id TEXT NOT NULL DEFAULT '',
    rank                  INTEGER NOT NULL DEFAULT 0,
    reason                TEXT NOT NULL DEFAULT '',
    redacted              INTEGER NOT NULL DEFAULT 0,
    snapshot_sha          TEXT NOT NULL DEFAULT '',
    created_at            REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_context_bundle_items
    ON context_bundle_items (bundle_id, rank);

-- Curated memory. scope='router' has conversation_id = NULL.
CREATE TABLE IF NOT EXISTS memory_blocks (
    id              TEXT PRIMARY KEY,
    scope           TEXT NOT NULL DEFAULT 'conversation', -- router|conversation
    conversation_id TEXT,
    kind            TEXT NOT NULL DEFAULT 'fact',      -- core|summary|decision|fact|open_loop|preference|constraint
    label           TEXT NOT NULL DEFAULT '',
    content         TEXT NOT NULL DEFAULT '',
    tokens          INTEGER NOT NULL DEFAULT 0,
    priority        INTEGER NOT NULL DEFAULT 0,
    pinned          INTEGER NOT NULL DEFAULT 0,
    state           TEXT NOT NULL DEFAULT 'active',    -- active|archived|redacted
    version         INTEGER NOT NULL DEFAULT 1,
    updated_by      TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    CHECK (
        (scope = 'router' AND conversation_id IS NULL)
        OR (scope = 'conversation' AND conversation_id IS NOT NULL)
    )
);
CREATE INDEX IF NOT EXISTS idx_memory_blocks_scope
    ON memory_blocks (scope, conversation_id, state);
CREATE INDEX IF NOT EXISTS idx_memory_blocks_pinned
    ON memory_blocks (pinned, priority);

CREATE TABLE IF NOT EXISTS memory_versions (
    id          TEXT PRIMARY KEY,
    block_id    TEXT NOT NULL REFERENCES memory_blocks(id),
    version     INTEGER NOT NULL,
    before      TEXT NOT NULL DEFAULT '',
    after       TEXT NOT NULL DEFAULT '',
    actor       TEXT NOT NULL DEFAULT '',
    reason      TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL,
    UNIQUE (block_id, version)
);

-- Sandboxes are disposable execution environments, not sessions.
CREATE TABLE IF NOT EXISTS sandboxes (
    id           TEXT PRIMARY KEY,
    host_id      TEXT NOT NULL,                        -- nodes.id
    kind         TEXT NOT NULL DEFAULT 'worktree',     -- worktree|container|microvm|k8s-job
    image        TEXT NOT NULL DEFAULT '',
    workspace_ref TEXT NOT NULL DEFAULT '',
    repo_target  TEXT NOT NULL DEFAULT '',
    state        TEXT NOT NULL DEFAULT 'creating',     -- creating|ready|busy|releasing|destroyed
    created_at   REAL NOT NULL,
    destroyed_at REAL
);
CREATE INDEX IF NOT EXISTS idx_sandboxes_host
    ON sandboxes (host_id, state);

-- Immutable references to diffs/PRs/reports/transcripts.
CREATE TABLE IF NOT EXISTS artifacts (
    id              TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL DEFAULT '',
    worker_id       TEXT NOT NULL DEFAULT '',
    ticket_id       TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL DEFAULT 'file',      -- transcript|diff|pr|report|file
    uri             TEXT NOT NULL DEFAULT '',
    sha256          TEXT NOT NULL DEFAULT '',
    bytes           INTEGER NOT NULL DEFAULT 0,
    metadata        TEXT NOT NULL DEFAULT '{}',
    created_at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_artifacts_conversation
    ON artifacts (conversation_id, created_at);
CREATE INDEX IF NOT EXISTS idx_artifacts_worker
    ON artifacts (worker_id, created_at);
```

### 2. 现有表变更

```sql
-- Workers become logical execution records, not node daemons.
ALTER TABLE workers ADD COLUMN conversation_id TEXT NOT NULL DEFAULT '';
ALTER TABLE workers ADD COLUMN sandbox_id TEXT NOT NULL DEFAULT '';
ALTER TABLE workers ADD COLUMN context_bundle_id TEXT NOT NULL DEFAULT '';
ALTER TABLE workers ADD COLUMN agent_runtime TEXT NOT NULL DEFAULT 'claude-code';
ALTER TABLE workers ADD COLUMN role TEXT NOT NULL DEFAULT 'worker'; -- worker|verify|research|review
CREATE INDEX IF NOT EXISTS idx_workers_conversation
    ON workers (conversation_id, state);

-- Tickets are delivery units produced by a conversation.
ALTER TABLE tickets ADD COLUMN conversation_id TEXT NOT NULL DEFAULT '';
ALTER TABLE tickets ADD COLUMN origin_worker_id TEXT NOT NULL DEFAULT '';
ALTER TABLE tickets ADD COLUMN kind TEXT NOT NULL DEFAULT 'delivery'; -- delivery|feedback|ops

-- Triggers remember which channel/conversation they belong to.
ALTER TABLE triggers ADD COLUMN channel TEXT NOT NULL DEFAULT '';
ALTER TABLE triggers ADD COLUMN conversation_id TEXT NOT NULL DEFAULT '';
ALTER TABLE triggers ADD COLUMN channel_message_id TEXT NOT NULL DEFAULT '';

-- Dispatch rows stay as node leases; add context pointers for tracing.
ALTER TABLE dispatches ADD COLUMN conversation_id TEXT NOT NULL DEFAULT '';
ALTER TABLE dispatches ADD COLUMN sandbox_id TEXT NOT NULL DEFAULT '';
ALTER TABLE dispatches ADD COLUMN context_bundle_id TEXT NOT NULL DEFAULT '';

-- Execution hosts get an explicit kind and sandbox provider.
ALTER TABLE nodes ADD COLUMN kind TEXT NOT NULL DEFAULT 'host';      -- host|k8s|runner
ALTER TABLE nodes ADD COLUMN sandbox_provider TEXT NOT NULL DEFAULT 'worktree';

-- Router messages can be tied to a conversation and a channel message.
ALTER TABLE router_messages ADD COLUMN conversation_id TEXT NOT NULL DEFAULT '';
ALTER TABLE router_messages ADD COLUMN channel TEXT NOT NULL DEFAULT '';
ALTER TABLE router_messages ADD COLUMN external_message_id TEXT NOT NULL DEFAULT '';

-- Transcripts are artifacts of a worker; conversation link helps retrieval.
ALTER TABLE transcript_turns ADD COLUMN conversation_id TEXT NOT NULL DEFAULT '';
ALTER TABLE transcript_turns ADD COLUMN sandbox_id TEXT NOT NULL DEFAULT '';
```

`subscriptions` is **not dropped** in v5. It remains for compatibility while the node channel
still uses worker/ticket routing. New code reads/writes `conversation_threads`; a later
migration can remove `subscriptions` after the direct-through path is fully conversation-aware.

### 3. 可选检索索引

SQLite FTS5 keeps the first version offline and dependency-free:

```sql
CREATE VIRTUAL TABLE IF NOT EXISTS conversation_messages_fts USING fts5(
    message_id UNINDEXED,
    conversation_id UNINDEXED,
    content,
    tokenize = 'unicode61'
);
```

The write path inserts/updates/deletes the FTS row with the message. Vector retrieval is an
optional future `ContextBroker` backend; it is not required for the first implementation.
Retrieval scoring should combine FTS relevance, recency, importance (memory priority), and
graph proximity; don't make embeddings the only path.

## Invariants

1. `conversations.id` is the durable context identity. A Worker belongs to exactly one
   Conversation; a Conversation can have many Workers.
2. `conversation_threads` is unique per `(conversation_id, thread_id)`; a Worker does not
   own a subscription.
3. `context_bundle_items` are immutable once written; `snapshot_sha` records the source
   version. A Worker may request more context, but a bundle is not edited in place.
4. `memory_blocks.version` increments on every write; `memory_versions` is append-only.
   `scope='router'` requires `conversation_id IS NULL`; `scope='conversation'` requires it.
5. `conversation_edges` is a DAG for `derived_from` / `forked_from`; cycles are rejected by
   the service layer even though SQLite's CHECK only catches self-edges.
6. `sandboxes` are disposable; a destroyed Sandbox cannot be resumed. A Worker can be
   re-created with a new Sandbox and the same Conversation/Bundle policy.
7. `tickets.conversation_id` is the provenance link; a Ticket never becomes a Conversation.
8. `workers` keeps the table name but no longer means "node process"; `nodes` is the
   Execution Host. Reward code review for this distinction.

## Migration v4 → v5

`SCHEMA_VERSION = 5`. `db.migrate()` accepts `0`, `3`, `4`, `5`; v3 goes through the
existing v3→v4 additive step and then v5. Older versions are rejected, as today. A fresh
v5 database gets these columns in the `CREATE TABLE` baseline; a v4 database gets them via
the `ALTER TABLE` statements above. The migration code must be idempotent (check
`PRAGMA user_version` and column presence before each step).

The migration is additive and idempotent:

1. Create the new tables/columns/indexes.
2. **Router sessions → conversations**: create one `conversations` row per existing
   `router_sessions` id with deterministic id `rs-<router_session_id>`, `kind='router'`,
   `channel='console'`, `status='idle'`; copy `summary`; link
   `router_messages.conversation_id` to that id.
3. **Threads/tickets → conversations**: for each `threads` row that has at least one ticket,
   create a conversation with deterministic id `c-<thread_id>`, `kind='thread'`,
   `channel=threads.source`, title from the newest ticket; copy the ticket summary into a
   pinned `summary` memory block. Link all tickets and triggers with that `thread_id` to the
   conversation.
4. **Existing workers**: set `conversation_id` from `workers.ticket_id` → ticket's
   conversation. If a worker has no ticket, leave it empty; it is a historical row.
5. **Subscriptions**: backfill `conversation_threads` from distinct
   `(conversation_id, thread_id)` in `subscriptions`, state `active`, mode from the existing
   row. Keep the old rows for compatibility.
6. **Memory**: create one `summary` block per conversation from the ticket summary, with
   deterministic id `m-<conversation_id>-summary`; create `memory_versions` version 1 with
   `actor='migration'`. Do not copy full transcripts into memory; artifacts/transcripts
   remain queryable.
7. **No backfill for context bundles/artifacts/sandboxes**: they are created on the new
   execution path. Existing dispatches stay valid; their new columns are empty strings.

The migration must run inside the usual write connection with a backup first
(`deploy/scripts/backup-skein.sh`). Because v5 adds columns but does not rewrite
`subscriptions`/`workers`/`tickets`, a rollback to v4 code requires restoring the DB snapshot;
old code may not understand `PRAGMA user_version = 5`. Document this in the upgrade notes.

## Consequences

- New tables increase schema surface; the control plane's "one writer" rule still applies.
- `conversations` and `conversation_messages` become the durable context; `tickets` remains
  the delivery/review record.
- Query paths need new indexes; the console ticket list remains on tickets, while the
  conversation view reads conversations/messages/memory.
- Existing node channel can continue to write `workers`/`dispatches`; the new `workers`
  columns are nullable defaults, so the old path does not break.
- `memory_blocks` and `context_bundles` need retention/redaction jobs; see ADR-0002.

## Open questions

- Whether `router_sessions`/`router_messages` should remain separate or converge into
  `conversations`/`conversation_messages` in a later v6.
- Whether to rename `workers` → `worker_runs` after the new path stabilizes.
- Whether to use FTS5 only or add an optional vector index; where embeddings are computed.
- Whether `conversation_threads.mode` needs `mention_only` / `observe` variants beyond
  `observe|write`.
- How to represent in-flight memory proposals (`memory_proposals` table vs outbox events).

## References

- [ADR-0001](ADR-0001-layers.md), [ADR-0002](ADR-0002-memory-and-routing.md)
- [LangGraph Checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers)：
  thread/checkpoint 作为持久状态的主键。
- [OpenAI Agents SDK Sessions](https://openai.github.io/openai-agents-python/sessions/)：
  session 历史、`pop_item` 修正、`clear_session`。
- [Letta Memory](https://docs.letta.com/guides/agents/memory)：memory blocks 与 shared blocks。
- [Generative Agents](https://arxiv.org/abs/2304.03442)：relevance/recency/importance 检索。
