# Schema migrations

Skein keeps its state in one SQLite file. `SCHEMA_VERSION` in
`services/control/src/skein/db.py` is the single source of truth for the shape of that file,
and `PRAGMA user_version` records the shape a database actually has. Startup calls
`db.migrate()`; a database it cannot bring to `SCHEMA_VERSION` is refused rather than
served half-migrated.

## Version history

| Version | Contents | Owner rule |
| --- | --- | --- |
| v3 | `candidates` (review bound to a durable candidate; follow-ups resume from it) | frozen upgrade source |
| v4 | `control_verifications` (the control plane's independent check of a candidate head) | frozen upgrade source |
| v5 | `schema_migrations`, the additive-step framework, and the `dispatches` draft-PR retry columns (`pr_error`, `pr_retry_count`, `pr_next_attempt_at`) plus `idx_dispatches_pr_pending` | frozen upgrade source |
| v6 | `thread_links`, `thread_bindings`, `authorization_decisions`, `routing_decisions`; additive columns on `triggers`, `tickets`, `dispatches`, `audit`, `router_turns`; the single-writer and single-ready-candidate partial unique indexes; cleanup and backfill of legacy rows | frozen upgrade source |
| v7 | `outbox.updated_at` (stamped on insert and every retry/settle; legacy rows backfilled from `created_at`) so the disclosure inbox orders by last change | frozen upgrade source |
| v8 | Ticket fields `reproduction` / `acceptance`; its legacy P2 tables and `service_id` column are removed again by v16 | frozen upgrade source |
| v9 | `tickets.scope` (ticket scope rules) and `triggers.outcome` / `outcome_note` (per-follow-up result) | frozen upgrade source |
| v10 | `tickets.execution` / `parent_ticket_id` (per-ticket execution overrides, split parent), the `repo_baselines` table and `idx_tickets_parent` | frozen upgrade source |
| v11 | `watchdog_findings` (durable external Watchdog findings with open-dedup unique index, state and target indexes) | frozen upgrade source |
| v12 | `memories` (durable scoped Router memory, active-key unique index, scope and updated indexes) | frozen upgrade source |
| v13 | `thread_observations` (per-ticket durable observations of observed Threads; unique per trigger and ticket, ticket/thread indexes) | frozen upgrade source |
| v14 | `router_chat_jobs` (durable full-duplex Router chat queue with client-message unique index and state/work indexes) | frozen upgrade source |
| v15 | `thread_bindings.worker_id` (live writer attached to the active write binding), `idx_thread_bindings_worker`; legacy `subscriptions` copied into bindings and dropped | additive step |
| v16 | Drops the legacy P2 operations tables (`services`, `service_events`, `incidents`, `incident_events`, `runbooks`, `runbook_versions`, `recovery_actions`, `recovery_attempts`, `external_prs`, `pr_reviews`) and the unused `tickets.service_id` column; their runtime code was removed earlier | additive step |
| v17 | Merges the redundant `assigned` ticket state into `running` (both meant "worker active") | current |

The exact DDL is `db.py`'s `SCHEMA` (the fresh baseline) plus the version steps
(`_apply_v5_dispatch_pr_retry`, `_apply_v6_bindings_and_ledgers`, …). This page describes
the rules those steps follow, not a second copy of the DDL.

## One owner per version

Only one version may be in development at a time. A release that needs new tables or
columns owns the whole next `SCHEMA_VERSION`, and every other work package consumes what
that migration created; nobody else edits `SCHEMA_VERSION`, `SCHEMA` or `migrate()`.
Parallel schema edits were how six same-named tables and two overlapping concepts appeared
in one round of proposals — `CREATE TABLE IF NOT EXISTS` would then silently keep whichever
definition ran first.

## Two paths, one destination

- **Fresh database** (`user_version = 0`): `SCHEMA` runs as the latest baseline. Tables are
  declared with every current column already in place, and the version steps are recorded
  in `schema_migrations` without executing any `ALTER` — the columns exist.
- **Existing database** (`user_version` 3 to 9): every step is replayed in order.
  Objects are created `IF NOT EXISTS`, columns are added after an existence check, then
  cleanup and backfill run, then indexes are created.

Both paths must converge on the same schema. `test_migrations.py` migrates a fresh database
and the frozen fixtures (the last two releases, v4/v5, and the previous release v8) and
compares the table set, every column definition (name,
type, NOT NULL flag, default) and every index definition; column *order* differs by
construction (an `ALTER` appends), so the comparison deliberately ignores it.

## How a migration runs

Everything happens inside one `BEGIN IMMEDIATE` transaction, statement by statement:

- `executescript` is forbidden inside the migration: it commits any open transaction
  first, so a failure halfway through would leave a partially migrated database that still
  claims its old version. `_statements()` splits the DDL instead.
- `PRAGMA table_info` rows are read **positionally** (`row[1]`), because the migration
  tests also call `migrate()` on plain `sqlite3.connect()` handles without a row factory
  (the server itself opens the database through `db.connect()`, which installs one).
- New columns carry constant defaults only (`''`, `0`, `'{}'`), so existing rows are never
  rewritten and the upgrade stays O(1) per row.
- Unique and partial indexes are created **after** `ALTER` and after cleanup. Legacy rows
  can violate an invariant the new index must enforce (duplicate active writers, several
  ready candidates), so the migration first makes the data satisfy the invariant.
- `PRAGMA user_version` is set last, inside the transaction. A failure rolls the whole
  transaction back, leaves `user_version` untouched, and aborts startup with the original
  error; fixing the cause or restoring a backup and restarting is enough.
- Each logical change is one idempotent step recorded in
  `schema_migrations(name, applied_at, detail)`. A step checks its name first and the
  objects themselves second, so replaying a step — or running it on a fresh database that
  already has the objects — is a no-op.

## Backups

With `SKEIN_MIGRATION_BACKUP=1` (the pilot profile sets it), an existing file-backed
database is copied with SQLite's online backup API to `<db>.pre-v<N>-<ts>.bak` before the
transaction starts. A fresh database makes no backup — there is nothing to roll back to.
The copy is a consistent snapshot even under WAL. See
[deployment.md](deployment.md) for the upgrade and restore procedure, and
[configuration.md](configuration.md) for the key.

## Cleanup and backfill diagnostics

Some versions must change existing rows before they can add a constraint. Those changes are
audited (`migration.candidate_superseded`, `migration.subscription_released`,
`migration.binding_conflict`, …) and their counts are written to `schema_migrations.detail`,
so an operator can see what the upgrade took away without reading the audit table. v6
records, for example:

```
ready-candidates superseded=1 tickets=1; duplicate-subscriptions released=1;
ticket-bindings=2 conflicts=1; trigger-work=2; ticket-origins=1;
audit-rows=2 unparsed=1; authorization-decisions=2
```

Backfills are best-effort by design: a row whose `detail` is not valid JSON keeps NULL/empty
new columns instead of failing the whole upgrade (`unparsed=` counts those). The new
columns are additive, so a blank value never hides the old data.

## What gets rejected

- `user_version` greater than `SCHEMA_VERSION`: the database was written by a newer
  release; run that release or restore a pre-upgrade backup.
- `user_version` 1 or 2 (anything older than v3): no upgrade path; start with a fresh data
  directory or restore into the current schema.
- Any failure inside a step: the whole migration rolls back (above).

## Adding a version

1. Bump `SCHEMA_VERSION` and extend the baseline `SCHEMA` in `db.py` with the new tables and
   columns (fresh path).
2. Add one `_apply_vN_<topic>(conn)` step: `_step_applied` guard, `CREATE ... IF NOT
   EXISTS`, existence-checked `ALTER`s, cleanup/backfill, then unique indexes, then
   `_record_step` with a short diagnostics string. Register it in `migrate()` after the
   previous version's step, and extend the accepted `current` tuple only if that old
   version is deliberately still an upgrade source.
3. Freeze the outgoing schema: copy the `SCHEMA` from the commit before the bump into
   `services/control/tests/fixtures/schema_v<N>.sql` (the fixture is the previous version,
   not the new one).
4. Add tests next to the existing ones: rows survive an upgrade from the frozen fixture;
   the duplicate cleanup leaves the invariant the index requires; backfill fills the new
   columns and leaves unparseable rows blank; a second `migrate()` is a no-op; an injected
   failure rolls everything back and leaves `user_version` alone; a plain
   `sqlite3.connect()` upgrade works with and without a backup.
5. Update the version table above and the data-model notes in
   [control-plane.md](control-plane.md).
