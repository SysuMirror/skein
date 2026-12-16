# Architecture

> This describes the code in `services/`. Everything here maps to something in the
> repository; ideas that were considered but are not implemented are listed in the last
> section instead of being implied along the way. The visual companion is the maintained
> [architecture map](architecture-map.html).

## One sentence

Skein does not write code. It turns an event from any source into a ticket, dispatches it to
an isolated coding-agent worker on a node, and hands the result — a branch, commits, a draft
pull request and a receipt — back to a person to accept.

## Concept layer

The stable concepts are **Source, Connector, Trigger, Thread, Ticket, Worker, Verification,
Receipt and Human**. [concepts.md](concepts.md) defines them; this page maps them to the
code. A forum, a chat, an issue tracker, a CI job and a monitoring alert are all sources; a
connector is the adapter that normalizes one into a trigger. The core does not know which
source it is talking to.

Two durable records carry continuity across tickets and channels: **thread bindings**
(which work record owns a Thread, and whether it may write) and the **decision ledgers**
(`authorization_decisions` for human decisions, `routing_decisions` for Router choices).
A **context bundle** is a bounded, sourced, read-only projection of those records for one
ticket.

## Overview

```mermaid
flowchart TB
  subgraph ext [Outside]
    src[Sources: forum / chat / issue / CI / monitoring]
    conn[Connectors]
    wd[Watchdog]
  end
  subgraph control [Control plane · one process]
    triggers[Trigger ingest<br/>dedup + admission]
    threads[Threads]
    tickets[Tickets]
    router[Router<br/>rules or model]
    dispatch[Dispatch<br/>durable]
    verify[Verification / receipt]
    forge[Draft PRs]
    outbox[Outbox<br/>signed connector callbacks]
    dom[("Domain store (SQLite)<br/>triggers · threads · tickets · workers<br/>dispatches · subscriptions · verifications")]
  end
  subgraph node [Node · dials out]
    na[node-agent]
    wt[Worker · worktree + HOME]
    agent[Coding agent]
  end
  sess[("Transcript store<br/>index rows + content-addressed blobs")]

  src --> conn --> triggers
  triggers --> threads
  triggers --> tickets
  triggers -->|active Thread| na
  router --> tickets
  tickets --> dispatch
  dispatch <-->|WebSocket| na
  na --> wt --> agent
  agent -->|branch| git[(Code hosting)]
  git --> forge
  agent --> verify
  verify --> outbox
  forge --> outbox
  conn --> outbox
  triggers <--> dom
  tickets <--> dom
  dispatch <--> dom
  router <--> dom
  wd -->|HTTP| triggers
  na -->|per-turn transcript| sess
```

## Three parts

### Control plane (`services/control`)

A single Python process and the **intended** only writer (SQLite in WAL mode). The Watchdog is
a separate process and no longer opens the database; it only calls the HTTP API.

| Module | Responsibility |
| --- | --- |
| `access.py` | The permission matrix: roles, permissions, which route needs which permission |
| `api.py` | HTTP surface and app wiring |
| `auth.py`, `auth_middleware.py`, `auth_providers/` | External authentication: one request middleware, HTTP session verifier, trusted headers, plugins |
| `connectors.py`, `connectors_api.py` | Connector credentials; management endpoints |
| `notify.py` | Connector status callbacks: the ticket change and its outbox row commit together; the drain posts signed bodies and retries with backoff |
| `public_api.py` | `/api/v1`: trigger submission, ticket reads, optional traces |
| `triggers.py` | The single ingest path: dedup, Thread, deterministic admission, ticket/direct-through |
| `store.py` | Threads, tickets, guarded transitions |
| `router.py` | Router chat and the proactive dispatcher (rules or model) |
| `llm.py` | One OpenAI-compatible model client |
| `channel.py` | Node channel: registration, durable dispatch, progress/results, steering, release |
| `scheduler.py` | Node registry, repo targets, capacity |
| `forge.py` | Draft PRs through a pluggable code-hosting client |
| `ui_api.py` | Console read API, snapshots and SSE |
| `watchdog.py` / `watchdog_agent.py` | Facts and the optional external control loop (HTTP-only) |
| `session_store.py` | Transcript index + content-addressed blobs, per-turn idempotence |
| `llm_trace.py` | Model-call records |
| `metrics.py`, `logbuf.py`, `middlewares.py` | Prometheus counts, log ring, same-site guard |
| `config.py` | Every environment key, read in one place |
| `__main__.py`, `cli.py` | `python -m skein [serve | user | connector | version]` |

### Node agent (`services/node-agent`)

A Node process that **dials out** to the control plane (WebSocket), so a node needs no
inbound port and can sit behind NAT. On the node:

- one worker per dispatch: its own `git worktree` (`wt-<workerId>`) and its own HOME
  (`home-<workerId>`), created with a strict environment allowlist;
- a worker is a coding-agent session that edits code, commits to a fix branch and pushes it;
- the node runs `VERIFY_COMMAND` after the agent commits and returns the command, exit code,
  log tail and head SHA; the control plane stores the receipt;
- `pushed` is true only when `git push` exits 0; a failure is returned as `push_error` and the
  control plane does not open a PR;
- a worker is retained through review by default so a follow-up on the same Thread reaches
  the same worker; `SKEIN_WORKER_RETAIN=0` releases it on result;
- cancelling and releasing kill the whole process group (SIGTERM, SIGKILL 10 seconds later);
- the worker never sees the node token or the control-plane master token.

### Console (`services/console`)

Vue 3 single-page app, served by the control plane at `/console/`. Three work surfaces:
Today, Tickets, Operations — and a Router chat. Data arrives as SSE snapshots
(`/internal/stream`) with polling as the fallback. The console is still Chinese-only; English
is roadmap.

## The trigger loop

```text
connector POST /api/v1/triggers
  → (source, external_id) dedup
  → Thread resolution (source + thread_key)
  → deterministic admission: ignore / record / process
  → process + active worker subscription: deliver to that worker (no new ticket)
  → process + active ticket: append the follow-up
  → process + no active ticket: create a ticket
  → a person or the Router dispatches the ticket to a repo target
  → node creates a worker, runs the agent, pushes the fix branch, runs VERIFY_COMMAND
  → control plane stores the result, verification and draft PR
  → a person reviews; review releases the worker and its subscription
```

The human gate is hard: `ticket.review` is signed-in only, and Skein never merges.

## Node channel protocol

One WebSocket between control plane and node (`/api/agent/channel`); messages are JSON
distinguished by `t`. No business frame is accepted before `node.register`.

```text
node → control plane
  node.register   {node_id, token, name, host, repo_targets[], capabilities[], max_workers, workers[]}
  node.heartbeat  every 15 seconds
  worker.created  {worker_id, dispatch_id, session_id}
  worker.create_failed {worker_id, reason}
  ack             {ticket_id, worker_id}
  nack            {ticket_id, worker_id, reason}
  progress        {ticket_id, worker_id, step, message, pct}
  result          {ticket_id, worker_id, result{ok, repo_target, branch, base_commit, commits,
                   diffstat, pushed, push_error, summary, session_id, head_sha, verification}}
  steer_accepted  {worker_id, trigger_id}
  steer_applied   {worker_id, trigger_id, result{...}}
  worker.out_of_scope {worker_id, trigger_id, reason}
  worker.released {worker_id}

control plane → node
  node.registered {node_id}
  worker.create   {worker_id, dispatch_id, repo_target, repo, resume?}
  dispatch        {worker_id, dispatch_id, ticket{id, code, title, summary, source, thread_id, repo_target, resume?}}
  worker.steer    {worker_id, trigger_id, text}
  worker.release  {worker_id, reason}
  cancel          {ticket_id, worker_id}
  error           {reason}
```

Conventions:

- **One worker per dispatch.** The dispatch is persisted before `worker.create` is sent; the
  in-memory pending map is gone.
- **Frames are bound to the node.** A frame naming a worker that belongs to another node is
  rejected and audited.
- A result for a terminal dispatch is ignored; a late result cannot revive a cancelled or
  accepted ticket.
- A node without the `steer` capability keeps the old one-shot behavior; the control plane
  falls back to a ticket follow-up.

## Three sources of truth

| Source | Content | Where |
| --- | --- | --- |
| Domain | triggers, threads, tickets, candidates, workers, dispatches, subscriptions, verifications, router, outbox, audit, thread_links, thread_bindings, authorization_decisions, routing_decisions | SQLite (one file) |
| Session | transcripts, turns, `head_sha`, branch | index rows in the domain store + content-addressed files (named by `sha256`) |
| Code | fix branches | the code-hosting platform; Skein reads state and opens PRs, never merges |

Transcripts (big bytes) never go into SQLite; tickets are not copied anywhere else; **Skein
never merges code on anyone's behalf**.

The v6 schema adds four ledgers beside these tables: `thread_links` (canonical issue/PR
references for a Thread), `thread_bindings` (which work record owns a Thread, and whether it
may write), `authorization_decisions` (versioned human approval history, appended live by
every review) and `routing_decisions` (replayable Router decisions). Thread bindings are
written by ingest, worker activation and PR creation, and can be inspected or corrected by
hand through `/internal/bindings`; authorization decisions travel with a resume
(ids plus display-only context lines). Three invariants are database constraints rather
than conventions — **one active write binding per Thread**, **one active write subscription
per Thread and per Ticket**, and **one ready candidate per Ticket** — enforced by partial
unique indexes. See [schema-migrations.md](schema-migrations.md).

## Admission before models

`triggers.ingest` classifies an event by **code** before a model is asked:

```text
source disabled        → IGNORE
mention required, none → RECORD (or IGNORE, depending on the source policy)
too short              → RECORD
on the allow list      → PROCESS
```

Model judgement is spent on "how to fix this", not "is this worth answering". The policy is
data in `kv` (`admission:policies`), not prompt text.

## Router

The Router is the one human-facing agent. It has a `primary` session, saves its messages in
`router_messages`, and records turns in `router_turns`.

- `SKEIN_ROUTER=off`: no proactive loop; a person dispatches.
- `rules`: a staged ticket is auto-dispatched only when exactly one repository target is
  online; the Router records what it did.
- `model`: the model drives the proactive tick and the chat. The tick asks the model once
  what to do with the staged tickets, throttled to one call per 30 seconds per Router,
  and only `dispatch` and `cancel` are offered there. Both ticks enforce the per-source
  daily cap and the global active cap. Chat can choose `create_ticket`, `dispatch`,
  `cancel` or `inspect`; when `inspect` runs, its result is fed back to the model once so
  the answer can use it. The control plane re-checks every action and enforces
  permissions.
- `inspect` returns the ticket together with a bounded Context Bundle (see below).

The Router has no shell, no repository write and no merge. It is not the console's old
administrator Q&A page; that page was removed.


## Context bundles

`context.build_ticket_context` assembles a read-only bundle for one ticket from the durable
records, without copying transcripts or keeping a second conversation store:

- priority-ordered slices: `brief` (ticket summary, reproduction, acceptance), `decision`
  (latest authorization decisions), `delivery` (current candidate, dispatch, PR and both
  verification states), `service`, `incident`, `link` (thread links), `routing` (routing
  decisions) and `discussion` (recent triggers on the Thread);
- every slice carries `kind`, `id`, `source`, `version`, `audience: "internal"`, `text` and
  `refs`;
- secret-shaped strings are redacted and a fixed item/character budget (`max_items`,
  `max_chars`) caps the bundle; `truncated` and per-kind counts say what was left out;
- it is served by `GET /internal/tickets/{id}/context` (`read`) and included in the Router's
  `inspect` tool result. The bundle is a projection, not the Conversation/memory model
  proposed in [super-agent/README.md](super-agent/README.md): there is no persisted memory,
  cross-task retrieval or embedding store.

## Worker lifecycle and receipt

1. The control plane picks a node by repo target and capacity.
2. It persists a worker and a dispatch, then sends `worker.create`.
3. The node creates a worktree and HOME; no init model call.
4. The control plane sends `dispatch`; the node runs the agent, pushes, verifies and returns
   one result.
5. A successful result becomes a `candidates` row. The ticket points at the current candidate;
   a later result on the same ticket supersedes it instead of overwriting its head.
6. A follow-up with no live worker becomes a `resume` dispatch: the new worker checks out the
   current candidate's `head_sha` before running. The ticket is `revising` until the new
   candidate lands, so the old head cannot be approved meanwhile.
7. The control plane moves the ticket to `review`, stores the node's verification and opens a
   draft PR when the push succeeded. With an independent verifier configured, it also
   schedules its own check of the same head. Review names the current `candidate_id`; a stale
   confirmation is a conflict, not an approval.
8. Review (or cancel) sends `worker.release` and releases the Thread subscription.

The write slot moves in the transaction that activates a worker: `worker.created` releases
every other active writer of the same Thread and ticket before the new subscription becomes
active. A resume releases the ticket's current writer when it creates the replacement
worker and asks the displaced worker's node to drop its worktree; a failed dispatch
releases the failed worker's subscription. A Thread never has two live writers, and a stale
subscription cannot deliver a follow-up to a worker that has moved on.

The node receipt is the `verifications` row plus the dispatch result for the current
candidate: command, exit code, log tail, head SHA, branch, commits and diffstat. The control
plane records it from the node's report; it does not make the report independently true.

With `SKEIN_VERIFIER=local`, a second row in `control_verifications` records the control
plane's own run of `SKEIN_VERIFIER_COMMAND` against the same `head_sha`, in a disposable
worktree of the control-side clone and with a scrubbed environment. The two rows are never
merged: a node pass and a control failure is a `verification.mismatch` audit record, and
approval is refused while `SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION` is on. The local
backend is an honesty and reproducibility check, not a sandbox; use a container or microVM
backend before checking untrusted candidate code.

## Watchdog

The Watchdog is a separate process. It polls `GET /internal/signals` over HTTP and never opens
the domain database. When enabled, it turns a new signal into a trigger through
`POST /internal/triggers`; trigger idempotency makes repeated polls harmless.

## Explicitly not done

- Not merging code or making release decisions for a person.
- Not using a model to decide whether a message is worth answering in the default path.
- Not syncing credentials, dependency directories or whole workspaces.
- Not binding the core to one identity provider, one code host or one deployment.
- Not a Conversation / memory graph: context bundles are an on-demand read projection.

## Prototyped, not implemented

- **Router batching and a semantic slow path** — the Router is rules-first and dispatches one
  ticket at a time.
- **Per-PR ephemeral verification** — the node runs one command; there is no preview backend.
- **Multi-repo ChangeSets** — one ticket is one repository.
- **Strong worker isolation** — the node/container is the default boundary; the
  `systemd-run` sandbox is opt-in.
- **A second coding-agent adapter and a second forge.**
- **English-first console.**
