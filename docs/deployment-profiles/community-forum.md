# Deployment profile: community forum

> An example, not a core assumption. A community forum is one source among many. The core
> sees only a source label, an external id, a thread key and text.

## The situation

A small team runs a community forum. Posts and comments contain bug reports and feature
requests. The team wants an accepted item to become a ticket, a worker to fix it on the
team's own node, and a human to approve a draft pull request.

## Mapping

| Profile concept | Generic concept | Example value |
|---|---|---|
| A forum post or comment | Source | `community` |
| A forum webhook/poller | Connector | `community-forum` |
| The post's id | Trigger `external_id` | `post:42` |
| The post's id (the conversation) | Trigger `thread_key` | `post:42` |
| The post's author | Trigger `actor` / ticket `requester` | `community:278` |
| The forum's repository | Repo target | `acme/app` (forge slug), `/srv/repos/app` (node clone) |
| The integration branch | Repo target `base` | `develop` |
| The repository's test command | Verification | `python -m pytest -q` |
| A human maintainer | Human review | `admin` role |

## The envelope

The connector normalizes a post into the public API:

```json
{
  "title": "Sign-in button is off screen on phones",
  "description": "Reported in the community thread. Screenshot and browser details are in the linked post.",
  "source": "community",
  "external_id": "post:42",
  "requester": "community:278",
  "severity": "normal",
  "category": "bug",
  "links": ["https://community.example.com/p/42"]
}
```

The same envelope is valid for a chat message, an issue or an alert; only the source and the
external id change.

## Policy

- **Trust:** the connector's key is scoped to this source. The forum's webhook signature is
  verified before a trigger is created.
- **Noise:** only posts in a support category or comments on an existing ticket are
  submitted. A mention may be required for comments; the current deterministic admission
  rules can express "mentioned" and "allowlisted".
- **Budget:** the connector rate-limits its own outbound submissions; the control plane also
  rate-limits per credential. The semantic slow path and per-source budgets are roadmap.
- **Requester:** the forum's user id is recorded for display; Skein does not authenticate
  forum users. The connector vouches for them.

## Follow-ups

Today:

- A new comment can be submitted as a new ticket with its own `external_id`; it will not be
  appended to the original ticket through the public API.
- A trusted internal automation can use `/internal/intake` with `thread_id`, `parent_id` and
  `message_id` to append a follow-up to the active ticket. That endpoint requires the master
  token and is not for an external connector.

Roadmap:

- `thread_key` on the public API, and subscription direct-through so a follow-up reaches the
  same worker.
- Until then, the connector should put the post link in `links` and the post id in the
  description; do not pretend the follow-up path is implemented.

## What is not in the core

The following must not appear in core code, core docs or core defaults:
`forum_post`, `forum_comment`, `forum_ccomment`, `market`, or a specific forum product name.
They live in this profile and in the connector, not in the control plane.

## Deploying the example

1. Issue a connector key for `community-forum`.
2. Deploy the forum connector with its key and the forum's webhook secret.
3. Register the repository target `acme/app` on a node; clone it with a deploy key that can
   push `fix/*`.
4. Configure the verification command for the repository.
5. Submit a test post; confirm a ticket, a draft PR, a receipt, and a human review.

If a step requires a capability that is still roadmap, the profile says so instead of
pretending it works.
