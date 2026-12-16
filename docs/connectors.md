# Connectors

> A **connector** turns an external source into Skein triggers. A forum, a chat, an issue
> tracker, a CI job and a monitoring alert are all connectors. The core does not know which
> one it is talking to.
>
> The code and older docs call a connector's credential an **assistant**. "Connector" is the
> open-source name; the credential, the public API and the callback signature are the same
> thing. The code keeps `assistant` for compatibility.

## The contract in one picture

```text
Source (forum, chat, issue tracker, CI, monitoring, email, …)
   │  the connector receives or observes an event
   ▼
Connector (a small adapter with its own scoped key)
   │  verify authenticity, normalize, deduplicate
   ▼
POST /api/v1/triggers
   │
   ▼
Trigger → Thread → Ticket → Worker → Verification → Receipt → Human
```

A connector is **not** the control plane and **not** a worker. It has no repository write
access, no control-plane database access, and no cluster credentials.

## What a connector may do

- Submit a trigger idempotently with its own key.
- Read the tickets its source produced.
- Receive signed `ticket.status` callbacks, if it registers a callback URL.

It may **not** dispatch, review, cancel, read another source's tickets, or call the
control-plane management API. Those are separate credentials and permissions.

## The envelope

`POST /api/v1/triggers` accepts:

| Field | Required | Meaning |
|---|---|---|
| `title` | no | 1–200 characters; if empty, the first line of the text is used |
| `text` | no | up to 20 000 characters; the ticket body (`description` is accepted as an alias) |
| `source` | yes | the source label, lowercase slug; it must equal the connector's declared source (or `*`) |
| `external_id` | yes | the event's id in that source; `(source, external_id)` is the idempotency key |
| `thread_key` | no | the conversation key; defaults to `external_id`. A follow-up uses the same key with a new `external_id`. |
| `requester` | no | the person in the source system's own identifiers (`actor` is accepted as an alias); Skein does not authenticate them |
| `mentioned` | no | whether the agent was explicitly mentioned; a source policy may require it |
| `severity` | no | `low`, `normal`, `high`, `critical` |
| `category` | no | a short slug, e.g. `bug`, `feature` |
| `labels` | no | up to 20 short strings |
| `links` | no | up to 10 `http(s)` URLs: evidence, the original thread, logs |

Unknown fields are rejected with `422 invalid_request` instead of being ignored, so a
misspelled field name shows up at submission time rather than as a silent gap.

Response:

```json
{
  "created": true,
  "trigger": {"id": "trg_…", "state": "routed", "reason": "explicit_mention"},
  "direct": false,
  "ticket": {"id": "…", "code": "SK-…", "status": "staged", "public_status": "received"}
}
```

`direct: true` means the trigger was delivered to an existing worker on the same Thread;
the `ticket` is the one that worker is already handling.

## Idempotency and retries

- The key is `(source, external_id)`, enforced by a unique index.
- The same request again returns `200` with `created: false` and the original trigger/ticket.
- The same key with different content returns `409 trigger_conflict`; that is almost always a
  connector bug. Use a new `external_id` for a new event.
- Retrying a `429` or a network error is safe. Honour `Retry-After`.
- A `4xx` other than `429` is not retryable; fix the payload.
- If the control plane is unreachable, queue locally with exponential backoff and a bounded
  dead-letter file. Do not lose the event silently.

## Authentication

- Each connector has its own key: `Authorization: Bearer skein_ct_…`.
- The source in the body must match the connector's declared source. A `*` source is allowed
  for an operator-issued multi-source connector. A `*` connector may read tickets across
  sources; a source-scoped connector reads only the tickets its source produced.
- The master token `SKEIN_TOKEN` is not accepted on `/api/v1/*`, and a connector key is not
  accepted on `/internal/*`.
- Keys are shown once and stored as a SHA-256 hash; rotate or revoke them without touching
  other connectors.
- A connector's key is not a repository credential. Do not put a forge token in a connector.

## Callbacks

Register `callback_url` on the credential. Status changes arrive as `ticket.status` events:

```http
POST /internal/skein/notify HTTP/1.1
X-Skein-Event: ticket.status
X-Skein-Webhook-Timestamp: 1795444400
X-Skein-Webhook-Signature: v1=…
```

The signature is `v1=<hex HMAC-SHA256(secret, "<timestamp>.<body>")>`. Reject anything older
than a few minutes and compare in constant time.

Delivery is durable: when a ticket's status changes, the control plane commits the change and
one outbox row in the same transaction, so the notification survives a restart. A background
drain posts the signed body every few seconds; a failed post is retried with exponential
backoff (first retry after 10 seconds, doubling up to a 5-minute cap) for at most ten
attempts, then parked as `failed`. The webhook secret is never stored in the outbox; the
drain reads it from the connector when it sends. A callback is still a hint: treat
`GET /api/v1/tickets/{ref}` as the source of truth.

## Thread replies

The discussion itself also gets answers, not just the status field. For a ticket whose
thread came from a connector trigger, the control plane queues a `thread.reply` event on
the same outbox and posts it to the connector's callback URL (same HMAC envelope as
`ticket.status`):

```json
{
  "event": "thread.reply",
  "connector_id": "community",
  "reply": {
    "text": "Ticket SK-3XAMPLE1 is in review. Head 4c9… Verification passed.",
    "audience": "public",
    "delivery_id": "…",
    "dedup_key": "community:<thread>:candidate.ready",
    "event": "candidate.ready",
    "target": {"provider": "", "repo": "acme-corp/app", "number": 101,
               "thread_id": "…", "connector_id": "community"}
  }
}
```

Post `reply.text` into the original discussion thread and keep `delivery_id`: a replay of
the same `dedup_key` never queues twice, so one delivered reply is enough. The text is
public-safe by construction — ticket code, status, PR URL, short head SHA and verification
verdict only, never internal titles or logs. Replies fire on `ticket.received`,
`candidate.ready`, `pr.opened` and `review.approved`. For native GitHub threads the same
replies are posted as issue/PR comments carrying an HTML `<!-- skein-delivery:… -->` marker,
gated by `SKEIN_GITHUB_REPLY` (off by default). A reply row parked as `failed` can be
re-armed with `POST /internal/outbox/{id}/retry`.

## A generic webhook example

```bash
curl -s -X POST "$SKEIN_URL/api/v1/triggers" \
  -H "Authorization: Bearer $SKEIN_CONNECTOR_KEY" \
  -H "Content-Type: application/json" \
  -d '{
        "title": "Sign-in button is off screen on phones",
        "text": "Reported in the community thread; screenshot attached there.",
        "source": "community",
        "external_id": "post:42",
        "thread_key": "post:42",
        "requester": "community:278",
        "mentioned": true,
        "severity": "normal",
        "category": "bug",
        "links": ["https://community.example.com/p/42"]
      }'
```

The same request again is a replay, not a duplicate. The response tells you which.

## Writing a connector in five steps

1. **Pick the source and the event.** Decide what a "thread" is (a post, a PR, a chat
   thread) and what an "event" is (the post, a comment, a status change).
2. **Verify authenticity.** A webhook uses its own signature; a poller uses the source's API
   token. Never trust an unauthenticated body.
3. **Normalize.** Build the envelope: a stable `source`, a stable `external_id`, a stable
   `thread_key`, a human-readable title and description, and a `requester` string. Strip
   source-specific fields the core does not need.
4. **Submit and retry.** POST to `/api/v1/triggers` with the connector key. Treat `200` and
   `201` as success, `409` as a bug, `429` with `Retry-After`, and queue on network errors.
5. **Receive callbacks (optional).** Register `callback_url`; verify the HMAC; treat the
   callback as a hint and re-read the ticket when it matters.

A connector should be small enough to read in one sitting. If it needs repository access,
it is a worker, not a connector.

## Threads and follow-ups

A connector sends the same `thread_key` for every event in one conversation:

- If a worker is already handling that Thread (an active subscription), the trigger is
  delivered to that worker and no new ticket is created.
- If an active ticket exists but no worker is subscribed, the trigger is appended to the
  ticket as a follow-up.
- Otherwise, a new ticket is created.

The `external_id` must still be new for each event; reusing it is a replay, not a follow-up.
A Thread has at most one active write worker: when a new worker starts on the same Thread
or ticket, the previous writer's subscription is released in the same transaction, so a
follow-up is delivered to one worker only.

## Example connectors

| Source | Connector shape | Status |
|---|---|---|
| Community forum | A webhook or poller that normalizes a post/comment into the envelope | Example only; see [deployment-profiles/](deployment-profiles/) |
| Chat | A bot that receives a message and submits it; the message thread becomes the thread key | Roadmap |
| GitHub issues / PR comments | The signed webhook below; repo + issue number is the thread key | Implemented (`SKEIN_GITHUB_WEBHOOK_SECRET`) |
| CI | A webhook on a failed job; the job id is the external id | Roadmap |
| Monitoring | A webhook on an alert; the alert fingerprint is the external id | Roadmap |
| Generic signed webhook | The smallest reference connector; useful for tests and demos | Roadmap |

## Signed GitHub ingress

GitHub gets its own front door instead of a connector key, so a leaked connector key
cannot forge GitHub events:

- `POST /api/v1/github/webhook` verifies `X-Hub-Signature-256` (HMAC of the raw body with
  `SKEIN_GITHUB_WEBHOOK_SECRET`) **before** parsing anything; a bad signature is 401 and
  nothing is stored. An empty secret keeps the route unregistered (404).
- Only repositories in `SKEIN_GITHUB_REPOS` are accepted; other repositories are
  acknowledged and ignored, so GitHub does not retry them.
- Deduplication still uses `(source='github', external_id)`, where `external_id` is built
  from object ids and timestamps inside the **signed** body — never the unsigned
  `X-GitHub-Delivery` header. Editing a comment or issue produces a new event.
- Issue and PR numbers share one space, so the thread key is always `owner/repo#N`;
  which kind it is lives in `thread_links`. A PR that says `Fixes #12` lazily lands on
  issue #12's thread when it exists.
- `audience` is `public` only when the repository is definitely public; everything else
  (private, unknown) stays `private`.
- Only `author_association` values in `SKEIN_GITHUB_TRUSTED_ASSOCIATIONS` may trigger
  work. Everyone else is stored as evidence (`recorded` / `evidence_only`) and can never
  open a ticket or steer a worker. Bots, the bot's own login and bodies carrying the
  `<!-- skein-delivery:` reply marker are dropped.
- A connector key cannot submit `source='github'` to `/api/v1/triggers` (422); the
  internal API with the machine token can, for testing and compensation.
- A comment event (`issue_comment`, `pull_request_review_comment`, or a submitted review with
  a body) is titled with the first meaningful line of the comment (Markdown markers
  stripped); the issue or PR title stays as the first line of the body for context. An empty
  comment keeps the issue or PR title as the title.

The supported events are `issues.opened/reopened/edited`,
`issue_comment.created/edited` (comments on PRs included),
`pull_request_review_comment.created/edited`, `pull_request_review.submitted`, and
`pull_request.synchronize/closed` (recorded as lifecycle evidence). CI events are not
ingested yet. Replies back to GitHub are a separate switch (`SKEIN_GITHUB_REPLY`, not yet
implemented).

A forum is **one** source, not the default. The core docs never assume a forum.

## Security rules for connectors

- Verify the source's signature before parsing the body.
- Keep the connector key in the connector's environment, never in the repository.
- Do not put secrets, credentials or personal data in a ticket body; the whole team can read
  the ticket.
- Do not trust the `requester` field for authentication; the connector vouches for it.
- Rate-limit your own outbound submissions; the control plane also rate-limits.
- A connector that observes a public source should have a policy for noise: allowlists,
  mention requirements, and a budget. The deterministic admission rules are in
  [architecture.md](architecture.md); the semantic slow path is roadmap.

## Forum connector（示例）

An independent process polls a forum and posts `thread.reply` callbacks back onto the
original discussion. It uses the public API and the signed callback only. It does not open
the control-plane database and it is not part of the core.

The example is [services/connectors/forum/README.md](../services/connectors/forum/README.md):
how to register it on the Connectors page (`source` is `forum`; `github` stays reserved),
the environment variables, and the poll plus callback flow. Register `callback_url` at the
process, for example `http://127.0.0.1:7810/callback`. Placeholder hosts only:
`forum.example.com` and `127.0.0.1`.
