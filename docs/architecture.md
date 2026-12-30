# Architecture

> This describes the code in `services/`. Everything here maps to something in the
> repository; [status.md](status.md) is the capability list and
> [architecture-map.html](architecture-map.html) is the visual companion.

## The shape

One SuperAgent coordinates changes across repositories. A control process runs one
Router loop and shares one AgentStore and decision ledger across all execution targets.
Each work item targets one repository. For example, the Router can split a single
request to update a client and its API into two work items under the same goal.

```text
External collector → registered project + root topic → evidence in a conversation
                                                               ↓ human request
Console ────────────────────────────→ shared event queue → one Router
                                                               ├─ investigate → findings in chat
                                                               └─ project session (goal)
                                                                    ├─ client work → worker A
                                                                    └─ API work    → worker B
Worker reports → plan decision when required → changes → checks → versioned human review
```

The collector owns polling, source visibility, redaction and classification. Skein owns
the directory, idempotency, routing and human decisions. A conversation groups one
project and root topic. Comments stay with their post. Another project gets its own
conversation. A new comment never authorizes an action on a running task.

1. `agent/feedback.py` accepts evidence with a dedicated collector credential.
   `AgentStore.record_feedback` stores an already handled event and a neutral receipt
   in one transaction. Replaying the source kind and item ID returns the original
   receipt. The collector cannot chat, read work, approve, or invoke the generic intake.
2. The message API accepts `mode` for one human request. `auto` preserves ordinary
   delivery. `investigate` and `plan` bypass subscriptions and occupy separate turns.
   Investigation can read relevant Skein records and ends with a reply. Attaching a
   `feedback_event_id` restricts analysis to that same conversation's evidence without
   tools. The original text and resulting assessment stay out of future Router prompts.
3. Planning accepts only new work with a human plan gate. It cannot steer, cancel or
   decide another task. For human approval the store records the report, its handled
   event and a chat notice together. The open report supplies the card and todo directly.
   Neither the report nor a reminder asks the Router to decide for the user.
   A revision produces a new card before implementation can proceed.
   Use explicit planning whenever implementation requires prior approval.

### Can two changes coexist?

```text
New work → same repository, including aliases → live peers in any conversation
    ├─ shared concrete path ────────────────────────────→ human plan
    └─ different or unknown paths → compare outcomes
                                     ├─ conflicting or uncertain → human plan
                                     └─ compatible → independent dispatch
```

The comparison reads titles, summaries and acceptance criteria, without tools.
It must cite the work and the incompatible clauses. The decision ledger records
references so the console can show the actual requirements. Workers see a warning
and a work code. When a peer finishes, its warning disappears. A queued job checks
again before it starts. A collision still requires an explicit plan choice after
the other work closes. Seeing the other work code does not authorize the Router
to dispatch, steer, cancel, correct or approve work in that conversation.
Missing, invalid or late model results require a decision
when a comparison was requested. Unconfigured models and unnamed legacy workspaces
only detect a short list of exact opposite defaults. Semantic judgments can be wrong.
The person chooses which behavior to keep, how to revise it, or when to proceed.

The plan's declared edits (`proposal.files`) use the same allow/deny rules as
verification. A plan that exceeds scope requires a revision or rejection. Both
the approval card and the decision endpoint enforce this, including for older
open reports. Legacy narrative plans may omit files. The actual diff still
goes through scope verification after implementation.

Three kinds of sessions connect a request to its execution.

- **Conversation / Thread** — the person ↔ Router chat (`threads`). A conversation can be
  attached to several project sessions (`thread_sessions`, many-to-many), so one conversation
  can drive several projects and one project session can serve several conversations.
- **Project session** — one goal or task group (`project_sessions`, code `S-XXXXXX`).
  It owns a summary, session memory and work items. A single goal can have work in
  several repositories. A [Hub group](project-hub.md) organizes repositories independently.
- **Worker session** — at most one live execution session for a work item (`W-XXXXXX`).
  Each work item records a single target in `work_projects`. Each target supplies its
  worker driver, worktrees, concurrency limit, checks and delivery settings. Project Hub
  registers a repository as a target after provisioning its checkout and verifying HEAD.

There is one durable event stream (`events`): chat messages, external triggers, worker
reports, submissions, worker failures, filed work, system notices and Pulse ticks are all
rows in it. A Router turn claims a batch, replies and acts, and records everything in the
same decision ledger.

## Modules

| Module | Responsibility |
| --- | --- |
| `__main__.py` | `python -m skein [serve\|version]`; assembles one global Super Agent core (`build_agent`) from configuration, builds the unified model profile/client and injects the derived model env into the `local`/`container` driver, registers every Project Hub project whose execution connection is ready as a runtime target on that shared core, runs uvicorn |
| `frontend_trial.py` | Built-in read-only bridge for single-file UI previews: a sandboxed iframe plus a policy-bound JSON proxy limited to whitelisted GET routes |
| `project_hub.py` | Optional Project Hub (`/internal/hub`): repository discovery, operator-owned connection policy, drafts, trials and previews, filtered logs, sandbox status, registry and audit in SQLite or MySQL, execution profiles that provision a checkout and register a project runtime on the shared core, top-level project groups spanning several repositories, per-repository main/development branch architecture tracks, branch sync (`sync_branch`: re-reads the remote head, advances the Hub-owned checkout, updates the registered sha, flags stale snapshots and schedules re-modeling), the HMAC-signed push webhook intake (`/webhooks/repo`) and background architecture modeling over `.arch/*.mmd` (built-in modeler or trusted adapter), and project links (manual coupling plus derived shared-environment siblings) |
| `modeling.py` | Built-in architecture modeling: reads a repository at a commit (read-only API or applied checkout), asks the configured model for a low-entropy ADD diagram plan and each Mermaid source, and validates/repairs replies against `architecture.py` path, size, diagram-family and annotation rules before the snapshot is stored |
| `architecture.py` | Living architecture model over `.arch/*.mmd` (ADD / arch-model conventions): two-layer diagram classification (`context`/`domain`/`flow` above, `impl/` below), `%% @review`/`%% @reply` annotation threads, entity extraction, structural + line diffs against a base revision, snapshot summaries, bounded worker-brief context (ready model first, checkout `.arch/` fallback) and per-commit git change collection |
| `projects.py` | `project_profile`, `build_driver` and `register_project_runtime`: validate a Hub execution profile into per-project execution settings (worktrees, worker driver, verification, acceptance and delivery adapter) and register it as one target on the shared Super Agent with its architecture, log-hint and branch-sync providers |
| `config.py` | Every environment key, read in one place (validation for auth, drivers, containers, daemon, intake limits, watchdog) |
| `db.py` | Database connection layer: SQLite by default (WAL, sqlite3.Row, helper functions) and optional MySQL via PyMySQL with `?`/dialect translation, per-store table prefixes and sqlite3-compatible rows; fresh MySQL schema DDL for AgentStore and Project Hub |
| `api.py` | `create_app`: health, metrics, session (ready project targets and hub capability), `/internal/logs`, the one agent router under `/internal/agent`, optional Project Hub routes (which register project runtimes on the same core), static console; lifespan runs `recover()` and starts the single Router/Pulse/delivery-reaper/Watchdog loops, shutdown calls `aclose()` |
| `access.py` | The permission matrix: roles, permissions, `HUMAN_ONLY`, machine vs person, `project_visible` owner scoping |
| `auth.py`, `auth_middleware.py`, `auth_providers/http.py`, `auth_providers/headers.py`, `auth_providers/claims.py` | One request middleware: master token or external authenticator (`http` session API, trusted `headers`, `module:` plugin); role/group mapping |
| `llm/profile.py` | Unified model profile: protocol (`openai` default or `anthropic`), base URL normalization, key, model, role overrides (`reviewer_model`, `watchdog_model`) and `profile_from_config` |
| `llm/clients.py` | Protocol adapters behind one `ChatModel` interface: `OpenAICompatModel` (Chat Completions) and `AnthropicCompatModel` (Messages), shared HTTP error mapping, base normalization and reasoning-budget retry; `build_model_client(profile)` |
| `llm/json_reply.py` | `parse_json_object` and `complete_json`: one shared JSON-object completion path with bounded empty-reply retry, validation hook and repair prompt |
| `llm/worker_env.py` | `worker_model_env(profile)`: projects the same model profile into worker coding-agent env (`SKEIN_MODEL_*` plus `OPENAI_*`/`ANTHROPIC_*` protocol names) |
| `redact.py` | Secret-pattern redaction for text and payload keys before storage, context and memory |
| `schemas.py` | Shared `StrictModel` request base: unknown body fields are rejected with 422 |
| `middlewares.py` | Pure ASGI middleware: request-body limit (413) and same-site cookie guard |
| `background.py` | `TaskSupervisor`: background loops are cancelled and awaited at shutdown |
| `logbuf.py` | In-process log ring (`GET /internal/logs`) and optional JSON line format |
| `metrics.py` | Prometheus counts from the store and in-process activity gauges used during [deployment](deployment.md) |
| `agent/models.py` | Minimal vocabulary: work/session/report/submission/event statuses, snapshots, acceptance/scope cleaners, `check_scope`, `effective_verification`, `MAX_AUTONOMOUS_LAUNCHES` |
| `agent/coordination.py` | Cross-file goal comparison, bounded inputs, evidence references and a final check after model calls |
| `agent/store.py` | Shared store (`SCHEMA_VERSION = 2`, fresh-only) for `project_sessions`, `threads`, `thread_sessions`, `messages`, `events`, `works`, `work_projects` (work target project/repository), `work_plan_approval` (human or router plan approval), `worker_sessions`, `subscriptions`, `session_inbox`, `reports`, `submissions`, `submission_targets` (frozen delivery obligation), `memories`, `decisions`, `turns`, `watchdog_findings`, `agent_meta`; partial unique indexes enforce one live session per work, one open plan per work, one pending submission per work; session merge/split moves works, thread links and memories |
| `agent/context.py` | Bounded Router context bundle (`events`, `threads`, `messages`, executable `projects`, focus `sessions`, `works`, `open_reports`, visible-scope `memories`, `recent_decisions`, `refs`, `budget`, `truncated`) with deterministic clipping; focus sessions (≤3) expand goal/summary/works/memory, payloads clip to 600 chars keeping small keys |
| `agent/prompts.py` | The Router prompt covers session layers, routing precedence, the JSON envelope (`replies` + `actions`), target selection from `context.projects`, clarification via `ask_user`, subscriptions, read-only tools, proactive feedback and memory rules |
| `agent/router.py` | Claims a batch (≤8) or an individual plan choice, binds writes to their source and target, resumes interrupted work creation and records results. Model turns can repair empty/prose replies once and use `search` / `inspect` / `recall` (≤2 rounds, ≤4 each). Failed turns requeue with backoff and escalate after five attempts. |
| `agent/worker.py` | `WorkerDriver` protocol between the core and an execution plane (`start`, `resume`, `steer`, `release`, optional `verify`); drivers call back with `worker_report` and `worker_submit` |
| `agent/reviewer.py` | Dedicated read-only acceptance agent, changed-line citations and policy checks |
| `agent/cases.py` | Designs, cross-checks and freezes independent examples. Repeats observed failures before repair. |
| `agent/acceptance.py` | Reviews the submitted diff and test evidence against the original request, criteria and delivered corrections. Records gaps and limits repairs on the same branch. |
| `agent/verification.py` | Runs baseline and path-selected suites, reporting uncovered files and per-check evidence to the same approval gate on submission and rerun |
| `agent/local_driver.py` | `LocalWorktreeWorkerDriver`: per-session git worktree and home, coding-agent command, `SKEIN_PLAN:` parsing, architecture model in the worker brief when modeling is complete, commit + verification, architecture change evidence per submission, optional verification rerun, workspace state file, process-tree termination, environment allowlist + inherited unified model env + `SKEIN_AGENT_ENV` pass-through and explicit overrides |
| `agent/container_driver.py` | `ContainerWorkerDriver`: same protocol; bind-mounts the host worktree and session home into an ephemeral container (`--network none` by default), runs agent and verification inside, forwards the inherited unified model env plus configured names |
| `agent/remote_daemon_driver.py`, `agent/daemon.py` | `RemoteDaemonWorkerDriver` plus the stateless edge daemon (`python -m skein.agent.daemon`): node bearer token, snapshot-in/callbacks-out HTTP protocol, local worktree execution on the worker machine |
| `agent/delivery.py` | Optional [delivery gate](delivery.md): revision-bound candidate previews, serialized integration, a separate human release of the whole integration tip, durable preview expiry reaped in the background, embedded/preview-only modes and the trusted external adapter contract |
| `agent/service.py` | `SuperAgent` facade and shared runtime registry: one conversation list, Router and store for all projects; each registered project supplies its own worker driver, verification, acceptance, delivery, architecture provider and worker log note (work target stored in `work_projects`), per-work architecture history and the list of works that changed `.arch`, human-gated plan approval, per-submission delivery obligations with fail-closed review, work-level runtime locks, repository branch sync before starting a worker and after a delivery integration, rule corrections (`amend_work` in place, `correct_work` replacing), ingest `/router` prefix and routing precedence, threads/project-session CRUD and merge/split, `file_work`, Router actions and proactive feedback, Pulse/todos, queueing and concurrency cap, tracked background worker runs, worker reports/submissions, `decide_report`/`review`/`verify_submission`/`cancel_work` gates with override ledger, inbox steering, scoped memory, rolling summaries, context read tools, startup `recover`, `run_forever`, Watchdog loops |
| `agent/api.py` | One global HTTP router under `/internal/agent` for all project targets: state, todos, events/retry, decisions, chat, threads/messages, sessions/merge/split/attach/detach, works (file, list, detail, correct, architecture changes, dispatch, steer, cancel, verify, review, delivery preview/release, authenticated preview entry), architecture works list, reports and decisions, memories CRUD, watchdog brief/findings; every route declares `require(...)` |
| `services/console/src/` | Vue 3 + naive-ui console: 项目 (`/projects`: architecture status/diagrams/annotations, linked repositories with jump, onboarding trials), 对话 (`/chat/:threadId?`, one global conversation list spanning projects), 任务 (`/works/:ref?` with 架构改动 tab and target project picker), 记忆 (`/memories`), 动态 (`/activity`), 使用说明 (`/about`) |

## The loop

All entry points use the same `events` table; there is no separate chat/intake/tick loop.
Event types: `message` (a person's chat message), `trigger` (an external channel event),
`report` (a worker's upward report or plan), `submission`, `worker_failed` (work back in
`open` with consecutive failure count), `work_filed`, `notice` (system message; `message`
and `notice` project into `messages` in the same transaction) and `tick` (Pulse's
deterministic overdue reminder, at most one pending per thread).

**Routing precedence.** Explicit `to_router` (console default or `/router` prefix), investigations
and plan requests go to the Router. Direct follow-ups reach only live subscribed workers
whose work originated in this conversation. A selected `target_project` narrows that set.
Sharing a goal or seeing another conversation's work in history grants no direct delivery.
The event becomes `done` with a `direct_through` decision listing the actual recipients.
If no worker receives the message, it stays pending for the Router. The Router then decides project-session ownership: explicit
`S-XXXXXX` code, attached session, `search`/`inspect`, or a new `create_session`; ambiguous
messages call for clarification.

**Planning context.** A plan request uses the current event once, the project directory
and up to twelve earlier messages ending before the request. Later messages, unrelated
work and architecture snapshots stay out of that prompt. A malformed answer must be
repaired as a whole before a work item can be created.

**Choosing a repository.** A message can span repositories when no target is selected.
The Router creates one work item per target from `context.projects`. With a selection,
`create_work` inherits any omitted target and a conflicting target is refused. Actions
on existing work, including subscription changes, must match the source conversation
and any selected target. A batch with multiple requests requires the source event ID
on each work action, even when the targets coincide.

The direct work form and the Router use `SuperAgent._select_runtime`. An unknown
project fails with `project_not_found`. Omitting the project selects the only named
runtime, uses the environment default when none is named, or raises `project_required`
when several are available.

When the repository or intent is unclear, the Router can use `ask_user`. Answering
`POST /internal/agent/questions/{question_id}/answer` posts a new message to the
conversation with the original target and carries the question, its options and the chosen
labels in `payload.question_answer`, so the next Router turn executes exactly the option the
client picked. Submission review requires a separate human decision.

Each open human-gated plan has one card derived from its worker event and report.
The report determines the card identity, so a revision starts with a fresh choice and draft.
Only an explicit choice on that card or a signed-in report decision in work detail can
approve, return or reject a human-gated plan. Free text has no approval authority, even
when only one plan is waiting. A plan outside the allowed scope cannot be approved.
The Router claims a signed-in card answer individually and applies
one `decide_report` through the usual permission checks and decision ledger. Other
events remain queued. Returning a plan preserves the work, its rules and its worker.
Changing those rules requires a separate confirmation. After the client confirms, an
extension amends the same work in place (`amend_work`: updated rules plus the instruction
for the live worker, same work code and session), while a replacement creates a new clean
work and keeps the old record (`correct_work`). Actions a batch closes (`correct_work`,
`cancel_work`) drop parallel `steer_worker`, `amend_work` or `dispatch_work` for the same
work before anything runs.
Returning a submission writes a redacted notice with the work code, reviewed
revision and feedback to its originating thread in the same transaction. This
provides history to the Router and the user without dispatching a second event.

Case generation and acceptance share one requirements list. A single target retains
the original message. For a request dispatched to multiple projects, each worker
uses its own brief, criteria and chronological corrections. The existing dispatch
checkpoint covers siblings still being created, before their target rows exist.

```text
Conversation → shared queue → Router ┬─ free text → scoped actions ──────┐
                                    └─ plan card → report decision ────┴→ shared ledger
Work → pending submission + revision → sandbox → human review → optional integration
```

A model turn claims up to eight due events, builds the bounded context bundle and asks
the model for one JSON object: `replies` for events and a small list of `actions` —
`create_session`, `use_session`, `create_work`, `dispatch_work`, `decide_report`,
`steer_worker`, `amend_work`, `correct_work`, `cancel_work`, `ask_user`, `remember`,
`subscribe`, `unsubscribe`, `ignore`. When it
needs more than the preloaded context it can first call read-only `search`, `inspect` and
`recall` tools for up to two rounds; each call and result is recorded in the ledger. Empty
replies are retried once and non-JSON prose is repaired once before the turn fails. A failed
turn returns its events to the queue with exponential backoff; after five failed attempts
an event becomes `failed` (system `notice` events keep retrying), one `notice` tells the
Router to explain the failure to the client, and `event_failed` lands in the ledger.
`POST /internal/agent/events/{id}/retry` returns a failed event to the queue with a fresh
attempt budget and supersedes its still-pending failure notice. Turns are serialized by one
lock. Missing or conflicting source, target or human choice calls for clarification
without an automatic retry notice. Other failed side effects queue a notice and a
conversation message so the next turn can correct or explain the failure.

**Proactive feedback.** Workers can report `plan`, `progress`, `concern`, `proposal` or
`blocker` while running. The Router scans open reports, pending submissions, failures and
notices each turn and surfaces only what needs the client; `GET /internal/agent/todos`
aggregates cross-conversation todos. Pulse is a deterministic loop (no model call) that
checks overdue items every `SKEIN_PULSE_INTERVAL` with `SKEIN_FEEDBACK_COOLDOWN`
deduplication and enqueues one `tick` event per conversation. Pulse skips submissions
already announced in the trailing run of review notifications (up to six messages). Other submissions and the review queue stay visible.

**Full-duplex steer and concurrency.** `steer_worker` and direct-through follow-ups never
fail with `worker_busy`: they are accepted `202` and appended to `session_inbox`. After a
run ends, if the session is still active and has queued input, the core consumes and merges
it into the next `driver.steer` round. When input is pending at submission time, a tracked
run defers review and continues in the same worktree. Only the combined submission enters
review. Work details and Router inspection show the latest follow-up and pending count.
Delivery means the instruction reached the driver, not that the change passed verification.
Input arriving during review blocks ordinary approval until a reviewer requests changes
or explicitly overrides with a reason. Cancellation drops pending inbox rows (`inbox_dropped`).
Router-created work targeting exactly the same explicit files as a running or waiting
subscription in this project and conversation is blocked unless explicitly requested as
`parallel=true`. The repository check also spans goals and project aliases. At dispatch,
queue promotion and plan review, matching concrete files require a human decision.
Pending submissions supply their changed files. Broad or unknown scopes warn without
serializing unrelated work. A path match alone cannot prove a conflict in intent.

For different paths, compare the product outcomes as if both proposals were implemented.
Planning and approval instructions belong in the summary, separate from functional
acceptance criteria. A compatible verdict must cite a requirement from each work and
identify matching outcomes, independent effects or disjoint conditions. Missing evidence
requires human review. A new dispatch rechecks older compatibility claims without evidence.
Integration and release share one lock per repository within the control process.
Each runtime limits its own live runs (default 2). The default runtime reads
`SKEIN_AGENT_MAX_CONCURRENT`, and Hub runtimes use their profile's `agent.max_concurrent`.
The same cap covers dispatch, plan approvals and revisions, returned submissions and
follow-ups. At capacity, a decision is recorded and the work waits in `queued`. The
original session stays `waiting` for a plan or `submitted` for a returned submission.
Promotion skips full targets and resumes that session with its pending instructions
when a slot opens. Dispatch returns scope `overlap_with` hints and submissions carry `base_sha`.

**Plan-first and review gates.** Complex work sets `plan_first=True`: the worker submits a
`kind='plan'` report; the work and session wait; only after Router or human approval does the
worker implement and submit. A rejected plan cancels the work; `request_changes` (note
required) asks the same worker for a new plan. The session's delivered updates, plan
revision notes and submission returns form one chronological history. Implementation
and acceptance use it after a restart as well. Later corrections take precedence over
the initial brief within the original scope. The local driver checks the revision
against feedback, retries a gap once and withholds approval for unresolved revisions.
A configured model checks meaning. Without one, unchanged proposals are still detected.

Submitted changes go to a person. `approve`
marks the work `done` and releases the session, `reject` cancels, `request_changes` (note
required) steers the same worker on the same branch. By default approval records a verdict
only. Effective verification (latest `verification.rerun` wins) and
`scope_check` (`changed_files` vs the work's allow/deny globs) gate approval: a failed
verification or violated scope needs `override: true` plus a note, otherwise the API answers
409 `gate_blocked`; the override lands in the ledger as `gate_overrides`. `POST
/works/{ref}/verify` re-runs verification through the driver (`work.operate`).

When configured, the worker driver pauses an implementation that stops making Git-visible
progress. It stops the process tree and reports a recovery plan. The existing waiting state
keeps the worktree across restarts and frees capacity. A plan decision resumes the same
session with queued instructions. The Watchdog retains its read-only role.

### Optional delivery, projects and onboarding

- **Delivery.** With `SKEIN_AGENT_DELIVERY` set, a passing submission first becomes a
  candidate preview (immutable branch and draft PR through the operator's trusted adapter).
  Chat and Router context share a preview summary for the current pending revision.
  Opening an old link explains how to return to the work without marking a newer
  preview as visited. Approval requires opening that exact `submission_id` + `head_sha`.
  Review-only workflows also validate any version identifiers a client supplies.
  Integration is serialized. A changed integration tip sends the work back to the same
  worker for re-verification.
  Release is a separate signed-in decision covering the whole current integration tip.
  Previews expire and are reaped in the background; `preview_only` records a human verdict
  without integrating. See [delivery.md](delivery.md).
- **Projects.** Project Hub repository entries are the only project entities. A project
  becomes executable when an authorized operator connection with a `profile` is enabled for
  it (`POST /internal/hub/{key}/execution`, or automatically on import when exactly one
  execution connection matches). Enabling provisions the checkout, verifies its HEAD and
  registers the project as an execution runtime (driver, worktrees, verification,
  acceptance, delivery, architecture and log hints) on the single global `SuperAgent`.
  There is one conversation list, one Router, one store and one `/internal/agent` API for
  all projects; a conversation and a project session can reference and dispatch works to
  several repositories. Each work item stores its target project (`work_projects`) and is
  dispatched to that project's runtime. `/api/session` lists the ready project targets for
  the work form; `project_visible` still scopes Hub management views.
  Work items may declare `plan_approval: "human"`; then only a signed-in human decision
  resolves the plan report. Submissions freeze their delivery obligation in
  `submission_targets`, and review refuses to proceed when the target runtime or delivery
  configuration is unavailable or changed. Before a worker starts (dispatch and queued
  promotion) the runtime's sync provider re-reads the remote branch head and advances the
  Hub-owned checkout, updating the registered sha and scheduling modeling when it moved; a
  successful delivery integration triggers the same refresh. Worker briefs prefer a current
  model and fall back to the synced checkout's `.arch/*.mmd` when the snapshot is stale.
  Clarification turns (`ask_user`) suppress all
  write actions in that Router turn. Context decisions/works/reports are scoped to the
  conversation's focus sessions, while the project directory stays compact unless a project
  is explicitly relevant.
- **Project Hub.** With `SKEIN_PROJECT_HUB` set, administrators can import a repository,
  derive a connection draft from operator-owned capabilities (`inspect`, `frontend`,
  `stack`), run a trial with preview (embedded handler or the built-in `frontend_trial`
  read-only bridge), query filtered log summaries, and apply a valid draft. Execution
  profiles and their `provision` adapters prepare the checkout independently of trial/apply.
  Repository scanning never executes repository code and a trial is not an approval to
  merge. See [project-hub.md](project-hub.md).
- **Architecture modeling.** When policy permits, import schedules modeling for the main
  branch and the optional development branch. The built-in modeler runs by default under
  that policy. A configured `modeling.command` selects a trusted adapter. Both produce
  `.arch/*.mmd` sources. The control plane validates paths and sizes, stores a parsed snapshot (diagrams,
  entities, annotation threads, summary) and exposes status `absent`/`modeling`/`ready`/
  `failed`. Re-modeling is scheduled whenever the branch tip moves (pre-use sync, delivery
  integration, hub push webhook, manual refresh; the manual refresh route re-reads the
  remote head first) and a snapshot built for an older commit is marked `stale`. Once ready, worker briefs embed a
  bounded architecture context with ADD working
  rules (read diagrams first, keep `.arch/*.mmd` in sync in the same commit, mark staged work
  with `kind=impl` annotations, record drift as `kind=drift`, apply Rule of Two, keep one
  living model and touch only the diagrams the change needs). Plan, implement, resume and
  steer prompts add phase-specific architecture notes; independent code review asks that
  diagrams stay language-agnostic when `.arch` files change; the Router context carries a
  compact architecture summary (source, revision, diagram index, stale) and its prompt requires
  architecture-aware acceptance criteria and diagram-change callouts in submission notices.
  Worker briefs prefer a current main-branch snapshot; a stale snapshot yields to the synced
  checkout's `.arch/*.mmd` and, without those files, reaches the worker with an explicit
  staleness warning. Without any model the code-based brief applies. Generating a Hub
  snapshot leaves the checkout unchanged.
  Each submission records the `.arch` diff against its base commit (file status,
  added/modified/removed nodes, line diff, annotation changes, annotation-stripped after
  body) plus the content revisions of the whole `.arch` tree at base and head
  (`base_revision`, `after_revision`), readable per work
  (`GET .../works/{ref}/architecture`) and as a project-wide list of works that changed
  architecture (`GET .../architecture/works`, including the changed diagram paths for
  per-diagram grouping and current-model comparison).
- **Project links.** Administrators can relate two projects (`coupled`, `depends-on`,
  `shared-environment`) with a note; applying the same connection to two projects derives
  a shared-environment sibling automatically. Links are visible both ways, scoped by
  `project_visible`, and the console jumps directly to the linked repository.

### Optional requirements review

With [case runners](configuration.md#independent-examples) enabled, the acceptance
agent designs test data from the request, criteria, corrections and adapter contract
before implementation. A separate conversation derives the expected values without
seeing the first answers. These calls can share a model and its blind spots. The store
freezes the plan in `agent_meta` per session, brief and runner configuration. Neither
the candidate nor its test assertions inform the plan. Only matching changed paths
trigger execution. A repair reuses the plan. A revised brief needs a new plan.

When a [trusted reference](configuration.md#deterministic-expectations) is configured,
its deterministic results replace model judgments of expected values. Optional corpus
expansion and single-field variations run before freezing. The reference cannot see
the candidate through the runner interface. Forward and reverse evaluations must
agree, and all supported results must still match at verification. A reproducible
candidate mismatch then supplies direct evidence for the existing repair loop.
If code quality review is unavailable after successful scope, integrity and
requirements checks, a repeatable reference failure may still trigger a bounded
repair. An uncertain verdict blocks that path. Approval still requires both reviews.
A repair cannot omit a previous suite by dropping a file from the diff.
If it stalls, resuming the approved recovery plan restores the failed
examples from the latest unresolved repair without exposing passing examples.

In the default model-based path, the operator's adapter receives only inputs. The control plane compares observations
and repeats failures. Identical failures trigger one more independent derivation of the expected values
for that subset without exposing observed or original answers. Only confirmed
expectations advance to a comparison of the anonymous alternatives in both
orders. Only consistent support for the original expectation can trigger repair. Disputed
examples stay out of the verdict. An insufficient plan, non-repeatable result, missing
adapter or execution error blocks ordinary approval and automatic repair. These checks
supplement the existing suites and both reviews.

Before local or container submission, the driver can ask the control plane to review
the committed diff against the original message, acceptance criteria, delivered
follow-ups and human revision notes. The acceptance agent uses two fresh, tool-free
model conversations on the configured gateway. The first sees numbered diff and test
evidence. The second independently assesses correctness, maintainability, tests and
applicable base-commit coding policies. Neither sees the worker self-assessment.
Findings cite actual changed lines. Policy violations additionally cite a line from
a baseline document. An advisory suggestion never blocks approval on its own.
Missing, oversized or unreadable evidence requires human inspection. A repository
without policy documents still receives the three general checks. Skein validates one verdict per requirement and resolves citations
against the supplied lines. Missing or uncertain coverage blocks ordinary approval.
An oversized diff, unavailable reviewer, invalid response, unverified candidate or
scope violation goes to human review. A model judgment remains fallible.

In repair mode, a concrete omission returns to the same worktree before submission.
The ledger records the previous head, gaps and verdicts. At most two repairs are
allowed per worker session. Each consumes the shared autonomy budget. An unchanged
revision stops retries, and new inbox messages take precedence. Only the final
candidate enters human review. An explicit verification rerun also refreshes the reviews when checks pass.
It cannot trigger edits or clear a confirmed requirement or code blocker on the same revision.
A repeated block within newly added lines can generate a deterministic advisory hint.
This heuristic never determines the verdict. Approval remains human.

### Worker runs are background tasks

Worker runs are tracked asyncio tasks, so the Router can answer events while workers run. The
outcome returns through the same event stream. A failed run closes open reports, marks the
session `failed`, returns the work to `open` and tells the Router with the consecutive
failure count. `cancel_work` stops a run without counting a failure and works for `queued`
items too. Shutdown gives the current Router turn a short window to finish. At startup
`recover()` requeues interrupted events, fails lost active sessions and keeps queued
work and inbox rows. The background loop promotes work as capacity becomes available.

Each Router-created work item and its dispatch intent are saved together with the
remaining creation requests for that event. On retry after a committed creation, the
Router reuses the saved work, checks whether its initial dispatch is still due and
revalidates only the remaining `create_work` actions. This recovery path never replays
approval, cancellation, steering or delivery actions.

### Autonomy is bounded

One client request (a message or filed work in a thread) pays for at most six
Router-initiated worker launches — create-and-dispatch, dispatch, plan approval or
`request_changes`, and steer each count once. Past that the core refuses with
`autonomy_budget_exhausted`, posts one `notice` and starts nothing automatically until the
client writes again. Decisions made by a person through the API are never capped.

### Memory, context and summaries

Memory scope controls what goes into context. The Router can recall `global` memories,
`session` memories for up to three focus sessions, and `work` memories for items in
those sessions referenced by a work ID in the current batch. Explicit session codes
and event references take priority over other attached sessions.

Each worker brief receives a bounded selection of its goal's session memories. Two
workers on the same goal can therefore share context across repositories while
receiving different architecture snapshots and log hints from their respective runtimes.

Remembering the same content in the same scope updates tags and pin status. Each scope
has a soft cap of 500 and pinned memories come first. Long conversations and project
sessions produce rolling summaries once pending activity exceeds
`SKEIN_THREAD_SUMMARY_AFTER`. If summarization fails, clipping still applies.

## Data

All targets share one `AgentStore`. It writes `works` and `work_projects` in the same
transaction and releases transactions before awaiting models or workers. Hub worktrees
live under `projects/<project id>/workers/`.

SQLite uses `SKEIN_DB` in WAL mode and a separate `project-hub.db` for the Hub registry,
architecture snapshots and audit log. MySQL uses the same database for both stores
with distinct table prefixes (by default `agent_` and `hub_`). See [storage layering](data.md#storage-layering).

`AgentStore` checks the recorded schema version (`SCHEMA_VERSION = 2`) and refuses a
different version. Startup does not merge historical per-project databases.

## Lifecycles

| Object | States |
| --- | --- |
| Work | `open` → `active` → `waiting` (plan) or `review` (submitted) → `done` / `cancelled`. New and resumed runs may wait in `queued`. A failed worker returns the work to `open`. |
| Worker session | `active`, `waiting`, `submitted`, `released`, `failed` |
| Worker inbox | queued `steer`/`direct` rows, delivered, dropped on cancel |
| Report | `open`, `approved`, `rejected`, `revising` |
| Submission | `pending`, `revising`, `approved`, `rejected` |
| Event | `pending`, `processing`, `done`, `ignored`, `failed` |
| Project session | `active`, `archived` |
| Subscription | `active`, `released` |

## Roles and gates

Only a person can accept a submission. The Router may decide plans assigned to it
within its budget, assign work, answer, remember and escalate. It cannot decide a
human-gated plan on its own, approve a submission or merge a branch.

| Permission | Member | Admin / Owner | Machine token |
| --- | --- | --- | --- |
| `read` (everything the console shows) | ✓ | ✓ | ✓ |
| `work.file` (file work, raise events) | ✓ | ✓ | ✓ |
| `work.operate` (dispatch, steer, cancel, re-run verification, retry a failed event, merge/split sessions, resolve findings) | | ✓ | ✓ |
| `memory.manage` | | ✓ | ✓ |
| `work.review` (report decisions, submission review, delivery preview/release) | | ✓ | never (signed-in only) |
| `agent.chat` (create/rename/archive conversations, send messages) | | ✓ | never (signed-in only) |
| `project.manage` (import repositories, drafts, trials, apply, sandbox status) | | ✓ | never (signed-in only) |
| `project.logs` (read filtered project log summaries) | | ✓ | never (signed-in only) |

Every route declares its permission with `require(...)` from `api.py`; `access.py` is the
only place roles are interpreted. Project Hub management views are additionally filtered by
owner through `access.project_visible` (the importing administrator or a site owner).

## HTTP surface

- Public: `/health/live`, `/health/ready`, `/metrics`, `/console/`, `/api/session`
  (includes registered execution targets for authenticated users and whether they can manage the Hub),
  `/api/session/logout`, and `POST /webhooks/repo` (Hub push notification, HMAC-signed with
  the policy's `webhook.secret_file`; present only when the Hub policy configures it).
- Internal agent (`/internal/agent`, authenticated; one global surface for all project
  targets, with each work carrying its project id): reads
  (`state`, `todos`, `events`, `decisions`, `works`, `works/{ref}` with submissions,
  chronological events, scope overlaps and delivery state, `reports`, `threads`,
  `threads/{id}`, `threads/{id}/messages`, `questions`, `sessions`, `sessions/{ref}`, `memories`,
  `watchdog/brief`, `watchdog/findings`), chat, async message post `202`, event ingest and
  retry, session create/patch/attach/detach/merge/split, file work,
  dispatch/steer (202)/cancel/verify/review, delivery preview/release, authenticated
  preview entry `GET .../preview/{submission_id}/{head_sha}`, report decisions, memory
  create/patch/delete, finding resolve; `/internal/logs` (read) exposes the log ring.
- Project Hub (`/internal/hub`, signed-in only): import and group repositories, enable
  execution (`POST /{key}/execution`), read or refresh architecture models, create a
  draft plan, run a trial, preview it (`GET`/`POST /{key}/preview/{trial_id}`), apply
  a draft, query filtered log summaries, list delivery sandboxes.
- Request bodies use `StrictModel`: unknown fields are 422. Domain errors map to 404
  (`*_not_found`), 409 (conflicts such as `work_not_open`, `gate_blocked`,
  `delivery_stale`, `no_active_worker`), 422 (validation), 429 (`intake_rate_limited`) and
  503 (worker driver unavailable/verify unsupported or chat whose event failed).

## The console

`services/console` is one Vue 3 + naive-ui single-page app: 项目 (`/projects`),
对话 (`/chat/:threadId?`), 任务 (`/works/:ref?`), 记忆 (`/memories`), 动态 (`/activity`)
and 使用说明 (`/about`). It signs in through `/api/session`, drives the one global
conversation list and `/internal/agent` surface across all projects, lets the work form
choose a target project from `/api/session` and drives the hub routes from the 项目 page,
polling a few seconds apart and pausing on hidden tabs. See [console.md](console.md).

## Safety boundaries

- **Local workers are hygiene, not a sandbox.** `LocalWorktreeWorkerDriver` runs a coding
  agent as the control process's user in a per-session worktree with its own home directory
  and an operating-system-only environment: control-plane credentials are never inherited
  and the host user's agent-CLI settings are never read; what the agent needs is forwarded
  by name (`SKEIN_AGENT_ENV`). The unified model connection (base URL, model, and the key
  from `SKEIN_LLM_KEY`) is injected for the worker coding agent unless an explicit worker env
  or forwarded name overrides it, so the control-plane token still never reaches the worker;
  remote daemon hosts configure their own model environment. Use it only for trusted
  repositories.
- **Containers add a real boundary.** `ContainerWorkerDriver` bind-mounts only the session
  worktree and home, defaults the network to `none`, forwards only configured env names and
  runs verification inside the same container.
- **The daemon keeps code and local tools at the edge.** `RemoteDaemonWorkerDriver` sends
  snapshots to a stateless edge daemon authenticated by a per-node token; rotating the token
  revokes the node; the control-plane token never leaves the control plane.
- **Untrusted input is data.** Entry redaction strips obvious secret patterns before
  storage/context/memory; external events can be filtered and rate-limited
  (`SKEIN_INTAKE_RULES`, `SKEIN_INTAKE_RATE_LIMIT`); Router output can only request
  validated actions and can never bypass human gates, approval overrides or the budget.
- **Human gates.** Plan/report decisions, submission approve/reject/request_changes and
  conversation control are signed-in only; opt-in delivery requires a separate production decision.
  A worker submission has one review tied to its version. Generic questions on that event
  stay in the audit log and cannot become a second approval prompt.
- **Watchdog is read-only except findings.** Deterministic checks and optional model
  analysis only write `watchdog_findings`; they cannot approve, cancel or change permissions.
- **Repository execution and access.** Each Hub target has its own execution settings
  and worktrees. Conversations, the ledger and memory scopes span repositories.
  `project_visible` filters Hub management views only. Use separate control instances
  for repositories that require separate trust or access boundaries.
- **Onboarding capabilities are operator-owned.** Project Hub commands, repository scopes,
  connection modes and credentials come from the private `SKEIN_PROJECT_HUB` policy;
  administrators choose existing connections and cannot supply executables, hosts or ports.
  Repository scans read file trees only, and a trial is never an approval to merge.
- **Previews and delivery stay isolated.** Delivery adapters are trusted external programs
  invoked with a minimal environment and a single JSON object; credentials, branch
  protection and rollback stay outside the tree. Preview entry requires a signed-in
  reviewer with `work.review`; the built-in `frontend_trial` bridge serves a single-file UI
  in an opaque sandboxed iframe and proxies only whitelisted read-only GET routes. Read-only
  clients see deployment status only.
