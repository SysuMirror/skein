# Control plane (`services/control`)

One process, one SQLite database, one Router loop. It knows nothing about a particular
deployment: no site names, no identity provider's domain, no repository host — those come
in through providers and configuration.

## Modules

| Module | Responsibility |
| --- | --- |
| `__main__.py` | `python -m skein [serve\|version]`: builds the core from configuration (`build_agent`), chooses `local`/`container`/`daemon` driver and runs uvicorn |
| `config.py` | Every environment key, read in one place; validation for auth, workers, containers, daemon, intake limits and watchdog |
| `api.py` | The FastAPI app: `/health/live`, `/health/ready`, `/metrics`, `/api/session`, `/api/session/logout`, `/internal/logs`, the mounted agent router, the static console and the lifespan that runs `recover()` and Router/Pulse/Watchdog loops |
| `access.py` | The permission matrix: roles, permissions, `HUMAN_ONLY`, machine vs person |
| `auth.py`, `auth_middleware.py`, `auth_providers/http.py`, `auth_providers/headers.py`, `auth_providers/claims.py` | Request authentication: master token or external provider; role mapping |
| `redact.py` | Secret-pattern redaction for text and payload keys before storage, context and memory |
| `schemas.py` | `StrictModel`: request bodies reject unknown fields with 422 |
| `middlewares.py` | Pure ASGI middleware: request body limit (413) and same-site cookie guard |
| `background.py` | `TaskSupervisor`: background loops cancelled and awaited at shutdown |
| `logbuf.py` | In-process log ring and optional JSON line format |
| `metrics.py` | Prometheus counts from the store and in-process activity gauges |
| `llm/profile.py`, `llm/clients.py`, `llm/json_reply.py`, `llm/worker_env.py` | Unified model access layer: profile/config, OpenAI and Anthropic protocol adapters, shared JSON-reply retry/repair, and worker model environment derivation |
| `agent/` | The Super Agent core (see [architecture.md](architecture.md)): `models.py`, `store.py`, `context.py`, `prompts.py`, `router.py`, `worker.py`, `local_driver.py`, `container_driver.py`, `remote_daemon_driver.py`, `daemon.py`, `service.py`, `api.py` |

## Routes

`require(...)` in the table is the permission the route declares (see
[authentication.md](authentication.md)); “signed-in” means a person, never the machine
token.

| Method | Path | Requires | Purpose |
| --- | --- | --- | --- |
| GET | `/health/live`, `/health/ready` | — | Liveness; readiness probes the store |
| GET | `/metrics` | — | Prometheus counts, including claimed events (`skein_events_processing`) and in-process activity (`skein_operations_active`). See [deployment checks](deployment.md). |
| GET | `/api/session` | — | Configured provider and login/logout URLs; with a session, the user and permissions |
| POST | `/api/session/logout` | — | Revoke the upstream session and return the logout URL |
| GET | `/internal/logs` | `read` | Recent log records (`limit`, `level`, `component`) |
| GET | `/internal/agent/state` | `read` | Loop and worker state: running, driver, model, pending/failed events, workers, queued works, max concurrent, open reports/findings, work counts |
| GET | `/internal/agent/todos` | `read` | Cross-conversation todos: open reports, pending submissions (with blocked flag), failed events, open findings, with counts |
| GET | `/internal/agent/events` | `read` | Newest events |
| POST | `/internal/agent/events` | `work.file` | Put a message or trigger on the Router's inbox (idempotent per `source` + `external_id`; `source='worker'` is refused; `/router` prefix forces Router routing; `429 intake_rate_limited` past the per-source budget) |
| POST | `/internal/agent/events/{event_id}/retry` | `work.operate` | Return a permanently failed event to the queue with attempts reset; its still-pending notice is marked `ignored`; 409 unless the event is `failed` |
| GET | `/internal/agent/decisions` | `read` | Newest decisions, or one work's timeline (`?work=W-…`) |
| POST | `/internal/agent/chat` | `agent.chat` (signed-in) | Send a message and wait up to `SKEIN_CHAT_WAIT` seconds for the Router's reply; timeout returns the pending event; a permanently failed event answers 503 `router_turn_failed` |
| GET | `/internal/agent/threads` | `read` | Conversations with message counts, pending events, last activity and attached project sessions (`?include_archived=`) |
| POST | `/internal/agent/threads` | `agent.chat` (signed-in) | New conversation (`{title?}`) |
| GET | `/internal/agent/threads/{id}` | `read` | Conversation detail including messages, pending event count, projects, active subscriptions and a compact `works` index with worker sessions (`runs`) |
| PATCH | `/internal/agent/threads/{id}` | `agent.chat` (signed-in) | Rename (`title`), archive or restore (`archived`) |
| GET | `/internal/agent/threads/{id}/messages` | `read` | Message pagination (`limit`, `after`, `before`) |
| POST | `/internal/agent/threads/{id}/messages` | `agent.chat` (signed-in) | Append a message and return `202 {event_id, message_id, event}`. Optional `target_project` limits actions and direct delivery to that project in this conversation. `to_router`, `investigate` and `plan` bypass subscriptions. |
| POST | `/internal/agent/questions/{question_id}/answer` | `agent.chat` (signed-in) | Answer a clarification or submit a structured choice for one open plan. The Router processes a plan choice separately from model turns. |
| GET | `/internal/agent/sessions` | `read` | Project sessions (`?status=`, `?thread=`) with work/thread counts |
| POST | `/internal/agent/sessions` | `work.operate` | Create a project session `S-XXXXXX` (`{title, goal?, thread_id?}`) |
| GET | `/internal/agent/sessions/{ref}` | `read` | Project session detail: works, attached conversations, session memories |
| PATCH | `/internal/agent/sessions/{ref}` | `work.operate` | Rename, change goal, archive or restore |
| POST | `/internal/agent/sessions/{ref}/threads` | `work.operate` | Attach a conversation (`{thread_id}`, idempotent) |
| DELETE | `/internal/agent/sessions/{ref}/threads/{thread_id}` | `work.operate` | Detach a conversation (session, works and memories stay) |
| POST | `/internal/agent/sessions/{ref}/merge` | `work.operate` | Merge this session into `{into}`: works, thread links, session memories and summaries move; source becomes archived (`session_merged`) |
| POST | `/internal/agent/sessions/{ref}/split` | `work.operate` | Create a new session and move the listed works/thread links into it (`session_split`) |
| GET | `/internal/agent/works` | `read` | Work items, newest first (`?status=`, `?session=`, `?limit=`) |
| POST | `/internal/agent/works` | `work.file` | File a work item directly, plan-first unless `plan_first=false`; optional `session` (`S-…`), else auto-routed/created |
| GET | `/internal/agent/works/{ref}` | `read` | Work item with its project session, origin conversation, worker sessions, reports, all submissions, chronological events, latest submission, decision ledger and scope-overlapping sibling works (`overlaps`) |
| POST | `/internal/agent/works/{ref}/dispatch` | `work.operate` | Start a worker or queue it (`work_status: "queued"`) when at `SKEIN_AGENT_MAX_CONCURRENT`; includes `overlap_with`; 409 unless `open` |
| POST | `/internal/agent/works/{ref}/steer` | `work.operate` | Queue an instruction in the live worker's inbox (`202`, `queued` flag); 409 `no_active_worker` |
| POST | `/internal/agent/works/{ref}/cancel` | `work.operate` | Cancel open/queued/active/waiting/review work, stop its run, drop its inbox, close reports/submission |
| POST | `/internal/agent/works/{ref}/verify` | `work.operate` | Re-run verification in the pending submission's workspace; returns `{submission}` with `verification.rerun` and records a `verify` decision (409 unless review, 503 when unsupported) |
| POST | `/internal/agent/works/{ref}/review` | `work.review` (signed-in) | Review a pending submission (`approve` / `reject` / `request_changes` with note; `override: true` + note required when gated, else 409 `gate_blocked`) |
| GET | `/internal/agent/reports` | `read` | Open reports and plans waiting for a decision |
| POST | `/internal/agent/reports/{id}/decision` | `work.review` (signed-in) | Decide an open report (`approve` / `reject` / `request_changes`, the latter with note and for plans) |
| GET | `/internal/agent/memories` | `read` | Recall memories (`?query=&scope=&scope_id=&pinned=&limit=`) |
| POST | `/internal/agent/memories` | `memory.manage` | Remember (`{content, scope, scope_id?, tags?, pinned?}`); exact duplicates merge tags/pin |
| PATCH | `/internal/agent/memories/{id}` | `memory.manage` | Edit content, tags or pin |
| DELETE | `/internal/agent/memories/{id}` | `memory.manage` | Forget |
| GET | `/internal/agent/watchdog/brief` | `read` | Redacted state snapshot for operators/Watchdog |
| GET | `/internal/agent/watchdog/findings` | `read` | Findings (`?status=open\|resolved`) |
| PATCH | `/internal/agent/watchdog/findings/{id}` | `work.operate` | Mark resolved or reopen (`?resolved=false`) |
| GET | `/console/` | — | The static console (built into `services/console/dist`) |

Every JSON request body rejects unknown fields with 422. Domain errors map to 404
(`*_not_found`), 409 (conflicts such as `work_not_open`, `gate_blocked`,
`no_active_worker`), 422 (validation), 429 (`intake_rate_limited`) and 503 (worker driver
unavailable, verification unsupported or chat whose event failed).

Human-gated plans require a structured card choice or the report decision endpoint.
Chat text cannot decide them. A successful plan decision or request for changes may
return `work_status: "queued"` with `resumed: false`. The decision is saved and the
original worker session will resume when capacity permits.

## Data

The control process is the sole writer to one SQLite database (`SKEIN_DB`) in WAL
mode. See [storage boundaries and schema compatibility](data.md).

## Known limitations

- **One worker session per work item, one live session at a time**; a submitted revision
  continues in the same session and worktree.
- **Delivery depends on project configuration.** Approval records a verdict by default.
  With [integration enabled](delivery.md), approval can merge the tested revision.
  Releasing the integration tip requires separate confirmation.
- **One replica.** SQLite with WAL is the single write point by design.
- **No old-key compatibility**: a key that is not in `.env.example` is ignored.
- **Local workers are hygiene, not a sandbox.** Use `container` (or more) when isolation is
  required; see [configuration.md](configuration.md).
