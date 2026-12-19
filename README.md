# Skein

[English](README.md) | [简体中文](README.zh-CN.md)

[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

**Every agent change ships with a reviewable delivery.**

Skein is a self-hosted control plane for coding agents. Any event — a chat message, an issue,
a monitoring alert — can become a ticket. A worker fixes it in an isolated worktree and
pushes a branch. The control plane verifies the change and attaches a **receipt** — the
command, exit code, log tail and head SHA — and opens a draft pull request with the branch,
commits and diffstat. A human approves or rejects it. Nothing merges itself.

Skein does not assume a particular source. A forum, a chat, an issue tracker, a CI job and a
monitoring alert are all connected through a small **connector**; the core only sees a source
label, an idempotent external id, a thread key and text. The same control plane works for a
community forum, a GitHub-only team, or an internal monitoring system.

> **One Router, many isolated Workers.** Skein's Router (`off` / `rules` / `model`) sits
> beside the ticket chain; unified Thread write bindings route follow-ups to the same
> worker, and observation bindings let a ticket watch other Threads. See
> [ROADMAP.md](ROADMAP.md) for what comes next.

## What it is, and is not

| Skein is | Skein is not |
| --- | --- |
| A self-hosted, single-tenant control plane for coding agents | A multi-tenant SaaS or a hosted agent platform |
| A source-agnostic intake and routing layer | A general workflow builder, RPA tool, or cron runner |
| An orchestrator of isolated workers over git worktrees | A coding-agent harness, IDE, editor, or model |
| A delivery layer with evidence, draft PRs, and a human gate | An autonomous merge/deploy system |
| Model-agnostic through one LLM gateway | A model gateway or inference server |
| Connector-friendly: bring your own source | Tied to one forum, chat, or issue tracker |

## How it works

```text
Source → Connector → Trigger → Thread → Ticket → Worker → Verification → Receipt → Human
```

- **Source** — where the event came from: a forum, chat, issue tracker, CI, monitoring,
  email. A source is a policy label, not a process.
- **Connector** — a small adapter with its own scoped key. It verifies the source, normalizes
  the event, and submits it. It has no repository write access and no control-plane token.
- **Trigger** — one idempotent event: `source` + `external_id`, plus `thread_key` when
  available. Admission decides whether to ignore, record or process it into a ticket; with
  `SKEIN_ROUTER_INTAKE=1` new-Thread events can wait for a batched Router model decision.
- **Thread** — the conversation identity: a post, a pull request, a chat thread.
- **Ticket** — the unit of work a person tracks: provenance, status, delivery.
- **Worker** — one isolated coding-agent session on a node: one repository, one worktree,
  one branch. It never talks to the end user and never merges.
- **Verification / Receipt** — the control plane runs the repository's checks and records the
  command, exit code, log tail and head SHA. Later versions add a preview URL and a sandbox
  attestation, but only when they are real.
- **Human** — approves or rejects. Skein never merges.

See [docs/concepts.md](docs/concepts.md) for the full model and
[docs/connectors.md](docs/connectors.md) for how to connect a source.

## Try it in five minutes

**Watch the whole loop**, with a mock coding agent and no model key:

```bash
git clone https://github.com/OWNER/skein.git && cd skein
docker compose up --build
# console: http://localhost:7800/console/   login: click through the mock SSO
docker compose logs -f demo                  # a ticket going through the whole pipeline
```

**Or run it from source** (Python 3.10+, Node 22+):

```bash
make install && make build-console
node deploy/dev/mock-auth.mjs &   # fake external SSO
services/control/dev.sh           # console: http://127.0.0.1:7800/console/
```

**Then connect a real node** — a machine with a coding agent (Claude Code by default) and a
clone of your repository — and do one for real:

```bash
bash deploy/pod/setup.sh                  # on the node: checks, ~/repos, a starting env file
bash deploy/pod/install-supervisor.sh     # keep the node agent running
```

Full walkthrough: [docs/quickstart.md](docs/quickstart.md). Node details:
[deploy/pod/README.md](deploy/pod/README.md).

## Connect your source

A connector is any program that can POST JSON with its own credential. The reference path is
the public API ([docs/connectors.md](docs/connectors.md)); the first connector examples are a
generic signed webhook, GitHub, chat, monitoring and a community forum. A forum is **one**
example, not the default.

```bash
skein connector issue --name community-bot --purpose "turns community posts into tickets"
curl -s -X POST $SKEIN_URL/api/v1/triggers \
  -H "Authorization: Bearer $SKEIN_CONNECTOR_KEY" -H "Content-Type: application/json" \
  -d '{"title":"Cannot upload avatars","source":"community","external_id":"post:42","mentioned":true}'
```

Each connector has its own scoped credential, separate from the control-plane token. See
[docs/connectors.md](docs/connectors.md) and the
[deployment profiles](docs/deployment-profiles/README.md).

## Core concepts

| Concept | What it is |
| --- | --- |
| **Source** | A label for where an event came from, plus its trust policy. Not a process. |
| **Connector** | A small adapter with its own key that verifies, normalizes and submits events. |
| **Trigger** | One idempotent event. It may be ignored, recorded, or turned into a ticket. |
| **Thread** | The conversation identity that groups triggers and tickets. |
| **Ticket** | The work a person tracks (`staged → assigned → running → review → done / rejected`). |
| **Repo target** | A repository a node serves: forge slug, base branch and local clone. |
| **Node** | A machine that dials out to the control plane and runs workers. No inbound port required. |
| **Worker** | One isolated coding-agent session: one repo, one worktree, one branch. |
| **Verification / Receipt** | The control-plane-run checks and the evidence attached to a change. |
| **Human review** | Approve or reject. Skein never merges. |

## Architecture

```text
services/control     control plane (Python/FastAPI, one process, the only writer)
  ├─ intake, triggers, tickets, threads, audit   SQLite + content-addressed blobs
  ├─ node channel (WebSocket)                    nodes dial in; dispatch, progress, results
  ├─ /api/v1 (connectors), /internal (console)   both authenticated, never interchangeable
  └─ console served at /console/
services/console     console (Vue 3 + naive-ui)
services/node-agent  node agent (Node): reverse channel, worktree isolation, agent sessions
deploy/              systemd units, node installer, docker images, nginx template
docs/                operator and design docs (English; translations in docs/zh-CN)
```

Three sources of truth, never merged: the domain store (SQLite), the session store
(transcripts as content-addressed files), and the code (branches on your code host). Read
[docs/architecture.md](docs/architecture.md) before changing how they fit together.

## Configuration overview

Every switch is optional; with none set, machines can still authenticate but no human can
sign in. Configure an external authenticator to open the console. The ones most deployments
touch:

| Key | What for |
| --- | --- |
| `SKEIN_TOKEN` | The master token: machines and the CLI; **not** a human login |
| `SKEIN_NODE_TOKENS` / `skein node issue` | Per-node, revocable tokens bound to one node id |
| `SKEIN_AUTH_*` | External identity: HTTP session verify (UniSSO-style), trusted headers, or a plugin |
| `SKEIN_GITHUB_TOKEN` + `SKEIN_GITHUB_REPOS` | Open draft PRs after a worker pushes |
| `SKEIN_CONNECTORS`, `SKEIN_PUBLIC_URL` | Connector credentials and their ticket links |
| `SKEIN_ROUTER`, `SKEIN_ROUTER_MAX_*`, `SKEIN_LLM_*` | Router mode (`off` / `rules` / `model`), semantic intake, pause/budgets and the model gateway |
| `SKEIN_WATCHDOG*` | The optional external control loop |

The annotated list is [`.env.example`](.env.example); the reference is
[docs/configuration.md](docs/configuration.md).

## Documentation

Start at [docs/README.md](docs/README.md). Good entry points:

- [docs/concepts.md](docs/concepts.md) — Source, Connector, Trigger, Thread, Ticket, Worker,
  Verification, Receipt
- [docs/connectors.md](docs/connectors.md) — connect any source; the public API, idempotency,
  callbacks
- [docs/quickstart.md](docs/quickstart.md) — demo, source, a real node, a connector
- [docs/architecture.md](docs/architecture.md) — the parts and their boundaries
- [docs/status.md](docs/status.md) — implemented / prototype / roadmap
- [docs/deployment-profiles/](docs/deployment-profiles/README.md) — a community forum, a
  GitHub-only team
- [docs/authentication.md](docs/authentication.md) — external identity, roles, the permission
  matrix, HTTP/header/plugin authenticators
- [docs/deployment.md](docs/deployment.md) — install, upgrade, backup, self-checks
- [docs/configuration.md](docs/configuration.md) — every key
- [docs/extending.md](docs/extending.md) — connectors, code hosts, model gateways,
  notifiers
- [ROADMAP.md](ROADMAP.md) — the public roadmap
- [docs/implementation-plan.md](docs/implementation-plan.md) — the engineering plan

Chinese translations live in [docs/zh-CN/](docs/zh-CN/README.md); English is authoritative.

## Status

Early public release (`0.1.0`). The ticket → isolated worker → draft PR loop is implemented
together with connector triggers, Thread bindings and direct-through, durable dispatch,
verification receipts and human review. The Super Agent spine is also implemented: the
Router (`off` / `rules` / `model`), semantic intake (opt-in), directory search, Context
Bundles, scoped memory, Thread observations, Watchdog brief/findings, async chat jobs and
capability-aware node placement/drain. Still roadmap: per-change ephemeral verification,
multi-repo ChangeSets and strong worker isolation by default. See
[docs/status.md](docs/status.md) for the capability matrix and [ROADMAP.md](ROADMAP.md) for
the plan.

## Security

Credentials live in one environment file outside the repository. Workers never see the
control plane's token; connector keys are separate from it; roles and permissions are
enforced on every request. External authentication, rotation and how to report a
vulnerability: [SECURITY.md](SECURITY.md). The current isolation level and its limits are in
[docs/worker-runtime.md](docs/worker-runtime.md).

## Contributing

[CONTRIBUTING.md](CONTRIBUTING.md) covers the development loop, tests (which must pass
without network access), commits and the `develop → main` release flow. Questions and ideas:
[SUPPORT.md](SUPPORT.md). This project follows the
[Contributor Covenant](CODE_OF_CONDUCT.md).

## License

[Apache-2.0](LICENSE).
