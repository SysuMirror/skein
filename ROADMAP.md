# Roadmap

> This is the public roadmap. The implemented capability list is
> [docs/status.md](docs/status.md). Dates are estimates, not commitments. Skein never
> merges code on its own.

## Guiding idea

Skein is the open control plane for agent-authored changes: a person asks, one persistent
Router plans and assigns, isolated worker sessions do the work in their own git worktrees,
and every plan and every submission stops at a person. One event stream, one decision
ledger, one manager.

## Built in 2.0

- **Three session layers** — conversations (person ↔ Router), project sessions
  (`S-XXXXXX`, Router ↔ Workers) and worker sessions (one live per work), with
  many-to-many conversation attachments, merge and split.
- **Full-duplex conversations** — async `202` messages, `/router` bypass, subscriptions
  with direct-through into `session_inbox`, queued steering merged at run boundaries.
- **Proactive feedback** — worker `plan` / `progress` / `concern` / `proposal` /
  `blocker` reports, cross-conversation `todos`, deterministic Pulse ticks with cooldown
  deduplication.
- **Concurrency and gates** — `SKEIN_AGENT_MAX_CONCURRENT` queueing with FIFO promotion,
  overlap hints, `base_sha`, verification rerun, `scope_check`, approval overrides.
- **Scoped durable memory** — `global` / `session` / `work`, pinned-first, deduplication,
  session-only worker briefs, rolling thread and project-session summaries.
- **Execution drivers** — local worktree, ephemeral container (`container`), and stateless
  edge daemon (`daemon`, per-node token, `python -m skein.agent.daemon`).
- **Intake and Watchdog** — `SKEIN_INTAKE_RULES`, per-source rate limits, secret redaction,
  deterministic + optional model Watchdog findings.
- **Console rebuilt around conversations** — `/chat/:threadId?`, todos, session chips,
  gates, memory scopes/pinning, activity findings.
- **Operations** — external authentication (`http`, `headers`, `module:` plugin), a
  permission matrix in one module, health/metrics/logs, systemd installer, backup/restore.

## Now — polish and distribution

- A wheel that ships the built console, tagged releases with checksums, a real security
  contact.
- English-first console copy with Chinese as a locale, then more locales.
- An evaluation harness for Router decisions; keep improving memory and context from
  dogfooding runs.
- Keep public docs deployment-agnostic.

## Next — verified delivery and multi-repo

- Per-change ephemeral verification behind the driver boundary (container backend first),
  with TTL, quotas, cleanup and an evidence bundle.
- Read-only multi-repo context; then ordered cross-repo changes reviewed and verified
  together.
- Credential broker and egress policy for worker sessions.
- Repository-host integration as an optional adapter (push a submission's branch, open a
  draft pull request on approval) without putting a host in the core.

## Explicitly not planned

- Automatic merge or automatic approval; a person is the gate.
- Multi-tenant SaaS, billing, or a plugin marketplace.
- Prompt self-modification, a peer-to-peer worker mesh, or gVisor/microVMs in the near term.
- A general workflow builder, RPA tool, or chat product.
