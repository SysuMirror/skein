# Status

> Every claim on this page maps to code or a test. If a row says **roadmap**, it is not
> implemented. This page is the source of truth for the README status table.

## How to read this page

- **Implemented** — code exists and is exercised by a test in this repository.
- **Roadmap** — not implemented. See [../ROADMAP.md](../ROADMAP.md).

The control plane's test suite is the authority. It runs offline; external services are
faked. If you find a claim here that the code does not satisfy, that is a bug in this page.

## Super Agent core

| Capability | Status | Where |
|---|---|---|
| Event stream and one Router loop | Implemented | One idempotent `events` table (`message`, `report`, `submission`, `worker_failed`, `work_filed`, `notice`); one turn claims a batch (≤ 8) and returns one JSON envelope (`replies` + `actions`); replies and actions land in one `decisions` ledger; empty replies retried once, non-JSON prose repaired once, failures requeued with backoff; the context bundle bounds event text and payloads and drops the oldest works first when shrinking (`agent/router.py`, `agent/context.py`, `agent/prompts.py`, `agent/store.py`; `tests/test_agent_core.py`) |
| Event failure escalation and retry | Implemented | A failed turn backs off; after five failed attempts the event becomes `failed`, one `notice` asks the Router to explain it to the client, `event_failed` is recorded (system notices keep retrying instead of nesting notices); `POST /internal/agent/events/{id}/retry` (`work.operate`) requeues it with attempts reset and marks its pending failure notice `ignored`; HTTP chat answers 503 `router_turn_failed` for a failed event; `state` reports `failed_events` and `/metrics` exports `skein_events_failed` (`agent/router.py`, `agent/store.py`, `agent/service.py`, `agent/api.py`; `tests/test_agent_core.py`, `tests/test_agent_core_api.py`) |
| Read-only planning tools | Implemented | `search`, `inspect` and `recall` run before replying or acting and are fed back for up to two rounds; every call and result is in the ledger (`agent/router.py`, `agent/context.py`, `agent/service.py`; `tests/test_agent_core.py`) |
| Plan-first work and revisions | Implemented | `plan_first` work waits on a `kind='plan'` report; approve resumes the worker, reject cancels without implementing, `request_changes` (note required) marks the plan `revising` and asks the same worker for a new plan (`agent/service.py`; `tests/test_agent_core.py`) |
| Submission review | Implemented | `approve` marks the work `done`, `reject` cancels, `request_changes` (note required) marks the submission `revising` and steers the same worker to resubmit on the same branch; approval never merges (`agent/service.py`, `agent/api.py`; `tests/test_agent_core.py`, `tests/test_agent_core_api.py`) |
| Verification rerun | Implemented | `POST /internal/agent/works/{ref}/verify` (`work.operate`) re-runs the verification command in the pending submission's worktree; the fresh state, command, exit code, log tail, actor and time are stored beside the node report as `verification.rerun` and recorded as a `verify` decision; the original report is untouched (`agent/service.py`, `agent/local_driver.py`, `agent/api.py`; `tests/test_agent_core.py`, `tests/test_agent_core_api.py`) |
| Background worker runs | Implemented | Dispatch, plan decisions, returned submissions and steer start tracked tasks; outcomes return as `report` / `submission` events; a failed run closes open reports, marks the session `failed`, returns the work to `open` and posts `worker_failed` with the consecutive failure count; `cancel_work` stops a run without counting a failure (`agent/service.py`; `tests/test_agent_core.py`) |
| Autonomy budget | Implemented | One client request pays for at most six Router-initiated worker launches; past it the core refuses with `autonomy_budget_exhausted`, posts one `notice` and starts nothing until the client writes again (`agent/service.py`, `agent/models.py`; `tests/test_agent_core.py`) |
| Startup recovery | Implemented | `recover()` requeues events claimed by an interrupted turn and reports sessions lost to a restart (`agent/service.py`, `agent/store.py`; `tests/test_agent_core.py`, `tests/test_agent_core_api.py`) |
| Local worktree worker driver | Implemented (`SKEIN_AGENT_WORKER=local`) | Per-session git worktree and home, coding-agent command, `SKEIN_PLAN:` parsing, commit + verification, `verify` rerun in the existing worktree, workspace state file for cross-restart resume, process-tree termination, OS-only environment with `SKEIN_AGENT_ENV` pass-through (`agent/local_driver.py`; `tests/test_agent_core.py`) |
| Agent store | Implemented | Standalone SQLite, fresh-only schema v3 (`SCHEMA_VERSION = 3`, another release's file is refused), partial unique indexes for one live session / one open plan / one pending submission per work, idempotent events (`agent/store.py`; `tests/test_agent_core.py`) |
| HTTP API and permissions | Implemented | `/internal/agent/*` behind `require(...)` from `access.py` (member: read + work.file; admin/owner: work.operate, work.review, agent.chat, memory.manage; review and chat are signed-in only) (`api.py`, `agent/api.py`, `access.py`; `tests/test_agent_core_api.py`, `tests/test_access.py`, `tests/test_auth.py`) |
| Durable memory | Implemented | Scoped `global` / `thread` / `work` notes; Router `remember` / `recall`, HTTP list/recall/add/forget (`agent/store.py`, `agent/api.py`; `tests/test_agent_core.py`, `tests/test_agent_core_api.py`) |
| Console workbench | Implemented | 对话 / 工作项 / 记忆 / 流水 / 这是什么 under `/console/` (`services/console/src/`; exercised in the browser against a live core) |
| Health, metrics, logs | Implemented | `/health/live`, `/health/ready`, `/metrics` counts from the store snapshot, `/internal/logs` ring (`api.py`, `metrics.py`, `logbuf.py`; `tests/test_agent_core_api.py`) |
| External authentication | Implemented | `http` session-verify API, trusted `headers`, `module:` plugin; roles owner / admin / member (`auth.py`, `auth_middleware.py`, `auth_providers/`; `tests/test_auth.py`) |
| Remote worker adapter | Roadmap | The only `WorkerDriver` is `local`; a container or remote-worker adapter is future work |
| Automatic merge or deploy | Not planned | A person reviews and merges; Skein never merges |
