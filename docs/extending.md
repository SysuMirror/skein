# Extending Skein

There are six places a deployment can plug something in. The first three are stable today;
the last three are the target shape and are marked roadmap where they do not exist yet. Each
has a small interface and, where it exists, a test with a fake; none of them requires
touching the core.

| Extension point | Interface | Register in | Selected by |
| --- | --- | --- | --- |
| Login / identity | `Authenticator` | `skein/auth_providers/` or a `module:` plugin | `SKEIN_AUTH_PROVIDER=http`, `headers`, `module:<module>:<factory>`, or `none` (explicit development opt-out) |
| Code host (draft PRs) | `ForgeClient` | `forge.py` → `FORGES` | `SKEIN_FORGE` |
| Model gateway (Router chat) | `ChatModel` | pass an instance to `create_app(model_client=…)` | `SKEIN_LLM_BASE` / `SKEIN_LLM_KEY` |
| Connector (any source) | HTTP `POST /api/v1/triggers` | — | its own credential |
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
can coexist), falls back to the platform → repository mapping, and resolves the base branch
as documented in [release-workflow.md](release-workflow.md). New configuration keys belong
in `config.py`, `.env.example` and [configuration.md](configuration.md) — defaulting to "off".

## Model gateway

The console Agent calls one method:

```python
class ChatModel(Protocol):
    async def complete(self, model: str, messages: list[dict]) -> ChatResult:  # content + token usage
```

`OpenAICompatModel` is the default and works with any OpenAI-compatible `/chat/completions`
gateway. To use something else, build an instance and pass it where the app is assembled
(`create_app(..., model_client=…)` in `__main__.build`). Traces are recorded around the
call regardless of the implementation.

## Notification channel

`notify.Notifier` turns a ticket status change into a payload and hands it to a `Channel`
(`send(url, payload, secret)`). The built-in `WebhookChannel` posts JSON with an HMAC
signature; it is used per assistant, whose `callback_url` and secret live in the credential
store. A Slack/Matrix/email channel is a class with a `send` method; register it in
`CHANNELS` and select it where the notifier is assembled. Delivery is best-effort by
design — the API (`GET /api/v1/tickets/{ref}`) is the source of truth.

## Connectors

A connector is a program outside the repository; there is no in-process connector type. The
current contract is `POST /api/v1/tickets` with a scoped connector key (the code calls it an
**assistant**). A chat, a forum, an issue tracker, a CI job and a monitoring alert all use the
same envelope: `source`, `external_id`, `title`, `description`, `requester`, `labels`,
`links`. See [connectors.md](connectors.md) for the full contract, idempotency, retries and
callbacks.

`/internal/triggers` (master token) is trusted internal automation, not a connector API. It
supports a forum-like thread and appends follow-ups to the active ticket; it is a
compatibility path, not the open-source contract.

A connector should be small enough to read in one sitting. If it needs repository access, it
is a worker, not a connector.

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

Not implemented. The intended signature is deliberately small, so a prototype does not invent
a second one:

```python
class VerificationRequest(TypedDict):
    ticket_id: str
    repo_target: str
    head_sha: str

class Verification(TypedDict):
    id: str
    state: str        # pending / running / passed / failed / error
    head_sha: str
    exit_code: int
    log_tail: str

class VerificationBackend(Protocol):
    name: str
    def start(self, request: VerificationRequest) -> Verification: ...
    def status(self, verification_id: str) -> Verification: ...
```

Do not add a route, a console panel or a receipt field until a backend can return these
fields. The worker's `summary` is not an implementation of this protocol.

## What not to do

- Don't add a role or permission check outside `access.py`; add a row to the matrix.
- Don't put a provider's host, cookie name or claim names in the core.
- Don't make the core require a new service to start; if it is needed by one deployment,
  it is an integration.
