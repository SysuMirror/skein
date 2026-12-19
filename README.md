# Skein

[English](README.md) | [简体中文](README.zh-CN.md)

[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

**Every agent change ships with a reviewable submission.**

Skein is a self-hosted **Super Agent control plane** for coding agents. A person is the
client; one persistent **Router** is the manager; **worker sessions** are the employees.
What the client says — a chat message, a filed work item, an event pushed by an integration
— becomes work. A worker investigates in its own git worktree, submits a plan first when
the work asks for one, then implements and submits a branch with the verification result
attached. A person approves, returns it for revision, or rejects it. **Nothing merges
itself**, and nothing is accepted without a person.

> **One Router, many isolated Workers.** One durable event stream and one decision ledger:
> chat, plans, submissions and failures all reach the same manager.

## What it is, and is not

| Skein is | Skein is not |
| --- | --- |
| A self-hosted, single-tenant control plane for coding agents | A multi-tenant SaaS or a hosted agent platform |
| One Router that turns requests and worker reports into decisions | An org chart of separate agents or a chat product |
| An orchestrator of workers in isolated git worktrees | A coding-agent harness, IDE, editor, or model |
| A review workbench with plans, submissions and evidence | An autonomous merge/deploy system |
| Model-agnostic through one OpenAI-compatible gateway | A model gateway or inference server |
| Bring-your-own identity through an external authenticator | A password store or login service |

## How it works

```text
person ◀── chat / decisions / review ──▶ Console
                                            │
                                  one event stream
                                            │
                                     Router (manager)
                                   plan · assign · answer
                                            │
                          dispatch ──▶ worker session (own worktree, own branch)
                                            │
                      plan report (wait) ──▶ implement ──▶ submission (verification)
                                            │
                     person: approve / request_changes / reject  (Skein never merges)
```

- **Router** — the one manager. Claims a batch of events (chat messages, worker reports,
  submissions, failures, filed work, system notices), replies and acts through a small
  action vocabulary; can look things up with read-only tools first.
- **Work** — the unit a person tracks (`W-XXXXXX`): acceptance criteria, scope, plan-first
  or direct, status `open → active → waiting → review → done / cancelled`.
- **Worker session** — one coding agent in an isolated git worktree and branch with its own
  home directory. It reports plans upward, submits changes, never talks to people and never
  merges.
- **Submission** — branch, head, changed files, the worker's note and the **verification**
  result. A person approves, returns it for revision (the same worker revises the same
  branch) or rejects.
- **Decision ledger** — every reply, action, tool call, decision and review, append-only.

See [docs/concepts.md](docs/concepts.md) for the full vocabulary.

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

**Then give it a model and a real worker**: set `SKEIN_LLM_BASE`, `SKEIN_LLM_KEY`,
`SKEIN_AGENT_MODEL`, `SKEIN_AGENT_WORKER=local`, `SKEIN_AGENT_REPO` and
`SKEIN_AGENT_COMMAND` (see [`.env.example`](.env.example)). Full walkthrough:
[docs/quickstart.md](docs/quickstart.md).

## Core concepts

| Concept | What it is |
| --- | --- |
| **Router** | The one persistent manager; one JSON turn over a batch of events. |
| **Event** | One idempotent row in the single stream: message, report, submission, failure, filed work, notice. |
| **Thread** | Conversation scope; the console uses one thread. |
| **Work** | The unit a person tracks (`W-XXXXXX`), with acceptance, scope and status. |
| **Session / Worker** | One worker's engagement with a work item: a coding agent in its own worktree and branch. |
| **Report** | An upward plan, concern, proposal or blocker waiting for a decision. |
| **Submission** | A branch with its verification result, waiting for a human. |
| **Decision ledger** | Append-only record of everything the Router and people did. |
| **Memory** | Durable scoped notes the Router remembers and recalls. |
| **Human gate** | People decide plans and review every submission. Skein never merges. |

## Architecture

```text
services/control     control plane (Python/FastAPI), one process, one SQLite database
  ├─ agent/          the Super Agent core: event stream, Router loop, store, worker driver
  ├─ api.py          health, metrics, session, /internal/agent/*, static console
  └─ auth_providers/ external identity: http session verify, trusted headers, plugin
services/console     console (Vue 3 + naive-ui): 对话 / 工作项 / 记忆 / 流水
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
| `SKEIN_DB` | The core's SQLite database (fresh-only schema) |
| `SKEIN_TOKEN` | The master token: machines for `/internal/*`; **not** a human login |
| `SKEIN_AUTH_*` | External identity: HTTP session verify, trusted proxy headers, or a plugin |
| `SKEIN_LLM_BASE`, `SKEIN_LLM_KEY`, `SKEIN_AGENT_MODEL` | The Router's model gateway and model |
| `SKEIN_AGENT_WORKER`, `SKEIN_AGENT_REPO`, `SKEIN_AGENT_COMMAND` | The local worktree worker driver and its coding-agent CLI |
| `SKEIN_AGENT_ENV`, `SKEIN_AGENT_VERIFY` | Variables forwarded to the agent by name; the verification command |

The annotated list is [`.env.example`](.env.example); the reference is
[docs/configuration.md](docs/configuration.md).

## Documentation

Start at [docs/README.md](docs/README.md). Good entry points:

- [docs/concepts.md](docs/concepts.md) — Router, Event, Thread, Work, Session, Report,
  Submission, Verification, Decision ledger, Memory
- [docs/quickstart.md](docs/quickstart.md) — compose demo, from source, a real worker, the
  HTTP API
- [docs/architecture.md](docs/architecture.md) — the parts and their boundaries
- [docs/console.md](docs/console.md) — the console pages and what each role sees
- [docs/status.md](docs/status.md) — implemented / roadmap
- [docs/authentication.md](docs/authentication.md) — external identity, roles, the
  permission matrix, HTTP/header/plugin authenticators
- [docs/deployment.md](docs/deployment.md) — install, upgrade, backup, self-checks
- [docs/configuration.md](docs/configuration.md) — every key
- [docs/extending.md](docs/extending.md) — authenticator, model gateway, worker driver,
  coding agent
- [ROADMAP.md](ROADMAP.md) — the public roadmap

English is authoritative; Chinese translations live in [docs/zh-CN/](docs/zh-CN/README.md).

## Status

Early public release (`0.1.0`). The Super Agent core is the control plane: one durable
event stream, one Router loop with read-only planning tools, plan-first work with
revisions, background worker runs, submission review with `request_changes`, an autonomy
budget, a local worktree worker driver, an HTTP API with a permission matrix and a console
built around it. The previous generation (tickets, connectors, node agents, the Forge
client) has been removed. Still roadmap: a container or remote worker driver, per-change
ephemeral verification, and multi-repo changes. See [docs/status.md](docs/status.md) and
[ROADMAP.md](ROADMAP.md).

## Security

Credentials live in one environment file outside the repository. Workers start from an
operating-system-only environment with their own home directory, so the control plane's
token is never inherited. Roles and permissions are enforced on every request from one
matrix. How to report a vulnerability: [SECURITY.md](SECURITY.md).

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) covers the development loop, tests (which must pass
without network access), commits and the `develop → main` release flow. Questions and ideas:
[SUPPORT.md](SUPPORT.md). This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md).

## License

[Apache-2.0](LICENSE).
