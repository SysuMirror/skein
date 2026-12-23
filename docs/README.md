# Documentation

English is authoritative. Chinese translations live in [`zh-CN/`](zh-CN/README.md); they
may lag behind and say so.

## Start here

1. [../README.md](../README.md) — what Skein is, and the shortest path to seeing it work
2. [quickstart.md](quickstart.md) — compose demo, from source, a real worker, the HTTP API
3. [concepts.md](concepts.md) — Router, Event, Conversation, Project session, Work, Worker
   session, Report, Submission, Verification, Decision ledger, Memory, Autonomy budget
4. [architecture.md](architecture.md) — one process, one stream, one Router loop, three
   session layers; the maintained visual companion is
   [architecture-map.html](architecture-map.html)
5. [product.md](product.md) — who it is for, the loop, the workbench
6. [status.md](status.md) — what is implemented, and what is roadmap
7. [../ROADMAP.md](../ROADMAP.md) — the public roadmap

## Operating it

- [deployment.md](deployment.md) — docker / systemd / a reverse proxy, upgrade, backup,
  self-checks
- [configuration.md](configuration.md) — every environment key, its default and meaning
- [authentication.md](authentication.md) — external identity, roles, the permission matrix,
  http/headers/plugin authenticators
- [deploy/docker/README.md](../deploy/docker/README.md) — the docker compose demo
- [deploy/dev/README.md](../deploy/dev/README.md) — local development with mock auth
- [examples/auth/http-provider/](../examples/auth/http-provider/README.md) — an HTTP
  session-verify recipe (SSO-style) for the built-in `http` authenticator
- [release-workflow.md](release-workflow.md) — `develop` and `main`, what ships when
- [../SECURITY.md](../SECURITY.md) — credentials, boundaries, how to report a problem

## Internals

- [control-plane.md](control-plane.md) — modules, routes, error mapping
- [data.md](data.md) — the single SQLite schema, invariants, fresh-only rule
- [console.md](console.md) — pages, interactions, what each role sees
- [extending.md](extending.md) — authenticator, model gateway, worker driver, coding agent
- [../CHANGELOG.md](../CHANGELOG.md) — what changed in each release

## Conventions

- [../CONTRIBUTING.md](../CONTRIBUTING.md) — branches, commits, tests, PR flow
- [../AGENTS.md](../AGENTS.md) — the same for coding agents working in this repository
