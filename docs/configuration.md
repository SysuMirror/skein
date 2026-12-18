# Configuration reference

Everything is read from the environment by one module
(`services/control/src/skein/config.py`). [`.env.example`](../.env.example) is the
copy-paste version; this page is the reference. Two rules apply:

- **Nothing secret belongs in the repository.** Credentials live in one file the operator can
  read (mode 600), e.g. `/etc/skein/env`.
- **This release does not migrate old keys.** A key that is not listed here is ignored; a
  database written by a newer release is rejected, and a database from a supported older
  schema is upgraded in place by additive, idempotent steps.

Booleans accept `1/0`, `true/false`, `yes/no`.

## Core

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_TOKEN` | empty | The master token: machines for `/internal/*` and the CLI. It is **not** a human login. Empty means machine callers cannot authenticate. |
| `SKEIN_NODE_TOKENS` | `{}` | JSON map of node id → token. Per-node and bound; issue/rotate with `skein node issue`. No shared node token. |
| `SKEIN_DB` | `data/skein.db` | SQLite database |
| `SKEIN_BLOB_ROOT` | `data/blobs` | Content-addressed transcript and evidence files |
| `SKEIN_HOST` / `SKEIN_PORT` | `127.0.0.1` / `7800` | Listen address |
| `SKEIN_CONTROL_URL` | empty | The control plane's own address (the Watchdog uses it) |
| `SKEIN_MIGRATION_BACKUP` | `0` | `1` copies an existing database to `<db>.pre-v<N>-<ts>.bak` before an in-place schema upgrade (a fresh data directory makes no backup). The pilot profile sets `1`; a normal deployment keeps `0` and relies on its own backups |
| `SKEIN_CONSOLE_DIR` | empty | Directory whose `dist/` holds the console; empty = `services/console` next to the source |
| `SKEIN_CONSOLE_INBOX_LIMIT` | `50` | Cards per group in the「待我处理」inbox (`1`–`200`); the per-group counts stay complete |
| `SKEIN_PR_REVIEW` | `off` | `off` (default) leaves the external-PR routes unregistered (404). `read` lists external pull requests and records human verdicts. `read` requires a configured forge (`SKEIN_FORGE` plus a token) or the process refuses to start |
| `SKEIN_PR_REVIEW_COMMENT` | `0` | `1` queues one public GitHub comment after a verdict, and only when `SKEIN_GITHUB_REPLY=1`. Off keeps the verdict visible in Skein and posts nothing |
| `SKEIN_LOG_FORMAT` | `text` | `json` writes one object per line |

## Authentication

Skein ships no human login. An external authenticator resolves every browser request; when
none is configured the console and `/internal/*` stay closed, while machine credentials
(master token, node token, connector keys) keep working. A deployment that sets
`SKEIN_REQUIRE_AUTH=1` cannot start with the human surface closed; the explicit provider
value `none` is accepted only when that requirement is off. Roles come from the external
identity system through the mapping below.

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_REQUIRE_AUTH` | `0` | `1` refuses to start without a real human provider. The installer sets `1`; use `0` only for a closed development install |
| `SKEIN_AUTH_PROVIDER` | empty | `http`, `headers`, or `module:<module>:<factory>`. Empty or `none` = no human login; both are rejected when `SKEIN_REQUIRE_AUTH=1` |
| `SKEIN_AUTH_LOGIN_URL` | empty | Where the console sends an unauthenticated browser (usually the SSO login page) |
| `SKEIN_AUTH_LOGOUT_URL` | empty | Where the console goes after logout; the provider's logout page |
| `SKEIN_AUTH_SESSION_COOKIE` | empty | The browser cookie owned by the external auth system; required for `http` |
| `SKEIN_AUTH_VERIFY_URL` | empty | `http`: POST a session to this URL; required |
| `SKEIN_AUTH_REVOKE_URL` | empty | `http`: POST the session here on logout |
| `SKEIN_AUTH_VERIFY_FORMAT` | `json` | `http` request body: `json` or `form` |
| `SKEIN_AUTH_CLIENT_ID` / `SKEIN_AUTH_CLIENT_SECRET` | empty | Optional credentials sent with verify/revoke |
| `SKEIN_AUTH_TIMEOUT` | `5` | Seconds before the auth service is considered unavailable |
| `SKEIN_AUTH_CACHE_TTL` | `60` | Seconds a successful identity is cached |
| `SKEIN_AUTH_DEFAULT_ROLE` | `member` | Role for authenticated users with no role/group match; empty denies them |
| `SKEIN_AUTH_ROLE_FIELD` | `role` | Field carrying `owner`, `admin`, or `member` directly |
| `SKEIN_AUTH_GROUPS_FIELD` | `groups` | Field carrying a list or comma-separated group names |
| `SKEIN_AUTH_OWNER_GROUPS` | empty | Comma-separated groups that map to `owner` |
| `SKEIN_AUTH_ADMIN_GROUPS` | empty | Comma-separated groups that map to `admin` |
| `SKEIN_AUTH_REQUIRE_INTERNAL` | `0` | Require the identity response's `internal` flag |
| `SKEIN_AUTH_HEADER_USER` | `X-Forwarded-User` | `headers`: identity header; its presence enables the provider |
| `SKEIN_AUTH_HEADER_EMAIL` | `X-Forwarded-Email` | `headers`: trusted email header |
| `SKEIN_AUTH_HEADER_NAME` | `X-Forwarded-Name` | `headers`: trusted display-name header |
| `SKEIN_AUTH_HEADER_GROUPS` | `X-Forwarded-Groups` | `headers`: trusted groups header (comma-separated) |
| `SKEIN_AUTH_HEADER_ROLE` | `X-Forwarded-Role` | `headers`: trusted role header |
| `SKEIN_AUTH_PROXY_SECRET` | empty | `headers`: require this value in `X-Skein-Auth-Secret` |
| `SKEIN_AUTH_SETTINGS` | `{}` | JSON object passed to a `module:` plugin as `config.auth_settings` |

**HTTP contract.** The `http` provider reads `SKEIN_AUTH_SESSION_COOKIE` and POSTs
`{"session": "...", "client_id": "...", "client_secret": "..."}` (JSON, or form when
`SKEIN_AUTH_VERIFY_FORMAT=form`) to `SKEIN_AUTH_VERIFY_URL`. A `200` returns the user object
directly or under `{"user": …}`; `401/403/404` mean not signed in; `429/5xx/network` mean
the auth service is unavailable. The default is exactly the UniSSO
`/api/oauth/session/verify` shape, so that integration needs no new protocol.

**Plugin contract.** A `module:<module>:<factory>` provider's factory receives the `Config`
and returns an object with `name` and `async authenticate(request) -> Principal | None`.
It may also expose `login_url`, `logout_url`, `session_cookie`, `async logout(request)` and
`async aclose()`. The built-in classes live in `skein.auth_providers`.

## Connectors and the public API

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_PUBLIC_URL` | empty | Public base URL used in ticket links and callbacks; empty = no links |
| `SKEIN_API_RATE_LIMIT` | `60` | Requests per minute per connector credential |
| `SKEIN_API_BODY_LIMIT` | `262144` | Maximum request body for `/api/v1/*`; larger requests get `413 payload_too_large` before parsing |
| `SKEIN_UPLOAD_BODY_LIMIT` | `16777216` | Maximum body for node transcript uploads at `/internal/worker/turn` |
| `SKEIN_API_TRACE` | `0` | Mount `POST /api/v1/llm/calls` |
| `SKEIN_API_DOCS` | `0` | Expose `/docs` and `/openapi.json` |
| `SKEIN_CONNECTORS` | `[]` | JSON list of connectors to declare: `[{"name","purpose","source","key","callback_url"?}]`. Declared connectors follow the file; console/CLI-issued ones are untouched. |

## Repositories and pull requests

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_FORGE` | `github` | Code-hosting client (registered in `forge.py`) |
| `SKEIN_GITHUB_TOKEN` | empty | Token to open draft PRs. Fine-grained: `Contents: Read`, `Pull requests: Read and write`, scoped to every repository that may receive a PR |
| `SKEIN_GITHUB_REPOS` | `{}` | JSON repo target → `"owner/repo"` or `{"slug": "owner/repo", "base": "develop"}` |
| `SKEIN_GITHUB_BASE` | empty | Global PR base branch; resolution: repo `base` → this → `develop` if present, else the default branch |
| `SKEIN_GITHUB_API` | `https://api.github.com` | API base (GitHub Enterprise: `https://github.example.com/api/v3`) |
| `SKEIN_GITHUB_PR_DRAFT` | `1` | Open as draft |
| `SKEIN_GITHUB_WEBHOOK_SECRET` | empty | HMAC secret for the signed ingress `POST /api/v1/github/webhook` (`X-Hub-Signature-256`); empty keeps the route unregistered, non-empty needs ≥16 characters. Only repositories in `SKEIN_GITHUB_REPOS` are accepted |
| `SKEIN_GITHUB_BOT_LOGIN` | empty | The bot's own login: its comments are echo-filtered and `@login` counts as a mention |
| `SKEIN_GITHUB_TRUSTED_ASSOCIATIONS` | `OWNER,MEMBER,COLLABORATOR` | `author_association` values allowed to trigger work; everyone else is recorded as evidence only |
| `SKEIN_GITHUB_WEBHOOK_RATE_LIMIT` | `600` | Webhook requests per source IP per minute; `0` disables the limit |
| `SKEIN_GITHUB_REPLY` | `0` | Queue replies into native GitHub discussion threads (issue/PR comments) with a delivery marker; connector-bound threads always reply through the connector regardless of this flag |

## Router

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_ROUTER` | `off` | `off`, `rules`, or `model`. `rules` auto-dispatches staged tickets when exactly one repo target is online; `model` also lets chat choose actions |
| `SKEIN_ROUTER_MODEL` | empty | Model name for the Router |
| `SKEIN_ROUTER_MAX_PER_SOURCE_PER_DAY` | `50` | Auto-dispatch budget per source over a rolling 24h; `0` = unlimited |
| `SKEIN_ROUTER_MAX_ACTIVE` | `20` | Global cap on non-terminal dispatches; `0` = unlimited |
| `SKEIN_ROUTER_MAX_BATCH` | `8` | Staged tickets considered per dispatch tick and queued triggers per semantic-intake model call (`1`–`32`); sources over their daily budget are excluded before this limit |
| `SKEIN_ROUTER_MIN_CONFIDENCE` | `0` | Model-chosen actions below this confidence (0–1) are parked as `pending_human` decisions instead of executed; `0` disables the gate |
| `SKEIN_ROUTER_DECISION_STALE` | `600` | A chat turn still `running` after this many seconds is swept to `failed` at startup, releasing the one-turn-per-session lock |
| `SKEIN_ROUTER_RULES_CHAT` | `legacy` | `legacy` keeps calling the model in `rules` mode for non-command messages; `deterministic` answers only with the `/status /pending /ticket /dispatch /cancel /help` commands (deterministic commands resolve before any model call in both settings) |
| `SKEIN_ROUTER_INTAKE` | `0` | `1` enables the semantic slow path: new-Thread `PROCESS` triggers wait with `state=queued` for one batched Router model decision (`ticket` / `record` / `ignore`) instead of creating a ticket directly; requires `SKEIN_ROUTER=model`, `SKEIN_ROUTER_MODEL`, `SKEIN_LLM_BASE` and `SKEIN_LLM_KEY` |
| `SKEIN_LLM_BASE` / `SKEIN_LLM_KEY` | empty | OpenAI-compatible gateway; without them, chat reports state and never calls a model |
| `SKEIN_LLM_MAX_TOKENS` | `1200` | Output budget of one model call. A reasoning model spends it on thinking before the answer, so a budget that is too small returns an empty reply |
| `SKEIN_LLM_EXTRA_BODY` | `{}` | JSON object merged into every model request, for example `{"chat_template_kwargs":{"enable_thinking":false}}` to turn thinking off for the Router's short structured calls |
| `SKEIN_WORKER_RETAIN` | `1` | Retain a worker's worktree/HOME through review so a follow-up reaches the same worker; `0` releases on result |
| `SKEIN_RESUME_CONTEXT_ITEMS` | `5` | How many past authorization decisions travel with a resume (ledger ids plus display-only context lines; `1`–`20`) |

## Review

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_REVIEW_REQUIRE_VERIFICATION` | `1` | Approve only when the latest verification passed; `0` is for demos without a verification command |
| `SKEIN_REVIEW_REQUIRE_DELIVERY` | `0` | Approve only after a successful push. When a forge is configured, approval also requires the recorded draft PR URL, regardless of this flag |
| `SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION` | `1` when `SKEIN_VERIFIER=local`, else `0` | Approve only when the control plane's own check of the same head passed. Requires a configured verifier; set `0` only as a deliberate waiver |

## Independent verification

The node's receipt is evidence, but the control plane should not be the only party that
cannot check it. With `SKEIN_VERIFIER=local`, each completed result schedules a second
check on the control host: the candidate `head_sha` is resolved in the clone named by
`SKEIN_VERIFIER_REPOS` for that repo target, a detached git worktree is created, and
`SKEIN_VERIFIER_COMMAND` runs with a scrubbed environment and a timeout. The result is
stored separately in `control_verifications`, never overwriting the node's row.

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_VERIFIER` | `off` | `off` or `local`; `local` re-runs the check on the control host |
| `SKEIN_VERIFIER_REPOS` | `{}` | JSON map of repo target → clone path the control host can read; required for `local` |
| `SKEIN_VERIFIER_COMMAND` | empty | Command run in a detached worktree of the candidate head; required for `local` |
| `SKEIN_VERIFIER_TIMEOUT` | `300` | Seconds before a control-side check is killed and recorded as an error |
| `SKEIN_VERIFIER_FETCH` | `0` | `1` fetches the clone's remotes before resolving the candidate head |

`local` is an honesty and reproducibility check, not a security boundary. It runs
candidate code as the control process's user; the scrubbed environment removes control
credentials but cannot stop the child from reading files that user can read. Use it only
for repositories whose candidate code is trusted, and use a container or microVM backend
before accepting untrusted sources.

If the control check fails while the node reported a pass, the row is marked
`mismatch=1`, an audit record `verification.mismatch` is written, and approval is refused
unless `SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION=0`. Pending checks left by a restart are
marked `interrupted` and rescheduled; an `error` row gets one retry when the control plane
starts, so fixing a repo mapping or clone and restarting is enough. A periodic recovery
loop also schedules any current candidate head that never had a check, including one whose
dispatch failed after a follow-up.

## Watchdog

The Watchdog is a separate process. It polls the control plane's `/internal/signals` and
never opens the database.

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_WATCHDOG` | `0` | Run the Watchdog loop |
| `SKEIN_WATCHDOG_INTERVAL` | `300` | Poll interval, seconds |
| `SKEIN_WATCHDOG_TICKETS` | `0` | Turn new signals into triggers (needs `SKEIN_CONTROL_URL` and `SKEIN_TOKEN`) |
| `SKEIN_WATCHDOG_AGENT` | `0` | Ask a model to review the Watchdog brief and report findings (`/internal/watchdog/brief`); requires `SKEIN_LLM_BASE`, `SKEIN_LLM_KEY` and a model |
| `SKEIN_WATCHDOG_MODEL` | (empty) | Model for the Watchdog agent; falls back to `SKEIN_ROUTER_MODEL` |

## Recovery

Recovery stays off unless a deployment turns it on. `observe` records whether an incident
is eligible for an enabled runbook action and does not run anything. `execute` runs the
configured adapter and is meant for test-environment drills only. The child process
receives an allowlist environment (`PATH`, `SYSTEMROOT`, `SYSTEMDRIVE`, `COMSPEC`, `TMP`,
`TEMP`, `HOME`), so control-plane credentials are not inherited.

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_RECOVERY` | `off` | `off`, `observe`, or `execute`. `off` leaves the recovery routes unregistered and starts no recovery loop. `observe` records eligibility only. `execute` runs the adapter |
| `SKEIN_RECOVERY_ADAPTER` | `command` | `command` runs `SKEIN_RECOVERY_COMMAND`. `module:<module>:<factory>` loads a factory that receives the config and returns an object with `run` and `observe` |
| `SKEIN_RECOVERY_COMMAND` | empty | Command template. `{target}` and `{action}` are replaced with the authorized target and action name. Required when the adapter is `command` and recovery is not `off` |
| `SKEIN_RECOVERY_TARGETS` | `{}` | JSON map of target name → address the executor is allowed to touch. A target outside this map is rejected |
| `SKEIN_RECOVERY_TIMEOUT` | `300` | Seconds before a recovery command is killed and recorded as `timeout` (`1`–`3600`) |

## Incidents and services

The service catalogue and incident routes stay unregistered unless a deployment turns
them on. `PATCH /internal/tickets/{id}` and the ticket fields `service_id`,
`reproduction` and `acceptance` stay available either way.

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_INCIDENTS` | `0` | `1` registers `/internal/services` and `/internal/incidents`. `0` leaves those routes unregistered (404) |

## Pilot metrics

The pilot aggregate stays unregistered unless a deployment turns it on. It only reads.
Definitions, the small-sample mark and the worked example are in
[pilot-metrics.md](pilot-metrics.md).

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_PILOT_METRICS` | `0` | `1` registers `GET /internal/metrics/pilot` (`read`). `0` leaves that route unregistered (404). A sample below 20 is marked and is not a conclusion |

## Node agent

The node has its own file:
[`deploy/pod/node-agent.env.example`](../deploy/pod/node-agent.env.example). It reads these
environment variables; `PLATFORMS` is not a node key. The node's `NODE_TOKEN` must be one of
the per-node tokens on the control plane; its node id is encoded in the token and cannot be
changed by editing the node env.

| Key | Default | Meaning |
| --- | --- | --- |
| `NODE_TOKEN` | required | Per-node `snt_…` token (`skein node issue --node-id <id>`); not the control-plane master token |
| `SKEIN_CONTROL_URL` / `CONTROLLER_URL` | empty | Control plane base URL; the channel URL is derived from `SKEIN_CONTROL_URL` unless `CONTROLLER_URL` is given |
| `NODE_ID` / `NODE_NAME` | `n-<hostname>` / node id | Stable identity reported at registration |
| `REPO_TARGETS` | empty | Comma-separated repository targets this node serves |
| `REPO_MAP` | `{}` | JSON map of repo target → local clone path |
| `MAX_WORKERS` | `2` | Concurrent workers on this node |
| `CLAUDE_BIN` | `claude` | Coding-agent executable |
| `PUSH_BRANCH` | `0` | `1` lets the worker push its fix branch; refused unless the control plane has the independent verifier and review gate |
| `VERIFY_COMMAND` | empty | Command run in the worker worktree after the agent commits; its exit code and log tail become the receipt |
| `SANDBOX_ENABLED` | `0` | `1` runs each worker under a `systemd-run` sandbox (Linux; see [sandbox.md](sandbox.md)) |
| `WORKER_ALLOWED_TOOLS` | built-in list | Replacement allowed-tools list for the coding agent. Keep it to the verification command: a blanket test or shell pattern lets the worker run far beyond the ticket |
| `IS_SANDBOX` / `POD_NAME` | unset | Marks the node as running inside a container |
| `WORKER_FULL_BYPASS` | `0` | `1` lets the in-container agent skip permission prompts (only when `IS_SANDBOX`/`POD_NAME` is set) |
| `HEARTBEAT_INTERVAL_MS` | `15000` | Heartbeat interval in milliseconds (minimum 50) |
| `NODE_STATE_DIR` | `services/data` | Where `node-state.json`, `pending-frames.json` and the transcript queue live |
| `ANTHROPIC_BASE_URL` / `ANTHROPIC_AUTH_TOKEN` / `ANTHROPIC_API_KEY` / `ANTHROPIC_MODEL` / `ANTHROPIC_SMALL_FAST_MODEL` | unset | Claude Code model-gateway variables, forwarded to each worker through `worker-env.mjs` |
| `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `OPENAI_MODEL` | unset | OpenAI-compatible gateway variables, forwarded the same way |
| `WORKER_MODEL_BASE` / `WORKER_MODEL_KEY` / `WORKER_MODEL` | unset | Generic worker-gateway variables, forwarded the same way |

Model-gateway configuration is environment-based: workers receive an explicit allowlist
(`services/node-agent/worker-env.mjs`), so gateway variables must be in the node's
environment (e.g. `~/node-agent.env`). A worker's HOME is fresh and does not receive
`~/.claude/settings.json`.

### Worker guardrails

The worker is told to run exactly `VERIFY_COMMAND` — not the whole test suite — and to
commit and stop once it passes.

| Key | Default | Meaning |
| --- | --- | --- |
| `WORKER_TASK_TIMEOUT_MS` | `1200000` | How long one agent turn may run before the node kills the worker's process group |
| `WORKER_VERIFY_TIMEOUT_MS` | `600000` | How long `VERIFY_COMMAND` may run before it is killed and recorded as `timeout` |
| `WORKER_STRICT_TOOLS` | `0` | `1` allows only reading, editing, git and `VERIFY_COMMAND` through a wrapper that ignores arguments (an allowed command cannot be extended by appending to it); the worker cannot start the whole test suite, an install or an arbitrary script |
| `WORKER_SALVAGE_ON_TIMEOUT` | `0` | `1` keeps a change the agent left uncommitted when it ran out of time: the node runs `VERIFY_COMMAND` on the worktree as it was left and commits it only when that passes; the receipt says the agent did not finish |
| `WORKER_WRAPUP` | `0` | `1` turns on the wrap-up reminder: near the end of the task time budget (budgets of at least 3 minutes), the node stops the agent and resumes its session once with a short "commit what you have and stop" prompt inside the remaining time |
| `BASELINE_COMMAND` | empty | Optional full-test command for the repository baseline probe. When set, the node probes each repo target's current HEAD in a scratch worktree at registration (and when asked): `VERIFY_COMMAND` runs once and `BASELINE_COMMAND` runs to record whether the whole suite finishes; empty disables probing |
| `BASELINE_TIMEOUT_MS` | `300000` | How long `BASELINE_COMMAND` may run during the baseline probe before it is recorded as `timeout` |

`PUSH_BRANCH=1` is a capability the control plane verifies at registration. If the
control's `SKEIN_VERIFIER` is off or `SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION` is not
enabled, the control answers `push_requires_independent_verification` and the node exits
instead of running. This makes a "push without independent verification" misconfiguration
fail closed.
