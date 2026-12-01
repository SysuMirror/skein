# Deployment profiles

> A **deployment profile** is a named bundle of sources, connectors, repository targets,
> policies and verification backends for one team. Profiles are examples and configuration,
> not core code. This is where a specific deployment — a community forum, a GitHub-only
> team, an internal chat — is mapped onto the generic concepts in
> [../concepts.md](../concepts.md).

The core documentation never assumes a profile. A reader should be able to understand Skein
without knowing which source their team uses.

## What every profile states

- **Sources and trust.** Which sources exist, whether a mention is required, which actors or
  groups are allowlisted, and what the noise budget is.
- **Connectors.** Which adapter receives each source, how it authenticates, and where its
  credential lives.
- **Thread identity.** What counts as one conversation: a forum post, a pull request, a chat
  thread.
- **Repository targets.** Which repository a node serves, its forge slug, its base branch,
  and the local clone path on the node.
- **Execution and verification.** Which sandbox the worker uses, which command verifies a
  change, and whether a preview environment is available.
- **Human review.** Who can approve or reject, and which team sees the ticket.

## Examples

- [community-forum.md](community-forum.md) — a forum post/comment source, a webhook
  connector, a repository target, and a test-command receipt.
- [github-only.md](github-only.md) — a GitHub issue/PR source; the GitHub connector is
  roadmap, but the profile shows the target shape.

## Rules

- Every host, account and repository in a profile is a placeholder (`example.com`,
  `acme/…`). No real domains, credentials or internal names.
- A profile is an example. It does not change the core's defaults.
- If a profile needs a source-specific field, the connector normalizes it into
  `source`, `external_id`, `thread_key`, `actor` and `text`. The core never sees the
  source's private schema.
- If a profile cannot be expressed with the current API, mark the missing piece as
  **roadmap** and link to [../../ROADMAP.md](../../ROADMAP.md) instead of pretending it
  works.
