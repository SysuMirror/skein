# Extending Skein

These are the places a deployment can plug something in. Each has a small interface and,
where it exists, a test with a fake; none of them requires touching the core.

| Extension point | Interface | Register in | Selected by |
| --- | --- | --- | --- |
| Login / identity | `Authenticator` | `skein/auth_providers/` or a `module:` plugin | `SKEIN_AUTH_PROVIDER=http`, `headers`, `module:<module>:<factory>`, or `none` (explicit development opt-out) |
| Code host (draft PRs) | `ForgeClient` | `forge.py` → `FORGES` | `SKEIN_FORGE` |
| Model gateway | `ChatModel` | `llm.OpenAICompatModel`; pass a client to `create_app(model_client=…)` | `SKEIN_LLM_BASE` / `SKEIN_LLM_KEY` |
| Connector (any source) | HTTP `POST /api/v1/triggers` and optional callback receiver | — | its own connector credential |
| Coding agent | a CLI process with the fixed stream-json contract | `services/node-agent` | `CLAUDE_BIN` |
| Verification backend | `Verifier`; `LocalVerifier` is implemented | `skein/verifier.py` | `SKEIN_VERIFIER=local` |

A `CLAUDE_BIN` path ending in `.js`, `.mjs` or `.cjs` is launched with the same Node runtime
that runs the node agent, so a JavaScript adapter or a test agent does not need a native
wrapper. Other values are spawned directly.

## Login method

See [authentication.md](authentication.md) for the plugin protocol. A plugin implements
`async authenticate(request) -> Principal | None`; it may also expose `login_url`,
`logout_url`, `session_cookie`, `async logout(request)` and `async aclose()`. An OIDC
plugin would run the authorization-code flow itself and return a Principal; a GitHub plugin
would map the provider's subject to a role.

## Code host

```python
class ForgeClient(Protocol):
    name: str

    def repo_from_remote(self, remote: str) -> str | None:
        """The worker's git remote → this host's repository id (None if not ours)."""

    def repo_info(self, repo: str) -> dict | None: ...        # at least {"default_branch": …}
    def has_branch(self, repo: str, branch: str) -> bool: ...
    def create(self, repo, head, base, title, body, draft=True) -> PullRequest: ...
```

`find_open(repo, head) -> PullRequest | None` is optional but recommended: the control
plane retries draft-PR creation after a crash between the forge call and the SQLite write.
A forge that can look up an open PR by head branch makes that retry converge on the same
PR instead of opening a second one.

Register a builder:

```python
# forge.py
FORGES["gitlab"] = lambda cfg: GitLabClient(cfg.gitlab_token, api=cfg.gitlab_api) if cfg.gitlab_token else None
```

`PullRequestService` tries each configured forge's `repo_from_remote` in order (so two hosts
can coexist), falls back to the configured forge → repository mapping, and resolves the base
branch as documented in [release-workflow.md](release-workflow.md). New configuration keys
belong in `config.py`, `.env.example` and [configuration.md](configuration.md) — defaulting
to "off".

## Model gateway

The Router and the Watchdog agent call one small interface:

```python
class ChatModel(Protocol):
    async def complete(self, model: str, messages: list[dict]) -> ChatResult:  # content + token usage
```

`OpenAICompatModel` is the default and works with any OpenAI-compatible `/chat/completions`
gateway; `create_app` builds it from `SKEIN_LLM_BASE`, `SKEIN_LLM_KEY`,
`SKEIN_LLM_MAX_TOKENS` and `SKEIN_LLM_EXTRA_BODY`, and the Watchdog agent uses the same
client. To use a non-compatible gateway, implement `ChatModel` and swap the construction
where the Router and Watchdog loop are assembled. Router token usage is stored on
`router_turns`; `llm_calls` is written only through the trace endpoints described in
[llm-trace.md](llm-trace.md).

## Notification channel

`notify.Notifier` turns a ticket status change into a payload and writes a durable outbox
row in the same transaction. A background drain posts JSON with an HMAC signature through
the `WebhookChannel`, using the connector's `callback_url` and secret from the credential
store; failed deliveries retry with backoff and end as `failed` with a manual re-arm route.
A Slack/Matrix/email channel is a class with a `send` method; register it in `CHANNELS` and
select it where the notifier is assembled.

## Connectors

A connector is a program outside the repository; there is no in-process connector type. The
contract is `POST /api/v1/triggers` with a scoped connector key. A chat, a forum, an issue
tracker, a CI job and a monitoring alert all use the same envelope: `source`, `external_id`,
`thread_key`, `title`, `text`, `requester`, `labels`, `links`. See
[connectors.md](connectors.md) for the full contract, idempotency, retries and callbacks.

`/internal/triggers` (master token) is trusted internal automation and the console, not a
connector API. It supports a thread key and appends follow-ups to the active ticket.

A connector should be small enough to read in one sitting. If it needs repository access,
it is a worker, not a connector.

## Coding agent

Today the node starts a CLI (Claude Code by default) with a fixed contract:
`-p <prompt> --output-format stream-json --verbose --resume <session>
--permission-mode acceptEdits --allowedTools …`. The result fields are fixed: `ok`, `branch`,
`commits`, `diffstat`, `pushed`, `summary`. `pushed` must be true only when `git push` exits
0; a failed push is an error, not a result.

A second implementation is not shipped. Do not claim "agent-agnostic" until there is one. The
node-side `CodingAgent` interface is roadmap; until it exists, a new agent is a new CLI
adapter behind the same flags, not a core change.

## Verification backend

`verifier.Verifier` is implemented with a local backend:

```python
class Verifier(Protocol):
    name: str

    def verify(
        self, *, repo_target: str, head_sha: str, command: str = ""
    ) -> VerificationResult:
        """Check head_sha in repo_target and return the observed result."""
```

`LocalVerifier` checks out the candidate head in a disposable git worktree on the control
host with a scrubbed environment and stores a separate `control_verifications` row. It is an
honesty check, not a sandbox: run it only for repositories whose candidate code is trusted.
A container or microVM backend can implement the same protocol without changing the review
gate; `SKEIN_VERIFIER_REPOS`, `SKEIN_VERIFIER_COMMAND` and related keys are in
[configuration.md](configuration.md).

## What not to do

- Don't add a role or permission check outside `access.py`; add a row to the matrix.
- Don't put a provider's host, cookie name or claim names in the core.
- Don't make the core require a new service to start; if it is needed by one deployment,
  it is an integration.
