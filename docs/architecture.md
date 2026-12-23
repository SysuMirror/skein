# Architecture

> This describes the code in `services/`. Everything here maps to something in the
> repository; [status.md](status.md) is the capability list and
> [architecture-map.html](architecture-map.html) is the visual companion.

## The shape

Skein is the control plane for agent-authored changes. One process, one SQLite database,
one Router loop. The person is the client/owner; the **Router** is the manager; **worker
sessions** are employees working in isolated git worktrees. Every plan and every submission
stops at a person before anything is accepted, and Skein never merges.

```
person ──chat / approve / review──▶ Console ──/internal/agent/*──▶ Router turn (one JSON)
                                                                       │
                       ┌───────────────┬───────────────────────────────┤
                       ▼               ▼                               ▼
                  AgentStore     background worker task ──▶ driver ──▶ worktree + coding agent
                  (SQLite)       (report/submission/worker_failed events flow back to the inbox)
```

There is one durable event stream (`events`). Chat messages, worker reports, submissions,
worker failures, directly filed work and system notices are all rows in it; one Router
turn claims a batch, replies and acts, and records everything in one decision ledger.

## Modules

| Module | Responsibility |
| --- | --- |
| `__main__.py` | `python -m skein [serve\|version]`; assembles the core from configuration (`build_agent`), runs uvicorn |
| `config.py` | Every environment key, read in one place (currently 45; validation for auth and workers) |
| `api.py` | `create_app`: health, metrics, session, `/internal/logs`, the mounted agent router, static console; lifespan runs `recover()` and the agent loop, shutdown calls `aclose()` |
| `access.py` | The permission matrix: roles, permissions, `HUMAN_ONLY`, machine vs person |
| `auth.py`, `auth_middleware.py`, `auth_providers/` | One request middleware: master token or external authenticator (`http` session API, trusted `headers`, `module:` plugin); role/group mapping |
| `llm.py` | One OpenAI-compatible model client and JSON extraction |
| `schemas.py` | Shared `StrictModel` request base: unknown body fields are rejected with 422 |
| `middlewares.py` | Pure ASGI middleware: request-body limit (413) and same-site cookie guard |
| `background.py` | `TaskSupervisor`: background loops are cancelled and awaited at shutdown |
| `logbuf.py` | In-process log ring (`GET /internal/logs`) and optional JSON line format |
| `metrics.py` | Prometheus text counts rendered from the store snapshot |
| `agent/models.py` | Minimal vocabulary: work/session/report/submission/event statuses, snapshots, acceptance/scope cleaners, `MAX_AUTONOMOUS_LAUNCHES` |
| `agent/store.py` | Standalone SQLite schema (`SCHEMA_VERSION = 3`, fresh-only) and repository for `threads`, `events`, `works`, `sessions`, `reports`, `submissions`, `messages`, `decisions`, `turns`, `memories`; partial unique indexes enforce one live session per work, one open plan per work, one pending submission per work |
| `agent/context.py` | On-demand bounded Router context bundle (`events`, `works`, `open_reports`, `messages`, `memories`, `recent_decisions`) with deterministic clipping and a character budget; event text and payloads are bounded, and shrinking drops the oldest works/reports first |
| `agent/prompts.py` | The single Router prompt: company roles, event types, one JSON envelope (`replies` + `actions`), action vocabulary, operating rules |
| `agent/router.py` | The one durable loop step: claim a batch, call the model, repair empty/prose replies once, run bounded read-only tool rounds (`search` / `inspect` / `recall`), record replies/actions/tool results; failures requeue with backoff |
| `agent/worker.py` | `WorkerDriver` protocol between the core and an execution plane (`start`, `resume`, `steer`, `release`); drivers call back with `worker_report` and `worker_submit` |
| `agent/local_driver.py` | `LocalWorktreeWorkerDriver`: per-session git worktree and home, coding-agent command, `SKEIN_PLAN:` parsing, commit + verification, optional verification rerun in the live worktree, workspace state file, process-tree termination, environment allowlist + `SKEIN_AGENT_ENV` pass-through |
| `agent/service.py` | `SuperAgent` facade: ingest/chat, `file_work`, dispatch, tracked background worker runs, worker reports/submissions, Router action execution, `decide_report`/`review`/`rerun_verification`/`cancel_work` gates, steer/memory APIs, autonomy budget, startup `recover`, `run_forever` |
| `agent/api.py` | HTTP router under `/internal/agent`: state, events, decision ledger, threads, chat, work (file, list, detail, dispatch, steer, cancel, verify, review), open reports and their decisions, memory |
| `services/console/src/` | Vue 3 + naive-ui console: the Super Agent workbench (`/chat`, `/works/:ref?`, `/memories`, `/activity`, `/about`) |

## The loop

All entry points use the same `events` table; there is no separate chat/intake/tick loop.
Event types: `message` (a person's chat message), `report` (a worker's upward report or
plan — the details are in open reports), `submission` (a worker finished; the work waits
for review), `worker_failed` (a worker run died; the work is back in `open`, with the
consecutive failure count in its payload), `work_filed` (a person filed work without the
Router) and `notice` (a system message, for example a refused action, an exhausted budget
or an event that failed permanently).

One Router turn claims up to eight pending events, builds the bounded context bundle and
asks the model for one JSON object: `replies` for events and a small list of `actions` —
`create_work`, `dispatch_work`, `decide_report`, `steer_worker`, `cancel_work`, `remember`.
When it needs more than the preloaded context it can first call read-only `search`,
`inspect` and `recall` tools for up to two rounds; each call and result is recorded in the
ledger. Empty replies are retried once and non-JSON prose is repaired once before the turn
fails. A failed turn returns its events to the queue with exponential backoff; after five
failed attempts an event becomes `failed` (system `notice` events keep retrying), one
`notice` tells the Router to explain the failure to the client, and `event_failed` lands in
the ledger. `POST /internal/agent/events/{id}/retry` returns a failed event to the queue
with a fresh attempt budget and supersedes its still-pending failure notice. Turns are
serialized by one lock, and `chat` waits for the reply of its own event whoever claims it
(the HTTP request itself without the background loop, the loop otherwise).

Complex work sets `plan_first=True`: the worker investigates and submits a `kind='plan'`
report; the work and session wait; only after Router or human approval does the worker
implement and submit. A rejected plan cancels the work; `request_changes` (note required)
marks the plan `revising`, returns the work/session to active and asks the worker to
submit a new plan report, which waits again.

A submitted change is reviewed by a person: `approve` marks the work `done` and releases
the session, `reject` cancels the work, and `request_changes` (note required) marks the
submission `revising`, returns the work/session to `active` and steers the same worker
with the note to build a new submission on the same branch, which waits for review again.
Approval only records the verdict — Skein never merges.

### Worker runs are background tasks

Dispatch, an approved or revised plan, a returned submission and a steer only start a
tracked asyncio task, so one Router turn keeps answering events while employees work. The
outcome of a run returns through the same event stream: `report`, `submission` or
`worker_failed`. A failed run closes the reports its session left open, marks the session
`failed`, returns the work to `open` and tells the Router with the consecutive failure
count — the Router decides whether to re-dispatch, escalate or stop, instead of a
hard-coded retry loop. `cancel_work` is the hard stop for a person: it closes open reports
and the pending submission, cancels the work and stops the run without reporting it as a
failure.

At startup `recover()` requeues events claimed by a turn that never finished and reports
sessions that were running when the process died. `run_forever` drains the queue
continuously, sleeps on an async wake event (new events call `wake()`) and stops cleanly.

### Autonomy is bounded

One client request (a message or filed work in a thread) pays for at most six
Router-initiated worker launches — create-and-dispatch, dispatch, plan
approval/`request_changes` and steer each count once. Past that the core refuses the
launch with `autonomy_budget_exhausted`, posts one `notice` event ("tell the client where
things stand and what you need them to decide") and starts nothing automatically until the
client writes again. A decision made by a person through the API is never capped.

## Data

One SQLite database (`SKEIN_DB`) owned by `AgentStore`, WAL mode, short `BEGIN IMMEDIATE`
transactions; no transaction is held while awaiting a model or a worker. Tables:

- `threads`, `events` — threads per channel and the single idempotent event stream
  (`UNIQUE (source, external_id)`);
- `works`, `sessions` — the work item and its worker session (one live session per work);
- `reports`, `submissions` — upward reports/plans (one open plan per work) and reviewable
  submissions (one pending submission per work);
- `messages` — thread conversation;
- `decisions`, `turns` — the append-only decision and Router-turn ledgers;
- `memories` — scoped durable notes (`global` / `thread` / `work`);
- `agent_meta` — schema version.

The schema is fresh-only (`agent/store.py`, `SCHEMA_VERSION = 3`): a fresh data directory
is created on startup, and an existing database from another release is refused with a
message saying so. There are no in-place migrations: discard the old data directory.

## Lifecycles

| Object | States |
| --- | --- |
| Work | `open` → `active` → `waiting` (plan) → `review` (submitted) → `done` / `cancelled`; a failed worker returns it to `open`; a rejected plan or submission cancels it |
| Session | `active`, `waiting`, `submitted`, `released`, `failed` |
| Report | `open`, `approved`, `rejected`, `revising` |
| Submission | `pending`, `revising`, `approved`, `rejected` |
| Event | `pending`, `processing`, `done`, `ignored`, `failed` |

## Roles and gates

The person is the client and the only gate. The Router may approve or return plans within
its budget, assign work, answer, remember and escalate; it never approves a submission,
cancels only when asked or clearly obsolete, and never merges.

| Permission | Member | Admin / Owner | Machine token |
| --- | --- | --- | --- |
| `read` (everything the console shows) | ✓ | ✓ | ✓ |
| `work.file` (file work, raise events) | ✓ | ✓ | ✓ |
| `work.operate` (dispatch, steer, cancel, re-run verification, retry a failed event) | | ✓ | ✓ |
| `memory.manage` | | ✓ | ✓ |
| `work.review` (plan/report decisions, submission review) | | ✓ | never (signed-in only) |
| `agent.chat` (talk to the Router) | | ✓ | never (signed-in only) |

Every route declares its permission with `require(...)` from `api.py`; `access.py` is the
only place roles are interpreted.

## HTTP surface

- Public: `/health/live`, `/health/ready`, `/metrics`, `/console/`, `/api/session`,
  `/api/session/logout`.
- Internal (`/internal/agent`, authenticated): reads (`state` with pending/failed event
  counts, `events`, `decisions`, `works`, `works/{ref}`, `reports`, `threads`,
  `threads/{id}/messages`, `memories`), chat, event ingest and retry
  (`events/{id}/retry`), file work, dispatch/steer/cancel/verify/review, report decisions,
  memory add/forget; `/internal/logs` (read) exposes the log ring.
- Request bodies use `StrictModel`: unknown fields are 422. Domain errors map to 404
  (`*_not_found`), 409 (conflicts such as `worker_busy`, `work_not_open`),
  422 (validation) and 503 (worker driver not configured, or chat whose event failed).

## The console

`services/console` is one Vue 3 + naive-ui single-page app: 对话 (`/`, `/chat`), 工作项
(`/works/:ref?`), 记忆 (`/memories`), 流水 (`/activity`) and 这是什么 (`/about`). There
is no other core. It signs in through `/api/session` and drives `/internal/agent/*`,
polling a few seconds apart; see [console.md](console.md).

## Safety boundaries

- **Local workers are hygiene, not a sandbox.** `LocalWorktreeWorkerDriver` runs a coding
  agent as the control process's user in a per-session worktree with its own home
  directory and an operating-system-only environment: control-plane credentials are never
  inherited and the host user's agent-CLI settings are never read; what the agent needs is
  forwarded by name (`SKEIN_AGENT_ENV`). Use it only for trusted repositories; a container
  or microVM backend would implement the same `WorkerDriver`.
- Verified in the worktree: the submission carries the verification command's state,
  exit code and log tail; the reviewer sees it next to the branch, files and worker note.
  A reviewer (or the machine token) can re-run the same command on the pending
  submission's worktree: the fresh result is stored beside the worker's original
  verification as `verification.rerun` (state, command, exit code, log tail, actor, time)
  and recorded in the decision ledger as `verify`; the original report is never overwritten.
- Human gates: plan approval/return, submission approve/reject/request_changes and cancel
  are signed-in only; approval never merges.
- The autonomy budget keeps an autonomous loop from burning runs without the client.
