# Deployment profile: community forum

This profile starts from [github-only.md](github-only.md) and adds one forum connector.
It does not use Kubernetes.

Hosts are placeholders: `https://github.example.com`, `https://forum.example.com`, and
the control plane on `127.0.0.1`.

## 1. GitHub-only base

Follow [github-only.md](github-only.md) through the installer and the GitHub webhook.
Do not add a cluster address.

## 2. Forum connector

The connector is a separate process. Its contract, environment and console registration
are in [the forum connector README](../../services/connectors/forum/README.md).

Use these placeholder values:

```text
SKEIN_BASE=http://127.0.0.1:7800
FORUM_API_BASE=https://forum.example.com/api
FORUM_CALLBACK_PORT=7810
```

In the Skein console Connectors page (once an external authenticator is configured):

1. Create a connector with `source` = `forum`.
2. Set `callback_url` to `http://127.0.0.1:7810/callback`.
3. Copy the one-time key into `FORUM_CONNECTOR_KEY`.

`source=github` stays reserved for the signed webhook from the github-only base. The
forum connector must not submit `source=github`.

## 3. What this profile still does not include

- No Kubernetes, pod or node-pool settings.
- No real forum or GitHub host. `forum.example.com` and `github.example.com` are
  placeholders.

## 4. Smoke

Repeat the checks from the github-only profile (`/health/live`, `/api/session`, one
trigger). The legacy service catalogue, incidents, recovery and external-PR review
routes have been removed from the control plane.
