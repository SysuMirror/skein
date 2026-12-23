# Core concepts

Skein's vocabulary is small. One process, one event stream, one manager — the **Router** —
and worker sessions that do the work. This page defines each word as the code uses it.

## Router

The one persistent manager. It reads a batch of events, replies to people and acts through a
small action vocabulary (`create_work`, `dispatch_work`, `decide_report`, `steer_worker`,
`cancel_work`, `remember`). It can look things up with read-only tools (`search`, `inspect`,
`recall`) before answering. It may approve or return a plan, assign work, answer and
escalate; it never approves a submission, never cancels unless asked or clearly obsolete,
and never merges. It is not a separate agent per channel: chat, reports and worker outcomes
all reach the same Router through the same stream.

## Event

One row in the single durable event stream (`events`), idempotent per
`(source, external_id)`. Types:

| Type | Meaning |
| --- | --- |
| `message` | A person's chat message |
| `report` | A worker's upward report or plan (the details are in `reports`) |
| `submission` | A worker finished a change; the work waits for review |
| `worker_failed` | A worker run died; the work is back in `open`, with the consecutive failure count |
| `work_filed` | A person filed a work item without going through the Router |
| `notice` | A system message, for example a refused action, an exhausted autonomy budget or an event that failed permanently |

Events are `pending` → `processing` → `done` (or `ignored` / `failed`). A failed Router turn
returns them to `pending` with exponential backoff; after five failed attempts an event
becomes `failed` (system notices keep retrying), a `notice` asks the Router to explain it to
the client, and `POST /internal/agent/events/{id}/retry` puts it back in the queue.

## Thread

Conversation scope, keyed by `(channel, external_key)`. The console uses one thread
(`console` / `primary`). A thread groups messages, filed work and Router decisions.

## Work

The unit a person tracks: a code (`W-XXXXXX`), title, summary, acceptance criteria, scope
(allow/deny paths) and status. `open` → `active` → `waiting` (a plan is waiting for a
decision) → `review` (a submission is waiting for review) → `done` / `cancelled`. A failed
worker returns it to `open`. With `plan_first` the worker must submit a plan before
implementing. A work item is not a worker and not a branch.

## Session and worker

A **session** is one worker's continuous engagement with a work item: at most one live
session per work item. A **worker** is the coding agent running inside that session under
the configured `WorkerDriver` — for the local driver, a CLI process in its own git worktree
on a branch `agent/<code>-<session>` with its own home directory. A returned submission or a
steer continues in the same session and worktree. The worker does not talk to people, does
not merge, and does not approve anything.

## Report

An upward message from a worker that wants a decision: a `plan` (for plan-first work),
`concern`, `proposal` or `blocker`. Reports are `open` → `approved` / `rejected` /
`revising`. At most one open plan per work item. Deciding a plan:

- **approve** — the worker implements the plan and submits;
- **request_changes** (note required) — the plan is `revising`, the work and session go
  back to `active`, and the same worker is asked for a new plan;
- **reject** — the work is cancelled without implementing.

The Router or a signed-in admin/owner may decide it; the autonomy budget bounds Router
approvals.

## Submission

A reviewable change: branch, head SHA, changed files, the worker's summary, and the
**verification** result. At most one pending submission per work item. A person (or the
Router for the initial plan gate, never for a submission) reviews it: `approve` marks the
work `done` and releases the worktree; `reject` cancels; `request_changes` (note required)
marks it `revising` and steers the same worker to build a new revision on the same branch.

## Verification

The repository's check command run in the worktree before a submission is offered for
review. Its state (`passed` / `failed` / `skipped`), command, exit code and log tail travel
with the submission — evidence the reviewer sees, not a claim by the agent. While the
submission is pending, a reviewer can re-run the same command in the same worktree; that
fresh run is kept beside the original report (`verification.rerun`) with who ran it and
when. Verification is not a shared test environment.

## Decision ledger

An append-only record of everything the Router and people did: actor, action, arguments and
result, linked to the work item it concerns. Every chat reply, action, tool call, plan
decision, review and cancel lands here; it is the audit trail.

## Memory

Durable notes the Router remembers across threads, scoped `global`, `thread` or `work`, with
tags. The Router writes them with `remember` and reads them with `recall`; people manage
them over HTTP and in the console under 记忆.

## Autonomy budget

One client request (a message or filed work) pays for at most six Router-initiated worker
launches. Past that the core refuses with `autonomy_budget_exhausted`, posts one `notice`
and starts nothing automatically until the client writes again. A decision made by a person
is never capped.

## Human

The client and the only gate that matters. People review every submission and decide plans;
Skein never merges and never approves a submission on its own. The human gate is the
product boundary, not a temporary limitation.

## WorkerDriver

The boundary between the core and the execution plane: `start`, `resume`, `steer`,
`release`, with callbacks `worker_report` and `worker_submit`; a driver may also implement
`verify` to re-run its verification command on a submitted session's workspace. The core
owns state and decisions; a driver owns processes, worktrees and cleanup. Only `local`
ships today.

## What is deliberately not a concept

- A **model**, an **IDE**, a **CI system**, or a **general workflow builder**.
- A **multi-agent org chart**: there is one Router and plain worker sessions.
- A **platform-specific field** such as an external tracker's internal id or a pull
  request's review comment — those belong to an adapter, not the core.
- **Ticket**, **Trigger**, **Connector**, **Node**, **Receipt**, **Forge**: the previous
  generation's vocabulary, removed in this release.
