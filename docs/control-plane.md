# Control plane (`services/control`)

One process, one intended writer. It knows nothing about a particular deployment: no site
names, no identity provider's domain, no one code host — those come in through providers,
connectors and configuration.

## Modules

| Module | Responsibility |
| --- | --- |
| `db.py` | SQLite (WAL), schema v15, versioned in-place upgrades, transactions, JSON helpers, audit rows. See [schema-migrations.md](schema-migrations.md). |
| `store.py` | Threads, tickets, candidates, guarded transitions, bindings, authorization decisions |
| `states.py` | Canonical v1 lifecycle state sets and SQL `IN` predicates shared by the old core |
| `scope.py` | Ticket scope rules: allow/deny path patterns, evaluation against reported changed files |
| `execution.py` | Per-ticket execution overrides: verify command, task/verify timeouts, token budget, strict tools, required capabilities |
| `triggers.py` | The single ingest path: idempotent triggers, deterministic admission, Thread resolution, ticket creation, direct-through/resume |
| `admission.py` | Deterministic admission policies (data in `kv`, no model call) |
| `routing.py` | Router decision ledger, deterministic commands, idempotent chat turns |
| `router.py`, `router_turn.py`, `pending.py`, `chat_jobs.py` | The human-facing Router (chat + rules/model dispatcher), its shared model-turn engine, the operator-hold registry and the durable full-duplex chat job queue |
| `context.py` | Bounded, sourced, redacted Context Bundle for a ticket and ticket-directory search |
| `memory.py`, `memory_api.py` | Durable scoped Router memory (`global`/`thread`/`ticket`) and its routes |
| `observations.py`, `observations_api.py` | Thread observation subscriptions and the `thread_observations` ledger |
| `text.py` | Shared secret redaction, SQL LIKE escaping and stored trigger-title helpers |
| `llm.py` | One OpenAI-compatible model client and JSON parsing |
| `llm_trace.py` | Model-call records |
| `channel.py` | Node channel: registration, durable dispatch, progress/result, steering, release, resume |
| `scheduler.py` | Node registry, repo targets, capabilities, drain state, dispatch placement |
| `repair.py` | Converges orphaned dispatches back to `staged` and frees worker slots |
| `verifier.py` | Independent verification of a candidate head on the control host |
| `connectors.py` | Connector credentials for the public API |
| `connectors_api.py` | Management endpoints for connector credentials |
| `public_api.py` | `/api/v1`: trigger submission, ticket reads, optional traces |
| `access.py` | The permission matrix: roles, permissions, which route needs which permission |
| `auth.py`, `auth_middleware.py`, `auth_providers/` | External authentication: one middleware, HTTP session verifier, trusted headers, plugins |
| `node_tokens.py`, `node_tokens_api.py` | Per-node, revocable tokens bound to one node id |
| `api.py` | HTTP surface and app wiring |
| `ui_api.py` | Console read API, snapshots and SSE |
| `inbox.py` | Operator inbox（「待我处理」）read model |
| `summary.py` | Control-plane overview |
| `forge.py` | Draft PRs through a pluggable code-hosting client |
| `pr_review.py` | External PR register, diff/CI read and human verdicts |
| `github_webhook.py` | Signed GitHub ingress: HMAC check, event normalization, filters (see [connectors.md](connectors.md)) |
| `notify.py`, `replies.py` | Durable callbacks and in-place replies through the outbox |
| `watchdog.py` / `watchdog_agent.py` / `watchdog_api.py` | Facts, durable findings, brief API and the optional external control loop (HTTP only) |
| `services.py` | Service catalogue |
| `incidents.py`, `incidents_api.py` | Incident records, merge/state machine and routes |
| `recovery.py` | Recovery actions, the observation window, reconcile and escalation |
| `recovery_api.py` | Recovery HTTP routes; unregistered while `SKEIN_RECOVERY=off` |
| `session_store.py` | Transcript index + content-addressed blobs, per-turn idempotence |
| `metrics.py`, `ratelimit.py`, `logbuf.py`, `middlewares.py` | Prometheus counts, pilot snapshot, rate limits, log ring, no-buffering middleware |
| `config.py` | Every environment key, read in one place |
| `__main__.py`, `cli.py` | `python -m skein [serve | node | connector | version]` |
| `agent/` | New Super Agent core vertical slice (parallel to v1, not yet wired to HTTP/Console): single event stream, one Router loop, minimal work/session/report/submission state, plan-first plans and `WorkerDriver` boundary (`agent/store.py`, `agent/router.py`, `agent/service.py`, etc.) |

## Routes

`require(…)` in the table is the permission the route declares (see
[authentication.md](authentication.md)); “machine” means the master token is enough,
“connector” means a connector key, “signed-in” means a person.

| Method | Path | Requires | Purpose |
| --- | --- | --- | --- |
| GET | `/health/live`, `/health/ready` | — | Liveness; database readable |
| GET | `/metrics` | — | Prometheus counts (no content) |
| GET | `/api/session` | — | Configured provider, login/logout URLs; with a session, the user and permissions |
| POST | `/api/session/logout` | — | Revoke the upstream session and return the logout URL |
| POST | `/api/v1/triggers` | connector key | Submit an idempotent trigger (`source='github'` is rejected; use the signed webhook) |
| POST | `/api/v1/github/webhook` | HMAC signature | Signed GitHub ingress; 404 while `SKEIN_GITHUB_WEBHOOK_SECRET` is empty |
| GET | `/api/v1/tickets`, `/api/v1/tickets/{ref}`, `/api/v1/me` | connector key | Read the connector's own tickets |
| POST | `/api/v1/llm/calls` | connector key | Model-call traces (only with `SKEIN_API_TRACE=1`) |
| GET | `/internal/summary`, `/internal/tickets`, `/internal/tickets/{id}`, `/internal/triggers`, `/internal/threads/{id}`, `/internal/workers*`, `/internal/verifications`, `/internal/topology`, `/internal/nodes`, `/internal/signals`, `/internal/llm/*`, `/internal/logs` | `read` | Console queries |
| GET | `/internal/stream` | `read` | SSE snapshot |
| POST | `/internal/triggers` | `trigger.ingest` | Trusted automation submits a trigger |
| GET/POST | `/internal/admission/policies` | `read` / `trigger.ingest` | Read the source admission policies; replace them whole |
| POST | `/internal/tickets` | `ticket.file` | A person files a manual ticket; source is always `manual` |
| PATCH | `/internal/tickets/{id}` | `ticket.operate` | Set `service_id`, `reproduction`, `acceptance`, `scope` (`{"allow": [...], "deny": [...]}` of repo-relative path patterns) and `execution` (`verify_command`, `task_timeout_ms`, `verify_timeout_ms` within the node ceiling, `token_budget`, `strict_tools`, `required_capabilities`). 404 missing ticket, 409 `ticket_closed` on a `done`/`rejected`/`split` ticket, 422 empty body, a malformed scope/execution or unknown service. Registered even when `SKEIN_INCIDENTS` is off |
| POST | `/internal/tickets/{id}/dispatch` | `ticket.operate` | Dispatch to a repo target (`repo_target` in the query string or a JSON body); an unknown ticket, a live dispatch or a ticket past staging is reported before a missing target |
| GET | `/internal/tickets/{id}/decisions` | `read` | Authorization decision timeline for the ticket |
| GET | `/internal/tickets/{id}/context` | `read` | Context Bundle for the ticket (`max_items` 1–100, `max_chars` 1–50000): brief, repository baseline, memory, decisions, delivery, service/incident, links, routing, observation, discussion |
| GET | `/internal/repos/baselines` | `read` | Latest repository baseline probe per repo target: base commit, verify state, full-test state and duration, probe time |
| POST | `/internal/repos/{repo_target}/probe` | `ticket.operate` | Ask a connected node with the `baseline` capability to re-probe that target; the node reports a `baseline` frame |
| GET | `/internal/inbox` | `read` | The「待我处理」read model: review / changes / decision / blocked / disclosure groups, each with a complete count and capped cards (`SKEIN_CONSOLE_INBOX_LIMIT`); decision cards carry the ticket code and hold `args` |
| POST | `/internal/tickets/{id}/followup` | `ticket.operate` | Turn an operator note into a console-source trigger on the ticket's thread and steer the worker; idempotent per `client_id` |
| POST | `/internal/tickets/{id}/cancel` | `ticket.operate` | Cancel the live dispatch, or close a staged ticket as rejected when there is none; 404 unknown ticket, 409 `no_live_dispatch` otherwise |
| POST | `/internal/tickets/{id}/review` | `ticket.review` (signed-in) | Approve / reject / request_changes; `reject` also closes a `staged` ticket without a dispatch or candidate; `request_changes` requires `comment` and moves the ticket to `revising` |
| POST | `/internal/tickets/{id}/followups/{trigger_id}/verdict` | `ticket.review` (signed-in) | Accept or reject one completed follow-up (`decision`: `accepted`\|`rejected`, optional `note`), appended to the decision ledger. 404 unknown follow-up, 409 `followup_not_applied` |
| POST | `/internal/router/chat`, GET `/internal/router/thread/{id}` | `router.chat` (signed-in) | Talk to the Router synchronously; chat takes an optional `client_message_id` for idempotent replay |
| POST | `/internal/router/chat/async`, GET `/internal/router/jobs[/{id}]`, POST `/internal/router/jobs/{id}/stop` | `router.chat` (signed-in) | Durable full-duplex chat queue: submit returns immediately, jobs report reply/actions/tools, stop cancels queued or running work |
| GET | `/internal/router/sessions` | `read` | Recent Router conversations (title from the first user message, message count, last update) for the console sidebar |
| GET | `/internal/routing/decisions` | `router.chat` (signed-in) | Routing decision ledger; `?state=pending_human` is the pending drill-down (the queue itself is `/internal/inbox`) |
| POST | `/internal/worker/turn` | node token | Transcript turns; the worker must belong to that node |
| GET/POST/DELETE | `/internal/node-tokens*` | `node.manage` | Per-node tokens |
| GET/POST | `/internal/router/state` | `read` / `router.chat` (signed-in) | Pause or resume auto-dispatch |
| GET/POST/PATCH/DELETE | `/internal/connectors*` | `connector.manage` | Connector credentials |
| GET/POST/DELETE | `/internal/bindings` | `read` / `binding.manage` | List Thread ↔ work bindings; bind by hand (a different active write binding is a 409 unless `demote`); release |
| GET/POST/DELETE | `/internal/tickets/{id}/subscriptions`, GET `/internal/tickets/{id}/observations` | `read` / `binding.manage` | Observe additional Threads without taking their write slot; read the durable observation ledger |
| GET/POST/DELETE | `/internal/memories*` | `read` / `memory.manage` | List, recall, remember or soft-delete durable scoped Router memories |
| GET/POST | `/internal/watchdog/brief`, `/internal/watchdog/findings*` | `read` / `ops.ingest` | Bounded Watchdog brief, durable findings (open-dedup), resolve/ignore |
| POST | `/internal/nodes/{id}/drain`, `/internal/nodes/{id}/resume` | `node.manage` | Exclude a node from new placement or return it to `online` without touching in-flight work |
| POST | `/internal/outbox/{id}/retry` | `connector.manage` | Re-arm one failed outbox row (connector callbacks and thread replies) |
| GET | `/internal/services` | `read` | Service catalogue. 404 while `SKEIN_INCIDENTS` is off |
| POST | `/internal/services` | `incident.manage` | Create or update a service by unique name. 422 when the name is missing |
| PATCH | `/internal/services/{id}` | `incident.manage` | Update one service by id. 404 when it does not exist. 404 while `SKEIN_INCIDENTS` is off |
| GET | `/internal/incidents` | `read` | List incidents. `?service=` and `?state=` filter. 404 while `SKEIN_INCIDENTS` is off |
| POST | `/internal/incidents` | `incident.manage` | Open an incident by hand. 404 when the service does not exist |
| PATCH | `/internal/incidents/{id}` | `incident.manage` | Set `state` and/or the root-cause `ticket_id`. 404 missing, 409 illegal transition |
| POST | `/internal/incidents/{id}/events` | `incident.manage` | Record an event for the incident's service. Merge, ambiguity and idempotency follow the incident rules. 404 when the incident does not exist |
| GET | `/internal/incidents/{id}/recovery` | `incident.manage` | Recovery actions for one incident, with attempt summaries. 404 when recovery is off or the incident does not exist |
| POST | `/internal/incidents/{id}/recovery` | `recovery.operate` (signed-in) | Authorize one runbook action. Idempotent on `idempotency_key`. 404 unknown incident, 409 target busy, 422 otherwise |
| POST | `/internal/recovery/{id}/reconcile` | `recovery.operate` (signed-in) | Settle an `unknown` action as failed, then re-authorize or escalate. 404 missing, 409 when the action is not `unknown` |
| POST | `/internal/recovery/{id}/escalate` | `recovery.operate` (signed-in) | Escalate the action and its incident. Body `{reason}` |
| GET | `/internal/external-prs` | `read` | List external pull requests. `?repo=` and `?state=` filter; `?detail=1` also batches the per-PR diff/CI readings so the console makes one request instead of N+1. Each item includes the latest review and a stale mark. 404 while `SKEIN_PR_REVIEW` is `off` |
| GET | `/internal/external-prs/{id}` | `read` | Diff summary (file count and changed lines) and CI checks. A forge read failure returns empty fields and `read_error` instead of 5xx. 404 while off, or when the id is unknown |
| POST | `/internal/external-prs/{id}/reviews` | `pr.review, human` | Body `{verdict: approve\|reject, note?}`. Records a verdict for the current head (`actor` is the signed-in principal). Optional `head_sha` must match that head. 409 `stale_head` when the head is stale; 409 `review_exists` when that head already has a verdict. 404 while off, or when the id is unknown |
| WS | `/api/agent/channel` | node token in the first message | Node channel |

Ticket detail reads the candidate, receipt, verification history and pending follow-ups from one
database snapshot. On approval or rejection, clients can send the displayed `dispatch_id` and
`head_sha`. If a supplied value has changed, the server returns HTTP 409 with `review_changed`.
Every JSON request body rejects unknown fields with 422 instead of ignoring them. The
trigger body is `text` (`description` is accepted as an alias) and its author is
`requester` on the public API and `actor` on the internal API, each accepting the other
name as an alias; a manual ticket records the signed-in person as its requester.
Clients that send only `decision` act on the current ticket. Rejection is available even while
a follow-up is in flight or verification is missing or failed; `request_changes` records the
verdict on the current head and its comment steers the retained worker (or resumes from the
candidate), and approval of a restricted ticket is refused with `scope_violation` or
`scope_unverified` unless the reported changed files stay inside the ticket's scope.

## Data

`triggers`, `threads`, `tickets`, `workers`, `dispatches`, `verifications`,
`control_verifications`, `candidates`, `router_sessions`, `router_messages`, `router_turns`,
`outbox`, `audit`, `kv`, `nodes`, `node_tokens`, `llm_calls`, `transcript_turns`,
`connectors`, the v6 ledgers `thread_links`, `thread_bindings` (with `worker_id` for the live writer since v15),
`authorization_decisions` and `routing_decisions`, the v8 tables `services`,
`service_events`, `incidents`, `incident_events`, `runbooks`, `runbook_versions`,
`recovery_actions`, `recovery_attempts`, `external_prs` and `pr_reviews`, plus the newer
tables `repo_baselines`, `watchdog_findings`, `memories`, `thread_observations` and
`router_chat_jobs`.

The schema is versioned (`SCHEMA_VERSION` in `db.py`; current v15). A database from v3–v14 is
upgraded in place inside one transaction on startup: v3 added `candidates`, v4 added
`control_verifications`, v5 added `schema_migrations` and the dispatch draft-PR retry
columns, v6 added the ledgers, additive columns, the single-writer/one-ready-candidate
indexes and the cleanup/backfill that makes legacy rows satisfy them, v7 added
`outbox.updated_at`, v8 added the P2 tables and the ticket fields `service_id`,
`reproduction` and `acceptance`, v9 added `tickets.scope` plus `triggers.outcome` and
`outcome_note`, v10 added `tickets.execution`, `tickets.parent_ticket_id` and the
`repo_baselines` table, v11 added `watchdog_findings`, v12 added `memories`, v13 added
`thread_observations`, v14 added `router_chat_jobs`, and v15 unified the legacy `subscriptions`
table into `thread_bindings.worker_id` and dropped it. With `SKEIN_MIGRATION_BACKUP=1` a consistent
`<db>.pre-v<N>-<ts>.bak` is written first. Unknown older versions (v1–v2) and databases from
a newer release are rejected at startup with a message saying so. The rules for adding a
version are in [schema-migrations.md](schema-migrations.md).

## Known limitations

- **Verification** is a command the node runs (`VERIFY_COMMAND`); the receipt labels it as
  node-reported and review refuses without a passed verification. With
  `SKEIN_VERIFIER=local` the control plane also reruns the command on the candidate head in
  a disposable worktree and stores a separate `control_verifications` row; this is an
  honesty check on the control host, not a sandbox, and there is no per-PR environment
  backend yet.
- **Scope rules** are path patterns, checked on the control plane from the `changed_files`
  the node reports against the ticket baseline; they flag out-of-scope changes and block
  approval, not a sandbox around the worker. Per-ticket `execution` overrides replace the
  verify command and tighten timeouts and tools only within the node's configured ceilings;
  a token budget is enforced from whatever usage the coding agent reports (the node reads
  completed per-message usage from the CLI transcript and merges it with the partial
  streaming usage), so it is best effort when the agent reports no usage.
- **Router** is deterministic in `rules` mode (chat only resolves commands and never calls
  a model); `model` mode enables model chat, semantic intake and the proactive tick. The
  rules proactive loop only dispatches when exactly one repo target is online.
- **Context bundles** are a read projection over durable rows; Router `search`/`recall`
  query ticket rows and explicit scoped memories, but there is no automatic transcript
  memory or embedding store.
- **Runbooks** have tables and an executor but no authoring API or command yet.
- **Multi-repo ChangeSets** are not implemented; one ticket is one repository.
- **Worker isolation** defaults to the node/container boundary; the `systemd-run` sandbox is
  opt-in.
- **Connector callbacks and thread replies** go through the durable outbox with retries; the
  read API remains the source of truth.
- **No old-key compatibility**: a key that is not in `.env.example` is ignored.

## High availability and backup

- `Restart=always` on the unit; nodes reconnect on their own; a restart sweeps an in-flight
  Router turn to failed so the session lock is released.
- One replica. SQLite with WAL is fine at this scale (a team's ticket flow), but it is a
  single write point by design.
- Backups: `deploy/scripts/backup-skein.sh` (SQLite online backup, keeps 7 days by default).
  Back up `SKEIN_BLOB_ROOT` with it.

| GET | `/internal/reports` | `read` | List worker reports/escalations newest first; `?state=` and `?ticket_id=` filter and `?limit=` caps the list |
| POST | `/internal/reports/{report_id}/decision` | `ticket.review, human` | Resolve an escalated worker report: body `{decision: approve\|reject, note?}`. Sends the instruction to the worker as a follow-up and marks the report resolved; 409 `report_already_resolved` when already decided |
