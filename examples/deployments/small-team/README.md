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
                    │      └── /api/agent/channel (WebSocket)                           │
                    └── /api/v1/tickets ←── connectors (community, monitoring)          │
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

# console Agent model
SKEIN_LLM_BASE=https://api.example-llm.com/v1
SKEIN_LLM_KEY=<key>
SKEIN_AGENT_MODEL=<model>

# sign-in with the team's existing provider, or local accounts, or token mode
# The in-tree example provider is `unisso` (non-OIDC, compatibility only); a generic
# OIDC provider is roadmap. For a fresh deployment, token or local accounts are simplest.
# SKEIN_SSO_PROVIDER=unisso
# SKEIN_SSO_BASE=https://sso.example.com
# SKEIN_SSO_CLIENT_ID=<client id>
# SKEIN_SSO_CLIENT_SECRET=<client secret>
# SKEIN_SSO_REQUIRE_INTERNAL=1

# draft PRs after a worker pushes a branch
SKEIN_GITHUB_TOKEN=<fine-grained token: Contents read + Pull requests read/write>
SKEIN_GITHUB_REPOS={
  "web":       {"slug": "example-org/web", "base": "develop"},
  "web-alerts":{"slug": "example-org/web", "base": "develop"},
  "api":       {"slug": "example-org/api", "base": "develop"}
}

# A shared environment link on the delivery card. This is not per-PR verification.
SKEIN_TEST_ENVS={
  "example-org/web": "https://web-test.example.com/",
  "example-org/api": "https://api-test.example.com/"
}

# the external watchdog
SKEIN_WATCHDOG=1
SKEIN_WATCHDOG_TICKETS=1
SKEIN_WATCHDOG_INTERVAL=300

# the first connector: a community forum webhook
SKEIN_PUBLIC_URL=https://skein.example.com
SKEIN_CONNECTORS=[{"name":"inbox","purpose":"turns community posts into tickets","key":"skein_at_…"}]
```

Configuration lessons:

- **One repository can answer to several source names.** `web` and `web-alerts` point at the
  same repository through different connectors (community feedback vs monitoring), which
  keeps the console able to show where a ticket came from.
- **`SKEIN_GITHUB_TOKEN` must be scoped to every repository that may receive a PR.** A
  private repository outside the token's scope yields `422 not all refs are readable` — the
  branch is pushed, the PR is not created. The audit table records the reason as `pr_error`.
- **Base branches**: every repository states `base` explicitly. Projects whose integration
  flow is "merge to develop, the shared environment redeploys" use `develop`; repositories
  without it leave `base` empty and get their default branch.
- **`SKEIN_TEST_ENVS` is keyed by repository slug**; the control plane maps it to source
  names at startup so the delivery card can link "shared test environment". It is a link,
  not a verifier. Do not configure it for projects without a web UI.
- **`SKEIN_SSO_REQUIRE_INTERNAL=1`** is a compatibility default for the example provider.
  A deployment that serves the public sets it to `0` and creates `member` accounts for people
  who should see the console.
- **Admins provision themselves on first sign-in** (the provider reports the admin flag);
  members are created by an owner: `skein user create --email … --role member`. See
  [../../../docs/authentication.md](../../../docs/authentication.md).

The release flow (a team convention, not enforced by Skein):

```text
worker pushes a fix branch → control plane opens a draft PR against develop
→ merging develop redeploys the shared environment → a person verifies there
→ a develop → main PR, approved by a person → production
```

## Execution node

The node is a long-lived container (no systemd) with `~/node-agent.env`:

```ini
CONTROLLER_URL=wss://skein.example.com/api/agent/channel
SKEIN_CONTROL_URL=https://skein.example.com
SKEIN_TOKEN=<the same master token>
NODE_ID=node-1
NODE_NAME=primary node
PLATFORMS=web,web-alerts,api,worker
REPO_MAP='{"web":"/home/agent/repos/web","web-alerts":"/home/agent/repos/web","api":"/home/agent/repos/api"}'
MAX_WORKERS=2
CLAUDE_BIN=/home/agent/.local/node/bin/claude
PUSH_BRANCH=1
```

- **One writable deploy key per repository**, selected in each clone with `core.sshCommand`.
  Otherwise git uses the default `id_ed25519` and pushes fail silently for the worker.
- **`MAX_WORKERS` bounds concurrency and therefore model spend.** A stuck worker keeps
  spending, which is why cancelling kills the process group and cleans the work directory.
- **Quote the `REPO_MAP` value**; see [../../../deploy/pod/README.md](../../../deploy/pod/README.md).
- The sources the control plane can dispatch to are exactly what online nodes report in
  `PLATFORMS`. Changing the env requires a node-agent restart.
- Containers usually cannot create mount namespaces, so the container itself is the isolation
  boundary: a dedicated container, not co-hosted with other services.

## The profile in generic terms

| Profile concept | Generic concept | Example |
| --- | --- | --- |
| A community post | Source | `community` |
| A forum webhook | Connector | `community-webhook` |
| A monitoring alert | Source | `monitoring` |
| The repository the node serves | Repo target | `web`, `api` |
| The shared environment | Shared test environment link | `SKEIN_TEST_ENVS` |
| The repository's test command | Verification (roadmap) | `python -m pytest -q` |
| A maintainer | Human review | `admin` role |

## Operations notes

- **Upgrade**: pull, rebuild the console, restart the control plane; for a node, update
  `node-agent.mjs` and restart it (pushed branches and PRs are unaffected).
- **Backup**: the control plane backs up SQLite daily; a node holds nothing that cannot be
  recreated (repositories can be cloned again, branches live on the remote).
- **Debugging dispatches**: the "recent dispatches" table shows why a dispatch failed; PR
  failures are `pr_error` in the audit table; worker failures (model quota, repository
  permissions) show on the delivery card and in the node log.
- **Tokens and keys** live only in the control plane's environment file and the node's env
  file (600); never in the repository or the docs.
