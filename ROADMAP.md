# Roadmap

> This is the public roadmap. The implemented capability list is
> [docs/status.md](docs/status.md). Dates are estimates, not commitments. Skein never
> merges code on its own.

## Guiding idea

Skein is the open control plane for agent-authored changes: a person asks, one persistent
Router plans and assigns, isolated worker sessions do the work in their own git worktrees,
and every plan and every submission stops at a person. One event stream, one decision
ledger, one manager.

## Built in the 0.1 development line

- **Super Agent core** — the v1 intake/ticket/node generation was removed; the core is now
  one durable event stream (`message`, `report`, `submission`, `worker_failed`,
  `work_filed`, `notice`) and one Router loop whose turns return one JSON envelope
  (`replies` + `actions`) with bounded read-only planning tools (`search`, `inspect`,
  `recall`).
- **Plan-first work and review** — plan approval, `request_changes` with a note on plans
  and on submissions (the same worker revises the same branch), rejection, steer and
  cancel; the human gate is hard and approval never merges.
- **Background worker runs** — outcomes flow back as events; a failed run returns the work
  to `open` with a failure count instead of a hard-coded retry loop; the autonomy budget
  bounds Router-initiated launches per client request.
- **Local worker driver** — a per-session git worktree, branch and home directory, an
  OS-only environment plus by-name pass-through, plan parsing, commit + verification,
  process-tree termination and cross-restart state.
- **Console** — rebuilt around the core as 对话 / 工作项 / 记忆 / 流水 with a light/dark
  theme, permission-aware actions and a new visual system.
- **Operations** — external authentication (`http`, `headers`, `module:` plugin), a
  permission matrix in one module, health/metrics/logs, systemd installer, backup/restore.

## Now — hardening the working spine

- A second `WorkerDriver`: a container backend so workers get a real isolation boundary
  (filesystem, processes, network) instead of hygiene only.
- English-first console copy with Chinese as a locale, then more locales.
- A wheel that ships the built console, tagged releases with checksums, a real security
  contact.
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
