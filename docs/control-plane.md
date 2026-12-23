# Control plane (`services/control`)

One process, one SQLite database, one Router loop. It knows nothing about a particular
deployment: no site names, no identity provider's domain, no repository host — those come
in through providers and configuration.

## Modules

| Module | Responsibility |
| --- | --- |
| `__main__.py` | `python -m skein [serve\|version]`: builds the core from configuration (`build_agent`) and runs uvicorn |
| `config.py` | Every environment key, read in one place; validation for auth and workers |
| `api.py` | The FastAPI app: `/health/live`, `/health/ready`, `/metrics`, `/api/session`, `/api/session/logout`, `/internal/logs`, the mounted agent router, the static console and the lifespan that runs the core |
| `access.py` | The permission matrix: roles, permissions, `HUMAN_ONLY`, machine vs person |
| `auth.py`, `auth_middleware.py`, `auth_providers/` | Request authentication: master token or external provider; role mapping |
| `schemas.py` | `StrictModel`: request bodies reject unknown fields with 422 |
| `middlewares.py` | Pure ASGI middleware: request body limit (413) and same-site cookie guard |
| `background.py` | `TaskSupervisor`: background loops cancelled and awaited at shutdown |
| `logbuf.py` | In-process log ring and optional JSON line format |
| `metrics.py` | Prometheus text counts rendered from the store snapshot |
| `llm.py` | One OpenAI-compatible model client and JSON extraction |
| `agent/` | The Super Agent core (see [architecture.md](architecture.md)): `models.py`, `store.py`, `context.py`, `prompts.py`, `router.py`, `worker.py`, `local_driver.py`, `service.py`, `api.py` |
| `agent.local_driver.py` | `LocalWorktreeWorkerDriver`: isolated worktree + home per session, coding-agent command, commit + verification, cleanup |

## Routes

`require(...)` in the table is the permission the route declares (see
[authentication.md](authentication.md)); “signed-in” means a person, never the machine
token.

| Method | Path | Requires | Purpose |
| --- | --- | --- | --- |
| GET | `/health/live`, `/health/ready` | — | Liveness; the store answers |
| GET | `/metrics` | — | Prometheus counts (works, sessions, reports, submissions, events, turns, uptime) |
| GET | `/api/session` | — | Configured provider and login/logout URLs; with a session, the user and permissions |
| POST | `/api/session/logout` | — | Revoke the upstream session and return the logout URL |
| GET | `/internal/logs` | `read` | Recent log records (`limit`, `level`, `component`) |
| GET | `/internal/agent/state` | `read` | Loop and worker state: running, driver, model, pending/failed events, workers, open reports, work counts |
| GET | `/internal/agent/events` | `read` | Newest events |
| POST | `/internal/agent/events/{event_id}/retry` | `work.operate` | Return a permanently failed event to the queue with attempts reset; its still-pending failure notice is marked `ignored`; 404 unknown, 409 unless the event is `failed` |
| GET | `/internal/agent/decisions` | `read` | Newest decisions, or one work's timeline (`?work=W-…`) |
| POST | `/internal/agent/events` | `work.file` | Put a message on the Router's inbox (idempotent per `source` + `external_id`; `source='worker'` is refused) |
| POST | `/internal/agent/chat` | `agent.chat` (signed-in) | Talk to the Router; waits up to 120 s for its reply, then answers 503 `router_reply_timeout` while the reply still lands in the thread; an event that used up its attempts answers 503 `router_turn_failed` |
| GET | `/internal/agent/threads` | `read` | Recent threads with message counts |
| GET | `/internal/agent/threads/{id}/messages` | `read` | One thread's conversation |
| GET | `/internal/agent/works` | `read` | Work items, newest first (`?status=`, `?limit=`) |
| POST | `/internal/agent/works` | `work.file` | File a work item directly, plan-first unless `plan_first=false`; the caller is the actor |
| GET | `/internal/agent/works/{ref}` | `read` | Work item with its sessions, reports, latest submission and decision ledger |
| POST | `/internal/agent/works/{ref}/dispatch` | `work.operate` | Start a worker session (409 unless the work is `open`) |
| POST | `/internal/agent/works/{ref}/steer` | `work.operate` | Instruct a running worker (409 `no_active_worker` / `worker_busy`) |
| POST | `/internal/agent/works/{ref}/cancel` | `work.operate` | Cancel the work and stop its run; closes open reports and the pending submission |
| POST | `/internal/agent/works/{ref}/verify` | `work.operate` | Re-run the verification command in the pending submission's worktree; the fresh result is stored as `verification.rerun` and recorded as a `verify` decision (409 unless the work is in `review`, 503 if the driver cannot verify) |
| POST | `/internal/agent/works/{ref}/review` | `work.review` (signed-in) | Review a submission (`approve` / `reject`, or `request_changes` with a required note: submission `revising`, work and session back to `active`, the same worker is steered with the note to resubmit on the same branch) |
| GET | `/internal/agent/reports` | `read` | Open worker reports and plans waiting for a decision |
| POST | `/internal/agent/reports/{id}/decision` | `work.review` (signed-in) | Decide an open report (`approve` / `reject` / `request_changes`, the latter for plans only) |
| GET, POST | `/internal/agent/memories` | `read` / `memory.manage` | Recall or remember durable Router memories |
| DELETE | `/internal/agent/memories/{id}` | `memory.manage` | Forget one memory |
| GET | `/console/` | — | The static console (built into `services/console/dist`) |

Every JSON request body rejects unknown fields with 422. Domain errors map to 404
(`*_not_found`), 409 (conflicts such as `worker_busy`, `work_not_open`), 422 (validation) and 503 (worker driver not configured). The
HTTP surface is described in [architecture.md](architecture.md) and
[console.md](console.md).

## Data

One SQLite database (`SKEIN_DB`), WAL mode, written only by this process: `threads`,
`events`, `works`, `sessions`, `reports`, `submissions`, `messages`, `decisions`, `turns`,
`memories` and `agent_meta`. See [data.md](data.md): the schema is one fresh baseline
(`SCHEMA_VERSION = 3`), and a database file written by another release is refused; there
are no in-place upgrades — discard the old data directory.

## Known limitations

- **Local workers are hygiene, not a sandbox.** The coding agent runs as the control
  process's user with an OS-only environment and its own home directory, but can read what
  that user can read. Use only trusted repositories; a container backend would implement
  the same `WorkerDriver`.
- **One worker per work item, one session live at a time**; a submitted revision continues
  in the same session and worktree.
- **No automatic merge**: approval records the verdict and releases the worktree; the
  branch stays for a person to merge.
- **One replica.** SQLite with WAL is the single write point by design.
- **No old-key compatibility**: a key that is not in `.env.example` is ignored.
