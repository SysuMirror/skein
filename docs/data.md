# Data and schema

The Super Agent core stores everything in one SQLite database (`SKEIN_DB`, default
`data/skein.db`), owned by `AgentStore` (`services/control/src/skein/agent/store.py`). The
connection runs in WAL mode; every multi-row write is one short `BEGIN IMMEDIATE`
transaction, and no transaction is held while a model call or a worker runs.

## Tables

| Table | What it holds |
| --- | --- |
| `agent_meta` | Schema version |
| `threads` | One row per channel + external key (e.g. `console` + `primary`) |
| `events` | The single idempotent event stream (`UNIQUE (source, external_id)`): `message`, `report`, `submission`, `worker_failed`, `work_filed`, `notice`; status `pending` / `processing` / `done` / `ignored` / `failed` |
| `works` | The work item: code `W-XXXXXX`, title, summary, status, acceptance, scope, `plan_first`, origin event |
| `sessions` | One worker session per work (status, branch, head, summary) |
| `reports` | Upward worker reports: `plan`, `concern`, `proposal`, `blocker`; status `open` / `approved` / `rejected` / `revising` |
| `submissions` | Reviewable submissions: branch, head, changed files, verification (state, command, exit code, log tail), summary; status `pending` / `revising` / `approved` / `rejected` |
| `messages` | Thread conversation (user and assistant messages, linked to their event) |
| `decisions` | Append-only ledger of everything the Router and people did |
| `turns` | One row per Router model turn: batch, model, token counts, status, error |
| `memories` | Durable scoped notes: `global`, `thread`, `work` |

## Invariants enforced by the database

- **One live session per work** — partial unique index on `sessions (work_id)` where status
  is `active`, `waiting` or `submitted`.
- **One open plan per work** — partial unique index on `reports (work_id)` where
  `kind = 'plan' AND status = 'open'`.
- **One pending submission per work** — partial unique index on `submissions (work_id)`
  where `status = 'pending'`.
- **Idempotent events** — `UNIQUE (source, external_id)`: replaying an external event
  returns the existing row (`duplicate: true`) instead of enqueuing it again.

## States

| Object | States |
| --- | --- |
| Work | `open` → `active` → `waiting` (plan) → `review` (submitted) → `done` / `cancelled` |
| Session | `active`, `waiting`, `submitted`, `released`, `failed` |
| Report | `open`, `approved`, `rejected`, `revising` |
| Submission | `pending`, `revising`, `approved`, `rejected` |
| Event | `pending`, `processing`, `done`, `ignored`, `failed` |

State transitions are guarded: `update_work_status` / `update_session_status` take
`from_states`, and a lost race is a `ConflictError` (HTTP 409) rather than an overwrite.

An event becomes `failed` after five failed Router turns (`MAX_EVENT_ATTEMPTS`); system
`notice` events are exempt and keep retrying with backoff. Requeueing a failed event resets
its attempts and marks its pending `event-failed:<id>` notice `ignored` in the same
transaction.

## Fresh-only schema

The schema is created on startup from one baseline (`SCHEMA_VERSION = 3`). There is **no
migration chain**: if the database file carries another schema version in `agent_meta`,
startup refuses it:

```
agent database schema 1 is from another release; discard it (this release creates schema 3)
```

Back up the file, discard the old data directory and start fresh. Worker worktrees and
per-session homes live next to the database (`worktrees/` unless `SKEIN_AGENT_WORKTREES` is
set) and are removed by the driver when a session is released; approved branches stay in
the repository for a person to merge.
