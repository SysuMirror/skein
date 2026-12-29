# Data, storage and schema

The Super Agent core stores durable state through `AgentStore`
(`services/control/src/skein/agent/store.py`). The default backend is SQLite (`SKEIN_DB`,
default `data/skein.db`, WAL mode). Setting `SKEIN_MYSQL_HOST` switches the same schema and
queries to MySQL through `skein/db.py` (PyMySQL), with a configurable table prefix in the
configured database (one global store serves every project). Every multi-row write is one short transaction; no transaction is held
while a model call or a worker runs.

## Tables

| Table | What it holds |
| --- | --- |
| `agent_meta` | Schema version (`SCHEMA_VERSION = 2`), delivery state, case plans and other small JSON documents |
| `project_sessions` | Project sessions (`S-XXXXXX`): title, goal, summary, summary cursor, status `active`/`archived`, activity times |
| `threads` | Conversations (`channel`, `external_key`, title, rolling summary + cursor, archive time, last message time) |
| `thread_sessions` | Many-to-many attachments between conversations and project sessions (`UNIQUE(thread_id, session_id)`) |
| `messages` | Conversation projection: user/assistant/system messages; `message`/`notice` events write here in the same transaction |
| `events` | The single idempotent event stream (`UNIQUE (source, external_id)`): `message`, `trigger`, `report`, `submission`, `worker_failed`, `work_filed`, `notice`, `tick`; status `pending` / `processing` / `done` / `ignored` / `failed`; attempts and `available_at` backoff |
| `works` | Work items: code `W-XXXXXX`, `session_id` (required project session), `thread_id` (origin conversation), title, summary, status, acceptance, scope, `plan_first`, origin event |
| `work_projects` | Target repository project and repository slug for each work (`work_id`, `project`, `repository`); one conversation and project session can hold works for several projects |
| `work_plan_approval` | Plan approver per work (`approver`: `human` or `router`); human-gated plans cannot be decided by the Router |
| `worker_sessions` | One live worker session per work (status, branch, head, summary) |
| `subscriptions` | Active/released direct-through subscriptions (`thread_id`, `session_id`) |
| `session_inbox` | Queued `steer`/`direct` input per worker session with `delivered_at` |
| `reports` | Upward worker reports: `plan`, `progress`, `concern`, `proposal`, `blocker`; status `open` / `approved` / `rejected` / `revising` |
| `submissions` | Reviewable submissions: branch, head, `base_sha`, changed files, verification, `scope_check`, architecture evidence, summary, review note and `review_override`; status `pending` / `revising` / `approved` / `rejected` |
| `submission_targets` | Delivery obligation frozen at submission time: target project/repository, whether delivery was required and the delivery command fingerprint; approval fails closed when the runtime is missing or changed |
| `decisions` | Append-only ledger of everything the Router and people did |
| `turns` | One row per Router model turn: batch, model, token counts, status, error |
| `memories` | Durable scoped notes (`global` / `session` / `work`) with tags, source, creator and `pinned` |
| `watchdog_findings` | Open/resolved findings keyed by check name, with severity and detail |

Project Hub keeps its smaller registry and audit tables in the same database when MySQL is
used (`hub_registry`, `hub_audit`); in SQLite mode they live in `project-hub.db` next to the
default database.

## Storage layering

- **Platform / shared layer**: identity is delegated to the external authenticator; Project
  Hub registry, project links, architecture snapshots and audit live under `hub_*`. The
  Project Hub policy (connections, execution profiles, modeling and logs) is a private JSON
  configuration file managed by the operator outside the public checkout.
- **Project execution layer**: all repositories share the single global AgentStore and Super
  Agent. Each ready Hub project supplies its own worker driver, worktree root
  (`projects/<project id>/workers/`), verification, acceptance, delivery and architecture
  context; `work_projects` records the target project/repository of each work item.
- **Memory scopes**: `work` memories belong to one work item, `session` memories follow the
  project session (including session merge/split), and `global` is global across the one
  shared AgentStore. Conversations, project sessions and memories are not isolated per
  repository; project sessions group goals that may span several repositories.
- **Runtime / disposable layer**: worker worktrees and per-session homes are created next to
  the database (`projects/<project id>/workers/` or `SKEIN_AGENT_WORKTREES`), removed by the driver
  when a session is released, and never backed up. Approved branches stay in the Git
  repository. In a container/pod, put the database, backups and project config on the
  persistent volume; the public code checkout is disposable and rebuilt by deploys.
- **Private configuration / secrets layer**: deployment env files, SSO client secrets and
  gateway modules live outside the database and outside the public repository with mode 600.

## Invariants enforced by the database

- **One live session per work** — unique constraint on live `worker_sessions (work_id)`
  (partial index in SQLite, generated column + unique key in MySQL) where status is
  `active`, `waiting` or `submitted`.
- **One open plan per work** — unique constraint on `reports (work_id)` where
  `kind = 'plan' AND status = 'open'`.
- **One pending submission per work** — unique constraint on `submissions (work_id)` where
  `status = 'pending'`.
- **Idempotent events** — `UNIQUE (source, external_id)`: replaying an external event
  returns the existing row (`duplicate: true`) instead of enqueuing it again.
- **Many-to-many conversation links** — `UNIQUE (thread_id, session_id)` in
  `thread_sessions`.
- MySQL connections use TLS, `autocommit=True` with explicit `START TRANSACTION` /
  `COMMIT`, and `CLIENT.FOUND_ROWS` so update row counts match SQLite.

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

The schema is created on startup from one baseline (`SCHEMA_VERSION = 2`). There is **no
migration chain**: if the database carries another schema version in `agent_meta`, startup
refuses it with a message saying the database is from another release. Back up the database,
discard the old schema (or restore a backup into a fresh one) and start fresh.

## Backups and restore

- SQLite: `deploy/scripts/backup-skein.sh` takes a consistent snapshot through SQLite's
  `backup()` API and writes a sha256 manifest; `restore-skein.py` verifies checksum,
  integrity and locks before restoring.
- MySQL: `deploy/scripts/backup-mysql.py` exports every table's DDL and non-generated rows
  to a gzip JSON snapshot (`mysql-<stamp>.json.gz` + `.sha256`) using the documented
  `SKEIN_MYSQL_*` settings; `restore-mysql.py` verifies the manifest and recreates the DDL
  and rows (`--confirm` required). Both scripts support `--prefix` for a partial drill.
  `--include-dir` (or `SKEIN_BACKUP_INCLUDE_DIRS`) additionally archives persistent
  directories such as the deployment checkpoint directory (`CKPT_DIR`) in a companion
  `.files.tar.gz`; its sha256 is in the same manifest and restore validates every path stays
  inside the recorded include directories before extracting.
- Back up before schema-changing deploys. A backup belongs on a separate persistent path;
  do not copy a live SQLite WAL file directly. In container/pod deployments schedule the
  backup with a persistent supervisor program, not an ephemeral container crontab.
