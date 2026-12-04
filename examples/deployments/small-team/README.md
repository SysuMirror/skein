# Example deployment: a small team

> **Status: example. Not the core contract.** Every host, account and repository below is a
> placeholder. A real deployment maps its own sources, connectors and repositories onto the
> generic concepts in [../../../docs/concepts.md](../../../docs/concepts.md).

## The situation

A small team maintains a web app, an API and a couple of stand-alone services. Feedback
arrives from a community forum and a monitoring system. The team wants an accepted item to
become a ticket, a worker to fix it on the team's own node, and a person to approve a draft
pull request. Nothing is merged automatically.

## Topology

```text
                    ┌──────────────────────── control plane host ─────────────────────────┐
browser ─ https://skein.example.com/console/ ─ nginx ─ control plane 127.0.0.1:7800 ─ SQLite + blobs
                    │      │                                                          │
                    │      ├── external auth service (session verify / login page)      │
                    │      └── /api/agent/channel (WebSocket)                           │
                    └── /api/v1/triggers ←── connectors (community, monitoring)        │
                                    │
                    ┌───────────────┴─────────── execution node (one container) ────────┐
                    │  node-agent ── one worker per ticket (own worktree + own HOME)     │
                    │  repos/web  repos/api  repos/worker  … (one writable deploy key each)│
                    └───────────────────────────────────────────────────────────────────┘
```

Only the control plane is exposed over HTTPS; nodes dial out, so no inbound port is needed.

## Control plane

Environment file (`/etc/skein/env`, mode 600):

```ini
SKEIN_DB=/var/lib/skein/skein.db
SKEIN_BLOB_ROOT=/var/lib/skein/blobs
SKEIN_HOST=127.0.0.1
SKEIN_PORT=7800
SKEIN_CONTROL_URL=https://skein.example.com
SKEIN_TOKEN=<32 random bytes>
SKEIN_NODE_TOKENS={"node-1":"snt_…"}   # issue with: skein node issue --node-id node-1

# External identity. This example calls the team's existing session-verify API.
SKEIN_AUTH_PROVIDER=http
SKEIN_AUTH_SESSION_COOKIE=team_sso_sid
SKEIN_AUTH_VERIFY_URL=https://sso.example.com/api/session/verify
SKEIN_AUTH_REVOKE_URL=https://sso.example.com/api/session/revoke
SKEIN_AUTH_VERIFY_FORMAT=form
SKEIN_AUTH_CLIENT_ID=<client id>
SKEIN_AUTH_CLIENT_SECRET=<client secret>
SKEIN_AUTH_LOGIN_URL=https://sso.example.com/login
SKEIN_AUTH_LOGOUT_URL=https://sso.example.com/logout
SKEIN_AUTH_REQUIRE_INTERNAL=1
SKEIN_AUTH_DEFAULT_ROLE=member

# The Router's optional model gateway; rules-first works without it.
SKEIN_ROUTER=rules
SKEIN_ROUTER_MODEL=<model>
SKEIN_LLM_BASE=https://api.example-llm.com/v1
SKEIN_LLM_KEY=<key>

# draft PRs after a worker pushes a branch
SKEIN_GITHUB_TOKEN=<fine-grained token: Contents read + Pull requests read/write>
SKEIN_GITHUB_REPOS={
  "web":       {"slug": "example-org/web", "base": "develop"},
  "web-alerts":{"slug": "example-org/web", "base": "develop"},
  "api":       {"slug": "example-org/api", "base": "develop"}
}

# the optional external watchdog
SKEIN_WATCHDOG=1
SKEIN_WATCHDOG_INTERVAL=300

# the first connector: a community forum webhook
SKEIN_PUBLIC_URL=https://skein.example.com
SKEIN_CONNECTORS=[{"name":"inbox","purpose":"turns community posts into tickets","source":"community","key":"skein_ct_…"}]
```

Configuration lessons:

- **One repository can answer to several source names.** `web` and `web-alerts` point at the
  same repository through different connectors (community feedback vs monitoring), which
  keeps the console able to show where a ticket came from.
- **`SKEIN_GITHUB_TOKEN` must be scoped to every repository that may receive a PR.** A
  private repository outside the token's scope yields `422 not all refs are readable` — the
  branch is pushed, the PR is not created. The audit table records the reason as `pr_error`.
- **Base branches**: every repository states `base` explicitly. Projects whose integration
  flow is "merge to develop" use `develop`; repositories without it leave `base` empty and
  get their default branch.
- **No shared test environment**: the worker runs `VERIFY_COMMAND` in its own worktree and
  uploads a receipt (command, exit code, log tail, head SHA). A per-PR environment is
  roadmap. Do not point the control plane at a shared environment as if it were a verifier.
- **`SKEIN_AUTH_REQUIRE_INTERNAL=1`** rejects identities your SSO marks as external. The
  `SKEIN_AUTH_DEFAULT_ROLE=member` lets every internal person see the console read-only;
  admins and owners come from the SSO flags/groups.
- **No passwords or accounts live in Skein**: sign-in, expiry and sign-out belong to the
  identity service. See [../../../docs/authentication.md](../../../docs/authentication.md).

The release flow (a team convention, not enforced by Skein):

```text
worker pushes a fix branch → control plane opens a draft PR against develop
→ CI verifies the branch → a person reviews and merges
→ the deployment platform ships it
```

## Execution node

The node is a long-lived container (no systemd) with `~/node-agent.env`:

```ini
CONTROLLER_URL=wss://skein.example.com/api/agent/channel
SKEIN_CONTROL_URL=https://skein.example.com
NODE_TOKEN=<the snt_… token issued for node-1>
NODE_ID=node-1
NODE_NAME=primary node
REPO_TARGETS=web,web-alerts,api,worker
REPO_MAP='{"web":"/home/agent/repos/web","web-alerts":"/home/agent/repos/web","api":"/home/agent/repos/api"}'
MAX_WORKERS=2
CLAUDE_BIN=/home/agent/.local/node/bin/claude
# Only after SKEIN_VERIFIER and SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION are live on the
# control plane; otherwise the control refuses this node's registration.
PUSH_BRANCH=0
VERIFY_COMMAND=python -m pytest -q
```

- **One writable deploy key per repository**, selected in each clone with `core.sshCommand`.
  Otherwise git uses the default `id_ed25519` and pushes fail for the worker.
- **`MAX_WORKERS` bounds concurrency and therefore model spend.** A stuck worker keeps
  spending, which is why cancelling kills the process group and cleans the work directory.
- **Quote the `REPO_MAP` value**; see [../../../deploy/pod/README.md](../../../deploy/pod/README.md).
- The repo targets the control plane can dispatch to are exactly what online nodes report.
  Changing the env requires a node-agent restart.
- Containers usually cannot create mount namespaces, so the container itself is the isolation
  boundary: a dedicated container, not co-hosted with other services.

## The profile in generic terms

| Profile concept | Generic concept | Example |
| --- | --- | --- |
| A community post | Source | `community` |
| A forum webhook | Connector | `community-webhook` |
| A monitoring alert | Source | `monitoring` |
| The repository the node serves | Repo target | `web`, `api` |
| The repository's test command | Verification receipt | `VERIFY_COMMAND` |
| A maintainer | Human review | `admin` role |

## Operations notes

- **Upgrade**: pull, rebuild the console, restart the control plane; for a node, update
  `node-agent.mjs` and restart it (pushed branches and PRs are unaffected).
- **Backup**: the control plane backs up SQLite daily; a node holds nothing that cannot be
  recreated (repositories can be cloned again, branches live on the remote).
- **Debugging dispatches**: the "recent dispatches" table shows why a dispatch failed; PR
  failures are `pr_error` in the audit table; worker failures show on the delivery receipt
  and in the node log.
- **Tokens and keys** live only in the control plane's environment file and the node's env
  file (600); never in the repository or the docs.
