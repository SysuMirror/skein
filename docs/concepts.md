# Core concepts

> Skein is source-agnostic. A forum, a chat, an issue tracker, a CI job and a monitoring
> alert are all the same shape to the control plane: an event with a source, a thread and an
> idempotent id. This page defines that shape. Deployment-specific examples live in
> [deployment-profiles/](deployment-profiles/), not here.

## The chain

```text
Source → Connector → Trigger → Thread → Ticket → Worker → Verification → Receipt → Human
```

The Router is the long-term human-facing agent that sits beside this chain. It is roadmap,
not a requirement for using Skein today.

## Core concepts (today)

### Source

Where an event came from: a forum, a chat, an issue tracker, a CI job, a monitoring system,
an email thread. A source is a **label and a policy boundary**, not a process. It answers:
"which trust rules, rate limits and allowlists apply to this event?"

**Not** a connector, and not a repository.

### Connector

A small adapter that receives or observes events from one source, verifies their
authenticity, normalizes them into a Trigger, and submits them to the control plane. A
connector has its own scoped credential. It has no repository write access, no control-plane
database access, and no cluster credentials.

The code still calls this credential an **assistant**. "Connector" is the open-source name;
the credential, the public API and the callback signature are the same thing. See
[connectors.md](connectors.md).

**Not** the control plane, and not a worker.

### Trigger

One normalized, idempotent event:

```json
{
  "source": "community",
  "external_id": "post:42",
  "thread_key": "post:42",
  "actor": "user:278",
  "text": "The sign-in button is off screen on phones",
  "mentioned": false,
  "payload": {}
}
```

A trigger may be ignored, recorded, or turned into a ticket. `(source, external_id)` is the
idempotency key. A trigger is **not** a ticket.

### Thread

The stable identity of a conversation: a forum post and its replies, a pull request and its
review comments, a chat thread. A Thread groups triggers and tickets so that a follow-up can
find the work that is already happening. It is **not** a session and not a ticket.

### Ticket

The unit of work a person tracks: provenance, status, the Thread it belongs to, and what was
delivered. A ticket moves through `staged → assigned → running → review → done / rejected`;
a staged ticket can also be closed as `rejected` without being dispatched (duplicate or no
longer wanted).
A staged ticket that is too big can be split into smaller child tickets (`split`), each
with its own thread and a link to its parent. It is **not** a worker and not a branch.

### Worker

One isolated coding-agent session on a node: one repository, one worktree, one branch. A
worker edits, commits and pushes a fix branch, and reports progress to the control plane. It
does not talk to the end user, does not open pull requests, and does not merge. It is **not**
the Router.

### Verification

A check that runs against a change and produces evidence: a command, an exit code, a log
tail, a head SHA — later, a disposable preview environment with a URL and a TTL. Verification
is **not** the shared test environment.

### Receipt

The control-plane-generated evidence bundle attached to a change. The agent never writes its
own receipt. The first version contains only what the control plane can actually produce:
the command, its exit code, the log tail and the head SHA. Preview URLs, image digests, cost
and sandbox attestation are added only when they are real. A receipt is **not** a claim by
the agent.

### Human

The person who approves or rejects the receipt and the draft pull request. Skein never
merges and never approves on its own. The human gate is the product boundary, not a
temporary limitation.

## Current behavior (0.2.0)

- Connectors submit triggers; `(source, external_id)` is the idempotency key and a Thread is
  keyed by `(source, thread_key)`.
- Admission is deterministic (`ignore`, `record`, `process`) and runs before any ticket is
  created. An active worker subscription makes a follow-up trigger direct-through; otherwise
  it joins the Thread's active ticket or creates a new one.
- Tickets move through `staged → assigned → running → review → done/rejected`. A machine
  token can dispatch and cancel, but review and Router chat are human-only.
- The Router is a real, persistent object: it can report state with no model, use
  rules-first auto-dispatch, or use a model for chat actions. It never merges.
- A worker result becomes a receipt: command, exit code, log tail and head SHA. The branch and
  draft PR are recorded only when the node truthfully reports a push.
- Not implemented yet: per-PR ephemeral verification, multi-repo ChangeSets, and strong
  worker isolation by default.

[status.md](status.md) is the authority for each row.

## Roadmap concepts

These are not implemented today. They are named here so the documentation and the code can
grow in the same direction.

- **ChangeSet** — a group of repository-scoped work items and pull requests that must be
  reviewed and verified together. It is **not** a branch and not a single pull request.
- **Deployment profile** — a named bundle of sources, connectors, repository targets,
  policies and verification backends for one deployment. A community forum is one profile;
  a GitHub-only team is another. Profiles are examples and configuration, not core code.

## Repository targets, not "platforms"

Older docs use **platform** for "a repository a node serves". That name collides with "the
source platform" (a forum, a chat). Current code and documentation use **repo target**: the
repository, its forge slug, its base branch and the local clone on a node.

## A worked example

A community forum is one deployment profile, not a core concept:

```text
Source:       community          (a policy label)
Connector:    community-forum    (a webhook adapter with its own key)
Trigger:      {source: "community", external_id: "post:42", thread_key: "post:42", ...}
Thread:       community:post:42
Ticket:       SK-…              (created only if the trigger is accepted)
Repo target:  acme/app          (the repository a node serves)
Worker:       one worktree, one branch, one agent session
Verification: the repository's test command, run by the control plane
Receipt:      command + exit code + log tail + head SHA
Human:        approves or rejects the draft PR
```

A chat message, a GitHub issue and a monitoring alert use the same chain with a different
connector and a different source policy. The core does not know which one it is.

## What is deliberately not a concept

- A **model**, an **IDE**, a **CI system**, or a **general workflow builder**.
- A **session** the user must manage. Sessions are an implementation detail; the ticket and
  the Thread are the durable objects.
- A **platform-specific field** such as a forum's parent-post id. The connector normalizes it
  into `thread_key`; the core never sees it.
