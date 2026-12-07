# Deployment profile: community forum

This profile starts from [github-only.md](github-only.md) and adds one forum connector
plus the incident catalogue. It still does not use Kubernetes or the recovery executor.

Hosts are placeholders: `https://github.example.com`, `https://forum.example.com`, and
the control plane on `127.0.0.1`.

## 1. GitHub-only base

Follow [github-only.md](github-only.md) through the installer and the GitHub webhook.
Keep `SKEIN_RECOVERY=off`. Do not add a cluster address.

## 2. Turn incidents on

Add these to the environment and re-run `deploy/scripts/install-control.sh`:

```text
SKEIN_INCIDENTS=1
SKEIN_RECOVERY=off
```

`SKEIN_INCIDENTS=1` registers the service catalogue and incident routes. Recovery stays
off, so `/internal/incidents/{id}/recovery` stays 404. Key meanings are in
[configuration.md](../configuration.md).

## 3. Forum connector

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

## 4. What this profile still does not include

- No recovery command, targets or executor (`SKEIN_RECOVERY` remains `off`).
- No Kubernetes, pod or node-pool settings.
- No real forum or GitHub host. `forum.example.com` and `github.example.com` are
  placeholders.

## 5. Smoke

Repeat the three checks from the github-only profile (`/health/live`, `/api/session`,
one trigger). Then confirm the catalogue is mounted and recovery is not:

```bash
curl -fsS http://127.0.0.1:7800/health/live
curl -fsS -H "X-Skein-Token: <master token>" http://127.0.0.1:7800/internal/services
curl -sS -o /dev/null -w "%{http_code}" \
  -H "X-Skein-Token: <master token>" \
  http://127.0.0.1:7800/internal/incidents/missing/recovery
```

`/internal/services` is 200 (an empty list until a service is created). The recovery
URL is 404 while `SKEIN_RECOVERY=off`.
