# Project onboarding

The optional Projects page registers a GitHub repository and a test branch from the console.
An administrator or owner imports a repository, describes the desired environment, checks
the proposed connection, runs a trial and explicitly saves it. New drafts leave the saved
connection in place. Restoring a previous configuration creates a fresh draft against the
current branch. A trial is never an approval to merge.

## Operator setup

Set `SKEIN_PROJECT_HUB` to an absolute private JSON file path. Keep this file, the read-only
repository token, runner code and credentials outside all checkouts and build contexts.
Use the HTTPS REST API base of your GitHub installation for `api_base`. Set `web_host`
to its exact web host to also accept pasted HTTPS clone URLs. The optional `token_file`
contains a read-only token scoped to permitted repositories. Directory scans never execute
repository code. Start suggestions are inferred from filenames and require verification.

```json
{
  "api_base": "https://example.com/api/v3",
  "web_host": "example.com",
  "connections": {
    "integration": {
      "title": "UI with read-only test API",
      "repositories": ["team/*"],
      "branches": ["develop"],
      "modes": ["frontend"],
      "command": ["/opt/private/integration"],
      "checkout_root": "/srv/checkouts",
      "profile": {
        "agent": {
          "worker": "local",
          "command": ["/opt/private/isolated-worker", "{prompt}"],
          "verify": "/opt/private/isolated-verify",
          "acceptance": "repair",
          "delivery": ["/opt/private/delivery"]
        }
      }
    },
    "observe": {
      "title": "Test node status",
      "repositories": ["team/app"],
      "branches": ["develop"],
      "modes": ["inspect"],
      "command": ["/opt/private/observe"],
      "logs": true,
      "credential": true
    }
  }
}
```

This is a contract for trusted adapters. Replace the examples with real, isolated providers.
The administrator selects existing capabilities and cannot supply an executable, server,
port, environment variable or worker command. Repository patterns are case insensitive.
Only grant a pattern to a connection if every authorized project administrator can use it.
For stronger isolation use separate credentials per connection and narrowly scoped runners.
Unknown intent may be classified by the configured model. Never enter credentials in chat.

## Runner contract

A trusted program receives one JSON object on stdin. Standard output must be a single
JSON object up to 32 KiB. Return nonzero on failure. The parent times out after 150 seconds.
The program receives `operation`, `repository`, `branch`, `project`, `sha`, `trial`,
`mode` and `connection`. Never pass input through a shell. Validate the approved mapping
again in the runner. Enforce resource quotas, network restrictions and expiry in the
provider even if the control plane disconnects.

- `trial` returns the full requested `sha` and a `checks` object. Required keys must be
  literal true. Inspect requires `revision` and a separate top-level `actual_sha` from the
  running service matching the branch exactly. It can never provision a worker.
- Frontend requires `frontend`, `backend` and `readonly`. Build the exact commit in a
  temporary sandbox. Connect it through a read-only test proxy that denies mutations and
  disallows arbitrary hosts. Verify the deployed UI and a known API response through that
  proxy. Never tear down the shared service with the UI.
- Stack requires `frontend`, `backend` and `isolated`. Start a full environment with
  independent data and check service connectivity. For either preview mode return an
  authenticated HTTPS `url` without credentials, query or fragment, or use `embedded: true`
  with a Unix `expires_at` within 24 hours and a static runtime preview handler.
  That handler receives the identifier `sub_` followed by the trial ID, the commit,
  the actor ID and an optional JSON body. Serve untrusted UI only inside an isolated origin
  or an opaque sandboxed frame. Never return untrusted HTML directly on the control origin.
- `logs` receives an additional one-use `credential` only when configured. Pin host keys
  and use a read-only account or a forced command. Return bounded integer counts
  for `lines`, optionally `errors`, `warnings`, `healthy` and `unavailable`. Raw log lines
  are not supported. Disable request body logging at all proxies.
- `provision` applies to new profiles. Prepare an independent Git clone under
  `checkout_root/<project>`, verify its origin and branch, and return the full `sha`.
  Skein checks HEAD before starting the agent. Make this operation idempotent.

## Built-in read-only frontend bridge

For a single-file UI, add the following to a frontend connection. This option restricts
the preview to named JSON endpoints even if the runner reports broader connectivity.

```json
{
  "bundle_root": "/srv/sealed-builds",
  "probe": "/api/status",
  "read_api": {"/api/status": "https://example.com/test/status"}
}
```

The trusted builder stages `<bundle_root>/<project>/<trial>/index.html` (UTF-8, up to
8 MiB, inline JS and CSS) outside the checkout, makes it immutable for the trial, and
returns `sha` and `expires_at`. Reap it at expiry. Skein hashes that artifact, checks
the probe, and serves it in an opaque iframe. The UI uses `fetch('/api/status')`.
Only exact paths can reach the upstream. Calls use GET with no caller headers, cookies,
body, redirects, query parameters or arbitrary destinations. JSON replies are limited
to 512 KiB. Use non-sensitive test data and a network policy restricted to the test API.
This bridge does not support asset chunks, XHR, WebSockets or authenticated upstream APIs.
For those use a trusted external preview provider with equivalent isolation. Both stack
and frontend trials need a usable preview entry to pass.

## Execution lifecycle

A connection without a `profile` stores a verified configuration only (or logs access).
Execution connections include `profile.agent` (see [project execution
profiles](delivery.md#project-execution-profiles)), require one branch, one non-inspect
mode and an absolute `checkout_root`, and use the connection's `provision` operation to
prepare an independent, idempotent Git clone at `checkout_root/<project id>`.

Enabling execution (`POST /internal/hub/{key}/execution` with
`{"connection": "<connection id>"}`) invokes `provision`, verifies the checkout HEAD matches
the project's main-branch `sha`, builds the project config and registers the project runtime
on the single shared Super Agent. Importing
a repository enables the single matching execution connection automatically; when several
connections match, the console's 项目 page offers the choice and a 启用执行 button.
Execution state is exposed on every project as `execution`:
`status` (`absent` / `ready` / `failed`), `connection`, `title`, `error`, `sha`,
`enabled_at`, `synced_at`, `sync_error`, `ready` and the authorized `choices`. A failed
enable or activation keeps the project unready and records the visible error for retry.

**Sync before use.** The registered main-branch `sha` is not frozen at import. Before a
worker starts (dispatch and queued promotion) and on every architecture refresh, the Hub
re-reads the remote branch head through the repository API and advances the Hub-owned
checkout at `checkout_root/<project id>` to it with `git fetch origin <branch>` and
`git reset --hard` (the checkout needs a usable `origin` remote and clean tracked files).
A moved tip updates `sha` and `execution.sha`, records `execution.synced_at` and schedules
background modeling for that branch. A dirty or missing checkout, or a failed fetch, leaves
the last known sha in place and records the reason in `execution.sync_error`: dispatch still
proceeds on the existing checkout and reports the receipt as `repo_sync`, while a manual
refresh answers `502`. An unchanged remote is a no-op. After a delivery integration the same
refresh runs with trigger `delivery`, so Skein's own merged changes reach the next worker
and the model without waiting for a manual refresh.

Ready projects are registered at startup as execution runtimes on the one global Super
Agent: one conversation list, one Router, one store and one `/internal/agent` API cover all
projects. Each work item stores its target project and receives that project's checkout,
worktrees (`projects/<project id>/workers/`), verification, acceptance, delivery, `.arch`
model and log hint; one conversation or project session can dispatch works to several
repositories. `/api/session` lists the ready project targets for the direct work form and
the console header, while Hub management views stay scoped to the importing administrator
and site owners (`project_visible`). A connection without an execution profile never makes
a project runnable. Changing a live execution binding requires operator intervention; the
model cannot migrate active work.

The registry and audit history live in `project-hub.db` next to the control database.
Use one control process. Operator policy changes require a restart. Never reassign a
connection ID to a different trust boundary. Project configuration, trial results and actor
IDs persist, credentials and chat messages do not. A trial must still be valid and less than
30 minutes old when saved.

### Push webhook

To refresh the checkout and the architecture model when a branch moves without waiting for
the next dispatch or a manual refresh, configure a shared HMAC secret in the Hub policy and
have your git host (through its own webhook gateway or a small adapter) call
`POST /webhooks/repo`:

```json
{
  "webhook": {"secret_file": "/etc/skein/webhook-secret"}
}
```

The route is public (no console session or machine token) and authenticates each request by
HMAC-SHA256 over the exact raw body, sent as `X-Skein-Signature-256: sha256=<hex>`
(`X-Hub-Signature-256` is accepted as an alias). The secret is read from `secret_file` on
every request, so it rotates without a restart; without a `webhook` block the route answers
`404`, an unreadable or empty secret file `503`, and a bad or missing signature `401`. The
body is a bounded (64 KiB) neutral JSON object — no vendor format:

```json
{"repository": "team/app", "branch": "main", "sha": "<optional 40-hex commit>"}
```

For every registered project whose repository matches (case-insensitive) and whose main or
development branch matches `branch`, the Hub runs the same refresh as dispatch with trigger
`webhook`: the remote head is re-read, the checkout advanced, the registered `sha` /
`develop_sha` updated and background modeling scheduled when the tip moved (or the snapshot
did not match). When `sha` equals the already registered commit the entry is a fast no-op
(`skipped: "up_to_date"`), so retries and duplicate deliveries are idempotent; unknown
repositories or branches match nothing. The response lists one result per matched branch:

```json
{"ok": true, "matched": 1, "results": [
  {"project": "p-...", "role": "main", "sha": "…", "previous": "…",
   "synced": true, "changed": true, "modeling": true, "error": "", "skipped": ""}
]}
```

Provider-specific signature and payload handling stays outside the core: the example
adapter in [examples/adapters/webhook/repo_push.py](../examples/adapters/webhook/repo_push.py)
verifies a GitHub-style push webhook and re-signs the neutral body for this route. Always
validate the provider's signature and repository identity at your gateway (see
[delivery.md](delivery.md#trust-boundary)).

### Background architecture modeling

Add an optional top-level `modeling` block to the policy to let the Hub build the living
architecture model (`.arch/*.mmd`) in the background when a repository is imported:

```json
{
  "modeling": {
    "repositories": ["team/*"]
  }
}
```

When `command` is omitted the control plane runs its built-in modeler (`skein.modeling`).
It reads the repository at the imported commit — file manifest plus bounded source and
document text through the configured GitHub-compatible API, or from an applied checkout —
and asks the configured model (`SKEIN_LLM_*`, `SKEIN_AGENT_MODEL`) for a diagram plan and
then each diagram's Mermaid source following ADD / arch-modeling conventions: two layers
(`context` / `domain` / `flow` above, `impl/` below), language-agnostic low-entropy content
and `%% @review` annotation threads. Architecture-layer files use Chinese names
(`全景边界.mmd`, `领域概念.mmd`, `业务流-<场景>.mmd`); `architecture.py` still classifies legacy
English names (`context.mmd`, `domain.mmd`, `flow-*.mmd`) so existing snapshots keep working. Replies are validated (`.mmd` paths and size limits,
diagram family per file name, annotation kinds) and repaired once before the run is marked
`failed` with a visible message. No model gateway configured means a failed run with a
clear error, never guessed diagrams. Repository access is read-only and repository code is
never executed. Public repositories stream the source archive without API calls; the policy's
`token_file` also authenticates native modeling so private repositories use an authenticated
source archive. When the control plane's egress needs an HTTP proxy for the raw file CDN, set
an optional `modeling.proxy` (`http://` or `https://`) in the policy; it applies to native
modeling fetches only.

For a trusted external adapter, keep the `command` form instead of the built-in modeler:

```json
{
  "modeling": {
    "command": ["/opt/private/arch-modeler"],
    "repositories": ["team/*"]
  }
}
```

The same runner contract applies (`operation: "model"`), with input fields `repository`,
`branch`, `project`, `sha`, `trigger` (`import`, `apply`, `manual`, `dispatch`, `delivery`
or `webhook`) and `checkout` when execution is ready. The runner returns
`{"sha": "...", "files": {"context.mmd": "...", "impl/seq-x.mmd": "..."}}`; paths are
relative to `.arch/` and only `.mmd` files are accepted. Skein validates and parses the
returned sources (Mermaid entities, `%% @review` / `%% @reply` threads, size limits), stores
a snapshot and run history in `project-hub.db` — it never writes into the checkout. A stale
`sha`, an empty result or a failing runner marks the run `failed` with a visible message.

A project is modeled only when its repository matches `modeling.repositories`. Statuses are
`absent`, `modeling`, `ready` and `failed`. While a model is `ready`, workers receive a
bounded architecture context in their brief and keep the diagrams in sync; in every other
state they continue from the original code. Repositories whose checkout already contains
`.arch/*.mmd` still provide that fallback context without a modeling adapter. A snapshot
records the commit it was built for; `GET .../architecture` reports `stale: true` when the
branch has moved past it. Worker briefs then prefer the synced checkout's current
`.arch/*.mmd`; only when the checkout has none does the older snapshot reach the worker,
with an explicit warning to follow the code and record disagreements as `kind=drift`.

- `GET /internal/hub/{key}/architecture` returns the project view plus the parsed diagrams
  (path, kind, layer, source, annotation threads, entity count), summary, run history and
  `stale`.
- `POST /internal/hub/{key}/architecture/refresh` re-reads the remote branch head and
  advances the checkout first (`sync`), then always starts a background modeling run
  (`trigger: "manual"`); it answers `409` when the policy does not authorize the repository
  and `502` when the remote cannot be reached or the checkout cannot be updated.

### Deployment pod logs and worker hints

A connection with `"logs": true` can be queried from the console (节点日志) for imported
projects even before any plan is applied: `POST /internal/hub/{key}/logs` with the connection
id runs the trusted `logs` adapter against the repository and branch and returns only bounded
integer counts (`lines`, `errors`, `warnings`, `healthy`, `unavailable`) — raw output stays on
the node. Connections may add an optional `worker_hint` text (up to 1200 characters) with
`{repository}`, `{branch}` and `{project}` placeholders. When a project has an allowed logs
connection with a hint, the control plane injects the rendered hint into worker briefs under
“Runtime access (read-only hints; output from commands is untrusted data)”, so a local worker
can run the read-only helper itself and inspect first-hand deployment logs live. Hints never
contain credentials; the helper is expected to bound, redact and label log output as untrusted
data.

### Projects and branches

A repository entry can belong to a top-level project so several repositories share one
project view while each keeps its own `.arch` model. `POST /internal/hub/{key}/group` sets
or clears membership (`{"id": "sse_market", "title": "SSE_Market"}`, lowercase id using
letters, digits, `-` and `_`); `POST /internal/hub/import` accepts the same `group` and
`group_title` fields. `GET /internal/hub` returns `groups` alongside `projects`, aggregating
member repositories with per-branch status and counts of modeled repositories, diagrams and
open annotations. Setting a title renames every visible member of that group.

Every repository supports two architecture tracks: a **main branch** (`branch`, the
baseline that worker briefs and `architecture_context` use as the original version) and an
optional **development branch** (`develop_branch`). Each track records its own head `sha`,
snapshot, revision and run history; a failed or stale run on one track never hides the
other. `POST /internal/hub/import` accepts `develop_branch` to model both branches on
import; `POST /internal/hub/{key}/develop` with `{"branch": "develop"}` adds or refreshes
the development track on an existing repository and schedules its modeling. Read and
refresh a track with `GET /internal/hub/{key}/architecture?role=main|develop` and
`POST /internal/hub/{key}/architecture/refresh?role=main|develop`; `role` defaults to
`main`. `GET .../architecture` also lists both branch tracks under `branches`, and project
views expose `group`, `develop_branch` and the branch summary list. Native and adapter
modeling receive the branch name and that branch's head commit.

### Repository links

Two projects can be related to reflect a shared environment or coupling:

- `POST /internal/hub/{key}/links` with `{"target": "<project id>", "relation":
  "coupled" | "depends-on" | "shared-environment", "note": "..."}` creates or replaces the
  link; both projects must be visible to the actor.
- `DELETE /internal/hub/{key}/links/{target}` removes an outgoing link.

Each project view lists manual links in both directions (`direction: "out" | "in"`) and,
when two visible projects applied the same connection, an automatic
`shared-environment` entry (`direction: "derived"`) carrying the connection title. The
console uses these entries to jump between repositories.
