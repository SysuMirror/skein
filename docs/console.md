# Console

> Vue 3 + naive-ui; built into `services/console/dist` and served by the control plane at
> `/console/`. The app is on the current trigger / worker / receipt API.
>
> UI copy is Chinese today; English-first is roadmap. Source labels such as `webhook`, `chat`
> or `manual` are display strings supplied by connectors, not core concepts.

## Pages

| Route | Page | Data | What you can do |
| --- | --- | --- | --- |
| `/today` | Today | `/internal/stream` | The deck, the loop ribbon, approve/reject, see what is stuck |
| `/agent` | Agent | `/internal/router/chat`, `/internal/router/thread/primary`, `/internal/router/state` | Talk to the one continuous Router; pause/resume auto-dispatch and see its budgets |
| `/tickets`, `/tickets/:id` | Tickets | `/internal/tickets`, `/internal/tickets/{id}`, `/internal/triggers` | List; file a manual ticket; dispatch; accept/reject; receipt, triggers, workers and verifications in the drawer |
| `/fleet` | Operations · overview | `/internal/topology` | Force-directed map (nodes / tickets / workers) and the recent-dispatch table |
| `/nodes`, `/nodes/:id` | Operations · nodes | `/internal/nodes` | Status, repository targets, capabilities, capacity, last heartbeat |
| `/workers`, `/workers/:id` | Operations · workers | `/internal/workers`, `/internal/workers/{id}` | Worker list; current dispatch; transcript turns uploaded by the node |
| `/events` | Operations · triggers | `/internal/triggers`, `/internal/threads/{id}` | Every trigger with its admission verdict; open the Thread to see all tickets and triggers |
| `/calls` | Operations · sessions | `/internal/llm/sessions`, `/internal/llm/calls` | Each model call: prompt, response, tokens, latency |
| `/signals` | Operations · signals | `/internal/signals` | Dispatch failures, timeouts and offline nodes that still hold work |
| `/connectors` | Operations · connectors | `/internal/connectors` | Issue, rotate, revoke credentials; set callbacks |
| `/about` | About | — | What this is |

Interaction conventions:

- **The delivery receipt** (ticket drawer) shows the verification command, exit code, log
  tail, head SHA, branch, whether the branch was pushed, the base branch and the draft PR when
  one exists. The verification is labeled **node-reported**, and approval is refused unless
  the latest verification passed. An unpushed branch is stated plainly; there is no shared
  test environment.
- **Recent dispatches** (operations overview) lists time, ticket, repository target, node,
  state and detail, with failed rows highlighted — a failed dispatch has to be visible without
  asking.
- **Dispatch asks for a repository target** the first time; the choice is remembered per
  ticket for the session. `repo_target_required`, `no_node`, `already_dispatched` and
  `node_not_connected` are reported instead of silently doing nothing.
- **Filing a ticket** writes a trigger with source `manual` through the same admission path as
  every other source. The `(source, external_id)` pair is the idempotency key.
- **Review is a person's decision.** A machine token cannot approve or reject, and nothing is
  merged automatically.
- Deep links work for tickets, workers and nodes.

## What each role sees

The console hides what a role cannot do; the server enforces it regardless.

| | member | admin | owner |
| --- | --- | --- | --- |
| Read everything | ✓ | ✓ | ✓ |
| File a manual ticket | ✓ | ✓ | ✓ |
| Dispatch / cancel | | ✓ | ✓ |
| Approve / reject a delivery | | ✓ | ✓ |
| Agent (Router chat) | | ✓ | ✓ |
| Connectors page | | ✓ | ✓ |
| Node tokens (`skein node`) | | ✓ | ✓ |

The machine token can do everything except actions reserved for people: approving/rejecting a
delivery and talking to the Router.

## Live updates

`GET /internal/stream` computes a snapshot every 2 seconds (summary, signals, the last 100
tickets, topology, the last 20 triggers) and compares it with the previous frame: a change is
sent as `event: snapshot`, silence as `event: ping` every 15 seconds.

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

Restrained, with one exception: the Today page may visualise the whole state (the radar and
the loop ribbon) because it is the one page that must be understood at a glance. Every dot
and every stage maps to a real object. No 3D, particles or parallax anywhere else; motion
only where state changes.

- All looping animation respects `prefers-reduced-motion: reduce`.
- With no data the radar and ribbon degrade quietly (empty rings, zeros) — never demo data.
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
