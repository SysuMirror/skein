# Architecture

> This describes the code in `services/`. Everything here maps to something in the
> repository; ideas that were considered but are not implemented are listed in the last
> section instead of being implied along the way. The visual companion is the maintained
> [architecture map](architecture-map.html).

## One sentence

Skein does not write code. It turns an event from any source into a ticket, dispatches it to
an isolated coding-agent worker on a node, and hands the result — a branch, commits, a draft
pull request and a receipt — back to a person to accept.

## Concept layer

The stable concepts are **Source, Connector, Trigger, Thread, Ticket, Worker, Verification,
Receipt and Human**. [concepts.md](concepts.md) defines them; this page maps them to the
code. A forum, a chat, an issue tracker, a CI job and a monitoring alert are all sources; a
connector is the adapter that normalizes one into a trigger. The core does not know which
source it is talking to.

Two durable records carry continuity across tickets and channels: **thread bindings**
(which work record owns a Thread, and whether it may write) and the **decision ledgers**
(`authorization_decisions` for human decisions, `routing_decisions` for Router choices).
A **context bundle** is a bounded, sourced, read-only projection of those records for one
ticket.

## Overview

```mermaid
flowchart TB
  subgraph ext [Outside]
    src[Sources: forum / chat / GitHub / CI / monitoring]
    conn[Connectors]
    wd[Watchdog]
    idp[Identity provider]
    forge[Code host / Forge]
    llm[Model gateway]
  end
  subgraph control [Control plane · one process]
    auth[Auth middleware + access matrix]
    triggers[Trigger ingest<br/>dedup + admission]
    bindings[Threads · links · bindings]
    tickets[Tickets · candidates<br/>decision ledgers]
    context[Context bundle<br/>bounded read projection]
    router[Router<br/>off · rules · model]
    dispatch[Dispatch<br/>durable]
    verify[Verification<br/>node + control]
    forge_p[Draft PRs]
    outbox[Outbox<br/>signed callbacks + replies]
    inbox[Inbox · read API · SSE]
    dom[("Domain store (SQLite v1)<br/>threads · tickets · workers · dispatches<br/>candidates · bindings · memories · observations<br/>decisions · outbox · repo baselines")]
  end
  subgraph node [Node · dials out]
    na[node-agent]
    wt[Worker · worktree + HOME]
    agent[Coding agent]
  end
  sess[("Transcript store<br/>index rows + content-addressed blobs")]

  src --> conn --> triggers
  idp --> auth --> inbox
  wd -->|HTTP| triggers
  triggers --> bindings --> tickets
  triggers -->|active Thread| na
  tickets --> context
  router --> context
  router --> tickets
  tickets --> dispatch
  dispatch <-->|WebSocket| na
  na --> wt --> agent
  agent -->|branch| forge
  forge --> forge_p
  agent --> verify
  verify --> outbox
  forge_p --> outbox
  conn --> outbox
  tickets <--> dom
  dispatch <--> dom
  router <--> dom
  context <--> dom
  na -->|per-turn transcript| sess
  llm --- router
```

## Agentic company and layered upward feedback

Skein is organized like a small delivery company, and the model is in control wherever
judgement is needed. The human user is the **client/owner**; the **Router** is the manager
and the only agent a person talks to; chats/threads are departments; node workers are
employees. Hard rules remain as fallbacks, safety ceilings and observability (permissions,
scope/verification gates, concurrency/source caps, human approval, decision ledgers and
audit), not as a substitute for the manager's decisions.

Feedback travels upward one layer at a time:

1. **Employee → manager**: while working, a worker may emit a `SKEIN_REPORT:` line
   (`concern` / `proposal` / `blocker`, with a prepared `proposal` and optional structured
   `scope` / `execution` / `acceptance`) or a verification/scope failure is recorded by the
   control plane; both become `worker_report` entries in the routing ledger and a `report`
   slice in the ticket Context Bundle. The worker continues the original plan until told
   otherwise.
2. **Manager triage**: proactive Router ticks read workspace tickets and open worker reports,
   may run read-only planning (`inspect` / `search` / `recall`), and call `decide_report` to
   approve or reject proposals inside manager authority (steering the worker) or escalate
   protected changes to the client with a concrete recommendation. Conflicts between tickets
   are held with `flag_conflict`; empty/stalled model replies surface as `tick_stalled`
   instead of silent spinning.
3. **Client decision**: a human reviewer resolves escalated reports through
   `POST /internal/reports/{id}/decision`; approval validates and applies structured proposal
   fields (`scope` / `execution` / `acceptance`, audited as `report.apply`) and steers the
   worker; final decisions are written to ticket-scoped durable memory
   (`report-decision:<id>`) so later sessions can recall them.
4. **Observability**: `/internal/reports`, the operator inbox, the Watchdog brief
   (`open_worker_reports`) and the Context Bundle (`report`, `routing`, `memory`) expose the
   same feedback trail to people and to the Watchdog agent.

Workers, Router ticks, the Watchdog and recovery loops keep hard fallbacks for unavailable
models and safety limits; the agentic loop is expected to retry/repair its own JSON shape,
inspect before acting, escalate with a proposal, and wait for approval before changing a
protected plan.

## Super Agent core (new parallel vertical slice)

A clean second core is being built under `services/control/src/skein/agent/` alongside
the existing delivery control plane; v1 remains the running surface until the new core
is wired and shadow-tested.

| Module | Responsibility |
| --- | --- |
| `agent/models.py` | Minimal domain vocabulary and snapshots: `Work`, `Session`, `Report`, status sets, bounded acceptance/scope cleaners |
| `agent/store.py` | Standalone SQLite schema and repository: idempotent `events` stream, `works`, `sessions`, `reports` (including plan reports), `submissions`, `messages`, `decisions`, `turns`, `memories`; partial unique indexes enforce one live session per work, one open plan per work, one pending submission per work; fresh-only schema (`SCHEMA_VERSION = 2`), a database file from another release is refused |
| `agent/context.py` | On-demand bounded Router context bundle (`events`, `works`, `open_reports`, `messages`, `memories`, `recent_decisions`) with deterministic clipping/budget |
| `agent/prompts.py` | The single Router prompt: company roles, one JSON envelope (`replies` + `actions`) and the small action vocabulary |
| `agent/router.py` | The one durable event loop: claim a batch, call the model, repair empty/prose replies once, run bounded read-only tool rounds (`search` / `inspect` / `recall`) and record replies/actions/tool results in the ledger |
| `agent/worker.py` | `WorkerDriver` protocol between the core and any execution plane (`start`, `resume`, `steer`, `release`); drivers call back with `worker_report` and `worker_submit` |
| `agent/local_driver.py` | `LocalWorktreeWorkerDriver`: creates an isolated git worktree per session, runs a coding-agent command, parses `SKEIN_PLAN:` for plan-first work, commits implementation changes, runs the verification command and reports plans/submissions; a state file beside each worktree lets a waiting session resume after a restart, a timed-out or cancelled run is terminated with its whole process tree, and the agent/verification start from an operating-system-only environment with a per-session home directory (the control plane's credentials and the host user's agent-CLI settings are never read; what the agent needs is forwarded by name) |
| `agent/service.py` | `SuperAgent` facade: ingest/chat, `file_work` (a person files work without the Router), work/session dispatch, worker reports/submissions, Router action execution, human `decide_report`/`review`/`cancel_work` gates, steer/memory APIs, startup `recover` and the persistent `run_forever` loop woken by new events; worker runs are tracked background tasks |
| `agent/api.py` | HTTP router under `/internal/agent`: loop and worker state, events, decision ledger, chat, work (file, list, detail, dispatch, steer, cancel, review), open reports and their decisions, threads, memory. Every route declares its permission with `require(...)`; mounted by `create_app(agent=…)` only when `SKEIN_AGENT=1` |

Flow: **Event stream → one Router turn → Work/Session → Worker report/submission → human review**.
All entry points (chat, external triggers, worker reports/plans) use the same `events`
table; there is no separate chat/intake/tick loop. When a Router turn needs more than
the preloaded context it can first call read-only `search`, `inspect` and `recall` tools
(up to two tool-result rounds; each call and result is recorded in the decision ledger). Complex work can set `plan_first=True`:
the worker investigates and submits a `kind='plan'` report, the work/session wait, and only
after Router or human approval does `WorkerDriver.resume` implement and submit. A rejected
plan cancels the work without implementation; `request_changes` marks the plan `revising`,
returns the work/session to active and asks the worker to investigate/revise and submit a
new plan report, which waits again. A submitted change is reviewed by a person:
`approve` marks the work done and releases the session, `reject` cancels the work, and
`request_changes` (note required) marks the submission `revising`, returns the
work/session to active and steers the same worker with the note to submit a new
revision on the same branch, which waits for review again. The slice is offline-tested with a fake
model, fake worker driver and SQLite; `LocalWorktreeWorkerDriver` can run a real coding
agent in a worktree and was smoke-tested against a temporary git repository. With
`SKEIN_AGENT=1` the control plane builds the core (`__main__.build_agent`: its own SQLite
file, the shared model gateway, an optional `local` worker), mounts `/internal/agent/*`
and runs the loop as a supervised lifespan task — startup calls `recover()`, shutdown
calls `aclose()`. No v1 route or table is modified. The console's 超级代理
section (`/core`, `AgentView`'s sibling views `Core*View.vue`) is the core's workbench: chat
with the Router, work items, plan/report decisions, submission review, memory and the
ledger, hidden while `/internal/agent/state` is 404. `run_forever` drains the event queue continuously, sleeps on an
async wake event, and new ingested events call `wake()`; `stop()` ends it cleanly.

Worker runs never block their caller. Dispatch, an approved or revised plan and a steer
only start a background task, so one Router turn keeps answering events while employees
work. The outcome of a run returns through the same event stream: `report`, `submission`
(the human review gate) or `worker_failed`. A failed run closes the reports its session
left open, marks the session `failed`, returns the work to `open` and tells the Router
with the consecutive failure count — the Router decides whether to re-dispatch, escalate
or stop, instead of a hard-coded retry loop. `cancel_work` is the hard stop for a person:
it closes open reports and the pending submission, cancels the work and stops the run
without reporting it as a failure. Router turns are serialized by one lock, and `chat`
waits for the reply of its own event whoever claims it. At startup `recover()` requeues
events claimed by a turn that never finished and reports sessions that were running when
the process died.

Autonomy is bounded. One client request (a message or filed work in a thread) pays for at
most six Router-initiated worker launches — create-and-dispatch, dispatch, plan
approval/`request_changes` and steer each count once. Past that the core refuses the
launch with `autonomy_budget_exhausted`, posts one `notice` event ("tell the client where
things stand and what you need them to decide") and starts nothing automatically until the
client writes again. This is the hard backstop behind the prompt: a live run showed the
Router sending a stalled worker's plan back for revision indefinitely, and later
cancelling and re-creating the work, without ever stopping. A decision made by a person
through the API is never capped.

## Three parts

### Control plane (`services/control`)

A single Python process and the **only** writer of the domain database (SQLite in WAL
mode). The Watchdog is a separate process and only calls the HTTP API.

| Module | Responsibility |
| --- | --- |
| `access.py` | The permission matrix: roles, permissions, which route needs which permission |
| `api.py`, `background.py` | HTTP surface and composition root; supervised background loops with lifespan startup/shutdown; mounts the Super Agent core's router and loop when one is configured |
| `schemas.py` | Shared `StrictModel` request base: unknown body fields are rejected with 422; canonical trigger field names and aliases |
| `auth.py`, `auth_middleware.py`, `auth_providers/` | External authentication: one request middleware, HTTP session verifier, trusted headers, plugins, claim/role mapping |
| `config.py` | Every environment key, read in one place |
| `db.py` | SQLite (WAL), fresh-only schema v1 (`CURRENT_SCHEMA`; old databases are refused), short-lived serialized write transactions (`write_transaction`), audit rows, shared JSON/int column helpers (`json_object`, `json_list`, `safe_int`) |
| `connectors.py`, `connectors_api.py` | Connector credentials and management endpoints |
| `public_api.py` | `/api/v1`: trigger submission, ticket reads, optional traces |
| `github_webhook.py`, `github_webhook_api.py` | Signed GitHub ingress: HMAC check, event normalization, filters, and the webhook route installer |
| `triggers.py` | The single ingest path: dedup, Thread resolution, admission, ticket/direct-through/resume |
| `admission.py` | Deterministic admission policies (`kv` data, no model call) |
| `routing.py` | Router decision ledger, idempotent chat turns, deterministic commands |
| `store.py` | Threads, tickets, candidates, guarded transitions, bindings, authorization decisions |
| `states.py` | Canonical v1 lifecycle state sets and SQL predicates shared by store, scheduler, channel, steer/result flow, inbox, watchdog, repair and Router |
| `scope.py` | Ticket scope rules: allow/deny path patterns, evaluation against reported changed files |
| `execution.py` | Per-ticket execution overrides: verify command, task/verify timeouts, token budget, strict tools, required capabilities |
| `router.py`, `router_prompts.py`, `router_actions.py`, `router_commands.py`, `router_turn.py`, `chat_jobs.py` | Router chat and proactive dispatcher (rules or model), prompt/action/command collaborators, the shared model-turn engine (`router_turn.py`: completion retry, JSON repair and read-only planning rounds used by chat/intake/tick), conflict holds (`flag_conflict`), stalled-tick feedback, and the durable full-duplex chat job queue with startup recovery |
| `pending.py` | The single owner of operator-hold namespaces stored as `pending_human` routing decisions: model outages, low confidence, ticket confirmations, repeated-dispatch failures, conflicts, tick stalls, their resolution and the stale-hold sweep |
| `context.py` | Bounded, sourced, redacted Context Bundle for a ticket (`GET /internal/tickets/{id}/context`; Router `inspect`) and compact ticket-directory search (`search_directory`; Router `search`) |
| `text.py` | Shared text helpers: secret redaction, SQL LIKE escaping and stored trigger titles |
| `memory.py`, `memory_api.py` | Durable scoped Router memory (global/thread/ticket), redacted with optional keys, tags, TTL, keyword recall, soft delete and the `/internal/memories` routes |
| `observations.py`, `observations_api.py` | Thread observation bindings (`thread_bindings` mode `observe`) and the durable `thread_observations` ledger; `/internal/tickets/{id}/subscriptions` and `/observations` routes |
| `llm.py` | One OpenAI-compatible model client and JSON parsing |
| `llm_trace.py` | Model-call records |
| `channel.py`, `control_verification.py`, `pull_requests.py`, `result_flow.py`, `steer_flow.py` | Node channel: registration, durable dispatch, progress/results, steering, release, resume; extracted control-verification, PR creation, result settlement and steer flows |
| `scheduler.py` | Node registry, repo targets, capabilities, capacity, draining and dispatch placement |
| `repair.py`, `dispatch_lifecycle.py` | Converges orphaned dispatches atomically via shared dispatch-failure transitions and frees worker slots |
| `verifier.py` | Independent verification of a candidate head on the control host |
| `session_store.py` | Transcript index + content-addressed blobs, per-turn idempotence |
| `forge.py` | Draft PRs and forge HTTP client through a pluggable code-hosting adapter |
| `notify.py`, `replies.py` | Durable connector callbacks and in-place thread replies (outbox, retries, markers) |
| `ui_api.py` | Console read API, snapshots and SSE (one shared snapshot poller across all subscribers) |
| `inbox.py` | Operator inbox（「待我处理」）read model: review / changes / decision / blocked / disclosure; `/internal/reports` lists/filters worker reports and escalations |
| `summary.py` | Control-plane overview for the console and troubleshooting |
| `watchdog.py`, `watchdog_agent.py`, `watchdog_api.py` | Deterministic signals, bounded agent brief (including redacted open worker reports/escalations), durable findings and the optional external control loop (HTTP only) |
| `ratelimit.py` | Sliding-window rate limits (public API, login) |
| `metrics.py` | Prometheus counts |
| `logbuf.py`, `middlewares.py` | Log ring / JSON log format, no-buffering ASGI middleware |
| `node_tokens.py`, `node_tokens_api.py` | Per-node revocable tokens bound to one node id |
| `__main__.py`, `cli.py` | `python -m skein [serve | node | connector | version]` |

## Node placement, capabilities and drain

A node registers its `repo_targets`, `capabilities` (`steer`, `reuse`, `verify`, plus
`baseline` when `BASELINE_COMMAND` is set and `sandbox` when `SANDBOX_ENABLED=1`) and
`max_workers`. Placement (`scheduler.pick_node`) considers only online nodes that accept
the repository target, have free capacity and advertise every capability required by the
ticket's `execution.required_capabilities` (a bounded list of up to eight slugs). When
online nodes accept the target but none has the required capabilities, dispatch and
resume return `no_capable_node` with the missing list instead of `no_node`.

Operators can take a node out of new placement with `POST /internal/nodes/{id}/drain`
(`node.manage`); its status becomes `draining`, it is skipped by placement, and its
connection and in-flight workers keep running. Heartbeats and re-registration preserve
the draining status. `POST /internal/nodes/{id}/resume` sets it back to `online`; the
next heartbeat refreshes `last_seen`. Both transitions are audited as `node.drain` and
`node.resume`.

### Node agent (`services/node-agent`)

A Node process that **dials out** to the control plane (WebSocket), so a node needs no
inbound port and can sit behind NAT. The code is split into small modules:
`node-agent.mjs` (channel and worker lifecycle), `worker-reports.mjs` (employee upward
report marker parsing/normalization), `worker-env.mjs` (environment allowlist,
strict tools, execution resolution), `budget.mjs` (token accounting and wrap-up),
`baseline.mjs`, `verify.mjs`, `result-evidence.mjs`, `git-run.mjs`, `transcript-sync.mjs`,
`outbox.mjs`, `steer-inbox.mjs`, `recovery.mjs`, `state-file.mjs` and `sandbox.mjs`. On the
node:

- one worker per dispatch: its own `git worktree` (`wt-<workerId>`) and its own HOME
  (`home-<workerId>`), created with a strict environment allowlist;
- model-gateway credentials are environment variables forwarded by that allowlist; no
  `settings.json` is copied;
- on Windows the worker also gets its HOME as `USERPROFILE`, and every worker gets a
  default git identity, so the agent uses the worker's own profile and can commit;
- the worker prompt carries the ticket's acceptance criteria, reproduction, its scope rules
  (allowed and forbidden path patterns), any per-ticket execution overrides (verify
  command, task timeout, token budget, strict tools, required capabilities) and the exact
  verification command,
  and a scope rule: run that command, commit, stop;
- `WORKER_STRICT_TOOLS=1` narrows the agent's tools to reading, editing, git and the
  verification command, run through a wrapper that ignores arguments (an allowed command
  cannot be extended by appending to it); a ticket's `execution.strict_tools` forces the
  same strict mode for that ticket only;
- an agent turn stops when the gateway-reported token usage exceeds a ticket's
  `execution.token_budget` (counted per API message from the CLI transcript, merged with
  the partial streaming usage by message id; the receipt reports `tokens_used`); with
  `WORKER_WRAPUP=1` the node stops a turn at about 75% of the task time budget and
  resumes the same session once with a short "commit and stop" prompt inside the
  remaining time;
- when an agent exceeds `WORKER_TASK_TIMEOUT_MS`, its process tree is killed and the turn
  fails with that reason; with `WORKER_SALVAGE_ON_TIMEOUT=1` the node first runs
  `VERIFY_COMMAND` on the worktree as it was left and commits it only when that passes,
  and the receipt says the agent did not finish;
- a worker is a coding-agent session that edits code, commits to a fix branch and pushes it;
- the node runs `VERIFY_COMMAND` after the agent commits and returns the command, exit code,
  log tail and head SHA; the control plane stores the receipt;
- reviewable evidence is anchored only to the ticket's current ready candidate; the newest
  dispatch is never a fallback candidate;
- evidence is cumulative from the ticket baseline (the first candidate's base, kept across
  follow-ups and resumes): the node reports `commits`, `diffstat`, `base_commit` and
  `changed_files` relative to it, so a follow-up receipt shows the whole candidate;
- `pushed` is true only when `git push` exits 0; a failure is returned as `push_error` and the
  control plane does not open a PR;
- a worker is retained through review by default so a follow-up on the same Thread reaches
  the same worker; `SKEIN_WORKER_RETAIN=0` releases it on result;
- cancelling and releasing kill the whole process group (SIGTERM, SIGKILL 10 seconds later);
- with `BASELINE_COMMAND` set the node advertises a `baseline` capability and, at
  registration and on `baseline.probe`, runs `VERIFY_COMMAND` and the full-test
  `BASELINE_COMMAND` at the repository's current HEAD in a scratch worktree (the full
  command under `BASELINE_TIMEOUT_MS`); the control stores the states and durations in
  `repo_baselines`;
- the worker never sees the node token or the control-plane master token;
- the optional `systemd-run` sandbox is off by default; the node/container boundary is the
  default isolation level.

### Console (`services/console`)

Vue 3 single-page app, served by the control plane at `/console/`. Pages are documented in
[console.md](console.md): the inbox, Router conversations (`/agent/:session`), Tickets and
the ticket review workspace, Fleet, Nodes, Workers, Events, Calls, Signals, Connectors,
and About. Data arrives as SSE snapshots (`/internal/stream`, one shared
poller per app so connected consoles do not multiply snapshot queries) with polling as
the fallback. The console is still Chinese-only; English is roadmap.

## The trigger loop

```text
connector POST /api/v1/triggers  (or signed GitHub webhook / Console follow-up / manual ticket)
  → (source, external_id) dedup, replay check
  → Thread resolution (source + thread_key)
  → deterministic admission: ignore / record / process
  → process + active write binding with a live worker: deliver to that worker (no new ticket)
  → process + active ticket: append the follow-up (or resume a new worker)
  → process + no active ticket: create a ticket and bind the Thread
  → a person or the Router dispatches the ticket to a repo target
  → node creates a worker, runs the agent, pushes the fix branch, runs VERIFY_COMMAND
  → control plane stores the candidate, verification receipt, scope check and draft PR
  → a person reviews: approve / reject / request_changes (the comment steers the worker or
    resumes from the candidate); review appends an authorization decision and releases the
    worker
```

The human gate is hard: `ticket.review` is signed-in only, and Skein never merges. A
restricted ticket `scope` is checked on the control plane from the reported changed files;
out-of-scope changes are marked on the receipt and block approval (`scope_violation`,
or `scope_unverified` when the node reported no file list).

A Thread's write binding owns the Thread only while its ticket is active
(`staged`/`running`/`review`/`revising`). When a new PROCESS event arrives on a
Thread whose bound ticket is closed (`done`/`rejected`/`split`), the Router intake queues it
or a new staged ticket is created, takes the write slot, and demotes the old binding to
`observe`. New tickets record the creating trigger in `origin_trigger_id` so context
discussion and routing slices anchor on it.

## Node channel protocol

One WebSocket between control plane and node (`/api/agent/channel`); messages are JSON
distinguished by `t`. No business frame is accepted before `node.register`.

```text
node → control plane
  node.register   {node_id, token, name, host, repo_targets[], capabilities[], max_workers, workers[]}
  node.heartbeat  every 15 seconds
  baseline        {repo_target, base_commit, verify{state, command, exit_code, log_tail,
                   duration_ms}, full{...}}
  worker.created  {worker_id, dispatch_id, session_id}
  worker.create_failed {worker_id, reason}
  ack             {ticket_id, worker_id}
  nack            {ticket_id, worker_id, reason}
  progress        {ticket_id, worker_id, step, message, pct}
  result          {ticket_id, worker_id, result{ok, repo_target, branch, base_commit, base_sha,
                   commits, diffstat, changed_files, pushed, push_error, summary, session_id,
                   head_sha, tokens_used, verification}}
  steer_accepted  {worker_id, trigger_id}
  steer_applied   {worker_id, trigger_id, result{...}}  (the control plane records outcome
                   changed/unchanged by comparing head_sha with the previous head)
  worker.out_of_scope {worker_id, trigger_id, reason}
  worker.released {worker_id}

control plane → node
  node.registered {node_id}
  worker.create   {worker_id, dispatch_id, repo_target, repo, resume?}
  dispatch        {worker_id, dispatch_id, ticket{id, code, title, summary, source, thread_id,
                   repo_target, reproduction, baseline, scope, execution, acceptance, resume?}}
  worker.steer    {worker_id, trigger_id, text}
  worker.release  {worker_id, reason}
  baseline.probe  {repo_target}
  cancel          {ticket_id, worker_id}
  result.ack      {worker_id, dispatch_id}  (releases the node's result outbox entry)
  steer.ack       {worker_id, trigger_id}  (releases the node's steer outbox entry)
  error           {reason}
```

Conventions:

- **One worker per dispatch.** The dispatch is persisted before `worker.create` is sent; the
  in-memory pending map is gone.
- **Frames are bound to the node.** A frame naming a worker that belongs to another node is
  rejected and audited.
- A result for a terminal dispatch is ignored; a late result cannot revive a cancelled or
  accepted ticket.
- A node without the `steer` capability keeps the old one-shot behavior; the control plane
  falls back to a ticket follow-up.

## Three sources of truth

| Source | Content | Where |
| --- | --- | --- |
| Domain | triggers, threads, tickets, candidates, workers, dispatches, verifications, control_verifications, router, outbox, audit, thread_links, thread_bindings, authorization_decisions, routing_decisions, repo_baselines, watchdog_findings, memories, thread_observations, router_chat_jobs | SQLite (one file) |
| Session | transcripts, turns, `head_sha`, branch | index rows in the domain store + content-addressed files (named by `sha256`) |
| Code | fix branches | the code host; Skein reads state and opens PRs, never merges |

Transcripts (big bytes) never go into SQLite; tickets are not copied anywhere else; **Skein
never merges code on anyone's behalf**.

The schema is a single fresh baseline (`db.CURRENT_SCHEMA`, `SCHEMA_VERSION = 1`). There
is no in-place upgrade path: an existing database from another release is refused and the
data directory is discarded. Two invariants are database constraints rather than
conventions — **one active write binding per Thread** and **one ready candidate per
Ticket** — enforced by partial unique indexes. See [schema-migrations.md](schema-migrations.md).

Thread bindings are written by ingest, worker activation and PR creation, and can be
inspected or corrected by hand through `/internal/bindings`; a ticket may own both its
source Thread and its PR Thread, while only its own Thread binding carries the live
`worker_id`. Authorization decisions travel with a resume (ids plus display-only context
lines).

## Admission before models

`triggers.ingest` classifies an event by **code** before a model is asked:

```text
source disabled        → IGNORE
mention required, none → RECORD (or IGNORE, depending on the source policy)
too short              → RECORD
on the allow list      → PROCESS
```

Model judgement is spent on "how to fix this", not "is this worth answering". The policy is
data in `kv` (`admission:policies`), not prompt text. Deterministic admission is the fast
path; with `SKEIN_ROUTER_INTAKE=1` a `PROCESS` event on a Thread with no active ticket or
writer is stored as `triggers.state='queued'` for the Router's semantic slow path. The
Router batches up to `SKEIN_ROUTER_MAX_BATCH` queued triggers into one model call and
resolves each as `ticket` (creating a staged ticket with validated acceptance/scope/
execution, or attaching to an existing Thread ticket), `record` or `ignore`; the result is
recorded per trigger in `routing_decisions` (`scope='intake'`) and in an `intake` Router
turn. Existing write bindings and active tickets keep the deterministic direct-through,
follow-up and resume paths. A model failure leaves the triggers queued, parks one
`model_unavailable:intake` decision and backs off before retrying. This is opt-in and
off by default (it requires `SKEIN_ROUTER=model` plus a configured model gateway).

## Router

The Router is the one human-facing agent and the manager of the delivery company: the
person is the client/owner, chats/threads are departments, and node workers are employees.
Its decomposition is internal, not a split into multiple agents: `router.py` keeps the single
super-agent loop (chat turns, semantic intake, proactive ticks, context/memory calls and the
decision ledger), while `router_prompts.py` holds prompt rendering, `router_actions.py` owns
the tool executor, `router_commands.py` owns the deterministic slash-command fast path, and
`router_turn.py` is the one shared model-turn engine (empty-reply retry, prose-to-JSON
repair, bounded read-only planning rounds and token accounting) behind chat, intake and
ticks. `pending.py` is the one owner of pending-operator namespaces (confirmations, failure
holds, conflicts, stalls, model outages). Chat workspace state includes staged tickets,
open worker reports and the queued-trigger count; an affirmative follow-up or a ticket title
in the message confirms a parked chat action, and router decisions still cannot act on a
ticket the person never referenced.
Proactive ticks see each staged ticket's summary, acceptance and scope, and may use up to
two read-only planning rounds (`inspect`, `search`, `recall`) before committing to actions;
a tick that finds contradictory requirements records a `flag_conflict` pending decision and
holds the affected tickets instead of dispatching them, and an empty/ignored model reply
records a deduplicated `tick_stalled` pending decision. Employee `worker_report` entries
are triaged in the same tick via `decide_report`: proposals inside the manager's authority
(no scope/acceptance/verification/budget changes) are approved or rejected with a steer
message to the worker; protected changes are escalated to the client as `pending_human`
with a recommendation, while the worker continues the original plan until
`POST /internal/reports/{id}/decision` resolves it; a human approval validates and applies
any structured `scope`, `execution` or `acceptance` fields in the worker proposal to the
ticket (audited as `report.apply`) before steering the worker. Final report decisions are
also stored as ticket-scoped durable memories (`report-decision:<id>`) and shown with their
resolution in the Context Bundle `report` slice, so later sessions can recall how a conflict
was resolved. A person resolves a conflict by
cancelling/rejecting one ticket (or dispatching one explicitly), which clears the hold; chat
turns can also call `flag_conflict` after search/inspect. It has a `primary`
session, saves its messages in
`router_messages`, and records turns in `router_turns`.

Semantic intake is also manager planning: the intake model receives the workspace state
(existing non-rejected tickets with code/title/status/summary/acceptance/scope plus open
worker reports and repo targets) alongside the queued triggers, so it can compare inbound
events with existing work and each other for duplicates or conflicts before deciding
`ticket` / `record` / `ignore`.

- `SKEIN_ROUTER=off`: no proactive loop; a person dispatches.
- `rules`: a staged ticket is auto-dispatched only when exactly one repository target is
  online; the Router records what it did, and chat answers only with deterministic commands
  (never a model call).
- `model`: the model drives the proactive tick and the chat. The tick asks the model what to
  do with the staged tickets, throttled to one call per 30 seconds per Router, and allows
  `dispatch`, `cancel`, `flag_conflict` plus read-only `inspect`/`search`/`recall` planning
  rounds (up to two follow-ups, results fed back before actions run). Both ticks enforce the
  per-source daily cap and the global active cap as safety fallbacks. Chat can choose
  `create_ticket`, `split_ticket`, `dispatch`, `cancel`, `inspect`, `search`, `remember`,
  `recall`, `forget` or `flag_conflict`:
  read-only tool results (from `inspect`, `search` and `recall`) are fed back to the model
  in a bounded chain of at most two follow-up rounds, so it can look up a ticket directory
  entry, recall a remembered decision and then inspect the referenced ticket before
  answering; side-effecting actions from follow-up rounds (dispatch/cancel/remember/forget)
  are not executed. The control plane re-checks every action and enforces permissions.
- `inspect` returns the ticket together with a bounded Context Bundle (see below).
- `search` queries the ticket directory across threads (ticket code, title, summary,
  thread key and trigger text/payload; all query words must match, with an optional
  `status` filter and limit up to 10). It returns compact redacted entries with thread
  key, summary excerpt, trigger count and related ticket codes, not full bundles; a search
  that returns nothing still answers deterministically when the model gives no reply.
- `remember` stores a durable scoped memory (global, thread or ticket; `scope_id` is
  required for thread/ticket and resolved to the canonical id). A non-empty key upserts
  that entry in its scope; tags (up to 10), refs, confidence and optional TTL are validated,
  secret-shaped text is redacted, and every write is audited. `forget` soft-deletes one
  memory; `recall` ranks active, unexpired memories by how many query words match (partial
  multi-word queries are allowed) within tags/scope and returns snippets with refs that
  can be followed by `inspect`/`search` (chain-of-recall).
  Operators can use `GET/POST/DELETE /internal/memories` with the same store.
- The proactive loop does not redispatch a ticket at once after a failed dispatch
  (`RETRY_BACKOFF_S`) and stops after `MAX_AUTO_RETRIES` failures, leaving one
  `pending_human` decision that clears when the ticket leaves `staged`; the decision keeps
  the failure count, the last failed dispatch and its error, and the inbox card and
  `/pending` reply show them.
- In a conversation, `dispatch` and `cancel` act only on a ticket the person named (by
  code) or one created earlier in the same turn; any other choice is parked as a
  `pending_human` decision with the confirming command in the reply. A failed action
  replaces the model's prose with a deterministic outcome, and a successful one appends
  the record of what ran, so the reply never claims a ticket that was not the one acted on.
  `/dispatch all [repo_target]` is the explicit batch outlet: it dispatches every staged
  ticket (still bounded by the active cap), and a successful dispatch or cancel clears the
  parked confirmation and any failure hold for that ticket. `/cancel <code>` cancels a
  live dispatch, or closes a staged ticket as rejected when there is none; when neither is
  possible it reports `no_live_dispatch`. Stale ticket confirmations (dispatch/split once
  the ticket leaves `staged`, cancel once it has no live dispatch) are swept even while the
  Router is paused.
- Tool arguments are accepted nested or flat, a ticket code in the message is always
  inspected, and an empty model answer is retried once before a status answer is built
  from the Context Bundle.
- `create_ticket` takes a bounded `acceptance` list, an optional `scope` (`allow` /
  `deny` repo-relative path patterns) and an optional `execution` override; a malformed
  scope or execution is rejected before any ticket is created.
- `split_ticket` turns one staged ticket that is too big into 2 to 8 child tickets: each
  child is a staged ticket in its own thread with its own optional acceptance, scope and
  execution, and the original is marked `split`. Ticket detail, the Context Bundle brief
  and the console show the parent and the children.

Full-duplex chat: `POST /internal/router/chat/async` stores a `router_chat_jobs` row and
returns immediately (`queued`) with a job id; the Router's background queue claims the
oldest queued job whose session has no running turn, runs the same chat pipeline, and stores
the reply, actions and tools on the job. `GET /internal/router/jobs[/{id}]` reads the
durable result. `POST /internal/router/jobs/{id}/stop` cancels a queued job at once or
cancels the running asyncio task, marks the job `cancelled` and clears the half-written
running turn so the session can continue. Submitting the same `client_message_id` returns
the existing job; jobs survive a restart and the startup sweep clears stale turns.

The Router has no shell, no repository write and no merge. It is not the console's old
administrator Q&A page; that page was removed.

Deterministic slash commands (`/status`, `/pending`, `/ticket`, `/dispatch <code>`,
`/dispatch all`, `/cancel`, `/help`) resolve before any model call in every mode. Every
model or rules choice lands in `routing_decisions` with replay dedup, confidence and
validation errors; a low-confidence model action parks as `pending_human` and appears in
the operator inbox.

## Thread observations

A ticket can observe additional Threads without taking their write slot: `POST
/internal/tickets/{id}/subscriptions` with a `thread_id` or `thread_key` (optionally
`source`) inserts a `thread_bindings` row with `mode='observe'`; the single active write
binding, its attached worker and the routing of the observed Thread are unchanged, and one Thread may have many
observers (currently capped at 50). `GET /internal/tickets/{id}/subscriptions` lists the
active observe subscriptions, and `DELETE /internal/tickets/{id}/subscriptions/{thread_id}`
releases one. Subscribing a ticket to its own Thread is a no-op returning `mode='write'`.

Every new non-ignored trigger on an observed Thread records one `thread_observations` row
per observing ticket in the same ingest transaction (unique per trigger and ticket).
`GET /internal/tickets/{id}/observations` returns the redacted ledger entries with trigger
refs. The latest five observations appear in the ticket's Context Bundle as `observation`
slices and travel in the dispatch payload (`ticket.observations`), which the node includes
in the worker prompt as read-only context.

## Context bundles

`context.build_ticket_context` assembles a read-only bundle for one ticket from the durable
records, without copying transcripts or keeping a second conversation store:

- priority-ordered slices: `brief` (ticket summary, reproduction, acceptance, scope and
  execution overrides, split relations), `repo` (repository baseline from
  `repo_baselines`), `memory` (up to five active memories scoped global, to the ticket or
  to its Thread), `decision`
  (latest authorization decisions), `delivery` (current candidate, dispatch, PR and both
  verification states), `link` (thread links), `report` (recent
  worker upward reports/proposals stored in `routing_decisions` as `worker_report`),
  `routing` (routing decisions), `observation` (recent triggers on observed Threads) and
  `discussion` (recent triggers on the Thread);
- every slice carries `kind`, `id`, `source`, `version`, `audience: "internal"`, `text` and
  `refs`;
- secret-shaped strings are redacted and a fixed item/character budget (`max_items`,
  `max_chars`) caps the bundle; `truncated` and per-kind counts say what was left out;
- it is served by `GET /internal/tickets/{id}/context` (`read`) and included in the Router's
  `inspect` tool result. The bundle is a projection, not a separate conversation store:
  there is no automatic transcript archive or embedding store. The Router's `search` is a
  bounded keyword query over durable ticket/trigger rows. Explicit Router memory lives in
  `memories` (`memory.py`): scoped notes with redaction, optional TTL and keyed upsert,
  keyword `recall` and soft delete.

## Worker lifecycle and receipt

1. The control plane picks a node by repo target and capacity.
2. It persists a worker and a dispatch, then sends `worker.create`.
3. The node creates a worktree and HOME; no init model call.
4. The control plane sends `dispatch`; the node runs the agent, pushes, verifies and returns
   one result. While working, an employee may emit a `SKEIN_REPORT:` line (concern,
   proposal or blocker with a prepared resolution); the node parser forwards it as a
   `worker.report` frame, the control plane stores it as a `worker_report` routing decision
   (pending human when `needs_decision` is true), and the ticket Context Bundle exposes a
   `report` slice. The dispatch payload also carries a bounded `company_context`
   (memory, worker-report, decision and routing slices) so the employee starts with the
   manager's durable context without a second conversation store. The worker continues the
   original plan until a supervisor approves a change. Verification failures (node verification failed/error, control verification
   failed/mismatch), out-of-scope candidate changes and changed-file overlaps with other
   active/review candidates also append a system `worker_report` concern/blocker so Router
   ticks and the operator inbox get the failure or integration risk as upward feedback.
   Workers can also record `acceptance_gaps` in a proposal (structured fields may be top-level
   or inside a JSON-string proposal); non-empty gaps force a pending decision and surface in
   the Context Bundle and Watchdog brief.
5. A successful result becomes a `candidates` row. The ticket points at the current candidate;
   a later result on the same ticket supersedes it instead of overwriting its head.
6. A follow-up with no live worker becomes a `resume` dispatch: the new worker checks out the
   current candidate's `head_sha` before running. The ticket is `revising` until the new
   candidate lands, so the old head cannot be approved meanwhile. A completed follow-up
   trigger records `outcome` `changed` or `unchanged` (candidate head comparison) plus the
   worker's `outcome_note`; a signed-in reviewer can accept or reject one completed
   follow-up, recorded in the authorization ledger.
7. The control plane moves the ticket to `review`, stores the node's verification and opens a
   draft PR when the push succeeded. With an independent verifier configured, it also
   schedules its own check of the same head. Review names the current `candidate_id`; a stale
   confirmation is a conflict, not an approval. Review is `approve`, `reject` or
   `request_changes`: the last requires a comment, records the verdict against that head,
   moves the ticket to `revising`, shows an inbox `changes` card, and delivers the comment
   as a steer to the retained worker (or a resume from the candidate). Approval of a
   restricted ticket is refused with `scope_violation` unless the reported changed files
   stay inside its `scope`.
8. Review (or cancel) sends `worker.release` and releases the Thread's live writer binding.

The write slot moves in the transaction that activates a worker: `worker.created` detaches
every other active writer of the same Thread and ticket before the new binding carries the
worker's `worker_id`. A resume detaches the ticket's current writer when it creates the
replacement worker and asks the displaced worker's node to drop its worktree; a failed
dispatch releases the failed worker's binding. A Thread never has two live writers, and a
stale binding cannot deliver a follow-up to a worker that has moved on.

The node receipt is the `verifications` row plus the dispatch result for the current
candidate: command, exit code, log tail, head SHA, branch, commits, diffstat and
`changed_files`, all relative to the ticket baseline when the node can resolve it. The
control plane records it from the node's report; it does not make the report independently
true.

With `SKEIN_VERIFIER=local`, a second row in `control_verifications` records the control
plane's own run of `SKEIN_VERIFIER_COMMAND` (or the ticket's `execution.verify_command`
when set, so both checks run the same command) against the same `head_sha`, in a disposable
worktree of the control-side clone and with a scrubbed environment. The two rows are never
merged: a node pass and a control failure is a `verification.mismatch` audit record, and
approval is refused while `SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION` is on. The local
backend is an honesty and reproducibility check, not a sandbox; use a container or microVM
backend before checking untrusted candidate code.

## Watchdog

The Watchdog is a separate process. It never opens the domain database; all reads and
writes go through HTTP.

- `GET /internal/signals` returns deterministic signals (`dispatch_timeout`,
  `dispatch_stalled`, `dispatch_failed`, `node_offline_with_work`). With
  `SKEIN_WATCHDOG_TICKETS=1`, a fresh signal becomes a trigger through
  `POST /internal/triggers`; trigger idempotency makes repeated polls harmless.
- `GET /internal/watchdog/brief` returns a bounded, redacted snapshot for the Watchdog
  agent: signals, active dispatches with their last reported progress and node/ticket
  state, dispatches that failed in the last 24 hours, and open findings. Progress messages
  and details are secret-redacted before leaving the control plane.
- With `SKEIN_WATCHDOG_AGENT=1`, the external loop sends the brief to the configured model
  (`SKEIN_WATCHDOG_MODEL`, falling back to `SKEIN_ROUTER_MODEL`) and records structured
  findings through `POST /internal/watchdog/findings` (`ops.ingest`). Model-proposed
  actions are limited to `note` and `file_ticket`: a new `file_ticket` finding opens a
  `watchdog` source trigger so it reaches the operator workflow. A finding is idempotent
  while open by `dedup_key`; `POST /internal/watchdog/findings/{id}/resolve` closes it as
  `resolved` or `ignored`, and every create/resolve lands in the audit log. The Watchdog
  cannot edit prompts, cancel dispatches or write the domain database directly.

## Explicitly not done

- Not merging code or making release decisions for a person.
- Not using a model to decide whether a message is worth answering in the default path.
- Not syncing credentials, dependency directories or whole workspaces.
- Not binding the core to one identity provider, one code host or one deployment.
- Not a full Conversation / memory graph: context bundles are an on-demand read projection,
  Router recall is keyword search plus scoped explicit memories, and there is no automatic
  transcript memory or embedding store.

## Prototyped, not implemented

- **Runbook authoring** — tables and executor exist, no HTTP/CLI surface.
- **Per-PR ephemeral verification** — the node runs one command; there is no preview backend.
- **Multi-repo ChangeSets** — one ticket is one repository.
- **Strong worker isolation** — the node/container is the default boundary; the
  `systemd-run` sandbox is opt-in.
- **A second coding-agent adapter and a second forge.**
- **English-first console.**
