# Implementation plan

> Current engineering plan for the working Super Agent spine. The public roadmap is
> [../ROADMAP.md](../ROADMAP.md); the capability matrix is [status.md](status.md); the
> code map is [architecture.md](architecture.md). Every change keeps the ticket → worker →
> draft PR loop working and the offline test suite green.

## Current state

Skein is one control-plane process (FastAPI + SQLite WAL, fresh-only schema v1), a dial-out Node
agent and a Vue console. The implemented loop covers:

- **Intake** — connectors submit idempotent triggers through `/api/v1/triggers`, the signed
  GitHub webhook normalizes issues/PRs/comments, and deterministic admission decides
  `ignore` / `record` / `process`. With `SKEIN_ROUTER_INTAKE=1` new-Thread `process`
  triggers can wait in a queue for one batched Router model decision.
- **Continuity** — Threads, triggers and tickets share durable `thread_bindings`: one
  active write binding per Thread, carrying the live `worker_id` when a worker is
  attached; observe bindings let a ticket watch other Threads. Follow-ups reach the active
  worker (or resume a retained one), and `thread_observations` records what observers saw.
- **Delivery** — durable dispatch, candidate evidence, node and control-host verification,
  receipts, scope and per-ticket execution overrides, capability-aware placement and node
  drain and draft PRs. Human approval/rejection is a hard gate; Skein
  never merges.
- **Router and memory** — `SKEIN_ROUTER=off|rules|model`, deterministic slash commands,
  proactive dispatch with budgets and confirmations, directory search, Context Bundles,
  durable scoped memory (`remember` / `recall` / `forget`) and durable full-duplex chat
  jobs. The Watchdog reports a bounded brief and durable findings and can optionally ask a
  model for findings (`note` or `file_ticket` only).

## Active workstreams

### Delivery and isolation

- Per-change ephemeral verification backend behind the existing `Verifier` protocol,
  starting with a container backend; the local verifier stays the honesty check.
- Read-only multi-repo aggregation, then ordered ChangeSets and joint verification.
- Stronger default worker isolation (containerized runtime, non-root, limits), an egress
  allowlist and short-lived model credentials per worker.
- Runbook authoring surface on top of the existing `runbooks` / `runbook_versions` tables.

### Router quality

- Evaluate semantic intake and Router actions against offline fixtures and real dogfooding;
  keep deterministic direct-through, follow-up and resume paths unchanged.
- Improve memory recall, Context Bundle slices and Watchdog findings from observed failures,
  without adding automatic transcript memory or an embedding store.
- The Router never gets shell access, repository writes or merge authority.

### Operator and open-source readiness

- English-first console copy with Chinese as a locale, a wheel that ships the built console,
  tagged releases with checksums, and a real security contact.
- Container isolation for standalone connector examples.
- Keep public docs deployment-agnostic: placeholders only, no real hosts or credentials.

## Rules

- One control-plane process, one SQLite writer; no Postgres or message queue.
- Authorization lives in `skein/access.py`; every route declares `require(...)`.
- Every new configuration key is documented in `.env.example` and
  [configuration.md](configuration.md) and defaults to the previous behaviour.
- Schema changes edit the fresh baseline in `db.py`; there are no in-place upgrades, and an
  existing database from another release is refused ([schema-migrations.md](schema-migrations.md)).
- Tests run offline with external services faked; UI claims must match code or be marked
  roadmap in [status.md](status.md).
- One logical change per commit; keep refactors separate from behaviour changes.

## Not planned

- Automatic merge or automatic approval; a person is the gate.
- Multi-tenant SaaS, billing or a plugin marketplace.
- Prompt self-modification, a peer-to-peer worker mesh or gVisor/microVMs in the near term.
- A general workflow builder, RPA tool or chat product.
