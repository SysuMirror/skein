# Roadmap

> This is the public roadmap. The current engineering plan is
> [docs/implementation-plan.md](docs/implementation-plan.md) and the implemented capability
> list is [docs/status.md](docs/status.md). Dates are estimates, not commitments. Skein
> never merges code on its own.

## Guiding idea

Skein is the open control plane for agent-authored changes: any event becomes a trigger,
deterministic admission decides whether it matters, a ticket carries the delivery, isolated
workers make the change, the control plane verifies it and attaches a receipt, and a human
decides. The Super Agent direction adds one persistent Router across channels, Thread
continuity so a follow-up reaches the same worker, memory, observations and a Watchdog
beside that ticket chain.

## Built in the 0.1 development line

- **Safe, durable ticket delivery** — connector credentials and `/api/v1/triggers`,
  signed GitHub ingress, deterministic admission, durable dispatch with reconnect
  reconciliation, isolated worktrees, node and control-host verification, receipts, scope
  and execution overrides, draft PRs and a hard human gate.
- **Continuity** — unified `thread_bindings` (schema v15): one active write binding per
  Thread carrying the live worker when attached, direct-through, follow-up and resume,
  plus observe bindings and a durable `thread_observations` ledger.
- **Router** — `off` / `rules` / `model`, deterministic slash commands, proactive dispatch
  with budgets and confirmations, directory search, Context Bundles, scoped memory
  (`remember` / `recall` / `forget`), opt-in batched semantic intake and durable
  full-duplex chat jobs.
- **Operations** — capability-aware placement and node drain, Watchdog brief and durable
  findings (opt-in model loop), durable outbox with callbacks and in-place thread replies.

## Now — hardening the working spine

- **Super Agent core** (`skein/agent`, opt-in with `SKEIN_AGENT=1`) — a console page over
  `/internal/agent`, a node adapter for its `WorkerDriver`, `request_changes` on submitted
  work, and a shadow run beside v1 before any part of v1 is retired.
- Release engineering: English-first console copy with Chinese as a locale, a wheel that
  ships the built console, tagged releases with checksums, a real security contact.
- An evaluation harness for semantic intake and Router decisions; keep improving memory,
  Context Bundles and Watchdog findings from dogfooding runs.
- Containerized standalone connector examples; keep public docs deployment-agnostic.

## Next — verified delivery and multi-repo

- Per-change ephemeral verification behind the existing `Verifier` protocol (container
  backend first), with TTL, quotas, cleanup and an evidence bundle.
- Read-only multi-repo aggregation; then ordered ChangeSets and joint verification.
- Containerized workers by default; credential broker and egress policy.

## Explicitly not planned

- Automatic merge or automatic approval; a person is the gate.
- Multi-tenant SaaS, billing, or a plugin marketplace.
- Prompt self-modification, a peer-to-peer worker mesh, or gVisor/microVMs in the near term.
- A general workflow builder, RPA tool, or chat product.
