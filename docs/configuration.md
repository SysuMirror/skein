# Configuration reference

Everything is read from the environment by one module
(`services/control/src/skein/config.py`). [`.env.example`](../.env.example) is the
copy-paste version; this page is the reference. Two rules apply:

- **Nothing secret belongs in the repository.** Credentials live in one file the operator can
  read (mode 600), e.g. `/etc/skein/env`.
- **This release does not migrate old keys.** A key that is not listed here is ignored; an
  older database is rejected rather than silently upgraded.

Booleans accept `1/0`, `true/false`, `yes/no`.

## Core

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_TOKEN` | empty | The master token: machines for `/internal/*`, the CLI, and the sign-in token in token mode. Empty means nobody can authenticate. |
| `SKEIN_NODE_TOKEN` | empty | The node token: nodes use it to register and upload transcripts. It is not the master token. |
| `SKEIN_DB` | `data/skein.db` | SQLite database |
| `SKEIN_BLOB_ROOT` | `data/blobs` | Content-addressed transcript and evidence files |
| `SKEIN_HOST` / `SKEIN_PORT` | `127.0.0.1` / `7800` | Listen address |
| `SKEIN_CONTROL_URL` | empty | The control plane's own address (the Watchdog uses it) |
| `SKEIN_CONSOLE_DIR` | empty | Directory whose `dist/` holds the console; empty = `services/console` next to the source |
| `SKEIN_LOG_FORMAT` | `text` | `json` writes one object per line |

## Login

Exactly one human login method is active. With none configured, the deployment runs in token
mode (the master token is exchanged for a browser session).

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_LOCAL_LOGIN` | `0` | Enable local accounts |
| `SKEIN_SSO_PROVIDER` | empty | Name of a provider registered in `auth_providers/__init__.py`. No external provider ships in the core; the example is compatibility-only. |
| `SKEIN_SSO_BASE` | empty | Provider base URL |
| `SKEIN_SSO_CLIENT_ID` / `SKEIN_SSO_CLIENT_SECRET` | empty | Provider credentials; both set enables the provider |
| `SKEIN_SSO_COOKIE_NAME` | empty | Session cookie name; empty = the provider's default |
| `SKEIN_COOKIE_DOMAIN` | empty | `host` = host-only; unset = from the provider; otherwise an explicit domain |
| `SKEIN_SSO_REQUIRE_INTERNAL` | `1` | Require the provider's "internal member" flag; set `0` for public deployments |
| `SKEIN_AUTH_AUTO_ROLE` | empty | Provision unknown identities as this role; empty = don't (`member` is the only value) |
| `SKEIN_SESSION_TTL_HOURS` | `168` | Lifetime of a Skein-issued session |
| `SKEIN_SESSION_COOKIE_NAME` | `skein_session` | Session cookie name |
| `SKEIN_SESSION_COOKIE_SECURE` | `1` | `Secure` flag; set `0` only for plain-HTTP demos |

## Connectors and the public API

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_PUBLIC_URL` | empty | Public base URL used in ticket links and callbacks; empty = no links |
| `SKEIN_API_RATE_LIMIT` | `60` | Requests per minute per connector credential |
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

## Router

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_ROUTER` | `off` | `off`, `rules`, or `model`. `rules` auto-dispatches staged tickets when exactly one repo target is online; `model` also lets chat choose actions |
| `SKEIN_ROUTER_MODEL` | empty | Model name for the Router |
| `SKEIN_LLM_BASE` / `SKEIN_LLM_KEY` | empty | OpenAI-compatible gateway; without them, chat reports state and never calls a model |
| `SKEIN_WORKER_RETAIN` | `1` | Retain a worker's worktree/HOME through review so a follow-up reaches the same worker; `0` releases on result |

## Watchdog

The Watchdog is a separate process. It polls the control plane's `/internal/signals` and
never opens the database.

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_WATCHDOG` | `0` | Run the Watchdog loop |
| `SKEIN_WATCHDOG_INTERVAL` | `300` | Poll interval, seconds |
| `SKEIN_WATCHDOG_TICKETS` | `0` | Turn new signals into triggers (needs `SKEIN_CONTROL_URL` and `SKEIN_TOKEN`) |

## Node agent

The node has its own file:
[`deploy/pod/node-agent.env.example`](../deploy/pod/node-agent.env.example). It uses
`NODE_TOKEN`, `REPO_TARGETS`, `REPO_MAP`, `MAX_WORKERS`, `CLAUDE_BIN`, `PUSH_BRANCH`,
`VERIFY_COMMAND`, `SANDBOX_ENABLED`, `WORKER_ALLOWED_TOOLS`, `IS_SANDBOX` and
`WORKER_FULL_BYPASS`. `PLATFORMS` and the master token are not node keys.
