# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Super Agent core (`skein/agent/`) — one durable event stream (`message`, `report`,
  `submission`, `worker_failed`, `work_filed`, `notice`) and one Router loop whose turn
  claims a batch (≤ 8) and returns one JSON envelope (`replies` + `actions`). The Router can
  call bounded read-only tools (`search`, `inspect`, `recall`) for up to two rounds before
  replying; empty replies are retried once, non-JSON prose is repaired once, failed turns
  requeue with backoff. Everything lands in one decision ledger.
- Plan-first work: the worker submits a `kind='plan'` report and waits; approve resumes
  it, reject cancels the work, `request_changes` (note required) marks the plan `revising`
  and asks the same worker for a new plan.
- Submission review: `approve` marks the work `done` and releases the worktree, `reject`
  cancels, `request_changes` (note required) marks the submission `revising` and steers the
  same worker to submit a new revision on the same branch. Approval never merges.
- Verification rerun: `POST /internal/agent/works/{ref}/verify` (`work.operate`) re-runs
  the verification command in the pending submission's worktree through the driver's
  optional `verify(session, work)` method. The fresh state, command, exit code, log tail,
  actor and time are stored beside the node report as `verification.rerun` (the original
  report is never overwritten) and a `verify` row lands in the decision ledger; the
  console's submission card shows the rerun and offers a 「重新验证」 button.
- Event failure escalation: a failed Router turn still backs off and retries, but after
  five failed attempts the event becomes `failed`, one `notice` asks the Router to explain
  the failure to the client, and `event_failed` lands in the decision ledger. System
  notices never become failed (they keep retrying so an outage does not swallow the
  explanation). HTTP chat now answers 503 `router_turn_failed` for a failed event;
  `state` reports `failed_events`, `/metrics` exports `skein_events_failed`, and the
  console shows failed events with a 「重试」 button.
- `POST /internal/agent/events/{event_id}/retry` (`work.operate`) returns a permanently
  failed event to the queue with a fresh attempt budget and marks its still-pending
  failure notice `ignored`.
- Background worker runs: dispatch, plan decisions, returned submissions and steer start
  tracked tasks; outcomes return as `report` / `submission` / `worker_failed` events. A
  failed run closes open reports, marks the session `failed`, returns the work to `open`
  and reports the consecutive failure count. `cancel_work` stops a run without counting a
  failure. Startup `recover()` requeues interrupted turns and reports lost sessions.
- Autonomy budget: one client request pays for at most six Router-initiated worker
  launches; past that the core refuses with `autonomy_budget_exhausted`, posts one `notice`
  and starts nothing automatically until the client writes again.
- Local worktree worker driver (`SKEIN_AGENT_WORKER=local`): a per-session git worktree,
  branch and home directory, an OS-only environment with by-name pass-through
  (`SKEIN_AGENT_ENV`), `SKEIN_PLAN:` parsing, commit + verification, process-tree
  termination and a workspace state file for resume across restarts.
- HTTP API under `/internal/agent` (state, events, decisions, threads, chat, works,
  dispatch / steer / cancel / review, reports and decisions, memories) behind
  `require(...)` from `access.py`; `/api/session` for external sign-in.
- Console rebuilt around the core: 对话 (`/chat`), 工作项 (`/works/:ref?`), 记忆
  (`/memories`), 流水 (`/activity`), 这是什么 (`/about`), with a light/dark theme,
  permission-aware actions and a new visual system.
- `AgentStore.metrics()` snapshot behind `/metrics`.

### Changed

- The Super Agent core **is** the control plane: `SKEIN_DB` is the agent store directly and
  the loop runs with the server. The `SKEIN_AGENT` switch and the separate
  `SKEIN_AGENT_DB` are gone.
- Permissions are `read`, `work.file` (member: read and file work/events), `work.operate`
  and `memory.manage` (admin), and the signed-in-only `work.review` and `agent.chat`.
- New configuration keys: `SKEIN_AGENT_MODEL` (was `SKEIN_ROUTER_MODEL`), `SKEIN_DOCS` (was
  `SKEIN_API_DOCS`). Removed: `SKEIN_AGENT`, `SKEIN_AGENT_DB`, `SKEIN_BLOB_ROOT`,
  `SKEIN_NODE_TOKENS`, `SKEIN_PUBLIC_URL`, `SKEIN_ROUTER*`, `SKEIN_WATCHDOG*`, connector
  and forge keys. Old keys are ignored.
- The agent store schema is `SCHEMA_VERSION = 3`, fresh-only; a database from another
  release is refused with a message saying so.
- Architecture map (`docs/architecture-map.html`) redrawn around the Super Agent core.
- Cleanup after the v1 removal: the unused `sessions.node_id` column and its dispatch
  field (`DispatchIn`), dead helpers and constants, the unused `websockets` dependency and
  old e2e test metadata are gone; wording left over from the node/connector era (Ticket,
  node token, UniSSO) was neutralized; the store has indexes for per-thread messages and
  events, and a Router cancel writes one ledger row instead of two.

### Removed

- The v1 core: tickets, triggers, admission, routing, Thread bindings and observations,
  the v1 Router/Watchdog, connector credentials and the public API, GitHub webhooks and
  the Forge client, nodes and the reverse channel, memory/transcript/inbox modules, the
  management CLI, and their routes, tables, tests and docs.
- `services/node-agent/`, `services/connectors/`, the pod and watchdog deployment assets,
  and the old console pages and components.
- In-place schema migrations: both the control plane and the agent store create a fresh
  baseline only.

### Fixed

- Router context budgeting keeps the newest work items when the bundle has to shrink
  (works arrive newest-first, so the oldest are dropped from the back) and bounds
  oversized event payloads so one large payload cannot crowd out the rest of the context
  or break the character budget.
- A local worker's coding agent and verification command no longer inherit the control
  plane's environment: they start from operating-system variables only, and what the agent
  needs is forwarded by name (`SKEIN_AGENT_ENV`).
- Every local worker session gets its own home directory, so a host user's agent-CLI
  settings (for example a `~/.claude/settings.json` pointing at another gateway) can no
  longer override the configured model gateway.
- `review` with `request_changes` is refused instead of silently approving when no note is
  given.
- The agent store opens its SQLite database in WAL mode as documented, so backups stay
  consistent and the restore script's in-use probe detects a running control plane.

## [0.1.0] - 2026-11-23

First public release.

### Added

- **Tickets and threads.** External sources submit a request (dedup by source + id); a
  ticket tracks it from intake to acceptance, and a ticket's thread collects follow-ups.
- **Nodes and workers.** Nodes dial in over a WebSocket channel, register the platforms
  they serve, and run one coding agent per ticket in an isolated worktree and HOME.
- **Draft pull requests.** When a worker pushes a branch, the control plane opens a draft
  PR against the integration branch (`develop` if it exists). Nothing merges itself.
- **Console.** Live overview, tickets, delivery cards with branch/commit/diffstat, node
  and worker views, session transcripts, model-call traces, watchdog signals.
- **Console Agent.** Ask the platform in natural language; it reads the real state and
  only dispatches or cancels when explicitly asked.
- **Watcher (Watchdog).** Reads facts from the database (dispatch timeouts, failed jobs,
  offline nodes with work), optionally turns them into tickets, capped per day.
- **Assistant integration.** A versioned public API (`/api/v1`) with per-assistant keys:
  submit a request idempotently, query your own tickets, optional signed status webhooks.
- **Identity and access.** Roles `owner` / `admin` / `member` with one permission matrix;
  three login methods (shared token, local accounts with scrypt, pluggable external
  provider); machine and human identities kept apart.
- **Runs anywhere.** Zero-configuration token mode, systemd units, node installer, a
  docker compose demo with a mock worker, and `python -m skein` management commands.
- **Observability.** `/health/live`, `/health/ready`, Prometheus counts at `/metrics`,
  in-process log ring at `/internal/logs`, optional JSON logs, an audit trail for every
  write.

### Notes

- The chat-proxy integration (`/api/v1/agent/*`) is an optional route mounted only when
  `SKEIN_QA_CHAT_UPSTREAM` is set; assistant keys are not valid on it.

[Unreleased]: https://github.com/SysuMirror/skein/compare/v0.1.0...develop
[0.1.0]: https://github.com/SysuMirror/skein/releases/tag/v0.1.0
