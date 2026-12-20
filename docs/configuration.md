# Configuration reference

Everything is read from the environment by one module
(`services/control/src/skein/config.py`). [`.env.example`](../.env.example) is the
copy-paste version; this page is the reference. Two rules apply:

- **Nothing secret belongs in the repository.** Credentials live in one file the operator can
  read (mode 600), e.g. `/etc/skein/env`.
- **This release does not migrate old keys or old databases.** A key that is not listed
  here is ignored; an existing database from another release is rejected and must be
  discarded.

Booleans accept `1/0`, `true/false`, `yes/no`.

## Core

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_DB` | `data/skein.db` | SQLite file of the Super Agent core. Fresh-only: a file written by another release is refused |
| `SKEIN_HOST` / `SKEIN_PORT` | `127.0.0.1` / `7800` | Listen address |
| `SKEIN_TOKEN` | empty | The master token: machines for `/internal/*`. It is **not** a human login. Empty means machine callers cannot authenticate |
| `SKEIN_CONSOLE_DIR` | empty | Directory whose `dist/` holds the console; empty = `services/console` next to the source |
| `SKEIN_DOCS` | `0` | `1` serves `/docs` and `/openapi.json` |
| `SKEIN_LOG_FORMAT` | `text` | `json` writes one object per line |

## Authentication

Skein ships no human login. An external authenticator resolves every browser request; when
none is configured the console and `/internal/*` stay closed, while the master token keeps
working for machines. A deployment that sets `SKEIN_REQUIRE_AUTH=1` cannot start with the
human surface closed; the explicit provider value `none` is accepted only when that
requirement is off. Roles come from the external identity system through the mapping below.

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
the auth service is unavailable. The contract is a plain session-verify API: the session
value plus optional client credentials in, a user object back.

**Plugin contract.** A `module:<module>:<factory>` provider's factory receives the `Config`
and returns an object with `name` and `async authenticate(request) -> Principal | None`.
It may also expose `login_url`, `logout_url`, `session_cookie`, `async logout(request)` and
`async aclose()`. The built-in classes live in `skein.auth_providers`.

## Router model

One OpenAI-compatible gateway serves the Router's turns (structured JSON replies, read-only
tool rounds).

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_LLM_BASE` / `SKEIN_LLM_KEY` | empty | Gateway address and key. Without them (or without `SKEIN_AGENT_MODEL`) every Router turn reports an error and events wait for a retry |
| `SKEIN_AGENT_MODEL` | empty | Model name the Router calls |
| `SKEIN_LLM_MAX_TOKENS` | `1200` | Output budget of one model call. A reasoning model spends it on thinking before the answer, so a budget that is too small returns an empty reply |
| `SKEIN_LLM_EXTRA_BODY` | `{}` | JSON object merged into every model request, for example `{"chat_template_kwargs":{"enable_thinking":false}}` to turn thinking off for the Router's short structured calls |

## Workers

The Super Agent core hands work to worker sessions through a `WorkerDriver`. This release
ships one driver: `local`, which runs a coding-agent command in an isolated git worktree on
the control host and runs the configured verification command before offering a submission
for review.

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_AGENT_WORKER` | `off` | `off` or `local`. Without a worker the Router can chat, plan and remember but cannot execute work. `local` requires `SKEIN_AGENT_REPO` and `SKEIN_AGENT_COMMAND` |
| `SKEIN_AGENT_REPO` | empty | Repository the local workers change; required for `local` |
| `SKEIN_AGENT_COMMAND` | `[]` | JSON argv of the coding-agent command; required for `local`. `{prompt}` receives the task, otherwise the task is appended as the last argument |
| `SKEIN_AGENT_ENV` | empty | Comma-separated variable names forwarded from the control plane's environment to the agent. Nothing else is: the agent starts from an operating-system-only environment with its own home directory, never inherits the control plane's credentials and never reads the host user's agent-CLI settings |
| `SKEIN_AGENT_VERIFY` | empty | Command run in the worktree before a submission is offered for review; its result is recorded with the submission. Empty skips verification |
| `SKEIN_AGENT_WORKTREES` | empty | Where worker worktrees and their per-session homes are created; empty = `worktrees/` next to `SKEIN_DB` |
| `SKEIN_AGENT_TIMEOUT` | `900` | Seconds before a coding-agent run is killed (with its whole process tree) and reported as a failed worker |
| `SKEIN_AGENT_VERIFY_TIMEOUT` | `300` | Seconds before the verification command is killed and recorded as failed |

`local` is hygiene, not isolation, like the verifier of any CI runner: the coding agent
runs as the control process's user and can read what that user can read. Point it only at
trusted repositories; a container or microVM backend would implement the same `WorkerDriver`.
