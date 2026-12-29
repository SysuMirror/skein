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
| `SKEIN_DB` | `data/skein.db` | SQLite file of the Super Agent core; fresh-only schema. When MySQL is configured this path is still the local data root for worktrees and project directories |
| `SKEIN_MYSQL_HOST` | empty | MySQL host; setting it switches the control plane from SQLite to MySQL. Requires database and user. Uses TLS |
| `SKEIN_MYSQL_PORT` | `3306` | MySQL port |
| `SKEIN_MYSQL_DATABASE` | empty | MySQL database for all control-plane tables; one shared AgentStore serves every project. |
| `SKEIN_MYSQL_USER` | empty | MySQL user |
| `SKEIN_MYSQL_PASSWORD` | empty | MySQL password |
| `SKEIN_HOST` / `SKEIN_PORT` | `127.0.0.1` / `7800` | Listen address |
| `SKEIN_TOKEN` | empty | Master token for machine operations. Empty disables master-token access |
| `SKEIN_FEEDBACK_TOKEN` | empty | Separate bearer credential restricted to the [feedback collector](#feedback-collector). Empty disables collection |
| `SKEIN_CONSOLE_DIR` | empty | Directory whose `dist/` holds the console; empty = `services/console` next to the source |
| `SKEIN_DOCS` | `0` | `1` serves `/docs` and `/openapi.json` |
| `SKEIN_LOG_FORMAT` | `text` | `json` writes one object per line |
| `SKEIN_DEPLOY_ENTRYPOINT` | empty | Optional executable invoked by root `deploy.sh` with the checkout path; overrides its default build-and-serve path. Not read by the control plane itself |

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

## Unified model access

One model connection serves every model consumer: Router turns (structured JSON replies,
read-only tool rounds), acceptance/review agents, independent case design, rolling
summaries, Watchdog analysis, hub intent classification, and local/container worker coding
agents. Only the base URL, key, model and (optionally) the protocol are needed.

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_MODEL_PROTOCOL` | `openai` | Wire protocol of the unified model layer: `openai` (Chat Completions, the default) or `anthropic` (Messages). The same choice selects the worker environment names (`OPENAI_*` or `ANTHROPIC_*`) |
| `SKEIN_LLM_BASE` / `SKEIN_LLM_KEY` | empty | Gateway address and key. For `openai`, any `/chat/completions` endpoint (a trailing slash or full `/chat/completions` suffix is accepted); for `anthropic`, any `/v1/messages` endpoint (a full `/v1/messages` suffix is accepted). Without them (or without `SKEIN_AGENT_MODEL`) model-driven turns fail and wait for a retry. Structured plan choices do not require a model turn. Reasoning models that stop at the token limit with no visible content are retried once with a larger budget |
| `SKEIN_AGENT_MODEL` | empty | Model name used for Router turns and, unless overridden, reviews, summaries and workers |
| `SKEIN_LLM_MAX_TOKENS` | `1200` | Output budget of one control-plane model call. A reasoning model spends it on thinking before the answer, so a budget that is too small returns an empty reply |
| `SKEIN_LLM_EXTRA_BODY` | `{}` | JSON object merged into every control-plane model request, for example `{"thinking":{"type":"disabled"}}` when a gateway supports turning thinking off for short structured calls |
| `SKEIN_MODEL_CONTEXT_TOKENS` | `0` (unset) | Real context window of the configured model. When positive, worker environments receive `CLAUDE_CODE_MAX_CONTEXT_TOKENS` so Claude Code does not assume a 1M window for an unrecognized gateway model ID |

**Worker model inheritance.** `build_agent` derives the worker coding-agent environment from
the same profile: `SKEIN_MODEL_PROTOCOL`, `SKEIN_MODEL_BASE_URL`, `SKEIN_MODEL_API_KEY` and
`SKEIN_MODEL_MODEL`, plus the protocol-standard names (`OPENAI_BASE_URL`, `OPENAI_API_KEY`,
`OPENAI_MODEL` for `openai`; `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`,
`ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` for `anthropic`), plus
`CLAUDE_CODE_MAX_CONTEXT_TOKENS` when `SKEIN_MODEL_CONTEXT_TOKENS` is set. Explicitly configured worker `env`
overrides these, and an explicitly forwarded `SKEIN_AGENT_ENV` name from the host
environment overrides them too. Remote `daemon` workers do not receive the key over HTTP;
export the same protocol variables on the daemon host and forward their names with its
`--agent-env` flag instead.

## Conversations, context, proactive feedback and memory

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_CHAT_WAIT` | `30` | Seconds `POST /internal/agent/chat` waits for a Router reply; on timeout it returns the pending event instead of failing |
| `SKEIN_THREAD_MESSAGES` | `12` | Recent messages per conversation included in the Router context (older ones are replaced by the summary) |
| `SKEIN_THREAD_SUMMARY_AFTER` | `30` | Rolling summary threshold in messages for conversations and project sessions; `0` disables summaries |
| `SKEIN_MEMORY_INLINE` | `12` | Memories inlined into the Router context (pinned first, then recent/relevant across visible scopes) |
| `SKEIN_PULSE_INTERVAL` | `30` | Seconds between deterministic Pulse passes; `0` disables Pulse. Pulse enqueues at most one `tick` per conversation with overdue items |
| `SKEIN_FEEDBACK_COOLDOWN` | `300` | Seconds an item is not reminded again after a Pulse tick or Router reminder |
| `SKEIN_WAITING_REMIND_AFTER` | `600` | Seconds an open plan/report, pending submission or stalled worker waits before Pulse treats it as overdue |
| `SKEIN_INTAKE_RULES` | `{}` | JSON Fast-Path filter: `{"sources":{"ci":"ignore","forum":"record","feedback":"process"},"default":"candidate"}`. Values: `ignore`/`record` store the event as `ignored`; `candidate` and `process` hand it to the Router. Empty keeps the old behaviour (every event reaches the Router) |
| `SKEIN_INTAKE_RATE_LIMIT` | `0` | Maximum new events per source per rolling minute (`0` = unlimited). Duplicates replay without counting; excess events get `429 intake_rate_limited` and a ledger record |

### Feedback collector

Generate a distinct secret for the collector and set `SKEIN_FEEDBACK_TOKEN` on the control plane.
Send it over HTTPS as `Authorization: Bearer <token>`. Keep the master token and browser
sessions out of the collector. Only the following two requests accept this credential.

- `GET /internal/agent/feedback/projects` returns `projects`, a list of executable targets
  with `id`, `title` and `repository`.
- `POST /internal/agent/feedback` accepts an exact target ID in `project`, a `kind`
  (`post`, `comment` or `reply`), `item_id`, root `post_id` and a `summary` of up to 500
  characters. Both IDs are positive decimal strings of at most 64 digits without leading
  zeros. A post uses the same ID for both. Remove author data, secrets and identifying
  details at the source. The receiver applies additional best-effort redaction.

A successful request returns HTTP 200 with `accepted`, `duplicate`, `thread_id` and
`event_id`. Replaying the same kind and item ID returns the original receipt.
The per-source intake rate limit applies to new receipts. An inactive target returns
404, invalid data returns 422 and a full intake budget returns 429.

Reports from the same project and root post share a conversation. The dedicated
`feedback:forum` source bypasses generic event routing and subscriptions. The console
shows the summary for human triage. A person can request a read-only investigation.
Receiving feedback never launches a worker or replenishes the autonomous launch budget.

## Workers

The Super Agent core hands work to worker sessions through a `WorkerDriver`. This release
ships `local` (hygiene worktree), `container` (bind-mounted ephemeral container) and `daemon`
(remote stateless node daemon).

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_AGENT_WORKER` | `off` | `off`, `local`, `container`, or `daemon`. Without a worker the Router can chat, plan and remember but cannot execute work. `local`/`container` require `SKEIN_AGENT_REPO` and `SKEIN_AGENT_COMMAND`; `container` also requires an image; `daemon` requires URL and token |
| `SKEIN_AGENT_REPO` | empty | Repository the workers change; required for `local` and `container` |
| `SKEIN_AGENT_COMMAND` | `[]` | JSON argv of the coding-agent command; required for `local`/`container`. `{prompt}` receives the task, otherwise the task is appended as the last argument |
| `SKEIN_AGENT_ENV` | empty | Comma-separated variable names forwarded from the control process to the agent (for example a tool token). The agent starts from an operating-system-only environment with its own home directory, plus the inherited model-connection variables described under [Unified model access](#unified-model-access). Forwarded and explicitly configured names override inherited values; control-plane credentials are never inherited and host agent-CLI settings are never read |
| `SKEIN_AGENT_VERIFY` | empty | Command run in the worktree/container before a submission is offered for review; its result is recorded with the submission. Empty skips the baseline |
| `SKEIN_AGENT_WORKTREES` | empty | Where worker worktrees and their per-session homes are created; empty = `worktrees/` next to `SKEIN_DB` |
| `SKEIN_AGENT_TIMEOUT` | `900` | Seconds before a coding-agent run is killed (with its whole process tree/container) and reported as a failed worker |
| `SKEIN_AGENT_STALL_TIMEOUT` | `0` | Seconds without edits or commits during implementation before pausing for a recovery plan. Zero disables the pause. Must be below the agent timeout when enabled |
| `SKEIN_PROJECT_HUB` | empty | Private [project management policy](project-hub.md) path (repository connections, execution profiles, modeling and logs). Empty disables onboarding and per-project execution runtimes. |
| `SKEIN_AGENT_DELIVERY` | `[]` | Optional JSON command array for a trusted [delivery adapter](delivery.md). Requires local or container workers and independent acceptance. |
| `SKEIN_AGENT_ACCEPTANCE` | `off` | Local and container workers only. `review` sends redacted requests, test tails and source diffs and baseline policy files to the acceptance agent for separate coverage and code reviews. `repair` also permits up to two follow-up runs per worker session for identified gaps. Requires executable verification for a passing result. Enable only if the model may receive repository code. |
| `SKEIN_AGENT_REVIEWER_MODEL` | empty | Optional reviewer model ID on the configured gateway. Empty uses the Router model in fresh conversations. With acceptance enabled the model may receive redacted base-commit `AGENTS.md` files on changed paths, root `CONTRIBUTING.md` and `.skein/review.md`. |
| `SKEIN_AGENT_CASE_RUNNERS` | `{}` | Trusted JSON adapters for reviewer-designed checks, selected by changed paths. Requires review or repair mode. |
| `SKEIN_AGENT_VERIFY_RULES` | `{}` | JSON object of named required checks selected by changed paths. Empty keeps the baseline-only policy |
| `SKEIN_AGENT_VERIFY_TIMEOUT` | `300` | Seconds before the verification command is killed and recorded as failed |
| `SKEIN_AGENT_MAX_CONCURRENT` | `2` | Maximum live runs in the default runtime, including resumed plans, returned submissions and follow-ups. Excess work waits for capacity. `1` runs one worker at a time. Each Hub runtime uses its own `agent.max_concurrent`. |
| `SKEIN_AGENT_CONTAINER_IMAGE` | empty | OCI image with the agent and verification tools; required for `container` |
| `SKEIN_AGENT_CONTAINER_RUNTIME` | `docker` | Container CLI executable (`docker`, `podman`, ...) |
| `SKEIN_AGENT_CONTAINER_NETWORK` | `none` | Container network mode; `none` keeps it offline unless you opt in |
| `SKEIN_AGENT_CONTAINER_WORKDIR` | `/workspace` | Absolute mount point of the worktree inside the container |
| `SKEIN_AGENT_CONTAINER_OPTIONS` | `[]` | Extra JSON argv added to `runtime run`, e.g. `["--memory","1g","--cpus","2"]` |
| `SKEIN_AGENT_DAEMON_URL` | empty | Base URL of the edge daemon; required for `daemon` |
| `SKEIN_AGENT_DAEMON_TOKEN` | empty | Per-node bearer token accepted by the daemon; required for `daemon`. Rotate or clear it to revoke the node |
| `SKEIN_AGENT_DAEMON_TIMEOUT` | `900` | HTTP client timeout in seconds for daemon calls |

### Independent examples

Enable `review` or `repair` with regular verification and set
`SKEIN_AGENT_CASE_RUNNERS` to a JSON object of up to eight trusted adapters.

```json
{"total":{"paths":["src/cart/**"],"fields":["prices"],"argv":["python","-I","/opt/checks/cart.py"],"contract":"Each input is an object with an integer array prices in cents. Observe the integer subtotal in cents."}}
```

The optional `fields` array lists the exact required top-level input keys (identifiers).
The adapter still validates types, ranges and nested values before invoking the candidate.
The contract describes the observable interface. Keep it free of secrets, answers and
implementation details. Use narrow path globs. Broad scopes can require planning
for multiple adapters before the changed paths are known. Budget for one design call and up to four independent
answer calls per plan, one additional planning attempt for invalid or narrow plans and up
to two runs per matching adapter. Require at least three agreed inputs and two
different expected outcomes. Choose interfaces with measurable variation.
On repeatable failure fresh calls must reproduce the disputed expectations from
the failing inputs alone. Up to two more calls compare anonymous answers with
the order reversed. A disagreement blocks automatic repair.

Install the adapter outside the worker's writable tree or bake it into the worker image.
It runs with the candidate as working directory. Validate untrusted JSON and pass data
to the actual API without evaluating code or building shell commands. For stdin
`[{"prices":[2,3]},{"prices":[]}]`, write only `[{"actual":5},{"actual":0}]` to stdout
as UTF-8 JSON in input order. Exit zero on successful observation. Runner failures,
invalid output, over 64 KiB of stdout or verification timeout require investigation.
The local driver runs candidate code with host permissions. Use container workers
for isolation. Their adapter runs offline with a read-only worktree. Inputs, expected
values and redacted observations can appear in review history. Use synthetic data.

#### Deterministic expectations

For an independent specification, known-good library or legacy implementation,
add `reference_argv` to the same rule. This optional trusted command computes
the expectations instead of relying on agreement between model calls. It must
implement the same contract and serve the current requirements. Update the rule
when the contract changes. Determinism alone does not prove correctness.

```json
{"cart":{"paths":["src/cart/**"],"fields":["prices","discount"],"contract":"prices is a list of integer cents. discount is an integer percentage. Observe the final amount in cents.","argv":["python","-I","/opt/checks/observe.py"],"reference_argv":["python","-I","/opt/checks/reference.py"],"vary":["discount"],"expand_argv":["python","-I","/opt/checks/corpus.py"]}}
```

- `reference_argv` receives an array of input objects and returns one
  `{"actual": value}` per input in order. It may explicitly return
  `{"skip": true}` for inputs outside the supported domain. Exceptions,
  missing outputs and malformed replies block the suite. There is no model fallback.
- Optional `expand_argv` receives the model's valid input objects and returns
  an array of up to 16 additional input objects. It can sample a project's
  regression corpus or apply property-based transformations. It supplies no verdicts.
- Optional `vary` names up to eight keys from `fields`. Skein varies one key
  at a time using values from other examples. The total is capped at 24 distinct
  inputs. Both expansion options require a reference. Validate generated values
  in the reference before passing supported cases to the candidate.
- Both commands use a fresh empty temporary directory on local workers or an offline
  container without the worktree mounted. Use absolute paths for scripts and data.
  Keep trusted code outside the candidate tree. Local workers still share host
  permissions. Commands are operator-supplied argument arrays, never model output.

Before implementation Skein compares reference responses in forward and reverse
order, then freezes the supported inputs and their results. Each verification first
rechecks the reference against the frozen plan. Drift, insufficient diversity and
inconsistent results require manual review. Only repeatable candidate failures
can initiate repair, subject to the existing review and budget checks. The console
shows corrected expectations, excluded inputs and failures from earlier attempts.

### Progress and acceptance checks

Set `SKEIN_AGENT_STALL_TIMEOUT` above the longest expected read-only investigation or
test run. During implementation the driver samples HEAD and Git-visible edits, including
timestamps and sizes of dirty files. Logs, ignored files and changes outside the worktree
do not reset the timer. On expiry the process tree stops, the slot is released and a
recovery plan preserves the workspace. Approve with new instructions to continue. Requesting
a revised plan checkpoints partial edits locally. Planning and verification retain their own
timeouts. Read-only work can trigger a pause, and repeated file writes can postpone one.
The total agent timeout still applies to each run.

For additional suites, configure up to 32 named rules using the same globs as work scopes.
For example, set `SKEIN_AGENT_VERIFY_RULES` to the following JSON.

```json
{"regression":{"paths":["*"],"command":"python -m pytest -q"},"flows":{"paths":["src/engine/**","tests/test_flow.py"],"command":"python -m pytest -q tests/test_flow.py"}}
```

Only operators supply shell commands. The baseline runs first if configured, then each
matching rule runs once with its own verification timeout, even after a failure.
With rules enabled, empty changes, any unmatched path or a failed check block ordinary
approval. Include a catch-all rule if needed. The name `baseline` is reserved.
Submission and rerun results include individual checks and uncovered paths. Passing suites
establish execution evidence. Reviewers still assess the acceptance criteria.
For daemon workers use the node flags `--stall-timeout` and `--verify-rules` instead,
and size the daemon request timeout for the worker and all matching checks.

`local` is hygiene, not isolation, like the verifier of any CI runner: the coding agent
runs as the control process's user and can read what that user can read. Point it only at
trusted repositories. `container` adds filesystem/process/network boundaries: only the
session worktree and its home directory are mounted, the network defaults to `none`, and
only `SKEIN_AGENT_ENV` names are forwarded into the container. `daemon` leaves the local
repository and toolchain on the worker machine; the edge daemon
(`python -m skein.agent.daemon --token ... --repo ... --worktrees ... --agent-command ...`)
holds no Router state and only accepts its per-node token, never the control-plane token.
The daemon's mount, runtime and agent command are flags of its own command line.

## Watchdog

| Key | Default | Meaning |
| --- | --- | --- |
| `SKEIN_WATCHDOG` | `off` | `on` runs deterministic liveness/anomaly checks (stalled workers, failed events, retry storms, queued work without a driver, SQLite WAL mode) and writes findings; `open_findings` appears in state/todos |
| `SKEIN_WATCHDOG_INTERVAL` | `60` | Seconds between Watchdog passes |
| `SKEIN_WATCHDOG_MODEL` | empty | Optional model name for a brief-driven Watchdog finding (`key=watchdog_summary`). Empty = deterministic checks only |
