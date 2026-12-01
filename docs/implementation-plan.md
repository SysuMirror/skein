# Implementation plan

> Internal engineering plan for the next 90 days. The public roadmap is
> [../ROADMAP.md](../ROADMAP.md). This page is deliberately concrete; it is a plan, not a
> commitment. Every phase keeps the existing ticket → worker → draft PR loop working.
>
> **Configuration note:** `SKEIN_*` keys named in this plan are proposals, not
> configuration yet. A key enters `.env.example` and [configuration.md](configuration.md)
> in the PR that implements it, and its default reproduces the behavior from before the key
> existed.

## 1. Current state

Skein already runs the Worker half of the two-layer architecture: a node dials out over a
WebSocket, a worker gets its own git worktree and HOME, and the control plane opens a draft
PR. It does not yet have the Router half, a trigger lifecycle, Thread subscriptions,
persistent worker sessions, per-change verification, or multi-repo change sets. The
control-plane Agent is an administrator question-and-answer tool, not a Router.

The security and durability gaps are load-bearing: business frames are accepted before
`node.register`; frames are not bound to the node's workers; the pending worker-creation map
is in memory; a late result can move a cancelled ticket back to `review`; `pushed` is true
even when `git push` failed; workers inherit most of the node's environment. Fix these
before adding features.

## 2. Scope and assumptions

- One control-plane process, one SQLite writer; no Postgres or message queue in this plan.
- One team/workspace; no multi-tenancy.
- The node remains the execution environment and keeps the repository in place.
- A model gateway is OpenAI-compatible. The Router must have a rules-only mode for offline
  demos and tests.
- The human gate is non-negotiable: no automatic merge, no automatic approval.
- Existing deployments keep working: new config keys default to the old behavior.

## 3. Workstreams

### P0 — safe, durable, honest (weeks 1–3)

**P0-1. Channel trust.**
- Reject every business frame before `node.register`.
- Bind each registered socket to one `node_id`; a frame carrying `worker_id` must belong to
  a dispatch of that node.
- Delete the peer/room listener and the `peer_url` field.
- Add security tests for forged `result`, `worker.created`, `ack`, and cross-node
  `worker_id`.

**P0-2. Durable dispatch.**
- Remove `ChannelHub._pending`; persist `dispatch_id` and `worker_id` before sending
  `worker.create`.
- Consume `node.register.workers[]` on reconnect and reconcile in-flight dispatches.
- Store progress and `nack`; guard every state transition with the previous state and
  `rowcount`.
- Use `BEGIN IMMEDIATE` for dispatch, result, and review transactions.
- Crash-injection test: kill the control plane between `worker.create` and
  `worker.created`; restart; no lost or duplicate dispatch.

**P0-3. Worker boundary and truthful result.**
- Replace the four-key denylist with an allowlist (`PATH`, `HOME`, `LANG`, explicit model
  variables, optional proxy variables).
- Stop copying the node's `~/.claude/settings.json` and `.claude.json` into the worker HOME.
- Record `pushed` only when `git push` exits 0; store `push_error` otherwise; do not open a
  PR for a failed push.
- Keep `session_id` from `worker.created` and associate it with the ticket, dispatch and
  node; pass the worker HOME to the transcript sync.
- Non-root node image; document the isolation level honestly.

**P0-4. Human-only review.**
- Add `ticket.review` to `access.py`, grant it to `admin`/`owner`, add it to `HUMAN_ONLY`,
  and update `api.py` to use it. Machine and assistant credentials get 403.
- Update the permission matrix documentation and its test.

**P0-5. Delete and tell the truth.**
- Delete the peer/room subsystem, `prompts.py` and the canary tables, `llm.py`,
  `scheduler.dispatch`, `store.assign`, `store.event_seen`, the `worker.destroy` branch,
  in-process driver execution, and the chat/QA reverse proxy from the core (move the last
  two to `examples/`).
- Remove the legacy forum source names and the old visibility/entry-level aliases from the
  core path; a forum connector normalizes them into the generic envelope.
- Fix the documentation claims that do not match the code (`no inbound port`, `running`,
  `progress`/`nack`, sandbox quotas, single writer, prompt revisions wired).
- Add `docs/status.md` with one row per capability and a link to code or a test.

**P0-6. Documentation concept layer.**
- Add `docs/concepts.md`, `docs/connectors.md`, `docs/status.md`,
  `docs/deployment-profiles/`, `examples/deployments/small-team/` and
  `examples/auth/legacy-provider/`.
- Rewrite `README.md`, `README.zh-CN.md`, `docs/product.md`, `docs/architecture.md`,
  `docs/quickstart.md`, `docs/assistants.md`, `docs/authentication.md`,
  `docs/extending.md`, `docs/control-plane.md`, `docs/console.md` and `.env.example` around
  the generic concepts.
- Move the deployment case study to the examples tree; leave a short pointer at the old path.
- Acceptance: core docs contain no internal or deployment-specific names; every capability
  in the README maps to a row in `docs/status.md`; `deploy/scripts/check-links.py` passes;
  the concept page uses Source/Connector/Trigger/Thread/Ticket/Worker/Verification/Receipt
  and does not present the legacy forum dialect as the default.

### P1 — continuity spine (weeks 4–9)

**P1-1. Triggers and Threads.**
- Add `triggers` and `subscriptions` tables; one `ingest_trigger()` on every intake path.
- Normalize `(source, external_id)`, `thread_key`, `actor`, `text`, `mentioned`.
- Resolve Threads with one `ThreadResolver`; public API tickets get a Thread.
- `admission.decide` runs on every intake path but defaults to record-only
  (`SKEIN_ADMISSION_ENFORCE=0`); the existing behavior is unchanged until an operator
  opts in.
- Add per-source rate limits and a content dedup window.

**P1-2. Worker sessions.**
- Add `worker_sessions` and `progress_events`; a worker has a stable identity per ticket.
- Retain the worktree and HOME through review when `SKEIN_WORKER_RETAIN=1`; default 0 is the
  old cleanup-at-result behavior.
- Reopen: check out the ticket branch (not a detached HEAD), resume the agent session when
  possible, otherwise reopen from the branch and ticket history.
- Add `worker.message` / `worker.release` / `steer_accepted` / `steer_applied` /
  `worker.out_of_scope`; persist steers so a node restart can redeliver unacknowledged ones.
- Release only when the branch is pushed or a human explicitly discards it.

**P1-3. Thin Router.**
- `SKEIN_ROUTER=off|rules|model`; rules first, model optional.
- A single `primary` session; `router_messages`, `router_turns`, `router_inbox`.
- Batch queued triggers (default 8) in one model call; one `running` turn per session.
- Tools: `create_ticket`, `append_to_ticket`, `dispatch`, `cancel`, `subscribe`,
  `unsubscribe`, `inspect`, `note`, `ask_human`. No Bash, no repository write, no merge.
- Every tool re-checks state and permissions; the model never writes SQL.
- On restart, an over-age `running` turn becomes `aborted` and its triggers return to
  `queued`.

**P1-4. Change Receipt v0.**
- One verification command per change: command, exit code, log tail, head SHA.
- The control plane generates the receipt; the agent never self-reports it.
- Render only fields that are real. `preview_url`, image digest, cost and sandbox
  attestation are P2 and must not appear in the UI or the launch copy before they exist.
- Attach the receipt to the ticket and the draft PR.

### P2 — isolation, verification, open source (weeks 10–13+, parallel where possible)

- Containerized worker runtime by default; non-root, read-only root, cgroup limits,
  ephemeral storage, egress allowlist; Kubernetes Job as an alternative backend.
- Per-change ephemeral preview environment (compose first, Kubernetes namespace second),
  with TTL, concurrency cap, cleanup and an evidence bundle.
- Read-only multi-repo aggregation (one ticket links to several existing PRs), then ordered
  ChangeSets and joint verification.
- Container isolation for connectors: no host network, no hostPath, no service-account
  token, resource quotas, local dead-letter file.
- OSS release engineering: English-first defaults, public-registry lockfiles, a wheel that
  contains the console, a tagged release with checksums, governance files and a real
  security contact.
- Watchdog read-only v2: facts over HTTP/SQL read-only, no direct database writes.

## 4. First 10 PRs

| # | PR | Main files | Acceptance |
|---|---|---|---|
| 1 | Delete the peer/room subsystem | `node-agent.mjs`, `channel.py`, `scheduler.py`, `db.py`, `docs/architecture.md` | no listening socket in the node; no `room.*`/`peer.*` producer |
| 2 | Channel trust: reject pre-register frames, bind the socket | `channel.py`, new `test_channel_security.py` | forged `result`/`worker.created` rejected; cross-node `worker_id` rejected |
| 3 | Durable dispatch and reconnect reconciliation | `channel.py`, `db.py`, `node-agent.mjs`, `scheduler.py` | kill between create/created loses nothing; late result cannot revive a terminal ticket |
| 4 | Worker boundary and truthful result | `worker-env.mjs`, `node-agent.mjs`, `transcript-sync.mjs`, `forge.py` | no control-plane token in the worker; failed push has `push_error` and opens no PR |
| 5 | Human-only review | `access.py`, `api.py`, tests | machine/assistant review is 403; a human admin can review |
| 6 | Delete dead code | `llm.py`, `prompts.py`, `watchdog_agent.py`, `scheduler.py`, `store.py`, `driver.py`, `config.py` | zero imports/references; tests stay green |
| 7 | Repository and release hygiene | `.gitignore`, lockfiles, `pyproject.toml`, version test | `npm ci` passes; wheel contains console, LICENSE and README |
| 8 | Documentation truth and status matrix | `README.md`, `docs/architecture.md`, `docs/sandbox.md`, `docs/control-plane.md`, new `docs/status.md` | every load-bearing claim matches code or is marked "not implemented" |
| 9 | English-first defaults | worker/dispatch/pr-body templates, console i18n, CI locale check | core prompts and PR body contain no Chinese; console defaults to English |
| 10 | Continuity skeleton | `triggers.py`, `threads.py`, `db.py`, `api.py`, `public_api.py`, tests | the same external event twice yields one trigger and one ticket; four intake paths resolve to one Thread |

PRs 1–9 are P0 and can mostly run in parallel; PR 10 starts P1. The Router, outbox and
receipt follow PR 10.

## 5. Test strategy

- Unit tests for every state transition and every permission cell.
- Protocol tests with a fake node: register, create, dispatch, progress, result, nack,
  cancel, reconnect; assert that unregistered frames are rejected.
- Crash tests: kill the control plane during dispatch and during a Router turn; restart and
  assert exactly-once delivery.
- End-to-end with a fake agent and a fake forge; no network.
- A real Linux smoke run for the sandbox: an intentional memory hog is killed by the cgroup
  and the control plane stays healthy. CI asserts the cgroup arguments; the real run is a
  release checklist item.

## 6. Acceptance and demo

The first demo is deliberately small: an un-mentioned event arrives; admission records it;
the Router opens a ticket and dispatches; the worker pushes a branch; the control plane
attaches a receipt (command, exit code, log tail, head SHA); a follow-up in the same Thread
reaches the same worker; a human approves. The demo must be able to show:

- the same `worker_id` before and after the follow-up;
- no new Router turn for the follow-up;
- a real receipt, not a string the worker wrote about itself;
- no merge, and no deployment to the shared test environment.

If the continuity spine is not ready, ship the receipt-only demo and label the Router as
the next milestone. Do not fake continuity.

## 7. Non-goals for this plan

- Automatic merge or automatic approval.
- Multi-tenant SaaS, billing, plugin marketplace.
- Prompt self-modification or a peer-to-peer worker mesh.
- gVisor/microVMs, a second forge, or a second coding-agent implementation before the first
  one is stable.
- A general workflow builder, RPA tool, or chat product.

## 8. Metrics

- Events that should not have been opened as tickets (false-positive rate).
- First-pass acceptance rate.
- Time from trigger to draft PR (p50/p95).
- Human interventions per task.
- Stuck dispatches after 24 hours.
- Cross-repo change success rate (once ChangeSets exist).
- Router decisions and tokens per batch; the same log replayed with direct-through off.
