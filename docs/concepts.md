# Core concepts

Skein's vocabulary is small. One process, one event stream, one manager — the **Router** —
three session layers, and worker sessions that do the work. This page defines each word as
the code uses it.

## Router

The one persistent manager. It reads a batch of events, replies to people and acts through a
small action vocabulary (`create_session`, `use_session`, `create_work`, `dispatch_work`,
`decide_report`, `steer_worker`, `amend_work`, `correct_work`, `cancel_work`, `remember`,
`subscribe`, `unsubscribe`, `ignore`, `ask_user`). It can look things up with read-only
tools (`search`, `inspect`, `recall`) before answering. It may approve or return a plan,
assign work, answer and escalate; it never approves a submission, never cancels unless asked
or clearly obsolete, and never merges. It is not a separate agent per channel or project:
chat, reports and worker outcomes all reach the same Router through the same stream.

## Event

One row in the single durable event stream (`events`), idempotent per
`(source, external_id)`. Types:

| Type | Meaning |
| --- | --- |
| `message` | A person's chat message; projected into `messages` in the same transaction |
| `trigger` | An external channel event (IM topic, forum capture, CI, feedback, ...) |
| `report` | A worker's upward report or plan (details in `reports`) |
| `submission` | A worker finished a change; the work waits for review |
| `worker_failed` | A worker run died; the work is back in `open`, with the consecutive failure count |
| `work_filed` | A person filed a work item without going through the Router |
| `notice` | A system message (refused action, exhausted budget, failed event); projected into `messages` |
| `tick` | A deterministic Pulse reminder for overdue items in a conversation |

Events are `pending` → `processing` → `done` (or `ignored` / `failed`). A failed Router turn
returns them to `pending` with exponential backoff; after five failed attempts an event
becomes `failed` (system notices keep retrying), a `notice` asks the Router to explain it to
the client, and `POST /internal/agent/events/{id}/retry` puts it back in the queue. Explicit
`to_router` or a `/router` prefix always bypasses subscriptions.

## Conversation (Thread)

A conversation between a person and the Router (`threads`), keyed by `(channel, external_key)`.
The console shows a conversation list (`/chat/:threadId?`), with titles, summaries, archive
state and attached project sessions. Conversations and project sessions are many-to-many via
`thread_sessions`: one conversation can drive several project sessions, and one project
session can serve several conversations (for example the console, a feedback entry and a
forum capture all about the same project).

## Project session

The Router ↔ Workers boundary for one project or ongoing goal (`project_sessions`, code
`S-XXXXXX`), with title, goal, summary, status (`active` / `archived`) and last activity. It
owns works, durable `session` memories and subscriptions. It is not a second Router: it is a
boundary for work, memory and routing inside the single Router loop.

## Work

The unit a person tracks: a code (`W-XXXXXX`), title, summary, acceptance criteria, scope
(allow/deny globs) and status. `open` → `queued` (concurrency slots full) → `active` →
`waiting` (a plan is waiting for a decision) → `review` (a submission is waiting for review)
→ `done` / `cancelled`. A failed worker returns it to `open`. With `plan_first` the worker
must submit a plan before implementing. Every work belongs to exactly one project session
(`session_id`) and records the conversation that started it (`thread_id`).

A confirmed rule change either amends the work in place (`amend_work`: same work code,
worker and project session; the updated rules and instruction reach the live worker through
its inbox) or replaces it with a new clean work and a new project session (`correct_work`;
the old work is cancelled and kept). `amend_work` refuses a work whose submission is
awaiting review.

## Worker session and worker

A **worker session** is one worker's continuous engagement with a work item: at most one
live session (`active` / `waiting` / `submitted`) per work item; it survives plan revisions
and returned submissions and ends `released` or `failed`. A **worker** is the coding agent
running inside that session under the configured `WorkerDriver` — a local worktree process,
an ephemeral container, or a remote stateless daemon. Workers do not talk to people, do not
merge, and do not approve anything.

For Project Hub targets, the control plane re-reads the remote branch head and advances the
Hub-owned checkout before a worker session starts (and after a delivery integration), so a
new session branches from the current branch tip; a moved tip also re-models the living
architecture model, and worker briefs treat a snapshot built for an older commit as stale.

Each session has a `session_inbox` for queued input: `steer` instructions and direct-through
follow-ups are accepted `202`, kept while the worker is running, waiting or submitted, and
merged into the next run boundary. Cancelling clears the inbox and records `inbox_dropped`.

## Subscription and direct-through

Dispatched work subscribes its origin conversation to the worker (`subscriptions`). New
messages or triggers in a subscribed conversation go straight into the worker's inbox and
are marked `direct_through` instead of waking the Router. Explicit `to_router` messages (or
a `/router` prefix) always go to the Router. Router actions `subscribe` / `unsubscribe`
change subscriptions explicitly; release/cancel releases them.

## Report

An upward message from a worker: `plan` (plan-first work), `progress` (informational),
`concern`, `proposal` or `blocker`. Reports are `open` → `approved` / `rejected` /
`revising`. At most one open plan per work item. `plan` and `blocker` need a decision;
`progress` is recorded and appears quietly in the activity feed and todos. Deciding a plan:

- **approve** — the worker implements the plan and submits;
- **request_changes** (note required) — the plan is `revising`, the work and session go
  back to `active`, and the same worker is asked for a new plan;
- **reject** — the work is cancelled without implementing.

The Router or a signed-in admin/owner may decide it; the autonomy budget bounds Router
approvals.

## Submission, gates and verification

A reviewable change: branch, head SHA, `base_sha`, changed files, the worker's summary, the
**verification** result and the `scope_check` (changed files against the work's allow/deny
globs: `passed` / `violated` / `skipped`). At most one pending submission per work item.

A signed-in person reviews it: `approve` marks the work `done` and releases the session;
`reject` cancels; `request_changes` (note required) marks it `revising` and steers the same
worker to build a new revision on the same branch. By default approval records the verdict only. Effective
verification is the latest `verification.rerun` when present, otherwise the original result.
If effective verification is `failed` or scope is `violated`, approval requires
`override: true` plus a note (`gate_overrides` in the ledger); otherwise the API answers
409 `gate_blocked`. While the submission is pending, `POST /works/{ref}/verify` re-runs the
verification command through the driver's `verify`.

## Pulse, todos and Watchdog

**Pulse** is a deterministic loop (no model call) that checks overdue open plans/reports,
pending submissions, stalled active workers and failed events older than
`SKEIN_WAITING_REMIND_AFTER`, deduplicates with `SKEIN_FEEDBACK_COOLDOWN`, and enqueues at
most one `tick` per conversation. The Router reacts only when the client needs to know.
`GET /internal/agent/todos` aggregates what needs a person across conversations: open
reports (not progress), pending submissions (marked blocked when gated), failed events and
open findings.

**Watchdog** is an optional loop (`SKEIN_WATCHDOG=on`) for liveness and anomalies: stalled
workers, failed events, retry storms, queued work without a driver, SQLite not in WAL mode,
plus an optional model brief finding. Findings are keyed, resolved automatically when the
condition clears, and only ever record findings — they cannot approve or cancel anything.

## Decision ledger

An append-only record of everything the Router and people did: actor, action, arguments and
result, linked to the work item, event, worker session or report it concerns. Every chat
reply, action, tool call, plan decision, review, steer, memory change, subscription
decision, summary and override lands here; it is the audit trail.

## Memory

Durable notes the Router remembers across conversations, with one visible scope:

| Scope | Bound to | Visible to |
| --- | --- | --- |
| `global` | the instance | every conversation, project session and entry |
| `session` | one project session `S-XXXXXX` | Router contexts of that session and its workers' briefs |
| `work` | one work `W-XXXXXX` | that work's Router context and worker brief |

The scope is a context boundary, not a permission boundary (the deployment is single-user,
multi-entry). Exact duplicate content in the same scope updates tags/pin instead of adding a
row; each scope has a soft cap of 500; `pinned` notes are inlined first. People manage them
over HTTP and the console under 记忆. When a conversation is attached to several project
sessions, only focus sessions (explicit reference or due items, ≤3) inject their memory.

## Autonomy budget

One client request (a message or filed work) pays for at most six Router-initiated worker
launches. Past that the core refuses with `autonomy_budget_exhausted`, posts one `notice`
and starts nothing automatically until the client writes again. A decision made by a person
is never capped.

## Human

The client and the only gate that matters. People review every submission and decide plans;
Only a person can approve a submission. The human gate is the product
boundary, not a temporary limitation.

## WorkerDriver

The boundary between the core and the execution plane: `start`, `resume`, `steer`, `release`,
with callbacks `worker_report` and `worker_submit`; a driver may also implement `verify` to
re-run its verification command on a submitted session's workspace. The core owns state,
scheduling and decisions; a driver owns processes, workspaces and cleanup. This release
ships `local`, `container` and `daemon` drivers behind the same protocol.

## What is deliberately not a concept

- A **model**, an **IDE**, a **CI system**, or a **general workflow builder**.
- A **multi-agent org chart**: there is one Router and plain worker sessions.
- A **platform-specific field** such as an external tracker's internal id or a pull
  request's review comment — those belong to an adapter, not the core.
- **Ticket**, **Connector**, **Node**, **Receipt**, **Forge**: the previous generation's
  vocabulary, removed in this release.
