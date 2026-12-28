# Extending Skein

The places a deployment can plug something in. Each has a small interface; the core does not
change.

| Extension point | Interface | Where | Selected by |
| --- | --- | --- | --- |
| Login / identity | `Authenticator` (`skein/auth.py`) | `skein/auth_providers/` or a `module:` plugin | `SKEIN_AUTH_PROVIDER=http`, `headers`, `module:<module>:<factory>`, `none` |
| Model gateway | `ChatModel` (`skein/llm/clients.py`) | `OpenAICompatModel`, `AnthropicCompatModel` | `SKEIN_MODEL_PROTOCOL` (default `openai`), `SKEIN_LLM_BASE`, `SKEIN_LLM_KEY`, `SKEIN_AGENT_MODEL` |
| Worker execution plane | `WorkerDriver` (`skein/agent/worker.py`) | `LocalWorktreeWorkerDriver`, `ContainerWorkerDriver`, `RemoteDaemonWorkerDriver` | `SKEIN_AGENT_WORKER=off\|local\|container\|daemon` |
| Coding agent | any CLI command | `SKEIN_AGENT_COMMAND` | JSON argv |
| Verification | any shell command | `SKEIN_AGENT_VERIFY` | string |
| Event input | `POST /internal/agent/events` with the master token | — | `source` + `external_id` idempotency, optional `SKEIN_INTAKE_RULES` |
| Edge execution | stateless daemon `python -m skein.agent.daemon` | `skein/agent/daemon.py` | node URL + bearer token + local repo flags |
| Watchdog brief | `watchdog_brief()` and findings API | `skein/agent/service.py` | `SKEIN_WATCHDOG=on`, optional `SKEIN_WATCHDOG_MODEL` |

## Login method

See [authentication.md](authentication.md) for the plugin protocol. A plugin implements
`async authenticate(request) -> Principal | None`; it may also expose `login_url`,
`logout_url`, `session_cookie`, `async logout(request)` and `async aclose()`. `Principal`
carries `sub`, `name`, `role` (`owner` / `admin` / `member`) and optional claims. The
built-in providers are the `http` session-verify client and trusted proxy `headers`.

## Model gateway

The Router calls one small interface:

```python
class ChatModel(Protocol):
    async def complete(self, model: str, messages: list[dict]) -> ChatResult: ...
```

The unified model access layer in `skein/llm/` has four layers: `profile.py` describes the
connection (`ModelProfile`, built from `SKEIN_MODEL_PROTOCOL`, `SKEIN_LLM_BASE`,
`SKEIN_LLM_KEY`, `SKEIN_AGENT_MODEL`, `SKEIN_LLM_MAX_TOKENS`, `SKEIN_LLM_EXTRA_BODY`);
`clients.py` adapts wire protocols (`OpenAICompatModel` for Chat Completions — the default —
and `AnthropicCompatModel` for Messages) behind `ChatModel`; `json_reply.py` owns structured
JSON completion with one empty-reply retry and one repair; `worker_env.py` projects the same
profile into the environment of worker coding agents (`SKEIN_MODEL_*` plus `OPENAI_*` or
`ANTHROPIC_*` names). `build_model_client(profile)` selects the adapter. To add a protocol,
implement `ChatModel` and extend the profile/factory; to replace the client entirely, pass
your own `SuperAgent(store, model_client=…)` in `build_agent` (`__main__.py`). Router token
usage is stored on `turns`.

## WorkerDriver

```python
class WorkerDriver(Protocol):
    async def start(self, session, work) -> None: ...
    async def resume(self, session, work, report, decision, note) -> None: ...
    async def steer(self, session, work, text) -> None: ...
    async def release(self, session, work, reason) -> None: ...
```

The driver receives plain snapshots and calls back into the core it was bound to
(`driver.bind(core)`):

- `await core.worker_report(session_id, kind="plan"|"progress"|"concern"|"proposal"|"blocker",
  summary=…, proposal=…)` — an upward report (progress is informational; plan/blocker need a
  decision);
- `await core.worker_submit(session_id, branch=…, head_sha=…, base_sha=…, changed_files=[…],
  verification={"state": "passed"|"failed"|"skipped", "command": …, "exit_code": …,
  "log_tail": …}, summary=…)` — a reviewable change; the core computes `scope_check`.

The core turns those callbacks into `report` / `submission` events and owns every status
transition; a driver never writes the database. A driver may also implement

- `async verify(session, work) -> {"state": "passed"|"failed"|"skipped", "command": …,
  "exit_code": …, "log_tail": …}` — re-run the verification command on a submitted
  session's existing workspace while its submission is pending. Without this method a
  `POST /internal/agent/works/{ref}/verify` call is refused with
  `worker_verify_not_supported` (HTTP 503).

A container or remote-worker backend implements the same methods and gives each session
a workspace. Three drivers ship: `LocalWorktreeWorkerDriver` (`agent/local_driver.py`),
`ContainerWorkerDriver` (`agent/container_driver.py`: bind-mounted worktree/home, default
network `none`, env allowlist) and `RemoteDaemonWorkerDriver` (`agent/remote_daemon_driver.py`)
with the stateless edge daemon (`agent/daemon.py`), which executes locally and returns the
recorded callbacks to the control plane over a per-node-token HTTP API. The daemon runs
with `python -m skein.agent.daemon --token … --repo … --worktrees … --agent-command …`.

## Coding agent behind the local driver

`SKEIN_AGENT_COMMAND` is a JSON argv. `{prompt}` in an argument is replaced with the task;
without it the task is appended as the last argument. The agent runs with the worktree as
its working directory, a per-session home directory (`HOME` / `USERPROFILE`) and an
operating-system-only environment plus the variable names listed in `SKEIN_AGENT_ENV`.

Two prompt shapes exist:

- `PLAN_ONLY` — investigate read-only and end the final message with one line
  `SKEIN_PLAN: {"summary": …, "analysis": …, "steps": […], "files": […], "risks": […],
  "verification": …}`. The driver resets the worktree afterwards, so a plan leaves no
  edits behind.
- `IMPLEMENT` — change the worktree and exit 0. The driver stages and commits whatever is
  dirty (so the agent may commit itself or not), then runs `SKEIN_AGENT_VERIFY` and submits.
  The agent does not push.

A non-zero exit is a failed worker run: the core closes open reports, marks the session
`failed`, returns the work to `open` and posts `worker_failed` with the failure count.

## Verification

`SKEIN_AGENT_VERIFY` is one shell command run in the worktree after the agent returns; exit
code 0 is `passed`, anything else `failed`, empty skips it. Its command, exit code and the
last 4000 characters of output are stored with the submission.

## Event input

External automation pushes events with the master token:

```http
POST /internal/agent/events
X-Skein-Token: <SKEIN_TOKEN>
{"source": "ci", "external_id": "run:42", "text": "main is red since #1234", "thread_key": "ci"}
```

`(source, external_id)` makes the call idempotent; when `external_id` is omitted one is
generated, so the call is not idempotent. `source='worker'` is reserved and refused. Use
`"kind": "trigger"` for external channels (default `message`). The event is stored in the
thread `(source, thread_key)` (default key `default`) and the actor is the caller's
principal label. `SKEIN_INTAKE_RULES` can mark sources `ignore`/`record`/`candidate`/
`process`; `SKEIN_INTAKE_RATE_LIMIT` bounds new events per source per minute (429
`intake_rate_limited`). A leading `/router` in the text forces Router routing even when the
conversation has active subscriptions.

An event that fails five Router turns becomes `failed` and posts one `notice` for the
Router. After fixing the cause, `POST /internal/agent/events/{id}/retry` (`work.operate`)
requeues it with a fresh attempt budget and supersedes the still-pending failure notice.

## Rules for a new extension

- New configuration keys go in `config.py`, `.env.example` and
  [configuration.md](configuration.md); the default must reproduce the previous behaviour.
- Don't add a role or permission check outside `access.py`; add a row to the matrix.
- Don't put a provider's host, cookie name or claim names in the core.
- Don't make the core require a new service to start; if one deployment needs it, it is an
  integration.
- Tests must pass without network access; fake the external service.
