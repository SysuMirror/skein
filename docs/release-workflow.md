# Release workflow

Two long-lived branches, one rule: nothing reaches `main` without a person.

```text
feature branch ──PR──► develop ──deploy──► test environment
                          │
                          └──PR (1 approval)──► main ──deploy──► production
```

## Branches

| Branch | Meaning | Protection |
| --- | --- | --- |
| `develop` | Integration. Pull requests land here first; deploys to the test environment. | No approval required; CI must pass |
| `main` | Released. Merging `develop` into `main` *is* a release. | One approval required (set in the repository settings) |

`develop` is the default base branch for pull requests.

## What the platform does and does not do

Skein's workers change a branch in the configured repository (locally, `agent/<code>-…`)
and stop at a **submission**. Nothing is pushed, opened as a pull request, merged,
approved or deployed by the platform. Everything after "the submission is approved" is the
team's own process: a person pushes the branch or merges it. A repository host (GitHub,
GitLab, …) is not part of the core.

## Versioning

`CHANGELOG.md` follows Keep a Changelog; versions follow SemVer. One version number is used
by the control plane (`skein.__version__`) and the console; a test keeps them equal. A
release is a commit on `main` tagged `vX.Y.Z`, with the changelog section for that version.

## Verification

Before a submission is offered for review, the worker driver runs the repository's
verification command (`SKEIN_AGENT_VERIFY`) in the worktree. The command, exit code, log
tail and head SHA become the verification shown on the submission. A disposable preview
environment is roadmap; there is no shared test-environment URL in the core.
