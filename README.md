# Skein

[English](README.md) | [简体中文](README.zh-CN.md)

[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

**Every agent change ships with a reviewable submission.**

Skein is a self-hosted **Super Agent control plane** for coding agents. A person is the
client; one persistent **Router** is the manager; **worker sessions** are the employees.
People talk to the Router in conversations, the Router routes work into project sessions,
and workers report plans, progress, blockers and submissions back through the same manager.
A person approves, returns for revision, or rejects every submission. **Nothing merges
itself**, and nothing is accepted without a person.

> **One Router, three session layers.** Conversations (person ↔ Router) attach to project
> sessions (Router ↔ Workers), each tracking works and worker sessions. One durable event
> stream and one decision ledger.

## What it is, and is not

| Skein is | Skein is not |
| --- | --- |
| A self-hosted, single-tenant control plane for coding agents | A multi-tenant SaaS or a hosted agent platform |
| One Router that turns requests and worker reports into decisions | An org chart of separate agents or a chat product |
| An orchestrator of workers in isolated worktrees, containers or edge daemons | A coding-agent harness, IDE, editor, or model |
| A proactive workbench: todos, todos badges and Pulse reminders | A notification spammer; it stays quiet unless a person must act |
| A review workbench with plans, submissions, verification, scope and override gates | An autonomous merge/deploy system |
| Model-agnostic through one OpenAI-compatible gateway | A model gateway or inference server |
| Bring-your-own identity through an external authenticator | A password store or login service |

## How it works

```text
person ◀── conversations / todos / review ──▶ Console
                                                 │
                                        one event stream (routing precedence:
                                        to_router → subscriptions → Router)
                                                 │
                                         Router (one manager)
                              conversations ↔ project sessions (many-to-many)
                                                 │
                                                 ▼
                                        work item (W-XXXXXX)
                                                 │
                          worker session (local worktree · container · daemon)
                                                 │
                    reports: plan / progress / concern / proposal / blocker
                                                 │
                    submission + verification + scope_check ──▶ person gate
                                                 │
                     approve / request_changes / reject  (optional preview and delivery)
```

- **Conversations** — the person ↔ Router chat; multiple conversations, each attachable to
  several project sessions. Async messages (`202`), rolling summaries, `/router` override.
- **Project sessions** — `S-XXXXXX` boundaries for a project's works, session memory and
  subscriptions; merge and split are supported.
- **Router** — one persistent manager claiming batches of events (including deterministic
  Pulse ticks), replying and acting through a small action vocabulary; read-only
  `search` / `inspect` / `recall` tools for bounded context.
- **Work** — the unit a person tracks (`W-XXXXXX`): acceptance, scope, plan-first or
  direct, status `open → queued → active → waiting → review → done / cancelled`.
- **Subscriptions and full-duplex steering** — follow-ups in a subscribed conversation go
  straight into the worker's inbox; steer instructions queue (`202`) and merge at the next
  run boundary instead of failing with `worker_busy`.
- **Proactive feedback** — Worker reports, failed runs and overdue items become
  cross-conversation todos; Pulse enqueues at most one reminder tick per conversation with
  cooldown and ledger deduplication.
- **Gates** — verification (with rerun), file `scope_check`, and an explicit override path
  (`override: true` + note, recorded as `gate_overrides`) when verification failed or scope
  was violated. By default approval records the verdict only.
- **Memory** — durable notes scoped `global` / `session` / `work`, pinned-first, exact
  deduplication, soft caps, session-only worker briefs.
- **Execution drivers** — `local` worktree, `container` (ephemeral OCI container, network
  `none` by default), or `daemon` (stateless edge node with per-node bearer token).
- **Intake** — idempotent events, `SKEIN_INTAKE_RULES` Fast-Path filter, per-source rate
  limit, and secret redaction before storage/context/memory.
- **Watchdog** — optional deterministic liveness/anomaly findings plus optional model brief,
  shown in the activity page.

See [docs/concepts.md](docs/concepts.md) for the full vocabulary and
[docs/DESIGN.md](DESIGN.md) (Chinese) for the rebuild design.

## Try it in five minutes

**See the console with a mock identity provider** (no model key needed to sign in):

```bash
git clone https://github.com/OWNER/skein.git && cd skein
docker compose up --build
# console: http://localhost:7800/console/   login: click through the mock SSO
```

**Or run it from source** (Python 3.10+, Node 22+):

```bash
make install && make build-console
services/control/dev.sh           # mock external SSO + control plane, console at :7800/console/
```

**Then give it a model and a worker**: set `SKEIN_LLM_BASE`, `SKEIN_LLM_KEY`,
`SKEIN_AGENT_MODEL`, `SKEIN_AGENT_WORKER=local`, `SKEIN_AGENT_REPO` and
`SKEIN_AGENT_COMMAND` (or choose `container` / `daemon`; see [`.env.example`](.env.example)).
Full walkthrough: [docs/quickstart.md](docs/quickstart.md).

## Core concepts

| Concept | What it is |
| --- | --- |
| **Router** | The one persistent manager; one JSON turn over a batch of events. |
| **Event** | One idempotent row in the single stream: message, trigger, report, submission, failure, filed work, notice, tick. |
| **Conversation (Thread)** | Person ↔ Router chat, attachable to several project sessions. |
| **Project session** | Router ↔ Workers boundary (`S-XXXXXX`) owning works, session memory and subscriptions. |
| **Work** | The unit a person tracks (`W-XXXXXX`), with acceptance, scope and status. |
| **Worker session** | One live worker per work item in its own workspace and branch. |
| **Report** | An upward plan, progress, concern, proposal or blocker. |
| **Submission** | A branch with verification and scope check waiting for a human. |
| **Decision ledger** | Append-only record of everything the Router and people did. |
| **Memory** | Durable notes scoped global / project session / work. |
| **Human gate** | People decide plans and review every submission. See [optional delivery](docs/delivery.md) for previews, integration and release. |

## Architecture

```text
services/control     control plane (Python/FastAPI), one process, one SQLite database
  ├─ agent/          the Super Agent core: event stream, Router loop, store, worker drivers, daemon
  ├─ api.py          health, metrics, session, /internal/agent/*, static console
  └─ auth_providers/ external identity: http session verify, trusted headers, plugin
services/console     console (Vue 3 + naive-ui): 对话 / 工作项 / 记忆 / 流水 / 这是什么
deploy/              systemd unit, installer, backup/restore, nginx template, docker demo
docs/                operator and design docs (English; translations in docs/zh-CN)
```

Three sources of truth: the Super Agent store (SQLite), the repository the workers change
(branches), and the decision ledger inside the store. Read
[docs/architecture.md](docs/architecture.md) before changing how they fit together.

## Configuration overview

Every switch is optional; with none set, machines can still authenticate with the master
token but nobody can sign in. Configure an external authenticator to open the console. The
ones most deployments touch:

| Key | What for |
| --- | --- |
| `SKEIN_DB` | The core's SQLite database (fresh-only schema v1) |
| `SKEIN_TOKEN` | The master token: machines for `/internal/*`; **not** a human login |
| `SKEIN_AUTH_*` | External identity: HTTP session verify, trusted proxy headers, or a plugin |
| `SKEIN_LLM_BASE`, `SKEIN_LLM_KEY`, `SKEIN_AGENT_MODEL` | The Router's model gateway and model |
| `SKEIN_AGENT_WORKER`, `SKEIN_AGENT_REPO`, `SKEIN_AGENT_COMMAND` | Worker driver (`off`/`local`/`container`/`daemon`) and coding-agent CLI |
| `SKEIN_AGENT_ENV`, `SKEIN_AGENT_VERIFY` | Variables forwarded to the agent by name; the verification command |
| `SKEIN_AGENT_MAX_CONCURRENT`, `SKEIN_PULSE_INTERVAL`, `SKEIN_WATCHDOG` | Concurrency/queueing, Pulse reminders, Watchdog checks |
| `SKEIN_INTAKE_RULES`, `SKEIN_INTAKE_RATE_LIMIT` | Event intake filtering and per-source rate limit |

The annotated list is [`.env.example`](.env.example); the reference is
[docs/configuration.md](docs/configuration.md).

## Documentation

Start at [docs/README.md](docs/README.md). Good entry points:

- [docs/concepts.md](docs/concepts.md) — Router, conversations, project sessions, works, worker sessions, reports, submissions, memory
- [docs/quickstart.md](docs/quickstart.md) — compose demo, from source, a real worker, the HTTP API
- [docs/architecture.md](docs/architecture.md) — the parts and their boundaries
- [docs/console.md](docs/console.md) — the console pages and what each role sees
- [docs/status.md](docs/status.md) — implemented / roadmap
- [docs/authentication.md](docs/authentication.md) — external identity, roles, the permission matrix
- [docs/deployment.md](docs/deployment.md) — install, upgrade, backup, self-checks
- [docs/configuration.md](docs/configuration.md) — every key
- [docs/extending.md](docs/extending.md) — authenticator, model gateway, worker driver, daemon
- [ROADMAP.md](ROADMAP.md) — the public roadmap

English is authoritative; Chinese translations live in [docs/zh-CN/](docs/zh-CN/README.md).

## Status

Version `2.0.0` is the rebuilt control plane: three session layers, asynchronous
conversations, subscriptions and queued steering, proactive feedback and todos, concurrency
queueing, verification/scope gates with overrides, scoped pinned memory, rolling summaries,
local/container/daemon drivers, intake filtering/rate limits, redaction, Watchdog findings,
and a console rebuilt around conversations. Still roadmap: English-first console copy and a
standalone Router evaluation runner. See [docs/status.md](docs/status.md) and
[ROADMAP.md](ROADMAP.md).

## Security

Credentials live in one environment file outside the repository. Workers start from an
operating-system-only environment (local) or only the variables forwarded by name (container
/ daemon) with their own home directory, so the control plane's token is never inherited.
Roles and permissions are enforced on every request from one matrix. How to report a
vulnerability: [SECURITY.md](SECURITY.md).

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) covers the development loop, tests (which must pass
without network access), commits and the `develop → main` release flow. Questions and ideas:
[SUPPORT.md](SUPPORT.md). This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md).

## License

[Apache-2.0](LICENSE).
