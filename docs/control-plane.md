# Control plane (`services/control`)

One process, one intended writer. It knows nothing about a particular deployment: no site
names, no identity provider's domain, no one code host — those come in through providers,
connectors and configuration.

## Modules

| Module | Responsibility |
| --- | --- |
| `db.py` | SQLite (WAL), the new schema, audit rows. Older databases are rejected, not migrated. |
| `store.py` | Threads, tickets, ticket transitions with a state guard |
| `triggers.py` | The single ingest path: idempotent triggers, deterministic admission, Thread resolution, ticket creation, direct-through |
| `router.py` | The human-facing Router: chat and the rules-first dispatcher |
| `llm.py` | One OpenAI-compatible model client and JSON parsing |
| `channel.py` | Node channel: registration, durable dispatch, progress/result, steering, release |
| `scheduler.py` | Node registry, repo targets, capacity, dispatch state |
| `connectors.py` | Connector credentials (the code still calls the record an assistant) |
| `connectors_api.py` | Management endpoints for users and connector credentials |
| `public_api.py` | `/api/v1`: trigger submission, ticket reads, optional traces |
| `access.py` | The permission matrix: roles, permissions, which route needs which permission |
| `auth.py` + `auth_providers/` | Login: token / local / pluggable provider |
| `accounts.py`, `sessions.py`, `passwords.py` | Users, identities, roles; Skein-issued sessions; scrypt |
| `api.py` | HTTP surface and app wiring |
| `ui_api.py` | Console read API, snapshots and SSE |
| `forge.py` | Draft PRs through a pluggable code-hosting client |
| `watchdog.py` / `watchdog_agent.py` | Facts and the optional external control loop (HTTP only) |
| `session_store.py` | Transcript index + content-addressed blobs, per-turn idempotence |
| `llm_trace.py` | Model-call records |
| `metrics.py`, `logbuf.py`, `middlewares.py` | Prometheus counts, log ring, same-site guard |
| `config.py` | Every environment key, read in one place |
| `__main__.py`, `cli.py` | `python -m skein [serve | user | connector | version]` |

## Routes

`require(…)` in the table is the permission the route declares (see
[authentication.md](authentication.md)); “machine” means the master token is enough,
“connector” means a connector key, “signed-in” means a person.

| Method | Path | Requires | Purpose |
| --- | --- | --- | --- |
| GET | `/health/live`, `/health/ready` | — | Liveness; database readable |
| GET | `/metrics` | — | Prometheus counts (no content) |
| GET | `/api/session` | — | Login mode; with a session, the user and permissions |
| POST | `/api/session/login`, `/api/session/logout` | — | Sign in / revoke the session |
| POST | `/api/v1/triggers` | connector key | Submit an idempotent trigger |
| GET | `/api/v1/tickets`, `/api/v1/tickets/{ref}`, `/api/v1/me` | connector key | Read the connector's own tickets |
| POST | `/api/v1/llm/calls` | connector key | Model-call traces (only with `SKEIN_API_TRACE=1`) |
| GET | `/internal/summary`, `/internal/tickets`, `/internal/tickets/{id}`, `/internal/triggers`, `/internal/threads/{id}`, `/internal/workers*`, `/internal/verifications`, `/internal/topology`, `/internal/nodes`, `/internal/signals`, `/internal/llm/*`, `/internal/logs` | `read` | Console queries |
| GET | `/internal/stream` | `read` | SSE snapshot |
| POST | `/internal/triggers` | `trigger.ingest` | Trusted automation submits a trigger |
| POST | `/internal/tickets/{id}/dispatch` | `ticket.operate` | Dispatch to a repo target |
| POST | `/internal/tickets/{id}/cancel` | `ticket.operate` | Cancel the live dispatch |
| POST | `/internal/tickets/{id}/review` | `ticket.review` (signed-in) | Approve / reject |
| POST | `/internal/router/chat`, GET `/internal/router/thread/{id}` | `router.chat` (signed-in) | Talk to the Router |
| POST | `/internal/worker/turn` | node token | Transcript turns |
| GET/POST/PATCH/DELETE | `/internal/users*` | `user.read` / `user.manage` | Users and roles |
| GET/POST/PATCH/DELETE | `/internal/connectors*` | `connector.manage` | Connector credentials |
| WS | `/api/agent/channel` | node token in the first message | Node channel |

## Data

`triggers`, `threads`, `tickets`, `workers`, `dispatches`, `subscriptions`, `verifications`,
`router_sessions`, `router_messages`, `router_turns`, `outbox`, `audit`, `kv`, `nodes`,
`node_tokens`, `llm_calls`, `transcript_turns`, `users`, `identities`, `login_sessions`,
`connectors`.

The database is a clean baseline. There is no migration from older schema versions; an older
database is rejected at startup and must be replaced.

## Known limitations

- **Verification** is a command the node runs (`VERIFY_COMMAND`); there is no per-PR
  ephemeral environment backend yet.
- **Router** is rules-first; model chat is optional and the proactive loop only dispatches
  when exactly one repo target is online.
- **Multi-repo ChangeSets** are not implemented; one ticket is one repository.
- **Worker isolation** defaults to the node/container boundary; the `systemd-run` sandbox is
  opt-in.
- **Connector callbacks** are best-effort; the read API is the source of truth.
- **No old-key compatibility**: a key that is not in `.env.example` is ignored.

## High availability and backup

- `Restart=always` on the unit; nodes reconnect on their own; a restart loses nothing except
  an in-flight Router turn, which is marked aborted and re-queued.
- One replica. SQLite with WAL is fine at this scale (a team's ticket flow), but it is a
  single write point by design.
- Backups: `deploy/scripts/backup-skein.sh` (SQLite online backup, keeps 7 days by default).
  Back up `SKEIN_BLOB_ROOT` with it.
