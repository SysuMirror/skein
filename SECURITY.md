# Security policy

## Reporting a vulnerability

Please report security issues privately — **do not open a public issue**.

- Preferred: GitHub's private vulnerability reporting, *Security → Advisories → Report a
  vulnerability* on this repository (this keeps the discussion private and lets us credit
  you).
- Or email `security@example.com` (placeholder — the maintainers will replace this with a
  real address).

Please include what you can: affected version or commit, a description, steps to
reproduce, configuration that matters (login method, whether a worker driver is enabled),
the impact you see, and any suggested fix. We will acknowledge the report, agree on a
timeline with you, fix it on a private branch, and publish an advisory once a release with
the fix is out. Please do not disclose the issue publicly before that.

## Supported versions

The project is at an early stage: fixes land on `develop` and go out with the next release
from `main`. Run a released version, not a random snapshot.

## Credentials in this repository

Nothing secret belongs in git. The deployment keeps its credentials in one environment
file outside the repository (mode 600), listed here so operators know what exists:

| What | Where it lives | Scope it should have |
| --- | --- | --- |
| `SKEIN_TOKEN` | control plane env file | the master machine credential for `/internal/*`. It is not a human login and cannot review, decide plans or chat. |
| `SKEIN_AUTH_CLIENT_SECRET` | control plane env file | the external identity service's client secret, if its verify/revoke API needs one |
| `SKEIN_AUTH_PROXY_SECRET` | control plane and ingress config | proves identity headers came from the trusted proxy |
| `SKEIN_LLM_KEY` | control plane env file | the model gateway key used by the Router, reviewers, summaries and inherited by local/container worker agents through the unified model environment |
| `SKEIN_AGENT_ENV` | control plane env file | names of extra variables forwarded to the coding-agent CLI (for example a tool token); overrides the inherited model environment for those names. The control plane's own token is never forwarded |
| agent CLI credentials | per-session home or forwarded variables | whatever the coding agent needs; the agent runs in its own home directory and an OS-only environment |

If a credential leaks: rotate it, then rewrite history if it was committed.

## What the platform protects

- **Workers never see control-plane credentials.** The local driver starts the coding
  agent and the verification command from an operating-system-only environment, with a
  per-session home directory, so neither the control plane's environment nor the host
  user's agent-CLI settings are inherited. Variables the agent needs are forwarded by name
  (`SKEIN_AGENT_ENV`).
- **Humans and machines are distinct.** A signed-in person is resolved by the deployment's
  external authenticator and carries a role (member < admin < owner); the master token is a
  machine identity and can never perform `HUMAN_ONLY` actions (review a submission, decide
  a plan or report, the Router chat).
- **No password store.** Skein stores no passwords and issues no login sessions. The
  external identity system owns credentials, expiry and sign-out; configure `http`,
  `headers` or a plugin as described in `docs/authentication.md`.
- **Trusted headers need a trusted proxy.** With `SKEIN_AUTH_PROVIDER=headers`, only expose
  the control plane behind an ingress that strips client-supplied identity headers and
  sends `X-Skein-Auth-Secret`; otherwise anyone could impersonate a user.
- **Local workers are hygiene, not a sandbox.** The coding agent runs as the control
  process's user and can read what that user can read. Use `local` only with trusted
  repositories; a container backend is roadmap.
- **The human gate is enforced.** A submission is never approved by the Router; approval
  records a verdict and never merges.
- **Bounded autonomy.** One client request pays for at most six Router-initiated worker
  launches; past that the core refuses and reports a notice.

## Out of scope

- Vulnerabilities in third-party dependencies — report those upstream; we bump versions.
- Anything that requires control-plane admin access, host access, or the master token to
  begin with (those are trusted by definition; tell us anyway if the impact is bigger than
  that trust implies).
