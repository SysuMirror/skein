# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Super Agent core — submission `request_changes`: a reviewer can send a submitted change
  back with a required note. The submission becomes `revising`, the work and session
  return to `active`, and the same worker is steered with the note to submit a new
  revision on the same branch, which waits for review again (`review`, HTTP review route,
  console card with 退回修改 / 待修订). The agent store schema is now `SCHEMA_VERSION = 2`
  and refuses a database from another release, like the control plane's own database.
- Console — 超级代理 section (`/core`): when the control plane runs the Super Agent core
  (`SKEIN_AGENT=1`) the console adds a navigation entry with four tabs: **对话** (chat
  with the core Router and a state strip: loop, model, driver, workers, queued events,
  open reports), **工作项** (status filters, a file-work form, a「待决定的上报」strip with
  approve / request_changes / reject for open plans and reports, and a detail view with
  acceptance, scope, dispatch / steer / cancel, the submission for review with verification
  and log, reports, sessions and the decision ledger), **记忆** (search, add, forget) and
  **流水** (events and the decision ledger). The entry is hidden while
  `/internal/agent/state` answers 404, so a control plane without the core looks
  unchanged. Backed by a new `GET /internal/agent/threads` listing.
- Super Agent core — autonomy budget: one client request (a message or filed work in a
  thread) pays for at most six Router-initiated worker launches (create-and-dispatch,
  dispatch, plan approval/`request_changes`, steer). Past it the core refuses the launch
  with `autonomy_budget_exhausted`, posts one `notice` event asking the Router to tell the
  client where things stand, and starts nothing automatically until the client writes
  again; decisions made by a person are never capped. The Router prompt now also says that
  `request_changes` delivers its note itself (no steer in the same turn), how to treat
  `notice` events and that a failed action must be reported honestly. Found by a live run
  where the Router kept sending a stalled worker's plan back for revision, then cancelled
  and re-created the work, without ever stopping.
- Super Agent core — HTTP surface: `SKEIN_AGENT=1` builds the core (`__main__.build_agent`:
  its own SQLite file, the shared model gateway, an optional `local` worker) and mounts
  `/internal/agent/*` (`agent/api.py`): state, events, decision ledger, Router chat,
  filing work without the Router, work detail/dispatch/steer/cancel/review, open reports
  and their decisions, memory. Every route declares an existing permission with
  `require(...)`; chat and both human gates stay signed-in only. The loop runs as a
  supervised lifespan task with `recover()` at startup and `aclose()` at shutdown. New
  keys: `SKEIN_AGENT`, `SKEIN_AGENT_DB`, `SKEIN_AGENT_WORKER`, `SKEIN_AGENT_REPO`,
  `SKEIN_AGENT_COMMAND`, `SKEIN_AGENT_ENV`, `SKEIN_AGENT_VERIFY`,
  `SKEIN_AGENT_WORKTREES`, `SKEIN_AGENT_TIMEOUT`, `SKEIN_AGENT_VERIFY_TIMEOUT`. The
  default (off) leaves the control plane unchanged.
- Super Agent core — background worker runs: dispatch, an approved/revised plan and a
  steer start a tracked background task instead of awaiting the worker, so the Router
  loop keeps answering while employees work. Outcomes return as events: a `submission`
  (the human review gate) and `worker_failed`, which carries the consecutive failure
  count after the failed session is closed and its work returns to `open`. Adds
  `cancel_work`, startup `recover()` (interrupted turns, sessions lost to a restart), a
  `chat` that waits for its reply whichever runner claims the event, serialized Router
  turns, and a local driver whose worktree state survives a restart.
- Super Agent core — local execution driver: `LocalWorktreeWorkerDriver` creates an
  isolated git worktree per worker session, runs a coding-agent command, parses
  `SKEIN_PLAN:` for plan-first work, commits implementation changes, runs the configured
  verification command and reports plans/submissions. Covered by an offline fake-agent
  test and a real Claude/qwen smoke test.
- Super Agent core — plan revision: `decide_report` accepts `request_changes` for plan
  reports; the old plan becomes `revising`, the work/session return to active, and the
  worker is resumed to submit a new plan report that waits for another decision.
- Super Agent core — persistent loop: `SuperAgent.run_forever` drains pending events
  continuously, sleeps on an async wake event, and `ingest`/`worker_report` call `wake()`;
  `stop()` exits cleanly. Covered by an offline loop test.
- Super Agent core — read-only planning tools: the Router can request `search`, `inspect`
  and `recall` before replying or acting; tool results are fed back for up to two rounds
  and recorded in the decision ledger. Store gains bounded work search, work inspection
  and keyword memory recall (`agent/store.py`, `agent/router.py`, `agent/service.py`).
- Super Agent core vertical slice (`skein/agent/`): standalone SQLite store with one
  idempotent event stream, minimal work/session/report/submission schema, bounded Router
  context and single model loop, plan-first worker reports with Router/human approval,
  `WorkerDriver` execution boundary and offline end-to-end tests; runs in parallel to v1
  and changes no v1 route or table.

### Removed

- In-place schema migrations: the control plane now creates one fresh baseline
  (`db.CURRENT_SCHEMA`, `SCHEMA_VERSION = 1`) and refuses any existing database from
  another release; migration steps, `schema_migrations`, `SKEIN_MIGRATION_BACKUP`, upgrade
  fixtures and migration tests are gone. Old data directories are discarded.
- Schema v16 drops the legacy P2 operations tables and the unused `tickets.service_id`
  column left by the removed subsystems; the fresh schema no longer creates them.
- Legacy P2 operations subsystems from the old core: service catalogue and incidents,
  recovery executor/runbooks, external PR review, and the pilot metrics snapshot. Their
  modules, routes, permissions, console page, config keys, installer entries, tests and
  docs are gone; the v8 schema tables/columns remain only for upgrade compatibility and
  have no runtime code.

### Fixed

- Super Agent core: a local worker's agent and verification no longer read the host
  user's home directory (and with it the user's own agent-CLI settings): every session
  gets its own home directory, so a host `~/.claude/settings.json` pointing at another
  gateway can no longer override the configured model gateway.
- Super Agent core: a local worker's coding agent and verification command no longer
  inherit the control plane's environment. They start from operating-system variables
  only; what the agent needs is forwarded by name (`pass_through`) or set explicitly.
- Super Agent core: `review` with `request_changes` is refused instead of silently
  rejecting the submission and cancelling the work; plan revision goes through
  `decide_report`.
- Old-core lifecycle cleanup: removed the redundant `assigned` ticket state; dispatch now
  moves a ticket directly to `running`, and schema v17 migrates existing `assigned` rows.
- Old-core cleanup: extracted canonical lifecycle state sets/SQL predicates into `states.py`
  and replaced duplicated literals across channel, steer/result flow, inbox, watchdog,
  repair, router, scheduler and db; unified failed-dispatch marking and ticket destination
  logic in `dispatch_lifecycle.py` (shared by result flow) and removed the now-unused
  candidate helper methods.
- Agent-native cleanup: centralized Router pending-hold state in `pending.py` (confirmations,
  repeated-failure holds, conflicts, tick stalls, model outages, sweeps); introduced
  `router_turn.py` so chat, semantic intake and proactive ticks share one completion/retry/
  JSON-repair/read-only-planning turn engine; chat state now exposes staged tickets, open
  worker reports and queued trigger count; natural affirmative follow-ups or ticket titles
  confirm parked actions; worker dispatch payloads carry bounded `company_context` slices.
  Lifecycle fixes: a new PROCESS event on a closed ticket's Thread opens a new ticket (or
  queues for semantic intake) and demotes the old binding instead of appending to the closed
  ticket; new tickets record `origin_trigger_id`; fallback resume accepts revising tickets;
  manual bindings are restricted to `work_kind='ticket'`; duplicate stall/blocked holds
  reopen correctly after resolution.
- Cleanup + residual iteration: extracted RouterActions conflict/report handlers and
  shared worker-report ticket joins; added candidate changed-file overlap preflight
  (integration concern report against active/review candidates), structured proposal
  normalization (JSON-string proposals, top-level scope/execution/acceptance fields) and
  `acceptance_gaps` that forces a pending decision and surfaces in Context Bundle and
  Watchdog brief.
- Agentic company — iteration 10: consolidated the company model and layered upward
  feedback contract in the architecture guide and map; final werewolf acceptance used
  workspace-aware semantic intake for a replay-summary requirement and verified the full
  worker → manager → supervisor → memory → observability trail.
- Agentic company — iteration 7: final report decisions are remembered as ticket-scoped
  durable memories (`report-decision:<id>`, tags `report-decision` + decision) and the
  Context Bundle `report` slice shows the resolution (`decision by actor: instruction/note`),
  giving cross-session handoff without a new store.
- Agentic company — iteration 8: Watchdog brief now includes redacted
  `open_worker_reports` (kind, severity, summary, proposal, needs_decision, age) and the
  Watchdog agent prompt treats unresolved escalations/verification reports as important
  context.
- Agentic company — iteration 9: operator observability adds `GET /internal/reports`
  (`state`/`ticket_id`/`limit` filters) over worker reports and escalations, and Router
  prompts rank critical/urgent work (blocking escalations, failed verification, crashes)
  before lower-priority staged work.
- Agentic company — iteration 5: supervisor report decisions now apply structured worker
  proposals. Approving a reviewable report validates and applies `scope`, `execution`
  and/or `acceptance` from the proposal to the ticket (audited `report.apply`) before the
  instruction follow-up is delivered; invalid proposals return 422 without resolving the
  report.
- Agentic company — iteration 6: verification and scope failures feed upward. Node
  verification failure/error, control verification failure/mismatch and out-of-scope
  candidate files create pending `worker_report` blocker/concern entries in the routing
  ledger so Router ticks and the operator inbox surface them as employee reports.
- Agentic company — iteration 4: Router semantic intake is now workspace-aware. The intake
  model receives existing non-rejected tickets (code/title/status/summary/acceptance/scope),
  open worker reports and repo targets with the queued triggers, and is prompted as a
  manager to spot duplicate/conflicting work before deciding ticket/record/ignore. Proactive
  ticks also retry blank model replies once and correct prose-only replies into the JSON
  envelope; malformed nested `needs_decision` in worker proposals is promoted.
- Agentic company — iteration 3: layered upward triage. Router proactive ticks now read
  open `worker_report` entries and can call `decide_report` to approve/reject proposals
  within manager authority (steering the worker) or escalate protected scope/acceptance/
  verification/budget proposals to the client as `pending_human` with a recommendation;
  `POST /internal/reports/{id}/decision` lets a human reviewer approve/reject an escalated
  report and sends the resulting instruction to the worker.
- Agentic company — iteration 2: worker upward feedback protocol. Workers can emit a
  `SKEIN_REPORT:` marker (concern/proposal/blocker with a prepared proposal and
  `needs_decision`); `worker-reports.mjs` parses/normalizes it, node-agent sends a
  `worker.report` frame, control stores a `worker_report` routing decision and exposes it
  in the Context Bundle `report` slice (pending human when a decision is requested).
- Agentic company — iteration 1: reframed Router prompts around the client → Router
  manager → workers organization and hard rules as fallback/observability; proactive
  ticks now run up to two bounded read-only planning rounds (`inspect`, `search`,
  `recall`) and feed results back before executing `dispatch`/`cancel`/`flag_conflict`.
  A werewolf ticket referencing an earlier rule was inspected and dispatched by the live
  manager loop.
- Conflict-aware Router feedback: proactive model ticks now receive each staged ticket's
  summary, acceptance and scope; the new `flag_conflict` tool records a deduplicated
  `pending_human` decision and holds the affected staged tickets instead of dispatching
  contradictory work. Empty or ignored proactive model replies record a `tick_stalled`
  pending decision instead of spinning silently; resolving/acting on a held ticket clears
  the hold. Chat turns can use `flag_conflict` after search/inspect as well. Regression
  tests cover conflict holds, stall feedback, and the enriched tick prompt.
- P2 review follow-ups: serialized `db.database_path` PRAGMA reads to remove a rare
  `IndexError` under concurrent writers; removed the legacy dispatch fallback from
  `store.review_evidence` so review evidence is always anchored to the current candidate;
  shared one SSE snapshot poller across all connected consoles; added `?detail=1` to list
  external PRs with batched diff/CI readings (one console request instead of N+1);
  guarded `AgentView` against stale chat/thread responses after session switches; aligned
  console API types with backend payloads; moved remaining raw SQL out of `api.py` into
  `routing.py`, `scheduler.py`, `notify.py` and `store.py`.
- SQLite durability and concurrency: all explicit multi-statement writes now go through
  `db.write_transaction`, which uses a short-lived serialized connection (`BEGIN IMMEDIATE`)
  for file-backed databases and a locked shared connection for in-memory tests, eliminating
  cross-thread transaction conflicts from the shared connection. `repair.converge` runs as
  one atomic transaction and reuse the shared dispatch-failure transition.
- Router chat job/turn recovery: startup marks orphaned `running` chat jobs and turns as
  failed/cancelled (`recover_startup`), stopping a running job with no live task settles it
  instead of leaving it stuck, and unexpected exceptions in chat, command and model ticks
  finalize the turn/decision as failed before re-raising.
- Node agent timeout and token-budget stops now escalate from SIGTERM to SIGKILL after a
  10-second grace period so a hung worker process tree cannot linger.

- Python 3.10 compatibility for the Router chat job queue: distinguish a cancelled job
  task from cancellation of the queue task without `asyncio.Task.cancelling()` (3.11+),
  so the `control (py3.10)` CI job passes.

### Changed

- Architecture review P1 refactors: extracted `ChannelHub` collaborators
  (`control_verification.py`, `pull_requests.py`, `result_flow.py`, `steer_flow.py`) and the
  shared `dispatch_lifecycle.py` failure transition; split the Router into prompt helpers
  (`router_prompts.py`), tool executor (`router_actions.py`) and deterministic commands
  (`router_commands.py`); added `background.py` with a `TaskSupervisor` and lifespan-managed
  startup/shutdown so every background loop (including `router.run_forever`) is tracked and
  cancelled cleanly; moved GitHub webhook route wiring to `github_webhook_api.py`; moved
  ticket PATCH and binding listing SQL into `store.py`.
- Cleanup: removed more historical baggage: dropped the forum-specific `forum_status`
  ticket field and its `incidents.forum_status` helper, the unused `release.confirmed`
  reply event, and the legacy `review.subscription` ticket-detail field; corrected forum
  status notes (`review.approved` is approval, not merge); pruned the obsolete
  `docs/super-agent` proposals/ADRs (keeping the experiment log), rewrote the sandbox
  docs to match `sandbox.mjs`, renamed the auth example to `http-provider`, and refreshed
  stale deployment comments, tests and terminology.
- Cleanup: removed the pre-candidate legacy control-verification fallback in
  `channel.recover_control_verifications` and refreshed stale documentation. Deleted the
  obsolete assistant page, the pre-v5 implementation plan, old Chinese planning/handoff
  archives and review records (including machine-specific absolute paths), and rewrote the
  README, roadmap, concept, connector, extension, LLM-trace and status docs around the
  current Router, Thread bindings, observations, memory and verification behavior.
- Unified Thread write ownership (schema v15): `thread_bindings.worker_id` now carries the
  live worker on the active write binding; legacy `subscriptions` rows are migrated (newest
  active write per binding) and the old table is dropped. Direct-through, steering,
  follow-up and resume paths read and write the single binding model; a ticket still may
  own separate write bindings for its source Thread and its PR Thread.
- Cleanup: removed the legacy `SKEIN_ROUTER_RULES_CHAT=legacy` compatibility branch.
  `rules` mode is now strictly the deterministic dispatcher and its chat answers only with
  deterministic commands, never a model call. Centralized secret redaction, SQL LIKE
  escaping, trigger-title parsing and ASGI header/JSON helpers; consolidated duplicate
  subscription release SQL and subscription queries.

### Added

- Capability-aware node placement and drain: `execution.required_capabilities` (up to
  eight slugs) filters dispatch/resume to nodes advertising every capability, returning
  `no_capable_node` when online nodes exist but lack them; the node advertises `sandbox`
  when sandboxing is enabled. `POST /internal/nodes/{id}/drain` / `/resume` (`node.manage`)
  take a node out of new placement or back in while preserving its connection, in-flight
  work and draining status across heartbeats/re-registration, with audit entries.

- Full-duplex async Router chat (schema v14): `POST /internal/router/chat/async` stores a
  durable `router_chat_jobs` row and returns immediately with a job id; the Router
  background queue runs one job at a time when its session is free and saves
  reply/actions/tools; `GET /internal/router/jobs[/{id}]` reads jobs and
  `POST /internal/router/jobs/{id}/stop` cancels queued jobs immediately or cancels the
  running task and clears the half-written turn; `client_message_id` is idempotent.

- Thread observation subscriptions (schema v13): a ticket can observe additional Threads
  through `thread_bindings` mode `observe` (up to 50 per Thread, write owner untouched);
  `POST/DELETE /internal/tickets/{id}/subscriptions` manage them and
  `GET /internal/tickets/{id}/observations` lists the durable redacted ledger. Every
  non-ignored trigger on an observed Thread records one observation per observer in the
  ingest transaction; Context Bundles gain an `observation` slice and dispatch payloads /
  worker prompts include the latest five observed updates as read-only context.

- Router durable memory and recall chain (schema v12): `memories` stores explicit
  global/thread/ticket scoped notes with redaction, keyed upsert, tags, refs, confidence
  and optional TTL; Router chat gains `remember`, `recall` (read-only, joinable in the
  bounded chain and followed by `inspect`/`search`) and `forget`; context bundles inline
  relevant active memories; `GET/POST/DELETE /internal/memories` (`memory.manage` for
  writes) exposes the same store with soft delete and audit.
- Watchdog agent control loop and durable findings (schema v11): `GET
  /internal/watchdog/brief` returns a bounded, secret-redacted brief of deterministic
  signals, active dispatches with their last progress, 24h failures and open findings;
  `POST /internal/watchdog/findings` records findings idempotently while open (dedup key)
  and `POST /internal/watchdog/findings/{id}/resolve` closes them as resolved or ignored,
  all audited. With `SKEIN_WATCHDOG_AGENT=1` (default `0`) the external Watchdog loop
  asks a model (`SKEIN_WATCHDOG_MODEL`, default `SKEIN_ROUTER_MODEL`) for structured
  findings and can only `note` or `file_ticket` (opening a `watchdog` trigger).
- Router directory search and chain-of-recall: chat gains a `search` tool over the ticket
  directory (tickets across threads plus trigger text/payload; all query words must match,
  optional status filter, limit up to 10) returning compact redacted entries with thread
  key, summary excerpt and related ticket codes. Read-only `inspect`/`search` results are
  fed back to the model in at most two follow-up rounds so search can chain into inspect;
  side-effecting actions proposed in follow-up rounds are not executed, and a deterministic
  directory answer is built when the model gives no reply.
- Router semantic intake (slow path): with `SKEIN_ROUTER_INTAKE=1` (default `0`; requires
  `SKEIN_ROUTER=model` and a gateway), a `PROCESS` trigger on a Thread with no active work
  is stored as `state=queued`; the Router batches up to `SKEIN_ROUTER_MAX_BATCH` queued
  triggers into one model call and records one `routing_decisions` row per trigger
  (`intake_ticket` / `intake_record` / `intake_ignore`), creating a staged ticket with
  validated acceptance, scope and execution or attaching to an existing Thread ticket.
  Existing direct-through, follow-up and resume paths stay deterministic, and a failed
  model call leaves the triggers queued with a `model_unavailable:intake` hold.
- Repository baseline probe: with `BASELINE_COMMAND` set, a node advertises a `baseline`
  capability and probes each repo target's current HEAD in a scratch worktree at
  registration (and on request): `VERIFY_COMMAND` and the full-test command run under
  `BASELINE_TIMEOUT_MS`, and the verify/full states (a hang is recorded as `timeout`)
  land in `repo_baselines`, the Context Bundle, the ticket page and
  `GET /internal/repos/baselines`; `POST /internal/repos/{target}/probe` re-runs it.
- Router ticket splitting: `split_ticket` turns one staged ticket that is too big into 2
  to 8 smaller child tickets (each its own thread, staged, with optional acceptance, scope
  and execution), marks the original `split`, and links parent and children in ticket
  detail, the Context Bundle brief and the console.
- Per-ticket budgets and wrap-up reminder: `execution.token_budget` stops an agent turn
  when its gateway-reported token usage exceeds the budget and the receipt reports
  `tokens_used`; `WORKER_WRAPUP=1` (default `0`) stops a turn at about 75% of its task
  timeout and resumes the same session once with a short commit-and-verify prompt inside
  the remaining time.
- Per-ticket execution overrides: a ticket's `execution` object (`verify_command`,
  `task_timeout_ms`, `verify_timeout_ms`, `strict_tools`) is set by
  `PATCH /internal/tickets/{id}` or the Router's `create_ticket`, travels in the dispatch
  and the worker prompt, replaces the node's verification command and the local control
  verifier's command, and lowers timeouts or tightens tools within the node's configured
  ceilings (schema v10).
- Ticket scope rules: a ticket's `scope` (`allow` / `deny` repo-relative path patterns) is
  set by `PATCH /internal/tickets/{id}` or the Router's `create_ticket`, travels in the
  worker prompt and the dispatch, and is evaluated on the control plane against the node's
  reported `changed_files`; the receipt, Context Bundle and console mark violations, and
  approval of a restricted ticket fails with `scope_violation` or `scope_unverified`.
- A first-class `request_changes` review outcome: the signed-in reviewer posts a required
  comment, the verdict lands in the authorization ledger against the current candidate
  head, the ticket moves to `revising` with a card in the inbox `changes` group, and the
  comment is delivered as a steer to the retained worker or as a resume from the
  candidate; approval waits for a new candidate.
- Per-follow-up outcomes and verdicts: a completed steer records `changed` or `unchanged`
  (by candidate head) with the worker's note, shown in the context bundle and timeline; a
  reviewer can accept or reject one completed follow-up
  (`POST /internal/tickets/{id}/followups/{trigger_id}/verdict`), appended to the ledger.
- `/dispatch all [repo_target]` dispatches every staged ticket in one explicit command,
  and a successful dispatch or cancel clears the parked confirmation and repeated-failure
  hold for that ticket.
- `dispatch_stalled` watchdog signal for a running dispatch with no progress for five
  minutes, surfaced in the signals view, the home stuck count and the ticket page.
- Ticket Context Bundle (`GET /internal/tickets/{id}/context`, `context.py`): a bounded,
  sourced, secret-redacted projection of a ticket's brief, decisions, delivery, service and
  incidents, links, routing decisions and discussion, also returned by the Router's
  `inspect` tool.
- Worker guardrails found in a local run with a small reasoning model: the dispatch carries
  the ticket's acceptance criteria and reproduction and the exact verification command;
  `WORKER_TASK_TIMEOUT_MS`, `WORKER_VERIFY_TIMEOUT_MS`, `WORKER_STRICT_TOOLS` and
  `WORKER_SALVAGE_ON_TIMEOUT` on the node; a default git identity and, on Windows,
  `USERPROFILE` for the worker and cleanup of the agent's orphaned shells.
- `SKEIN_LLM_MAX_TOKENS` and `SKEIN_LLM_EXTRA_BODY` shape the Router's model requests, and
  the reply parser tolerates fenced, tool-call-wrapped and multi-object answers.
- The proactive Router loop backs off after a failed dispatch and holds a ticket after
  repeated failures instead of dispatching it again on every tick.
- Signed GitHub ingress (`POST /api/v1/github/webhook`): HMAC-verified events become
  durable triggers with author trust, echo filtering and lazy thread binding; the public
  API refuses the reserved `source=github`, and only the machine token may submit it for
  compensation.
- Thread bindings and ticket-level direct-through: a bound thread's live writer receives
  follow-ups as direct steers, replies land in place through the connector outbox, and a
  conflicting write binding is a 409 unless demoted.
- Router contract and decision ledger: every dispatch choice is a recorded decision with
  replay dedup; deterministic `/status /pending /ticket /dispatch /cancel /help` commands,
  idempotent chat turns (`client_message_id`), stale-turn sweep at startup, and model
  failure degrades to rules with a visible reason.
- Authorization decisions and cross-node resume: review outcomes are versioned
  authorization rows; a follow-up can resume on any node from a durable candidate head,
  with resume context, attempt caps and `resume_unavailable` escalation.
- Console「待我处理」inbox (`GET /internal/inbox`): review / decision / blocked /
  disclosure card groups with complete counts, embedded in the SSE snapshot.
- Ticket dossier and console follow-up: `/internal/tickets/{id}` carries links, bindings,
  the decision timeline and same-thread context; `POST /internal/tickets/{id}/followup`
  turns an operator note into a steering trigger, idempotent per `client_id`.
- Router state surfaced in the console: degradation banner with pending-decision link,
  trigger payload table, and the external-PR review page gated by `SKEIN_PR_REVIEW`
  (its API ships with a later package).
- Service catalogue and incident records (`SKEIN_INCIDENTS`): fingerprint correlation
  with ambiguous-conflict handling, terminal incidents can recur, root-cause ticket
  linkage, and the forum tri-state on every ticket.
- Forum connector example (`services/connectors/forum/`): a standalone stdlib process
  that turns forum posts into triggers and posts signed, deduplicated replies back.
- Restricted recovery executor (`SKEIN_RECOVERY=off|observe|execute`): versioned
  runbooks with mandatory rollback actions, idempotent actions with one unsettled per
  target, restart sweep to unknown with reconcile-before-retry, observation windows,
  escalation, and an allowlisted child environment for the command adapter.
- External PR review (`SKEIN_PR_REVIEW=off|read`): webhook-fed PR list, diff and CI
  summaries read through the forge API only, per-head verdicts with stale-head 409s,
  and at most one sanitized public comment per head through the thread.reply outbox.
- Two deployment profiles documented: `github-only` and `community-forum`.
- Read-only pilot metrics (`GET /internal/metrics/pilot`, `SKEIN_PILOT_METRICS`) with
  small samples flagged as observations rather than conclusions.
- Schema version 8: all P2 tables (services, incidents, runbooks, recovery,
  external PRs, artifacts) plus ticket service fields; v3-v7 upgrade in place.
- One authentication middleware with external identity only: `http` (session verify API,
  UniSSO-style), `headers` (trusted reverse proxy), and `module:` plugins.
- Mock external SSO for the local preview and the docker compose demo.
- Per-node tokens bound to one node id, with issue/rotate/revoke commands.
- Orphaned-dispatch recovery: offline or timed-out dispatches return tickets to `staged`
  and release worker slots.
- Router pause and per-source/global dispatch budgets; the Agent page has a pause control.
- Node outbox for results and steer acknowledgements, replayed after reconnect.
- Review requires a passed verification, and receipts label evidence as node-reported.

### Changed

- A staged ticket can be closed as `rejected` without running it (duplicate, stale or no
  longer wanted): the console ticket page offers "关闭这张", and
  `POST /internal/tickets/{id}/review` with `decision: "reject"` and
  `POST /internal/tickets/{id}/cancel` both close a staged ticket with no live dispatch,
  recording the decision in the authorization ledger and clearing any pending Router
  confirmation for that ticket; the Router command `/cancel <code>` does the same and
  replies `closed`.
- The worker prompt tells the agent to put new tests in the files the verification command
  already runs: with strict tools and a fixed `verify_command`, a new test file is never run
  by node or control verification.
- Request bodies reject unknown fields with 422 instead of silently ignoring them. The
  public trigger API's body field is `text` (`description` accepted as an alias) and its
  author `requester` (`actor` accepted as an alias on both trigger APIs), and a manual
  ticket records the signed-in person as its requester.
- Receipt evidence is cumulative from the ticket baseline: the node keeps the first
  candidate's base across follow-ups and resumes and reports `commits`, `diffstat`,
  `base_commit` and `changed_files` relative to it, so a follow-up receipt shows the whole
  candidate instead of only its last turn.
- A GitHub comment ticket takes its title from the first meaningful line of the comment
  (Markdown markers stripped); the issue or PR title stays as the first line of the body.
- `POST /internal/tickets/{id}/dispatch` accepts `repo_target` in a JSON body as well as
  the query string, and reports `already_dispatched`, `not_staged` or `ticket_not_found`
  before `repo_target_required`.
- The Router's `create_ticket` takes a bounded `acceptance` list (shared with the console
  PATCH route) and an optional `scope`; the inbox has five groups (review / changes /
  decision / blocked / disclosure), and decision cards carry the ticket code plus hold
  details (failure count, last error).
- The master token is now a machine credential only; it is no longer a console login.
- Roles come from the external identity response (direct role, admin flags, or groups).
- Database schema version 7 (thread links, bindings, authorization and routing ledgers,
  resume state in v6; `outbox.updated_at` in v7); databases from 0.1.0 are rejected,
  v3–v6 upgrade in place.
- Router chat dispatches or cancels only a ticket the person named or one created in the same
  turn; a failed action is reported as failed instead of with the model's success prose, a
  successful one appends the record of what ran, and a status question about a named ticket
  is answered from the Context Bundle without relying on the model.
- The public trigger API accepts the body as `text` as well as `description`.
- A follow-up that changed nothing no longer marks an already-pushed delivery as unpushed.
- Console time formatting shares one `formatElapsed` helper; transaction and JSON-column
  helpers live in `skein.db`.

### Removed

- Token login, local password accounts, user management CLI/API, scrypt password storage,
  Skein-issued login sessions, and the console login form.
- The shared test-environment link (`SKEIN_TEST_ENVS`); verification is the worker receipt.
- The unwired runbook authoring module and the unused `artifacts` table; the `require_auth`
  config field, which nothing read at runtime.

### Fixed

- The Router's paused loop still clears stale `pending_human` ticket confirmations
  (`dispatch_confirm` / `split_ticket_confirm` / `dispatch_blocked` once the ticket left
  `staged`, and `cancel_confirm` once the ticket has no live dispatch), so the inbox does
  not keep cards for tickets that already moved on.
- `PATCH /internal/tickets/{id}` rejects a closed ticket (`done` / `rejected` / `split`) with
  409 `ticket_closed`; `POST /internal/tickets/{id}/cancel` returns 404 for an unknown ticket;
  and the Router `/cancel` command reports `no_live_dispatch` instead of `ok` when there is
  nothing live or staged to cancel.
- A GitHub comment ticket title strips a leading `@mention` (and a mention-only
  first line) along with Markdown markers, so the title is the demand, not
  `@bot ## ...`.
- `/dispatch all` lists a ticket whose dispatch was refused (for example `no_node` because
  the node is at capacity) under "Not dispatched" instead of counting it as dispatched.
- The worker's per-ticket token budget now counts each API message's completed usage from
  the CLI transcript (merged with the partial streaming usage by message id) instead of
  summing the stream-json `assistant` events, which carry only partial `message_start`
  usage repeated per content block and let a turn overrun its budget unnoticed; a late
  `result` event can no longer clear a timeout or budget stop.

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
