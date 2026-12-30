# Webhook channel adapter example

A small, standard-library reference adapter outside the core. It does three things a
channel integration owns, and nothing else:

1. verifies the `X-Hub-Signature-256: sha256=<hex>` HMAC over the raw request body;
2. normalises the payload into the core event envelope (`source`, `external_id`,
   `thread_key`, `kind: "trigger"`, `text`, `payload`); and
3. posts it to `POST /internal/agent/events` with the machine token, relying on
   `source + external_id` idempotency for retries.

```bash
WEBHOOK_SECRET=change-me \
SKEIN_CONTROL_URL=http://127.0.0.1:7800 \
SKEIN_TOKEN=... \
python examples/adapters/webhook/adapter.py --port 7910
```

The core stays vendor-neutral: source-specific fields live in this adapter, the control
plane sees only the envelope. `SKEIN_INTAKE_RULES` can mark this source `ignore`, `record`,
`candidate` or `process`, and `SKEIN_INTAKE_RATE_LIMIT` bounds its event rate. Replies are
read back through `GET /internal/agent/threads/{id}/messages?after=` (or the conversation can
be subscribed to a worker by the Router for direct-through follow-ups).

The example deliberately listens on `127.0.0.1` and only verifies one signature header;
put it behind your TLS ingress and adapt the signature and payload mapping to your provider.

## Repository push adapter

`repo_push.py` is the same pattern for repository pushes. It verifies the provider's
`X-Hub-Signature-256` HMAC over the raw body, maps a branch push to the neutral contract
(`{"repository", "branch", "sha"}`, ignoring tags and other refs) and re-signs it with the
Hub webhook secret for `POST /webhooks/repo` on the control plane:

```bash
WEBHOOK_SECRET=change-me \
SKEIN_WEBHOOK_SECRET="$(cat /etc/skein/webhook-secret)" \
SKEIN_CONTROL_URL=http://127.0.0.1:7800 \
python examples/adapters/webhook/repo_push.py --port 7911
```

The control plane's Hub policy enables the endpoint with
`"webhook": {"secret_file": "/etc/skein/webhook-secret"}`; see
[Project onboarding](../../../docs/project-hub.md#push-webhook). A gateway that already
validates push events can skip the adapter and sign the neutral body itself.
