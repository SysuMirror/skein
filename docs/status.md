# Status

> Every claim on this page maps to code or a test. If a row says **roadmap**, it is not
> implemented. This page is the source of truth for the README status table.

## How to read this page

- **Implemented** — code exists and is exercised by a test in this repository.
- **Prototype** — code exists but is not wired into the default path, or is not exercised
  end-to-end.
- **Roadmap** — not implemented. See [../ROADMAP.md](../ROADMAP.md).

The control plane's test suite is the authority. It runs offline; external services are
faked. If you find a claim here that the code does not satisfy, that is a bug in this page.

## Core loop

| Capability | Status | Where |
|---|---|---|
| Connector credentials (`/api/v1`) | Implemented | `services/control/src/skein/connectors.py`; `tests/test_public_api.py` |
| Signed GitHub ingress (`/api/v1/github/webhook`) | Implemented | HMAC before parsing, repo allowlist, evidence-only for untrusted authors, echo/bot filtering; `github_webhook.py`, `triggers.py`; `tests/test_github_webhook.py`, `tests/test_github_webhook_api.py` |
| GitHub comment ticket title | Implemented | A comment event's ticket title is the first meaningful line of the comment (Markdown markers stripped); the issue or PR title stays as the first line of the body, and an empty comment falls back to the old title (`github_webhook.py`; `tests/test_github_webhook.py`) |
| Trigger field names and strict request bodies | Implemented | Every JSON request body rejects unknown fields with 422 instead of ignoring them; the trigger body is `text` (`description` accepted as an alias) and its author `requester` on the public API (`actor` accepted as an alias; the internal API is the reverse). A manual ticket records the signed-in person as its requester (`schemas.py`, `public_api.py`, `api.py`; `tests/test_public_api.py`, `tests/test_api.py`) |
| Trigger body accepted as `text` | Implemented | The public trigger API takes the body as `description` or `text`; a connector that used the wrong name had its follow-up text silently replaced by the title (`public_api.py`; `tests/test_public_api.py`) |
| Trigger submission (`POST /api/v1/triggers`) | Implemented | `services/control/src/skein/triggers.py`, `public_api.py`; `tests/test_triggers.py`, `test_public_api.py` |
| Deterministic admission before a model | Implemented | `services/control/src/skein/admission.py`; `tests/test_admission.py` |
| Threads and follow-ups | Implemented | `triggers.py`; `tests/test_triggers.py` |
| Direct-through to an active worker | Implemented | Binding-first: the Thread's active write binding names the ticket, and a live worker on that ticket receives the follow-up directly — PR-thread events included (`triggers.py`, `channel.py`; `tests/test_triggers.py`, `test_channel.py`) |
| Thread ↔ work bindings | Implemented | One active write binding per Thread: ingest, worker activation and `open_pr` bind it; a manual bind never preempts (409); `GET/POST/DELETE /internal/bindings`, ticket detail (`store.py`, `api.py`, `ui_api.py`; `tests/test_bindings.py`) |
| In-place thread replies | Implemented | `ticket.received` / `candidate.ready` / `pr.opened` / `review.approved` queued on the outbox and posted through the connector callback, or as marker-tagged GitHub comments with `SKEIN_GITHUB_REPLY=1`; failed rows re-arm via `POST /internal/outbox/{id}/retry` (`notify.py`, `replies.py`; `tests/test_replies_delivery.py`, `test_replies.py`) |
| Tickets and guarded transitions | Implemented | `store.py`; `tests/test_db.py` |
| Node channel, registration and frame binding | Implemented | `channel.py`; `tests/test_channel.py` |
| Durable dispatch and restart reconciliation | Implemented | `channel.py`, `scheduler.py`; `tests/test_channel.py` |
| Worktree and HOME per worker | Implemented | `services/node-agent/node-agent.mjs`; `services/node-agent/test/*` |
| Worker retained through review | Implemented (default; `SKEIN_WORKER_RETAIN=0` releases on result) | `channel.py`, `node-agent.mjs`; `tests/test_channel.py` |
| Truthful push result | Implemented | `node-agent.mjs`; `tests/test_channel.py` |
| Push capability switch | Implemented | A node registering `push_branch` is refused unless `SKEIN_VERIFIER` and the control-verification review gate are both enabled; `channel.py`, `tests/test_channel.py` |
| Node-side verification and receipt | Implemented (`VERIFY_COMMAND`; command, exit code, log tail, head SHA) | `node-agent.mjs`, `channel.py`; `tests/test_channel.py` |
| Draft PR | Implemented | `services/control/src/skein/forge.py`; `tests/test_forge.py` |
| Human-only review | Implemented (`ticket.review`) | `access.py`, `api.py`; `tests/test_access.py`, `test_api.py` |
| Candidate-bound review | Implemented | Every delivered head becomes a candidate; approval names it; old candidates are superseded, never accepted by a stale confirmation (`store.py`, `api.py`; `tests/test_candidate_continuity.py`) |
| Follow-up resume | Implemented | A Thread follow-up after the worker is gone starts a new worker from the current candidate's head (`triggers.py`, `channel.py`, `node-agent.mjs`; `tests/test_candidate_continuity.py`, `services/node-agent/test/interrupted.test.mjs`) |
| Authorization decision ledger | Implemented | Every review outcome (approve / reject / request_changes) and follow-up verdict is a versioned `authorization_decisions` row in the same transaction; replay by `decision_id` is idempotent; the timeline is on ticket detail and `GET /internal/tickets/{id}/decisions` (`store.py`, `api.py`, `ui_api.py`; `tests/test_work_decisions.py`) |
| Request changes review outcome | Implemented | `POST /internal/tickets/{id}/review` accepts `decision=request_changes` with a required `comment`: it records the verdict against the current candidate head, moves the ticket to `revising`, shows a card in the inbox `changes` group, and delivers the comment as a steer to the retained worker or as a resume from the candidate; approval waits for the new candidate (`store.py`, `api.py`, `channel.py`, `inbox.py`, `triggers.py`; `tests/test_api.py`, `tests/test_review_workflow.py`) |
| Close a staged ticket | Implemented | `decision=reject` on a staged ticket (console "关闭这张", review API, or `POST /internal/tickets/{id}/cancel` / Router `/cancel <code>` when there is no live dispatch) moves it to `rejected` without a candidate, records the decision in the authorization ledger and clears pending Router confirmations; Router replies `closed`, and `PATCH /internal/tickets/{id}` rejects closed tickets with 409 `ticket_closed` (`store.py`, `router.py`, `api.py`; `tests/test_api.py`, `tests/test_router.py`) |
| Per-follow-up outcome and verdict | Implemented | A completed steer records `triggers.outcome` (`changed` or `unchanged`, comparing the candidate head) and the worker's `outcome_note`; the context bundle and console timeline show both. A signed-in reviewer can accept or reject one completed follow-up via `POST /internal/tickets/{id}/followups/{trigger_id}/verdict`, appended to the decision ledger (`channel.py`, `store.py`, `api.py`, `context.py`; `tests/test_channel.py`, `tests/test_api.py`, `tests/test_context.py`) |
| Ticket scope rules | Implemented | A ticket's `scope` (`{"allow": [...], "deny": [...]}` of repo-relative path patterns) is set by `PATCH /internal/tickets/{id}` or the Router's `create_ticket`; the dispatch prompt carries it, the node reports cumulative `changed_files` from the ticket baseline, and the receipt, context bundle and console mark violations. Approval is refused with `scope_violation` / `scope_unverified` for a restricted ticket (`scope.py`, `api.py`, `store.py`, `channel.py`, `context.py`, `ui_api.py`; `tests/test_scope.py`, `tests/test_channel.py`, `tests/test_api.py`) |
| Per-ticket execution overrides | Implemented | A ticket's `execution` (`verify_command`, `task_timeout_ms`, `verify_timeout_ms`, `token_budget`, `strict_tools`, `required_capabilities`) is set by `PATCH /internal/tickets/{id}` or the Router's `create_ticket`, travels in the dispatch and worker prompt, replaces the node's verification command and the local control verifier's command, and lowers timeouts or tightens tools within the node's configured ceilings; `required_capabilities` restricts placement to nodes advertising them (`execution.py`, `api.py`, `router.py`, `channel.py`, `node-agent.mjs`; `tests/test_execution.py`, `tests/test_channel.py`, `services/node-agent/test/worker-env.test.mjs`) |
| Per-ticket budgets and wrap-up reminder | Implemented | The node stops an agent turn when its gateway-reported token usage (completed per-message usage from the CLI transcript, merged with the partial streaming usage by message id) exceeds the ticket's `execution.token_budget` and reports `tokens_used` on the receipt; with `WORKER_WRAPUP=1` (off by default) a turn at about 75% of its task timeout is stopped and the same session is resumed once with a short commit-and-verify wrap-up prompt inside the remaining time (`budget.mjs`, `node-agent.mjs`; `services/node-agent/test/budget.test.mjs`) |
| Cumulative candidate evidence | Implemented | The node keeps the ticket's baseline (the first candidate's base), carries it across turns and resumes, and reports `commits`, `diffstat`, `base_commit` and `changed_files` relative to it, so a follow-up receipt shows the whole candidate rather than only its last turn (`node-agent.mjs`, `result-evidence.mjs`, `channel.py`; `services/node-agent/test/interrupted.test.mjs`, `tests/test_channel.py`) |
| Node drain and capability-aware placement | Implemented | Online nodes advertise capabilities (`steer`/`reuse`/`verify` plus `baseline` and `sandbox` when enabled); `scheduler.pick_node` filters by ticket `execution.required_capabilities` and returns `no_capable_node` when online nodes exist but lack them; `POST /internal/nodes/{id}/drain` and `/resume` (`node.manage`) exclude/include a node from new placement while keeping its connection and in-flight work, and heartbeats/re-registration preserve `draining` (`scheduler.py`, `execution.py`, `channel.py`, `node-agent.mjs`, `api.py`; `tests/test_scheduler.py`, `tests/test_execution.py`, `tests/test_channel.py`, `tests/test_api.py`) |
| Context Bundle | Implemented | On-demand, bounded, sourced and redacted context from durable rows (brief, repo, memory, decisions, delivery, service/incident, links, routing, observation, discussion); served by `GET /internal/tickets/{id}/context`, included in the Router's `inspect` result, and backed by a bounded keyword directory search (`search_directory`) for the Router's `search` tool (`context.py`, `ui_api.py`, `router.py`; `tests/test_context.py`, `tests/test_router.py`) |
| Thread observation subscriptions | Implemented | `thread_bindings` mode `observe` lets many tickets observe a Thread without changing its single write owner (cap 50); every non-ignored trigger records a durable `thread_observations` row per observer in the ingest transaction; `/internal/tickets/{id}/subscriptions` and `/observations` manage/read it, Context Bundles add an `observation` slice and dispatch prompts include up to five observations (`observations.py`, `observations_api.py`, `triggers.py`, `context.py`, `channel.py`, `node-agent.mjs`; `tests/test_observations.py`, `tests/test_channel.py`) |
| Router durable memory | Implemented | `memories` holds explicit scoped notes (global/thread/ticket) with redaction, keyed upsert, tags, refs, confidence and optional TTL; Router tools `remember`/`recall`/`forget` and `/internal/memories` routes expose it, `recall` ranks partial multi-word matches and joins the bounded read-only chain, and context bundles inline up to five relevant memories (`memory.py`, `memory_api.py`, `router.py`, `context.py`, `access.py`; `tests/test_memory.py`, `tests/test_memory_api.py`, `tests/test_router.py`, `tests/test_context.py`) |
| Cross-node resume | Implemented | A pushed candidate with a branch resumes on any node (the node fetches the exact head); an unpushed one only on its original node — elsewhere `candidate_unavailable`, and the trigger stays resume. The resume frame carries the latest authorization decisions (`SKEIN_RESUME_CONTEXT_ITEMS` ids + display-only context lines); a head the node cannot materialize fails visibly (`resume_sha_unavailable`/`resume_checkout_failed`) and retries up to `resume_attempts` 5 before `resume_unavailable` (`channel.py`, `scheduler.py`, `node-agent.mjs`; `tests/test_resume_handover.py`, `services/node-agent/test/resume.test.mjs`) |
| Single active writer per Thread and single ready candidate per Ticket | Implemented | Partial unique indexes on `thread_bindings` (one active write per Thread) and `candidates` (one ready candidate per ticket); since schema v15 the active write binding carries the live `worker_id`, activation/resume/failure detach the previous writer in the same transaction (`db.py`, `store.py`, `channel.py`; `tests/test_migrations.py`, `tests/test_bindings.py`, `tests/test_channel.py`) |
| Versioned schema with in-place upgrades | Implemented | A v3–v14 database upgrades to the current v15 inside one transaction with cleanup, backfill, diagnostics and optional backup; unknown older and newer databases are refused (`db.py`; `tests/test_migrations.py`; [schema-migrations.md](schema-migrations.md)) |
| Router chat (offline state report) | Implemented | `router.py`; `tests/test_router.py` |
| Rules-first proactive dispatch | Implemented (`SKEIN_ROUTER=rules`) | `router.py`; `tests/test_router.py` |
| Watchdog facts over HTTP | Implemented | `watchdog.py`, `watchdog_agent.py`; `tests/test_watchdog.py` |
| Watchdog agent brief and durable findings | Implemented (opt-in) | `GET /internal/watchdog/brief` returns bounded, redacted deterministic signals, active dispatches with progress, 24h failures and open findings; `watchdog_findings` stores external findings with open-dedup, resolve/ignore and audit. With `SKEIN_WATCHDOG_AGENT=1` the external loop asks the model for structured findings (`note` or `file_ticket` only) and reports them via `POST /internal/watchdog/findings`; a new `file_ticket` finding opens a `watchdog` trigger (`watchdog.py`, `watchdog_agent.py`, `watchdog_api.py`; `tests/test_watchdog.py`, `tests/test_watchdog_api.py`, `tests/test_watchdog_agent.py`) |
| Repository baseline probe | Implemented | With `BASELINE_COMMAND` set, the node advertises a `baseline` capability and probes each repo target's current HEAD in a scratch worktree at registration (and on `baseline.probe`): `VERIFY_COMMAND` and the full-test command run under `BASELINE_TIMEOUT_MS`, and the states and durations land in `repo_baselines`, the Context Bundle `repo` slice, the ticket page and `GET /internal/repos/baselines`; `POST /internal/repos/{target}/probe` asks for a re-probe (`baseline.mjs`, `channel.py`, `context.py`, `ui_api.py`; `services/node-agent/test/baseline.test.mjs`, `tests/test_channel.py`, `tests/test_api.py`, `tests/test_context.py`) |
| Stalled dispatch signal | Implemented | `dispatch_stalled` fires for a running dispatch with no progress for five minutes (before the one-hour `dispatch_timeout`, which it never duplicates); the console signals view, home stuck count and ticket page surface it (`watchdog.py`; `tests/test_watchdog.py`) |

## Authentication and access

| Capability | Status | Where |
|---|---|---|
| Single authentication middleware | Implemented | `auth_middleware.py`; `tests/test_auth.py` |
| External HTTP session verifier (UniSSO-style) | Implemented | `auth_providers/http.py`; `tests/test_auth.py` |
| Trusted reverse-proxy headers | Implemented | `auth_providers/headers.py`; `tests/test_auth.py` |
| `module:` authenticator plugins | Implemented | `auth_providers/__init__.py` |
| Built-in human login (token/local/password) | Removed | No login form, user table or Skein-issued session |
| Connector key scoped to a source | Implemented | `connectors.py`, `public_api.py`; `tests/test_public_api.py` |
| Per-node revocable tokens | Implemented | `node_tokens.py`; token is bound to one node id and checked on worker uploads; `tests/test_node_tokens.py` |
| Human-only review and Router chat | Implemented | `access.py`; `tests/test_access.py` |

## Router

| Capability | Status | Notes |
|---|---|---|
| Persistent Router session | Implemented | `router_sessions` / `router_messages` / `router_turns` |
| Routing decision ledger | Implemented | Every model/rules choice is a `routing_decisions` row with replay dedup, refs and validation errors; unknown or out-of-batch references are rejected, low-confidence actions park as `pending_human`; drill-down via `GET /internal/routing/decisions` (`routing.py`, `router.py`; `tests/test_routing.py`, `test_routing_api.py`) |
| Idempotent chat turns | Implemented | `client_message_id` replays the recorded outcome; one running turn per session (partial unique index); a turn left running by a crash is swept to failed at startup (`SKEIN_ROUTER_DECISION_STALE`) |
| Deterministic commands | Implemented | `/status`, `/pending`, `/ticket`, `/dispatch <code> [repo_target]`, `/dispatch all [repo_target]`, `/cancel`, `/help` resolve before any model call in every mode; `rules` mode chat answers only with deterministic commands and never calls a model |
| Full-duplex async Router chat | Implemented | `POST /internal/router/chat/async` enqueues a durable `router_chat_jobs` row (schema v14) with `client_message_id` idempotency and returns at once; the Router queue processes one job at a time when the session has no running turn, storing reply/actions/tools; `GET /internal/router/jobs[/{id}]` and `POST /internal/router/jobs/{id}/stop` read/cancel queued or running jobs (`chat_jobs.py`, `router.py`, `api.py`; `tests/test_router_jobs.py`) |
| Model-chosen actions | Prototype | `SKEIN_ROUTER=model` with a configured gateway: chat and a throttled proactive tick let the model choose actions; read-only `inspect`/`search` results are fed back in a bounded chain of at most two follow-up rounds (side-effecting follow-up actions are ignored); offline reports state; a missing gateway degrades to rules with `degraded_reason` in `/internal/router/state` |
| Rules-first auto-dispatch | Implemented | Dispatches a staged ticket only when exactly one repo target is online; zero or several targets parks one deduplicated `ask_human` decision that clears when the target recovers; sources over budget are excluded before the batch limit |
| Router pause + budgets | Implemented | `GET/POST /internal/router/state`; rules and model ticks enforce the per-source daily and global active caps; rules and model chat responses carry `decisions` and `replayed` |
| Chat dispatch requires a named ticket | Implemented | In a conversation `dispatch` / `cancel` act only on a ticket the person named by code or one created in the same turn; anything else parks as `pending_human` (`ticket_not_named`). A failed action is reported as failed instead of with the model's success prose, a successful one appends the record of what ran, and an empty model answer is retried once before a status answer is built from the Context Bundle (`router.py`; `tests/test_router.py`) |
| Batch dispatch confirmation | Implemented | `/dispatch all [repo_target]` dispatches every staged ticket in one explicit command (bounded by the active cap) and reports per-ticket outcomes, refusing to count `no_node` tickets as dispatched; a successful dispatch or cancel clears the parked `dispatch_confirm` confirmation and any `dispatch_blocked` hold for that ticket, and the Router tick (even while paused) sweeps stale dispatch/split/cancel confirmations once the ticket has moved on (`routing.py`, `router.py`; `tests/test_router.py`, `tests/test_routing.py`) |
| Proactive retry backoff | Implemented | A failed dispatch is not retried for `RETRY_BACKOFF_S` and never automatically after `MAX_AUTO_RETRIES` failures; the ticket is held with one deduplicated `pending_human` decision whose args carry the failure count, the last failed dispatch and its error, shown on the inbox card and in `/pending` (`router.py`, `inbox.py`; `tests/test_router.py`, `tests/test_inbox.py`) |
| Router-created acceptance and scope | Implemented | `create_ticket` takes a bounded `acceptance` list, an optional `scope` object (`allow`/`deny` repo-relative path patterns) and an optional `execution` override; a malformed scope or execution is rejected without creating a ticket (`router.py`, `store.py`, `scope.py`, `execution.py`; `tests/test_router.py`) |
| Router ticket splitting | Implemented | `split_ticket` turns one staged ticket into 2 to 8 child tickets under it — each staged, in its own thread, with its own acceptance, scope and execution — and marks the original `split`; a ticket not named in the message parks as a `pending_human` confirmation; ticket detail, the Context Bundle brief and the console show the parent and children (`router.py`, `store.py`, `context.py`, `ui_api.py`; `tests/test_router.py`, `tests/test_ui_api.py`) |
| Model budget and thinking switch | Implemented | `SKEIN_LLM_MAX_TOKENS` and `SKEIN_LLM_EXTRA_BODY` shape every Router model request; the parser tolerates fenced, `<tool_call>`-wrapped and multi-object replies (`llm.py`, `config.py`; `tests/test_llm.py`) |
| Router semantic intake | Implemented (opt-in) | `SKEIN_ROUTER_INTAKE=1` queues new-Thread `PROCESS` triggers as `triggers.state=queued`; the model-mode Router batches up to `SKEIN_ROUTER_MAX_BATCH` queued triggers into one model call and records `intake_ticket` / `intake_record` / `intake_ignore` decisions (with validated acceptance/scope/execution on ticket decisions); fast-path direct-through, follow-up and resume paths are unchanged; a model failure keeps the queue and parks `model_unavailable:intake` (`triggers.py`, `router.py`; `tests/test_router_intake.py`) |
| Router directory search and chain-of-recall | Implemented | `search` finds tickets across threads and trigger text (all words must match; optional status filter; limit up to 10), returning compact redacted entries with thread key, summary excerpt and related ticket codes; read-only `inspect`/`search` results feed back to the model in at most two follow-up rounds so search can chain into inspect, side-effecting follow-up actions are ignored, and a deterministic directory answer is built when the model gives none (`context.py`, `router.py`; `tests/test_context.py`, `tests/test_router.py`) |
| Trigger batching | Partially implemented | Semantic intake batches queued triggers into one Router call; proactive staged-ticket dispatch still works one candidate at a time |
| Orphaned dispatch recovery | Implemented | `repair.py`; a dispatched candidate keeps the ticket in `review`, a dispatch without one returns it to `staged`, and the worker is released |
| Durable result / steer delivery | Implemented | Node outbox + control acks; replayed after reconnect (`services/node-agent/outbox.mjs`) |

## Isolation and credentials

| Capability | Status | Notes |
|---|---|---|
| L0: node / container boundary | Implemented; the default | A dedicated node/container is required |
| L1: `systemd-run` sandbox | Implemented, off by default (`SANDBOX_ENABLED=1`) | Not available in most containers |
| Worker environment allowlist | Implemented | `worker-env.mjs`; `tests/node-agent/test/worker-env.test.mjs`. On Windows the worker HOME is also `USERPROFILE`, and a default git identity is provided |
| Strict worker tools | Implemented, off by default (`WORKER_STRICT_TOOLS=1`) | Only reading, editing, git and `VERIFY_COMMAND` through an argument-ignoring wrapper (`worker-env.mjs`, `node-agent.mjs`) |
| Timeout salvage | Implemented, off by default (`WORKER_SALVAGE_ON_TIMEOUT=1`) | After an agent timeout the node runs `VERIFY_COMMAND` on the worktree as left and commits it only when that passes; the receipt says the agent did not finish (`node-agent.mjs`) |
| Node token separate from the master token | Implemented | Per-node `snt_…` tokens via `SKEIN_NODE_TOKENS` / `skein node`; `X-Skein-Node-Token` |
| Container/Kubernetes worker by default | Roadmap | No gVisor or Kubernetes Job backend yet |
| Host egress allowlist | Roadmap | No proxy or nftables enforcement in the agent |

## Incidents and services (P2)

| Capability | Status | Notes |
|---|---|---|
| Service catalogue | Implemented | `GET/POST/PATCH /internal/services` upsert a unique name, owner, environment, deploy ref, repo target, health check and dependency list. `SKEIN_INCIDENTS=0` (default) leaves the routes unregistered (`services.py`; `tests/test_services.py`) |
| Incident merge | Implemented | An active incident joins on `(service, environment, fingerprint)`. An empty fingerprint stays separate. The same external id on one incident is idempotent. An external id that already belongs to another active incident of the service opens a separate record and writes `ambiguous` on both. A recovered or closed incident leaves the fingerprint free to open again (`incidents.py`; `tests/test_incidents.py`) |
| Incident states | Implemented | `open → recovering → recovered`; `open`, `recovering` or `escalated → escalated`; `open`, `recovering`, `escalated` and `recovered` can close. Any other move is rejected (`incidents.py`; `tests/test_incidents.py`) |
| Ticket linkage and forum status | Implemented | `PATCH /internal/tickets/{id}` sets `service_id`, `reproduction` and `acceptance` whether or not incidents are enabled. An incident stores its root-cause ticket. Ticket detail reports `forum_status` as `proposed_fix`, `merged` or `release_confirmed` from a pushed or headed dispatch, a `pr.merged` event, or a `release` service event (`api.py`, `ui_api.py`, `incidents.py`; `tests/test_incidents.py`) |

## Recovery (P2)

| Capability | Status | Notes |
|---|---|---|
| Runbook authoring | Roadmap | The v8 schema keeps `runbooks` / `runbook_versions` and the recovery executor reads enabled versions, but there is no authoring API or command yet; rows are provisioned out of band (`db.py`, `recovery.py`) |
| Recovery executor | Implemented | `SKEIN_RECOVERY=off` (default) registers no routes and starts no loop. `observe` records eligibility and never runs. `execute` runs the configured adapter for test-environment drills. One unsettled action per target; an idempotency key replays the existing action (`recovery.py`; `tests/test_recovery.py`) |
| Observation, reconcile, escalate | Implemented | A successful execute action is `recovered` only after the observation window stays green; a failure resets the window; a window that elapses still failing escalates. Restart moves `executing` to `unknown`, which must be reconciled before another attempt. `recovery.operate` is signed-in only |

## External PR review (P2)

| Capability | Status | Notes |
|---|---|---|
| External PR register | Implemented | A signed `pull_request` webhook upserts `external_prs` while `SKEIN_PR_REVIEW=read`, and only for a mapped repository. A new head marks that PR's `pr_reviews` stale. `off` (default) registers no routes (`pr_review.py`) |
| Diff and CI read | Implemented | `GET /internal/external-prs/{id}` summarizes files and checks through the forge HTTP API. Nothing is cloned, checked out or executed. A read failure returns empty fields and `read_error` |
| Human verdict and one public comment | Implemented | `POST /internal/external-prs/{id}/reviews` requires `pr.review` (signed-in). A stale head is 409 `stale_head`; the same head again is 409 `review_exists`. `SKEIN_PR_REVIEW_COMMENT=1` together with `SKEIN_GITHUB_REPLY=1` queues one public `thread.reply`. The note stays inside Skein |

## Pilot metrics (P2)

| Capability | Status | Notes |
|---|---|---|
| Pilot read-only metrics（试点只读指标） | Implemented | `GET /internal/metrics/pilot` (`read`) aggregates sample sizes, feedback-to-progress, channel switches, ambiguous merges, recovery escalations, reopened incidents and impact-to-probe. A small sample is marked explicitly（小样本显式标注） and a ratio is only an observation. `SKEIN_PILOT_METRICS=0` (default) leaves the route unregistered (`metrics.py`; `tests/test_metrics.py`; [pilot-metrics.md](pilot-metrics.md)) |

## Verification and delivery

| Capability | Status | Notes |
|---|---|---|
| Per-change receipt | Implemented | Node `VERIFY_COMMAND`; the receipt is labeled node-reported |
| Independent verification runner | Implemented (local backend) | `SKEIN_VERIFIER=local` reruns the check on the candidate head in a disposable worktree and stores a separate `control_verifications` row. It is an honesty check, not a sandbox; container/microVM backends are roadmap |
| Real node + repository e2e | Implemented | `tests/test_e2e_real_node.py` drives the real node agent over WebSocket against a fixture repository; a committing agent fixes it and a false-green variant must be caught by the control verifier. CI job `e2e` |
| Review gate on verification and delivery | Implemented | `SKEIN_REVIEW_REQUIRE_VERIFICATION=1` blocks approval without a passed node verification; `SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION` additionally requires the control plane's own pass; `SKEIN_REVIEW_REQUIRE_DELIVERY=1` also requires a successful push, and a configured forge requires the recorded draft PR |
| Per-PR ephemeral environment | Roadmap | No preview backend yet |
| Multi-repo ChangeSets | Roadmap | One ticket = one repository |
| Retrying outbox for callbacks | Implemented | Status change + callback row commit together; a 5-second drain retries with backoff up to ten attempts (`services/control/src/skein/notify.py`) |

## Packaging and operations

| Capability | Status | Notes |
|---|---|---|
| Docker compose demo with a mock agent | Implemented | `docker-compose.yml`; `deploy/docker/*` |
| Console on the current API | Implemented | Inbox, Agent (Router conversations), Tickets, Fleet, Nodes, Workers, Events, Calls, Signals, Connectors, External PRs and About all use triggers, dispatches, receipts, decisions and verifications |
| Operator inbox（「待我处理」） | Implemented | `GET /internal/inbox` builds five groups — review / changes / decision / blocked / disclosure — with complete counts and capped cards (`SKEIN_CONSOLE_INBOX_LIMIT`); decision cards carry the ticket code and hold details (`args`); the SSE snapshot embeds the same read model, and cards carry stable timestamps only so the digest does not churn (`inbox.py`; `tests/test_inbox.py`) |
| Ticket dossier | Implemented | `/internal/tickets/{id}` carries thread links, bindings, the authorization decision timeline and same-thread tickets/triggers next to the existing receipt, so one page shows the Thread's whole story |
| Console follow-up | Implemented | `POST /internal/tickets/{id}/followup` (`ticket.operate`) turns an operator note into a console-source trigger on the ticket's thread and steers the worker; idempotent per `client_id`, closed tickets answer `409 ticket_closed`, an unreachable worker answers `503 steer_pending` with the trigger still recorded |
| Router state surfaced in console | Implemented | AgentView banners `effective_mode`/`degraded_reason`/`last_model_error` with a pending-decision link to the inbox; EventsView renders trigger payloads (severity/labels/links); the external-PR review page (`/external-prs`) is shown when `features.pr_review` is on (`SKEIN_PR_REVIEW=read`) and posts verdicts to `/internal/external-prs/{id}/reviews` |
| External login by default | Implemented | No built-in login; configure `SKEIN_AUTH_PROVIDER`; `SKEIN_REQUIRE_AUTH=1` (the installer default) refuses to start without one; mock SSO in the demo |
| Wheel that includes the console | Roadmap | The console is served from `services/console/dist` today |
| Tagged release with checksums | Roadmap | No release tag exists yet |
| English-first console | Roadmap | The console is Chinese-only today |
| Governance files and a real security contact | Roadmap | `SECURITY.md` still uses a placeholder address |

## What this page deliberately does not claim

- That semantic intake is enabled by default (it is opt-in via `SKEIN_ROUTER_INTAKE=1`).
- That a per-PR environment exists.
- That a worker is strongly isolated by default.
- That the console is ready for a broad English-speaking audience.

If a capability is not in the table above, it is not implemented.
