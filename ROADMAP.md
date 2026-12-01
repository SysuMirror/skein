# Roadmap

> This is the public roadmap. The detailed engineering plan is
> [docs/implementation-plan.md](docs/implementation-plan.md). Dates are estimates, not
> commitments. Skein never merges code on its own.

## Guiding idea

Skein is the open control plane for agent-authored changes: any event becomes a ticket, a
worker makes the change in isolation, the control plane verifies it and attaches a receipt,
and a human decides. The long-term direction is a **Super Agent**: one Router across
channels, many isolated Workers, so a person does not switch sessions.

Today that idea is a roadmap, not a claim. The current product is the ticket-to-draft-PR
control plane described in [README.md](README.md).

## Now — 0.1: safe, honest, installable

Goal: make the current ticket → isolated worker → draft PR loop safe to run and honest to
describe.

- **Security.** Reject business frames before node registration; bind frames to the
  registered node and its workers; per-node tokens; worker environment allowlist;
  human-only review; truthful `pushed`.
- **Durability.** Persist a dispatch before sending it; consume `node.register.workers[]`
  on reconnect; store progress and `nack`; guard late results by dispatch and ticket state.
- **Cleanup.** Remove the peer/room subsystem, prompt-revision writes, the chat/QA proxy
  from the core, in-process driver execution, and dead dispatch code.
- **Docs.** Add the concept layer ([docs/concepts.md](docs/concepts.md)), the connector
  guide ([docs/connectors.md](docs/connectors.md)), and the capability matrix
  ([docs/status.md](docs/status.md); English-first defaults.
- **Install.** Lockfiles from the public registry; a wheel that includes the console; a
  tagged release with checksums.

## Next — 0.2: continuity spine

Goal: prove that a follow-up reaches the same worker, without a new session.

- **Triggers and Threads.** One ingest path, deterministic admission, idempotent triggers,
  a stable Thread identity across sources.
- **Worker sessions.** Stable worker identity, retained worktree/HOME with a TTL,
  resume/reopen from the ticket branch.
- **Subscriptions.** Direct-through for the same Thread; the Router only sees unsubscribed
  events.
- **Thin Router.** Rules first, model optional; batch triggers; create/dispatch/reply;
  no Bash and no repository writes.
- **Change Receipt v0.** Command, exit code, log tail, head SHA — only fields the control
  plane can actually produce.
- **ConversationView.** The human-facing surface for the Router.

## Later — 0.3: verified delivery and multi-repo

- Per-change ephemeral verification (compose first, Kubernetes namespace second), with TTL,
  quotas, cleanup and an evidence bundle.
- Read-only multi-repo aggregation; then ordered ChangeSets and joint verification.
- Containerized workers by default; credential broker; egress policy.
- An evaluation harness (internal 30+30, public method) and dogfooding on coupled
  repositories.
- More connector examples: GitHub, chat, monitoring, forum.

## Explicitly not planned

- Automatic merge or automatic approval; a person is the gate.
- Multi-tenant SaaS, billing, or a plugin marketplace.
- Prompt self-modification, a peer-to-peer worker mesh, or gVisor/microVMs in the near term.
- A general workflow builder, RPA tool, or chat product.
