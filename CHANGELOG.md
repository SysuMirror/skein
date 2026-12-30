# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Hub push webhook.** An opt-in `webhook: {"secret_file": "..."}` block in the Project Hub
  policy enables `POST /webhooks/repo` (outside the authenticated `/internal` surface),
  authenticated by an HMAC-SHA256 signature over the exact raw body
  (`X-Skein-Signature-256: sha256=<hex>`, `X-Hub-Signature-256` accepted as an alias; the
  secret is read per request so it rotates without a restart). The bounded neutral JSON body
  `{"repository", "branch", "sha"}` matches registered projects by repository and main or
  development branch and runs the same `sync_branch` refresh as dispatch with trigger
  `webhook` (checkout advance, registered sha update, re-modeling when the tip moved);
  an already registered `sha` is an idempotent `up_to_date` no-op, unknown repositories or
  branches match nothing, and responses list one bounded receipt per matched branch.
  Provider-specific push payloads stay outside the core: a standard-library
  `examples/adapters/webhook/repo_push.py` verifies a GitHub-style push webhook and
  re-signs the neutral body.
- **Repository sync before use and modeling refresh on branch movement.** Before a worker
  starts (dispatch and queued promotion) the runtime's sync provider re-reads the remote
  branch head through the repository API and fast-forwards the Hub-owned checkout
  (`git fetch origin <branch>` + `git reset --hard`; a dirty checkout is refused and
  reported through `execution.sync_error`). A moved tip updates the registered `sha` and
  `execution.sha`, records `synced_at` and schedules background modeling with trigger
  `dispatch`; a successful delivery integration triggers the same refresh (`delivery`).
  `POST /internal/hub/{key}/architecture/refresh` now re-discovers the remote head before
  modeling, a modeling run for an older commit no longer blocks re-modeling the new head,
  and snapshots built for an older commit are flagged `stale` in the API, the Router
  summary and worker briefs (the synced checkout's `.arch/*.mmd` wins; without those files
  the snapshot is included with a staleness warning).
- **In-place rule amendment and structured clarification answers.** A new Router action
  `amend_work` changes a live work item's title, summary, acceptance criteria or scope
  without replacing it: the same work code, worker and project session continue, and the
  updated rules plus the instruction reach the live worker through its inbox (an open work
  without a worker applies them on its next dispatch). It refuses works whose submission
  awaits review and works already done or cancelled. `answer_question` now carries the
  question, every option and the chosen labels in `payload.question_answer` (kept readable
  when the event payload is clipped), and the Router prompt requires carrying out exactly
  the option the client chose. `correct_work` remains the clean-replacement path and no
  longer stacks「（修正）」when a corrected group is corrected again.
- **Confirmation dialogs for uncertain Router decisions.** The Router context now carries
  `workspace` (`project` title and `repository` path); a new `ask_user` action asks one
  blocking structured question (header, 2–4 options with an optional recommended choice,
  multi-select and free-text) when the request names another repository/product, the target
  is ambiguous, or the next step is risky. The console shows the question as a modal dialog,
  stores it durably until answered, and posts the answer back as the next Router message.
  Router prompts no longer turn preview/merge/release process requests into acceptance
  criteria, and acceptance review requires the named page/component to match the diff.
  Workers that make no file changes (for example after stopping on a repository mismatch)
  report a blocker instead of submitting an empty change; the work review page shows the
  blocking reason up front and separates test results from acceptance findings.
- **Worker model window and workspace guard.** `SKEIN_MODEL_CONTEXT_TOKENS` projects the
  configured model's real context window into worker environments as
  `CLAUDE_CODE_MAX_CONTEXT_TOKENS` (no warning or 1M assumption for unrecognized gateway
  model IDs). Worker briefs now include a workspace rule: when a request clearly targets a
  different repository or product absent from the checkout, the worker stops without editing
  and reports the mismatch instead of substituting a similar file. Acceptance repair can now
  fix a concrete quality block or missing requirement even when an unrelated criterion is
  merely uncertain.
- **Pod log connections and worker log hints.** Project Hub logs connections can now be
  queried for imported projects without an applied plan (`POST /internal/hub/{key}/logs` with
  an allowed `logs` connection), and a connection may declare a `worker_hint` with
  `{repository}` / `{branch}` / `{project}` placeholders. Connected projects inject the
  rendered hint into worker briefs (`Runtime access`, marked as read-only untrusted data),
  while Hub log results stay bounded integer counts. `WorkSnapshot.runtime_note` carries the
  hint through local, container and daemon drivers.
- **Chinese architecture-layer diagram names.** Built-in modeling plans and validates
  architecture-layer files as `全景边界.mmd`, `领域概念.mmd` and `业务流-<场景>.mmd`; the
  architecture parser classifies these Chinese names (plus Chinese impl aliases) and keeps
  accepting legacy English names for existing snapshots. Private repositories can also be
  modeled through the policy's `token_file` (authenticated source archive).
- **Project groups and branch-scoped architecture models.** Project Hub repositories can
  belong to a top-level project (`group` / `group_title` on import, `POST
  /internal/hub/{key}/group`, aggregated `groups` in `GET /internal/hub`) so several
  repositories share one project view while each keeps its own model. Each repository now
  tracks a main branch and an optional development branch with independent head commits,
  snapshots, revisions and run history (`develop_branch` on import, `POST
  /internal/hub/{key}/develop`, `role=main|develop` on architecture read/refresh). The main
  branch remains the default and the baseline injected into worker briefs.
- **Built-in architecture modeling.** A Project Hub `modeling` policy block without a
  `command` now uses the control plane's own modeler (`skein/modeling.py`) instead of an
  external adapter: it reads the repository at the imported commit (manifest plus bounded
  source/document text through the configured GitHub-compatible API, or an applied checkout)
  and asks the configured model (`SKEIN_LLM_*`, `SKEIN_AGENT_MODEL`) for an ADD /
  arch-modeling diagram plan and each `.arch/*.mmd` Mermaid source. Replies are validated
  against path, size, diagram-family and `%% @review` annotation rules and repaired once;
  failures land as a visible `failed` run (including an unconfigured model gateway) and the
  existing snapshot, run history, worker-brief architecture context and manual refresh
  paths are unchanged. Operator policies that keep `command` still use their trusted
  external adapter.
- **MySQL persistence backend.** Setting `SKEIN_MYSQL_HOST` (plus `SKEIN_MYSQL_PORT`,
  `SKEIN_MYSQL_DATABASE`, `SKEIN_MYSQL_USER`, `SKEIN_MYSQL_PASSWORD`) moves AgentStore and
  Project Hub onto one MySQL database through PyMySQL, with TLS, SQLite-compatible SQL
  translation, per-project table prefixes (`p_<hash>_`), generated columns for partial
  unique constraints, and fresh schema v2 DDL. SQLite stays the default for local and
  offline use. `deploy/scripts/backup-mysql.py` / `restore-mysql.py` provide logical snapshots
  with sha256 manifests and restore verification, including optional `--include-dir`
  archives for persistent deployment state such as `CKPT_DIR`; docs/data.md documents the
  storage layers, memory scopes and backup boundaries.
- **Unified model access layer.** `skein/llm/` is now a layered package: `profile.py`
  (one `ModelProfile` from `SKEIN_MODEL_PROTOCOL`, `SKEIN_LLM_BASE`, `SKEIN_LLM_KEY`,
  `SKEIN_AGENT_MODEL`, role overrides), `clients.py` (`OpenAICompatModel` default and
  `AnthropicCompatModel`, shared error mapping and reasoning-budget retry),
  `json_reply.py` (one `complete_json` retry/repair path shared by Router, reviewer and
  hub intent) and `worker_env.py` (projects the same connection into local/container worker
  coding-agent environments as `SKEIN_MODEL_*` plus `OPENAI_*`/`ANTHROPIC_*`, with explicit
  worker env and pass-through precedence). The default protocol stays OpenAI-compatible;
  `SKEIN_MODEL_PROTOCOL=anthropic` lets a single URL/key/model serve both the control plane
  and Anthropic-speaking worker CLIs.
- **Gateway compatibility.** `SKEIN_LLM_BASE` accepts a trailing slash or a full
  `/chat/completions` endpoint; reasoning models that exhaust the reply budget with empty
  content are retried once with a larger token budget; gateway HTTP errors keep the status
  and response detail in `ModelError`.
- **Architecture-aware prompts and model versions.** Worker briefs now carry ADD working
  rules (two-layer `.arch` model as the structural source of truth, same-commit diagram
  sync, `kind=impl` / `kind=drift` review annotations, Rule of Two, one living model and
  parallel-branch scoping); plan/implement/resume/steer prompts add phase notes; Router
  context includes a compact architecture summary with architecture-aware planning rules;
  the independent code reviewer checks diagrams stay language-agnostic. Submission evidence
  records whole-tree `.arch` revisions (`base_revision` → `after_revision`); the project's
  工单架构改动 tab gains a 按图谱 view grouping works per diagram with deep links, revision
  badges and current-model comparison, and the work 架构改动 tab shows the revisions.
- **Foreground deploy script.** Root `deploy.sh` builds the console when npm is available and
  starts `python -m skein serve`; `SKEIN_DEPLOY_ENTRYPOINT` lets a deployment run a private
  wrapper kept outside the checkout.
- **Architecture-driven project management.** Project Hub imports can now schedule
  operator-authorized background architecture modeling (`.arch/*.mmd`), parsed into a
  living snapshot (two layers, Mermaid entities, `%% @review`/`%% @reply` threads) with
  `absent`/`modeling`/`ready`/`failed` status and a manual refresh route. Projects can be
  linked (`coupled`, `depends-on`, `shared-environment`) with notes; projects applied on
  the same connection appear as derived shared-environment siblings, and the console jumps
  between them. Worker briefs embed a bounded architecture context only when modeling is
  ready and fall back to the original code otherwise (or to a checkout's `.arch/`).
- **Architecture graph rendering.** Architecture diagrams render as Mermaid graphs in the
  console (lazy-loaded bundle, light/dark themed): the project workspace is one card with
  three tabs (架构模型 / 工单架构改动 / 仓库设置, the last grouping 关联仓库 / 联调方案 /
  验收沙箱 / 节点日志 / 配置历史 as sub-pills), a 图形/源码 toggle, a color-dot annotation
  summary and a collapsible batch-annotation panel; the work 架构改动 tab can switch between
  the rendered after-state graph and the line diff (submissions also store the
  annotation-stripped after-body per changed diagram).
- **Per-work architecture changes.** Submissions record their `.arch` diff against the
  base commit (file status, added/modified/removed nodes, line diff, annotation changes,
  whether modeling was ready). `GET /internal/agent/works/{ref}/architecture` and
  `GET /internal/agent/architecture/works` expose it; the console adds a 架构改动 work tab
  and a project-level 工单架构改动 list, plus a 架构模型 project tab with diagram tree,
  annotations and source.
- **Layered execution tracking.** `GET /internal/agent/works/{ref}` now returns every
  submission, the chronological work event list and scope-overlapping sibling works
  (`overlaps`). The console work detail gained 概览 / 执行轨迹 / 决策账本 tabs with a
  conversation → project session → work → worker session → event/report/submission timeline,
  and the conversation page opens a project-session drawer whose works deep-link into that
  trace.
- **Failed Router action notice.** A failed side-effect action (other than the already
  noticed budget refusal) queues one system notice + conversation message so the Router
  corrects or explains it instead of leaving a false success reply.
- **Console visual refresh.** New warm-paper/ink design tokens, refined sidebar and landing,
  conversation search and drawer, redesigned works, memory, activity, about and report cards,
  light/dark themes and mobile layout.

### Added

- **Preview sandbox, preview verification and chat plan approval.** Delivery previews for
  UniSSO now build the frontend from the exact submitted commit inside the isolated preview
  sandbox and package every asset into a self-contained, sandboxed iframe page served by a
  trusted embedded preview handler; repositories without a configured interactive preview
  return `preview_failed` with a reason instead of using a GitHub commit page as a fake
  preview. Opening the exact ready preview through the authenticated preview route records
  `preview_opened_sha` / `preview_opened_by`; `review` approval requires that evidence for
  the current submission revision (`preview_not_verified` otherwise), so merely clicking a
  bad link cannot enable merge and re-entering the task keeps the verified state. The task
  page separates 进入验收（沙箱） from 查看改动（GitHub commit） and the project 验收沙箱 list
  exposes the same direct preview link and failure reason. Chat/ask_user plan approvals now
  invoke `decide_report` with the client message event so the decision is actually recorded
  under the client's identity, and a second decision is rejected; the work list keeps the
  currently open task visible under status/session filters.

- **Review-driven safety and workflow iteration.** The Router now blocks every write action
  in a clarification turn whenever any `ask_user` action is present, and work creation
  requires an explicit target project when several repositories exist (no inheritance from
  an earlier work in the same session). Plan reports support a persisted `plan_approval`
  (`human` or `router`): a human-gated plan cannot be approved, rejected or revised by the
  assistant and stays waiting for the client; the work form defaults to human approval and
  shows it on the work. Submissions store their target project and delivery obligation
  (`submission_targets`); approval fails closed with `delivery_target_unavailable` or
  `delivery_config_changed` after a restart or configuration change, requires the matching
  submission version, and integrates the original submission once. Work-level serialization
  now resolves the target runtime's delivery lock (not the host default), so follow-ups
  during integration are rejected or left for the Router instead of being dropped.
  Delivery preview eligibility is separate from full acceptance (`preview_eligible`), so a
  ready preview can be inspected while acceptance review is still pending; process/delivery
  asks such as preview links are filtered out of functional acceptance criteria. Preview
  reaping is scoped per project runtime so another repository's adapter cannot clean it.
  Project execution enabling re-reads the project record after external provisioning so
  concurrent background modeling results survive. `POST /internal/agent/works/{ref}/correct`
  creates a clean follow-up work from confirmed old/new rules, cancels the old record with a
  ledger entry and keeps it; the Router can call the same via `correct_work` after
  confirmation. Context decisions/works/reports are scoped to the focus session/thread,
  project directory entries are compact with architecture summaries loaded only for focused
  projects, and ignored events no longer reset the autonomy budget. Open questions appear in
  global todos, answers are thread-bound, question drafts survive dismissal and switching,
  chat messages show the real author, and project-to-chat jumps prefill a removable target
  repository chip.

### Changed

- **Unified project model with one cross-project Super Agent.** Project Hub repository
  entries are now the only projects the platform manages, and the single global Super Agent
  stays in charge of all of them: one conversation list, one Router, one store and one
  `/internal/agent` API. The separate `SKEIN_PROJECTS_FILE` catalog, Hub `runtime` binding
  and per-project routers under `/internal/projects/<key>/agent` are removed. An authorized
  operator connection with a `profile` (execution profile) provisions a checkout
  (`operation: "provision"` verified against the main-branch `sha`) and registers one
  execution runtime per project (worktrees, worker driver, verification, acceptance,
  delivery, `.arch` model and log hints); a work item records its target project in
  `work_projects` and the Router context carries every ready project so one request can
  create/dispatch works to several repositories. Importing enables the single matching
  execution connection automatically; otherwise `POST /internal/hub/{key}/execution`
  enables or retries it and project views expose `execution` status
  (`absent`/`ready`/`failed`), error and authorized choices. `/api/session` lists ready
  project targets for the work form. The console conversation page no longer asks for a
  project or filters threads by project; the work form selects the target project and the
  项目 page shows execution state with enable/retry controls.
- Control-plane database schema is now v2: `submissions` gains an `architecture` column for
  the per-work architecture evidence (fresh-only; discard an older data directory).
- Router prompt now warns about overlapping branch scopes, asks Pulse reminders about
  already-mentioned items to stay to one line, and reports action failures from notices.

### Fixed

- **Conflicting correction actions in one Router turn.** When a batch replaces or cancels a
  work (`correct_work`, `cancel_work`), parallel `steer_worker`, `amend_work` or
  `dispatch_work` actions for the same work are dropped before execution instead of failing
  after the worker is gone and surfacing a misleading "部分操作未能执行" notice. The Router
  prompt now tells rule changes to confirm extend-versus-replace with `ask_user` and then
  call `amend_work` or `correct_work` according to the chosen option, resolving the
  contradiction between "never replace a running task" and "always correct by replacing".
- CI's private-adapter contract test no longer depends on pytest-asyncio.
- **Console build after a checkout refresh.** `deploy/scripts/build-console.sh` is now the
  shared console build path used by `deploy.sh` (and callable by private deploy wrappers
  with a lock-state file). It reuses `node_modules` only when `vue-tsc` and the installed
  package lock are actually present and match `package-lock.json`, so a refreshed or empty
  public checkout runs `npm ci` instead of failing with `vue-tsc: not found`.

## [2.0.0] - 2026-12-23

Full rebuild of the Super Agent control plane around the conversation layer.

### Added

- **Three session layers.** Conversations (`threads`) between a person and the Router, project
  sessions (`project_sessions`, `S-XXXXXX`) between the Router and workers, and one live worker
  session per work item. Conversations and project sessions are many-to-many (`thread_sessions`):
  one conversation can drive several project sessions and one project session can serve several
  conversations.
- **Asynchronous conversations.** `POST /internal/agent/threads/{id}/messages` returns `202` with
  the event and projected message; the console renders an optimistic bubble, polls for the reply
  and pauses when the tab is hidden. `POST /internal/agent/chat` keeps the bounded-wait convenience
  path. `/router` prefix or `to_router` always bypasses subscriptions.
- **Subscriptions and queued full-duplex input.** Dispatched works subscribe their origin
  conversation; follow-ups go straight into the worker's `session_inbox` (`direct_through`), with
  `subscribe`/`unsubscribe` Router actions for explicit changes. `steer_worker` and direct delivery
  are accepted `202` and merged at the next run boundary instead of failing with `worker_busy`.
- **Proactive feedback.** Workers report `plan` / `progress` / `concern` / `proposal` / `blocker`;
  the Router proactively surfaces what needs the client, `GET /internal/agent/todos` aggregates
  cross-conversation todos (also shown in the console), and the deterministic Pulse enqueues at
  most one `tick` per conversation with cooldown and ledger deduplication.
- **Concurrency and queueing.** `SKEIN_AGENT_MAX_CONCURRENT` (default 2), `queued` works promoted
  FIFO when a slot frees, `overlap_with` scope hints on dispatch, and `base_sha` recorded on
  submissions.
- **Union gates.** `scope_check` (glob allow/deny against changed files), effective verification
  (rerun preferred), approval overrides (`override: true` + note, `409 gate_blocked`,
  `gate_overrides` ledger), and re-run verification (`POST /works/{ref}/verify`).
- **Durable memory scopes.** `global` / `session` / `work` visibility boundaries, pinned memories,
  exact deduplication, per-scope cap, memory CRUD API and console page, focus-session context
  injection, and session-only worker briefs.
- **Rolling summaries and context budget.** Thread and project-session summaries, bounded Router
  context (12k chars, focus sessions ≤3), deterministic truncation and inline/spill read-only
  tools (`search` / `inspect` / `recall`, ≤2 rounds, ≤4 calls per round).
- **Project session management.** Create, rename, archive, attach/detach conversations, merge
  sessions (`session_merged`) and split works into a new session (`session_split`).
- **Execution drivers.** Local worktree driver (`local`), ephemeral container driver
  (`container`, network `none` by default, only worktree/home mounted), and remote stateless
  daemon driver (`daemon`, per-node bearer token, `python -m skein.agent.daemon`).
- **Intake filtering and limits.** `SKEIN_INTAKE_RULES` Fast-Path ignore/record/candidate/process
  rules, `SKEIN_INTAKE_RATE_LIMIT` per-source rolling-minute budget (`429`), redaction of secret
  patterns and sensitive payload keys before storage/context, and Router `ignore` action.
- **Watchdog.** Optional deterministic checks (stalled worker, failed events, retry storms,
  queued work without a driver, SQLite WAL mode) plus optional model brief findings, with
  findings API and console panel.
- **Console rebuilt for the conversation layer.** `/chat/:threadId?` with conversation sidebar,
  project-session chips, async reply polling and todo badges; works page with session filter,
  queueing, scope/base/override gates; memory page with scopes, pinning and editing; activity
  page with failed-event retry and Watchdog findings; about page with the new guarantees.
- **Fresh schema v1** (`SCHEMA_VERSION = 1`, fresh-only), one idempotent event stream with
  `message`/`notice` projection in the same transaction, and a single decision ledger.

### Notes

- This is a full replacement of the v1 core and its console; old databases are refused and must
  be discarded (fresh-only), and old configuration keys are not carried over.

### Core loop and lifecycle details

- **Single Router loop** — one turn claims up to eight due events, builds a bounded 12k-char
  context (focus sessions ≤3, payload clips at 600 chars keeping small keys), returns one JSON
  envelope with `replies` and `actions`, supports up to two read-only tool rounds
  (`search`/`inspect`/`recall`, ≤4 calls each), retries an empty reply once, repairs prose once,
  requeues failed turns with exponential backoff, and escalates to `failed` + one `notice`
  after five attempts (`POST /events/{id}/retry` restores a fresh budget).
- **Plan-first completion and review details** — `plan` reports wait for Router or human
  decision; approve resumes the same worker, reject cancels, `request_changes` (note required)
  requests a revised plan. Submission `request_changes` (note required) steers the same worker
  on the same branch; approve marks `done` and releases the workspace, never merging.
- **Background runs, budget and recovery** — dispatch/plan decisions/steer start tracked tasks;
  failures close open reports, mark the session `failed` and post `worker_failed` with the
  consecutive failure count; one client request pays for at most six Router-initiated launches;
  `recover()` requeues interrupted turns, fails lost sessions and preserves queued works/inbox.
- **Console** — `/chat/:threadId?` (conversation sidebar, message stream with optimistic sends
  and async polling, project-session chips, todo badges, right rail), `/works/:ref?` (filters,
  gates, verification rerun, override), `/memories` (global/session/work, pin/edit), `/activity`
  (events, retry, ledger, Watchdog findings), `/about`; light/dark themes.
- **Schema and data** — fresh-only `SCHEMA_VERSION = 1` SQLite store in WAL mode with partial
  unique indexes (one live worker session, one open plan, one pending submission per work),
  idempotent events (`UNIQUE(source, external_id)`), and `message`/`notice` projections written
  to `messages` in the same transaction as the event.

### Changed

- The v1 ticket/node/connector generation is replaced by the Super Agent core and its
  conversation/session model; old configuration keys and old databases are refused or ignored.
- Permissions are `read`, `work.file` (member), `work.operate` and `memory.manage` (admin), and
  the signed-in-only `work.review` and `agent.chat` (`HUMAN_ONLY` in `access.py`).
- Authorization, configuration parsing, redaction, schema validation and deployment assets
  each live in one place; the architecture map, docs and tests track the new module layout.

### Removed

- The v1 core and its node/connector/public-API surfaces, in-place schema migrations and old
  console pages; old databases must be backed up and discarded.

### Fixed

- Context budgeting keeps newest works first and bounds oversized payloads; worker processes in
  local mode never inherit control-plane credentials or host agent-CLI settings; `review`
  `request_changes` requires a note; the store opens with WAL for consistent backups.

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

[Unreleased]: https://github.com/SysuMirror/skein/compare/v2.0.0...develop
[2.0.0]: https://github.com/SysuMirror/skein/compare/v0.1.0...v2.0.0
[0.1.0]: https://github.com/SysuMirror/skein/releases/tag/v0.1.0
