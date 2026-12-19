# Documentation

English is authoritative. Chinese translations live in [`zh-CN/`](zh-CN/README.md); they
may lag behind and say so.

## Start here

1. [../README.md](../README.md) — what Skein is, and the shortest path to seeing it work
2. [quickstart.md](quickstart.md) — demo, from source, a real node, a connector
3. [architecture.md](architecture.md) — the three parts, three sources of truth, and what
   is deliberately not implemented; the maintained visual companion is
   [architecture-map.html](architecture-map.html)
4. [product.md](product.md) — who it is for, the loop, the three work surfaces
5. [status.md](status.md) — what is implemented, prototype, or roadmap
6. [../ROADMAP.md](../ROADMAP.md) — the public roadmap: what is built and what comes next
7. [implementation-plan.md](implementation-plan.md) — the current engineering plan

## Super Agent design notes

These are the original design notes for the Router / Conversation / Worker model. Much of
that model is now implemented in the control plane (Router, unified Thread bindings, scoped
memory, Thread observations, async chat jobs, Watchdog). Use [status.md](status.md) for the
authoritative implemented capability list; the ADRs are historical design records.

- [super-agent/README.md](super-agent/README.md) — the Router / Conversation / Worker
  model: one Router, durable conversations, sandboxed workers, and Ticket as the delivery
  unit.
- [super-agent/ADR-0001-layers.md](super-agent/ADR-0001-layers.md) — layer boundaries and
  the execution-host / sandbox / agent-runtime distinction.
- [super-agent/ADR-0002-memory-and-routing.md](super-agent/ADR-0002-memory-and-routing.md) —
  Router memory vs conversation memory, cross-conversation context, and human corrections.
- [super-agent/ADR-0003-schema.md](super-agent/ADR-0003-schema.md) — the historical schema
  v5 proposal; the current schema is v15 (see [schema-migrations.md](schema-migrations.md)).
- [super-agent/local-experiment-2026-12-16.md](super-agent/local-experiment-2026-12-16.md) —
  a local end-to-end run against a real repository with a small model: what broke, what was
  fixed, what is still open

## Concepts and connectors

- [concepts.md](concepts.md) — Source, Connector, Trigger, Thread, Ticket, Worker,
  Verification, Receipt; the generic chain
- [connectors.md](connectors.md) — how to connect any source; the public API, idempotency,
  callbacks, retries
- [deployment-profiles/](deployment-profiles/README.md) — examples of a specific
  deployment mapping onto the generic concepts

## Examples

- [examples/auth/legacy-provider/](../examples/auth/legacy-provider/README.md) — a
  UniSSO-style recipe for the built-in `http` authenticator
- [examples/deployments/small-team/](../examples/deployments/small-team/README.md) — a full
  deployment profile

## Operating it

- [deployment.md](deployment.md) — install (docker / systemd / K8s pod), upgrade and
  rollback, backup, self-checks
- [configuration.md](configuration.md) — every environment key, its default and meaning
- [authentication.md](authentication.md) — external identity, roles, the permission matrix,
  HTTP/header/plugin authenticators
- [connectors.md](connectors.md) — the public API and how to connect a source
- [deploy/docker/README.md](../deploy/docker/README.md) — the docker compose demo
- [deploy/pod/README.md](../deploy/pod/README.md) — the node side
- [release-workflow.md](release-workflow.md) — `develop` and `main`, what deploys when
- [examples/deployments/small-team/](../examples/deployments/small-team/README.md) — one
  example deployment's configuration, with placeholders
- [../SECURITY.md](../SECURITY.md) — credentials, boundaries, how to report a problem

## Internals

- [control-plane.md](control-plane.md) — modules, routes, data tables
- [schema-migrations.md](schema-migrations.md) — schema versions, upgrade rules, frozen fixtures
- [console.md](console.md) — pages, live snapshots, sign-in flow, what each role sees
- [worker-runtime.md](worker-runtime.md) — where a worker runs and how it is isolated
- [sandbox.md](sandbox.md) — the optional `systemd-run` sandbox around a worker
- [llm-trace.md](llm-trace.md) — model-call traces
- [extending.md](extending.md) — the extension points and how to add one
- [repo-metadata.md](repo-metadata.md) — the repository description and topics, kept in sync with GitHub

## Conventions

- [../CONTRIBUTING.md](../CONTRIBUTING.md) — branches, commits, tests, PR flow
- [../AGENTS.md](../AGENTS.md) — the same for coding agents working in this repository
