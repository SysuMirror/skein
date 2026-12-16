# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Ticket Context Bundle (`GET /internal/tickets/{id}/context`, `context.py`): a bounded,
  sourced, secret-redacted projection of a ticket's brief, decisions, delivery, service and
  incidents, links, routing decisions and discussion, also returned by the Router's
  `inspect` tool.
- Worker guardrails found in a local run with a small reasoning model: the dispatch carries
  the ticket's acceptance criteria and reproduction and the exact verification command;
  `WORKER_TASK_TIMEOUT_MS`, `WORKER_VERIFY_TIMEOUT_MS`, `WORKER_STRICT_TOOLS` and
  `WORKER_SALVAGE_ON_TIMEOUT` on the node; a default git identity and, on Windows,
  `USERPROFILE` for the worker and cleanup of the agent's orphaned shells.
- `SKEIN_LLM_MAX_TOKENS` and `SKEIN_LLM_EXTRA_BODY` shape the Router's model requests, and
  the reply parser tolerates fenced, tool-call-wrapped and multi-object answers.
- The proactive Router loop backs off after a failed dispatch and holds a ticket after
  repeated failures instead of dispatching it again on every tick.
- Signed GitHub ingress (`POST /api/v1/github/webhook`): HMAC-verified events become
  durable triggers with author trust, echo filtering and lazy thread binding; the public
  API refuses the reserved `source=github`, and only the machine token may submit it for
  compensation.
- Thread bindings and ticket-level direct-through: a bound thread's live writer receives
  follow-ups as direct steers, replies land in place through the connector outbox, and a
  conflicting write binding is a 409 unless demoted.
- Router contract and decision ledger: every dispatch choice is a recorded decision with
  replay dedup; deterministic `/status /pending /ticket /dispatch /cancel /help` commands,
  idempotent chat turns (`client_message_id`), stale-turn sweep at startup, and model
  failure degrades to rules with a visible reason.
- Authorization decisions and cross-node resume: review outcomes are versioned
  authorization rows; a follow-up can resume on any node from a durable candidate head,
  with resume context, attempt caps and `resume_unavailable` escalation.
- Console「待我处理」inbox (`GET /internal/inbox`): review / decision / blocked /
  disclosure card groups with complete counts, embedded in the SSE snapshot.
- Ticket dossier and console follow-up: `/internal/tickets/{id}` carries links, bindings,
  the decision timeline and same-thread context; `POST /internal/tickets/{id}/followup`
  turns an operator note into a steering trigger, idempotent per `client_id`.
- Router state surfaced in the console: degradation banner with pending-decision link,
  trigger payload table, and the external-PR review page gated by `SKEIN_PR_REVIEW`
  (its API ships with a later package).
- Service catalogue and incident records (`SKEIN_INCIDENTS`): fingerprint correlation
  with ambiguous-conflict handling, terminal incidents can recur, root-cause ticket
  linkage, and the forum tri-state on every ticket.
- Forum connector example (`services/connectors/forum/`): a standalone stdlib process
  that turns forum posts into triggers and posts signed, deduplicated replies back.
- Restricted recovery executor (`SKEIN_RECOVERY=off|observe|execute`): versioned
  runbooks with mandatory rollback actions, idempotent actions with one unsettled per
  target, restart sweep to unknown with reconcile-before-retry, observation windows,
  escalation, and an allowlisted child environment for the command adapter.
- External PR review (`SKEIN_PR_REVIEW=off|read`): webhook-fed PR list, diff and CI
  summaries read through the forge API only, per-head verdicts with stale-head 409s,
  and at most one sanitized public comment per head through the thread.reply outbox.
- Two deployment profiles documented: `github-only` and `community-forum`.
- Read-only pilot metrics (`GET /internal/metrics/pilot`, `SKEIN_PILOT_METRICS`) with
  small samples flagged as observations rather than conclusions.
- Schema version 8: all P2 tables (services, incidents, runbooks, recovery,
  external PRs, artifacts) plus ticket service fields; v3-v7 upgrade in place.
- One authentication middleware with external identity only: `http` (session verify API,
  UniSSO-style), `headers` (trusted reverse proxy), and `module:` plugins.
- Mock external SSO for the local preview and the docker compose demo.
- Per-node tokens bound to one node id, with issue/rotate/revoke commands.
- Orphaned-dispatch recovery: offline or timed-out dispatches return tickets to `staged`
  and release worker slots.
- Router pause and per-source/global dispatch budgets; the Agent page has a pause control.
- Node outbox for results and steer acknowledgements, replayed after reconnect.
- Review requires a passed verification, and receipts label evidence as node-reported.

### Changed

- The master token is now a machine credential only; it is no longer a console login.
- Roles come from the external identity response (direct role, admin flags, or groups).
- Database schema version 7 (thread links, bindings, authorization and routing ledgers,
  resume state in v6; `outbox.updated_at` in v7); databases from 0.1.0 are rejected,
  v3–v6 upgrade in place.
- Router chat dispatches or cancels only a ticket the person named or one created in the same
  turn; a failed action is reported as failed instead of with the model's success prose, a
  successful one appends the record of what ran, and a status question about a named ticket
  is answered from the Context Bundle without relying on the model.
- The public trigger API accepts the body as `text` as well as `description`.
- A follow-up that changed nothing no longer marks an already-pushed delivery as unpushed.
- Console time formatting shares one `formatElapsed` helper; transaction and JSON-column
  helpers live in `skein.db`.

### Removed

- Token login, local password accounts, user management CLI/API, scrypt password storage,
  Skein-issued login sessions, and the console login form.
- The shared test-environment link (`SKEIN_TEST_ENVS`); verification is the worker receipt.
- The unwired runbook authoring module and the unused `artifacts` table; the `require_auth`
  config field, which nothing read at runtime.

## [0.1.0] - 2026-11-23

First public release.

### Added

- **Tickets and threads.** External sources submit a request (dedup by source + id); a
  ticket tracks it from intake to acceptance, and a ticket's thread collects follow-ups.
- **Nodes and workers.** Nodes dial in over a WebSocket channel, register the platforms
  they serve, and run one coding agent per ticket in an isolated worktree and HOME.
- **Draft pull requests.** When a worker pushes a branch, the control plane opens a draft
  PR against the integration branch (`develop` if it exists). Nothing merges itself.
- **Console.** Live overview, tickets, delivery cards with branch/commit/diffstat, node
  and worker views, session transcripts, model-call traces, watchdog signals.
- **Console Agent.** Ask the platform in natural language; it reads the real state and
  only dispatches or cancels when explicitly asked.
- **Watcher (Watchdog).** Reads facts from the database (dispatch timeouts, failed jobs,
  offline nodes with work), optionally turns them into tickets, capped per day.
- **Assistant integration.** A versioned public API (`/api/v1`) with per-assistant keys:
  submit a request idempotently, query your own tickets, optional signed status webhooks.
- **Identity and access.** Roles `owner` / `admin` / `member` with one permission matrix;
  three login methods (shared token, local accounts with scrypt, pluggable external
  provider); machine and human identities kept apart.
- **Runs anywhere.** Zero-configuration token mode, systemd units, node installer, a
  docker compose demo with a mock worker, and `python -m skein` management commands.
- **Observability.** `/health/live`, `/health/ready`, Prometheus counts at `/metrics`,
  in-process log ring at `/internal/logs`, optional JSON logs, an audit trail for every
  write.

### Notes

- The chat-proxy integration (`/api/v1/agent/*`) is an optional route mounted only when
  `SKEIN_QA_CHAT_UPSTREAM` is set; assistant keys are not valid on it.

[Unreleased]: https://github.com/SysuMirror/skein/compare/v0.1.0...develop
[0.1.0]: https://github.com/SysuMirror/skein/releases/tag/v0.1.0
