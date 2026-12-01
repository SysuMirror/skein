# Deployment profile: GitHub-only team

> An example, not a core assumption. The GitHub connector is roadmap; the current forge
> client only opens draft pull requests. This profile shows the target shape so the docs and
> the code can converge.

## The situation

A team works entirely in GitHub. Issues and pull-request review comments are the source of
work. The team wants an accepted issue to become a ticket, a worker to push a fix branch, and
a human to approve a draft pull request.

## Mapping

| Profile concept | Generic concept | Example value |
|---|---|---|
| A GitHub issue or PR comment | Source | `github` |
| A GitHub App or webhook | Connector | `github-connector` (roadmap) |
| `owner/repo#123` | Trigger `thread_key` | `owner/repo#123` |
| The issue/comment id | Trigger `external_id` | `issue:123` or `comment:456` |
| The comment author | Trigger `actor` / ticket `requester` | `github:octocat` |
| The repository | Repo target | `owner/repo` |
| The integration branch | Repo target `base` | `develop` or `main` |
| The repository's test command | Verification | `npm test` |
| A reviewer | Human review | `admin` role |

## The envelope

```json
{
  "title": "Pagination helper is off by one",
  "description": "See the linked issue for the reproduction.",
  "source": "github",
  "external_id": "issue:123",
  "requester": "github:octocat",
  "severity": "normal",
  "category": "bug",
  "links": ["https://github.com/acme/app/issues/123"]
}
```

## Policy

- **Trust:** the GitHub App verifies the webhook signature; the connector key is scoped to
  the source.
- **Noise:** only issues with a configured label (for example `agent:try`) or comments on a
  ticket's PR are submitted. A mention is optional; the deterministic admission rules can
  require one.
- **Budget:** the connector rate-limits; the control plane rate-limits per credential.
- **Requester:** the GitHub login is recorded for display; it is not an authenticated Skein
  identity.

## Follow-ups

A PR review comment is a follow-up on the same `thread_key`. Today the public API does not
accept `thread_key`, so a comment becomes a separate ticket or is recorded by trusted
automation through `/internal/intake`. The roadmap adds `thread_key` and direct-through to
the worker that owns the PR.

## Current status

- The GitHub **forge** client can open a draft PR from a pushed branch. It is implemented.
- A GitHub **connector** that receives issues and comments is roadmap.
- Do not describe the current product as "GitHub-native" until that connector exists.

## What is not in the core

No repository-specific field, label name, branch name or GitHub-specific authentication
belongs in the core. The connector and this profile own them.
