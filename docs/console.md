# Console

> Vue 3 + naive-ui; built into `services/console/dist` and served by the control plane at
> `/console/`. The app is on the current trigger / worker / receipt API.
>
> UI copy is Chinese today; English-first is roadmap. Source labels such as `webhook`, `chat`
> or `manual` are display strings supplied by connectors, not core concepts.

## Pages

| Route | Page | Data | What you can do |
| --- | --- | --- | --- |
| `/inbox` (`/today` redirects here) | Today | `/internal/stream` | Live formation (nodes on two wings, the human review gate at the apex), a situation line, counters, the review/staged/stuck lanes, the「待我处理」inbox (review / changes / decision / blocked / disclosure), activity, fleet health and the review ledger |
| `/agent`, `/agent/:session` | Agent | `/internal/router/chat`, `/internal/router/thread/{session}`, `/internal/router/sessions`, `/internal/router/state` | One page per Router conversation; `/agent` starts a new one, the sidebar lists recent sessions; a right rail shows auto-dispatch state, budgets and pause/resume |
| `/core/chat`, `/core/works`, `/core/works/:ref`, `/core/memories`, `/core/activity` | Super Agent (`/core` sub-tabs: 对话 / 工作项 / 记忆 / 流水) | `/internal/agent/*` (mounted only with `SKEIN_AGENT=1`) | **对话**: talk to the core Router (`POST /internal/agent/chat`, 200 s wait, the reply lands in `/threads`), with a state strip (loop, model, driver, in-flight workers, queued events, open reports). **工作项**: list with status filters, "file work" form (title, summary, acceptance lines, scope allow/deny, plan-first), a「待决定的上报」strip for every open plan/concern/proposal/blocker with approve / request_changes / reject, and a per-work detail: acceptance, scope, dispatch / steer / cancel, the submission for review (branch, head, changed files, verification state and log, the worker's note, approve / reject — approval records the verdict, it never merges), reports, sessions and the decision ledger. **记忆**: search/recall, add and forget durable memories. **流水**: the newest events and decisions, refreshed every 5 s |
| `/tickets`, `/tickets/:id` | Tickets | `/internal/tickets`, `/internal/tickets/{id}`, `/internal/triggers` | List; file a manual ticket; the ticket page dispatches, cancels, closes a staged duplicate as rejected, accepts / rejects / requests changes, records accept-or-reject verdicts on follow-ups, and holds the receipt (with the scope check), triggers, workers, verifications, the split parent/children and the repository baseline (with a re-probe button) |
| `/fleet` | Operations · overview | `/internal/topology` | Force-directed map (nodes / tickets / workers) and the recent-dispatch table |
| `/nodes`, `/nodes/:id` | Operations · nodes | `/internal/nodes` | Status, repository targets, capabilities, capacity, last heartbeat |
| `/workers`, `/workers/:id` | Operations · workers | `/internal/workers`, `/internal/workers/{id}` | Worker list; current dispatch; transcript turns uploaded by the node |
| `/events` | Operations · triggers | `/internal/triggers`, `/internal/threads/{id}` | Every trigger with its admission verdict; open the Thread to see all tickets and triggers |
| `/calls` | Operations · sessions | `/internal/llm/sessions`, `/internal/llm/calls` | Each model call: prompt, response, tokens, latency |
| `/signals` | Operations · signals | `/internal/signals` | Dispatch failures, stalled and timed-out dispatches, and offline nodes that still hold work |
| `/connectors` | Operations · connectors | `/internal/connectors` | Issue, rotate, revoke credentials; set callbacks |
| `/about` | About | — | What this is |

Interaction conventions:

- **The delivery receipt** (ticket page) is bound to the current candidate: verification
  command, exit code, log tail, head SHA, branch, whether the branch was pushed, the base
  branch and the draft PR. The node's verification is labeled **node-reported**. When a
  control-side verifier is configured, the page also shows the control plane's own check of
  the same head and whether the two disagree; approval is refused unless the required
  evidence passed. While a follow-up is being built the ticket is `revising`: approval is
  disabled, rejection still uses the last ready candidate. An unpushed branch is stated
  plainly; there is no shared test environment. With scope rules on the ticket, the receipt
  lists the rules and marks out-of-scope files (or an unverifiable report) and approval is
  refused (`scope_violation` / `scope_unverified`).
- **Request changes** is a review outcome next to approve and reject: the reviewer writes
  what to change, the ticket moves to `revising` (its card appears in the inbox「修改」
  column) and the comment reaches the retained worker or resumes from the candidate.
- **Follow-ups carry an outcome**: a completed follow-up shows 有新改动 or 未产生新提交 with
  the worker's note, and a reviewer can mark one completed follow-up as accepted or not
  accepted; the verdict is kept in the decision ledger.
- **Stalled work is visible**: the ticket page warns when a running dispatch has not
  reported progress for five minutes, and the signals view lists `dispatch_stalled`.
- **Recent dispatches** (operations overview) lists time, ticket, repository target, node,
  state and detail, with failed rows highlighted — a failed dispatch has to be visible without
  asking.
- **Dispatch asks for a repository target** when several online targets are available;
  `repo_target_required`, `no_node`, `already_dispatched` and `node_not_connected` are
  reported instead of silently doing nothing.
- **Filing a ticket** writes a trigger with source `manual` through the same admission path as
  every other source. The `(source, external_id)` pair is the idempotency key.
- **Review is a person's decision.** A machine token cannot approve, request changes or
  reject, nor record a follow-up verdict, and nothing is merged automatically.
- **The Super Agent core has its own navigation entry** (超级代理). It appears only while
  `/internal/agent/state` answers; when the control plane runs without `SKEIN_AGENT=1` the
  entry stays hidden (a direct `/core` link explains how to enable the core). Core pages
  poll their reads a few seconds apart, and every action (file, dispatch, steer, cancel,
  plan decision, review, memory) is sent to `/internal/agent/*`, which re-checks the same
  permissions as the rest of the console; a member sees the pages read-only.
- **A plan decision reaches the worker; a submission approval does not merge.** Approving or
  asking for changes on a plan report resumes the worker in the core; approving a submission
  records the verdict and releases the session's worktree, while the branch stays for a
  person to merge. Sending a submission back (退回修改, note required) marks it 待修订 and
  the same worker posts a new revision of the branch, which appears on the same card.
- Deep links work for tickets, workers and nodes, and for a core work item
  (`/core/works/W-XXXXXX`).

## What each role sees

The console hides what a role cannot do; the server enforces it regardless.

| | member | admin | owner |
| --- | --- | --- | --- |
| Read everything (incl. core works, reports, ledger, memory) | ✓ | ✓ | ✓ |
| File a manual ticket or a core work item | ✓ | ✓ | ✓ |
| Dispatch / cancel / steer (tickets and core work) | | ✓ | ✓ |
| Approve / reject / request changes a delivery, plan or report | | ✓ | ✓ |
| Agent (Router chat, core chat) | | ✓ | ✓ |
| Connectors page | | ✓ | ✓ |
| Node tokens (`skein node`) | | ✓ | ✓ |
| Remember / forget core memories | | ✓ | ✓ |

The machine token can do everything except actions reserved for people: approving/rejecting a
delivery, deciding a plan or report, and talking to a Router.

## Live updates

`GET /internal/stream` uses one shared snapshot poller for all connected consoles: the
snapshot (summary, signals, the last 100 tickets, topology, the last 20 triggers) is
computed every 2 seconds once. Each subscriber compares its digest with the previous frame:
a change is sent as `event: snapshot`, silence as `event: ping` every 15 seconds.

- The client reads the stream with `fetch` (not `EventSource`) so the cookie set by the
  deployment's auth system and the abort signal work; no token is stored in the browser.
- Reconnects back off 1s → 2s → … → 15s; a 401 clears the connection and shows the landing
  page with the external login link.
- The header shows the state of this connection: “realtime” when open, “polling” when not
  (pages then poll every 10–15 s).
- Every connection starts with a full snapshot, so a reload never depends on a REST
  first-paint.

## Sign-in

The console has **no login form**. It asks `GET /api/session` for the provider and the
external URLs:

| Response | What the landing page shows |
| --- | --- |
| `{"provider": "http", "login_url": "…"}` | a button to the deployment's SSO login page |
| `{"provider": "headers"}` without a login URL | “login is handled by the deployment's auth gateway” |
| `{"provider": ""}` | “authentication is not configured” |
| 503 | keeps the signed-in state it already had; shows a degraded banner |

After the external login sets its cookie, reloading the console resolves the identity.
`POST /api/session/logout` revokes the upstream session when the provider supports it and
returns a `logout_url`. See [authentication.md](authentication.md).

## Tech choices

| Item | Choice | Note |
| --- | --- | --- |
| Framework | Vue 3 + Vite + TypeScript | `vue-tsc` typechecks during `npm run build` |
| Components | naive-ui | |
| State | Pinia | `store.ts` holds the session, role and permissions |
| Graph | hand-drawn force layout (`MeshGraph.vue`) | data assembly separate from drawing |
| Live | SSE with polling fallback | above |

## Visual and motion

An enterprise admin console in the Ant Design / Arco tradition: a cool neutral canvas,
white cards, one blue primary, all-sans typography, monospace only for identifiers and
timestamps. The shell is a Codex-style left sidebar: brand, "new conversation", the main
navigation, the recent Router conversations (each `/agent/<session>` is a real, resumable
conversation), the operations group, and connection/user state at the bottom. No top bar.

There is still one display centrepiece: the home is a live formation map, not a generic
dashboard. Nodes sit on two wings, review tickets ring the human gate at the apex, and
active dispatches draw arcs toward it. Every mark maps to a real node, worker, ticket or
dispatch; empty wings stay empty and say so.

- Every ticket shown in the lanes maps to a real staged, review, revising or stuck object;
  empty lanes say what is missing instead of showing demo data.
- All looping animation respects `prefers-reduced-motion: reduce`.
- UI copy is Chinese for now; identifiers appear only where they help troubleshooting. Making
  the copy translatable (i18n extraction) is a known follow-up.

## Build and smoke

```bash
cd services/console && npm ci && npm run build     # → dist/, mounted by the control plane
node deploy/scripts/console-smoke.mjs               # smoke test (control plane running)
```

On Windows, `services\control\preview.bat` starts a control plane on `127.0.0.1:7800` with a
fresh local database, a mock external SSO, and the token `dev` for machine calls; open
`/console/` and use the external login button.
