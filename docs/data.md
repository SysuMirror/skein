# Data and schema

The Super Agent core stores everything in one SQLite database (`SKEIN_DB`, default
`data/skein.db`), owned by `AgentStore` (`services/control/src/skein/agent/store.py`). The
connection runs in WAL mode; every multi-row write is one short `BEGIN IMMEDIATE`
transaction, and no transaction is held while a model call or a worker runs.

## Tables

| Table | What it holds |
| --- | --- |
| `agent_meta` | Schema version (`SCHEMA_VERSION = 1`) |
| `project_sessions` | Project sessions (`S-XXXXXX`): title, goal, summary, summary cursor, status `active`/`archived`, activity times |
| `threads` | Conversations (`channel`, `external_key`, title, rolling summary + cursor, archive time, last message time) |
| `thread_sessions` | Many-to-many attachments between conversations and project sessions (`UNIQUE(thread_id, session_id)`) |
| `messages` | Conversation projection: user/assistant/system messages; `message`/`notice` events write here in the same transaction |
| `events` | The single idempotent event stream (`UNIQUE (source, external_id)`): `message`, `trigger`, `report`, `submission`, `worker_failed`, `work_filed`, `notice`, `tick`; status `pending` / `processing` / `done` / `ignored` / `failed`; attempts and `available_at` backoff |
| `works` | Work items: code `W-XXXXXX`, `session_id` (required project session), `thread_id` (origin conversation), title, summary, status, acceptance, scope, `plan_first`, origin event |
| `worker_sessions` | One live worker session per work (status, branch, head, summary) |
| `subscriptions` | Active/released direct-through subscriptions (`thread_id`, `session_id`) |
| `session_inbox` | Queued `steer`/`direct` input per worker session with `delivered_at` |
| `reports` | Upward worker reports: `plan`, `progress`, `concern`, `proposal`, `blocker`; status `open` / `approved` / `rejected` / `revising` |
| `submissions` | Reviewable submissions: branch, head, `base_sha`, changed files, verification, `scope_check`, summary, review note and `review_override`; status `pending` / `revising` / `approved` / `rejected` |
| `decisions` | Append-only ledger of everything the Router and people did |
| `turns` | One row per Router model turn: batch, model, token counts, status, error |
| `memories` | Durable scoped notes (`global` / `session` / `work`) with tags, source, creator and `pinned` |
| `watchdog_findings` | Open/resolved findings keyed by check name, with severity and detail |

## Invariants enforced by the database

- **One live session per work** — partial unique index on `worker_sessions (work_id)` where
  status is `active`, `waiting` or `submitted`.
- **One open plan per work** — partial unique index on `reports (work_id)` where
  `kind = 'plan' AND status = 'open'`.
- **One pending submission per work** — partial unique index on `submissions (work_id)`
  where `status = 'pending'`.
- **Idempotent events** — `UNIQUE (source, external_id)`: replaying an external event
  returns the existing row (`duplicate: true`) instead of enqueuing it again.
- **Many-to-many conversation links** — `UNIQUE (thread_id, session_id)` in
  `thread_sessions`.

## States

| Object | States |
| --- | --- |
| Work | `open` → `queued` → `active` → `waiting` (plan) → `review` (submitted) → `done` / `cancelled` |
| Worker session | `active`, `waiting`, `submitted`, `released`, `failed` |
| Report | `open`, `approved`, `rejected`, `revising` |
| Submission | `pending`, `revising`, `approved`, `rejected` |
| Event | `pending`, `processing`, `done`, `ignored`, `failed` |
| Project session | `active`, `archived` |
| Subscription | `active`, `released` |

State transitions are guarded: `update_work_status` / `update_session_status` take
`from_states`, and a lost race is a `ConflictError` (HTTP 409) rather than an overwrite.

An event becomes `failed` after five failed Router turns (`MAX_EVENT_ATTEMPTS`); system
`notice` events are exempt and keep retrying with backoff. Requeueing a failed event resets
its attempts and marks its pending `event-failed:<id>` notice `ignored` in the same
transaction.

## Fresh-only schema

The schema is created on startup from one baseline (`SCHEMA_VERSION = 1`). There is **no
migration chain**: if the database file carries another schema version in `agent_meta`,
startup refuses it with a message saying the database is from another release. Back up the
file, discard the old data directory and start fresh.

Worker worktrees and per-session homes live next to the database (`worktrees/` unless
`SKEIN_AGENT_WORKTREES` is set) and are removed by the driver when a session is released;
approved branches stay in the repository for a person to merge. Against a remote daemon,
worktrees stay in the daemon's own directory on the worker machine.
