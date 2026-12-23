# Quickstart

Three ways in, shortest first. All of them end with a person talking to the Router, a
work item, a worker's change and a human decision. There is no built-in login; every path
uses an external authenticator (the compose demo and local dev include a mock one).

## A. See it run (docker compose)

```bash
git clone https://github.com/OWNER/skein.git && cd skein
docker compose up --build
```

That starts the control plane with the console at <http://localhost:7800/console/> and a
mock identity provider at <http://localhost:13099/login>. Open the console, click
“使用外部账号登录”, pick a mock user (管理员 / 普通成员 / 外部用户), and you are in.

With no model gateway the Router reports that it is not configured; to let it answer, pass
`SKEIN_LLM_BASE`, `SKEIN_LLM_KEY` and `SKEIN_AGENT_MODEL` in the environment when you run
`docker compose up`. The demo credentials are public; see
[deploy/docker/README.md](../deploy/docker/README.md) before reusing anything from it.

## B. Run it from source

Requirements: Python 3.10+ and Node 22+.

```bash
make install          # control plane, editable, with dev extras
make build-console    # vue-tsc + vite → services/console/dist
services/control/dev.sh   # starts the mock external SSO on :13099 and the control plane on :7800
```

Export `SKEIN_LLM_BASE`, `SKEIN_LLM_KEY` and `SKEIN_AGENT_MODEL` before `dev.sh` to give
the Router a model. Open <http://localhost:7800/console/>, click “使用外部账号登录”, pick
管理员, and you land in 对话. From there:

- **对话** — conversation list on the left (new/rename/archive, todo badges); talk to the
  Router in the main pane with async replies and attached project-session chips; the right
  rail shows core state, todos waiting for you and the newest work items.
- **工作项** — file a work item (acceptance lines, scope, plan-first, optional project
  session), filter by status or project session, dispatch (queue when at the concurrency
  limit), steer, decide plans, review submissions (verification rerun, scope/override
  gates), cancel.
- **记忆** — see, add, pin, edit and forget what the Router remembers across global,
  project-session and work scopes.
- **流水** — the event stream, decision ledger and Watchdog findings.

For the console with hot reload, run `services/control/dev.sh` and in another terminal
`cd services/console && npm run dev` (vite serves <http://localhost:5173/console/> and
proxies `/internal`, `/api` and `/health` to :7800).

## C. Run a real worker

Workers execute through the local worktree driver on the control host. It needs a git
repository and a coding-agent CLI installed; each session gets its own worktree and home
directory, and the agent only sees the environment variables you forward by name.

```bash
# 1. a git repository the workers may change, on the branch you want to start from
git clone /path/to/repo /srv/repos/app

# 2. configuration (add to /etc/skein/env or export before dev.sh)
SKEIN_AGENT_WORKER=local
SKEIN_AGENT_REPO=/srv/repos/app
SKEIN_AGENT_COMMAND='["claude","-p","{prompt}","--permission-mode","acceptEdits","--allowedTools","Bash,Edit,Write,Read,Glob,Grep"]'
SKEIN_AGENT_ENV=ANTHROPIC_BASE_URL,ANTHROPIC_AUTH_TOKEN
SKEIN_AGENT_VERIFY="python -m pytest -q"
```

`SKEIN_AGENT_COMMAND` is any CLI: `{prompt}` is replaced by the task. A plan-first work item
makes the agent stop at `SKEIN_PLAN: {...}` without editing; after approval (or a return for
revision) the same session and worktree implements and submits a change with the
verification result and scope check attached. Nothing is pushed and nothing is merged.
For stronger isolation set `SKEIN_AGENT_WORKER=container` plus
`SKEIN_AGENT_CONTAINER_IMAGE=…` (the worktree and session home are bind-mounted into an
ephemeral container, network `none` by default), or `SKEIN_AGENT_WORKER=daemon` with
`SKEIN_AGENT_DAEMON_URL` / `SKEIN_AGENT_DAEMON_TOKEN` pointing at an edge daemon started
with `python -m skein.agent.daemon --token … --repo … --worktrees … --agent-command …`.

Now restart the control plane, then in **工作项**:

1. **新建工作项** — "Fix the off-by-one in the pagination helper", add acceptance lines,
   keep 先出方案 (plan-first) on, and save.
2. **派工** — a worker session starts and reports a plan; decide it (批准方案 / 退回修改 /
   拒绝).
3. The worker implements; the submission appears with branch, head, changed files, the
   verification result and the worker's note.
4. **通过验收** — the work is done and the worktree is released; the branch
   `agent/W-XXXXXX-…` stays in the repository for you to merge. **退回修改** sends it back
   to the same worker with your note.

Requirements, defaults and the safety boundaries are in
[configuration.md](configuration.md) and [control-plane.md](control-plane.md).

## D. Drive it over HTTP

The master token (`SKEIN_TOKEN`) is for machines: it can read everything and file work and
events, but not review, decide plans or talk to the Router (those are signed-in people).

```bash
B=http://127.0.0.1:7800
T="X-Skein-Token: $SKEIN_TOKEN"

# put a message on the Router's inbox (idempotent per source + external_id)
curl -s -X POST $B/internal/agent/events -H "$T" -H 'Content-Type: application/json' \
  -d '{"source":"ci","external_id":"run:42","text":"main is red since #1234"}'

# file a work item directly (plan-first unless plan_first=false)
curl -s -X POST $B/internal/agent/works -H "$T" -H 'Content-Type: application/json' \
  -d '{"title":"Add a health check","summary":"GET /healthz returns ok","acceptance":["returns 200"]}'

# read state, work items, reports, the ledger
curl -s $B/internal/agent/state -H "$T"
curl -s $B/internal/agent/works -H "$T"
curl -s $B/internal/agent/reports -H "$T"
curl -s $B/internal/agent/decisions -H "$T"
```

The full route table is in [control-plane.md](control-plane.md).

## Where to go next

| You want to… | Read |
| --- | --- |
| Learn the vocabulary first | [concepts.md](concepts.md) |
| Understand the pieces and their boundaries | [architecture.md](architecture.md) |
| Know what is implemented | [status.md](status.md) |
| Connect your own identity system | [authentication.md](authentication.md) |
| Deploy for real (systemd, docker, a reverse proxy) | [deployment.md](deployment.md) |
| Know what every switch does | [configuration.md](configuration.md) |
| Add an authenticator, model gateway or worker driver | [extending.md](extending.md) |
| Work on the console | [console.md](console.md) |
| See the roadmap | [../ROADMAP.md](../ROADMAP.md) |
