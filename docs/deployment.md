# Deployment

Three parts: the control plane (required), execution nodes (needed to run workers), and
optional integrations (on demand). The smallest useful deployment is the control plane, one
node, and an external identity system for the console.

## Docker compose

The demo stack in `docker-compose.yml` is a working deployment shape too: `control` (the API
and the console), `node` (a real node agent), a `mock-auth` service, and a one-shot `demo`.
Replace the demo tokens and the mock auth with your own environment (an env file with
`SKEIN_AUTH_*`, a forge token, …), and drop the `demo` and `mock-auth` services. See
[deploy/docker/README.md](../deploy/docker/README.md).

## systemd (recommended for a plain server)

Requirements: Python 3.10+ (either `pip install services/control` or point `PYTHONPATH` at
`services/control/src`) and Node 22+ to build the console.

```bash
git clone https://github.com/OWNER/skein.git /opt/skein
cd /opt/skein/services/console && npm ci && npm run build
sudo bash /opt/skein/deploy/scripts/install-control.sh
```

`install-control.sh` is idempotent and does five things:

1. creates the data directory (`/var/lib/skein`, mode 700);
2. writes the environment file (`/etc/skein/env`, mode 600, previous copy kept as
   `.bak-<ts>`), generating `SKEIN_TOKEN` and a per-node token for `node-1` if you did not
   supply them;
3. installs `skein-control.service` from `deploy/systemd/` and starts it, and installs the
   management CLI as `/usr/local/bin/skein`;
4. adds the daily backup cron (03:17, 7 days kept);
5. checks `/health/live` and prints the configured authentication provider.

**With no authentication variables the console is closed**: the master token still serves
machines, but nobody can sign in. To open it, configure an external authenticator in the
calling environment:

```bash
sudo SKEIN_AUTH_PROVIDER=http \
     SKEIN_AUTH_SESSION_COOKIE=unisso_sid \
     SKEIN_AUTH_VERIFY_URL=https://sso.example.com/api/oauth/session/verify \
     SKEIN_AUTH_REVOKE_URL=https://sso.example.com/api/oauth/session/revoke \
     SKEIN_AUTH_VERIFY_FORMAT=form \
     SKEIN_AUTH_CLIENT_ID=… SKEIN_AUTH_CLIENT_SECRET=… \
     SKEIN_AUTH_LOGIN_URL=https://sso.example.com/login \
     SKEIN_AUTH_LOGOUT_URL=https://sso.example.com/logout \
     bash /opt/skein/deploy/scripts/install-control.sh
```

The HTTP provider calls your SSO's session-verify API directly; no login form or user table
lives in Skein. `headers` and `module:` plugins are the other options. See
[authentication.md](authentication.md).

Not using systemd? Run `python -m skein` yourself with the same variables. The console is
served by the control plane: if `services/console/dist` exists it is mounted at `/console/`
(`SKEIN_CONSOLE_DIR` points at it when the layout differs). Behind a reverse proxy, start
from `deploy/nginx/skein.conf` — SSE must not be buffered and `/api/agent/channel` is a
WebSocket.

## Kubernetes pod

A node is easiest to run as a pod (that is one of the reference deployments): a long-lived
container with a persistent volume for the repository clones, `node-agent.env`, and
supervisord starting the agent (`deploy/pod/install-supervisor.sh`). The control plane
itself needs a single writer — run **one** replica with a persistent volume for `SKEIN_DB`
and `SKEIN_BLOB_ROOT`; see [deploy/pod/README.md](../deploy/pod/README.md) for the node and
[control-plane.md](control-plane.md) for why one replica.

## Environment variables

All of them, with defaults and meanings, are in [configuration.md](configuration.md).
`.env.example` at the repository root is the annotated copy.

## Upgrade and rollback

```bash
cd /opt/skein && git pull --ff-only
cd services/console && npm ci && npm run build
sudo systemctl restart skein-control
curl -s http://127.0.0.1:7800/health/ready
```

The database schema is upgraded in place. On startup a database from a supported older
schema (v3 through v14) is brought to the current version inside one transaction; a database
from an unknown older or newer release is rejected with a message saying so. Set
`SKEIN_MIGRATION_BACKUP=1` to keep a consistent copy at `<db>.pre-v<N>-<ts>.bak` before
the first change (the pilot profile sets it; the default keeps the previous behaviour and
relies on your own backups — a fresh data directory makes no backup because there is
nothing to roll back to). Roll back the code with git; to roll back the database, stop the
service and either replace `SKEIN_DB` with the pre-upgrade `.bak` and remove the
`-wal`/`-shm` files next to it, or restore a backup set with
[restore-skein.py](../deploy/scripts/restore-skein.py).

Console sign-in is owned by the external identity system, so upgrading Skein does not expire
anyone's SSO session.

## Backup

`deploy/scripts/backup-skein.sh` takes a consistent snapshot through SQLite's online backup
API (copying the file under WAL can be inconsistent) and archives `SKEIN_BLOB_ROOT` in the
same run. A fresh install with no database prints a skip message and exits successfully, so
the timer does not report a failure before the first ticket exists.

```bash
SKEIN_DB=/var/lib/skein/skein.db SKEIN_BLOB_ROOT=/var/lib/skein/blobs \
  SKEIN_BACKUP_DIR=/var/lib/skein/backups \
  bash deploy/scripts/backup-skein.sh
```

Each run writes `skein-<stamp>.db`, `skein-<stamp>.blobs.tar.gz` (when the blob directory
exists) and `skein-<stamp>.sha256`. Restore: stop `skein-control` and run

```bash
python -I deploy/scripts/restore-skein.py --backup-dir /var/lib/skein/backups
```

The script verifies that the manifest covers the selected backup and its checksums, the
SQLite integrity, and a sample of blobs referenced by transcript turns; it refuses while
the control plane answers at `--control-url` or while any other process holds the database
open (the WAL probe catches a running service even without `--control-url`). It then moves
the current database and its `-wal`/`-shm` aside as `*.pre-restore-<ts>.bak`, restores the
database and the blob archive, and checks the result. The database rows reference
transcripts in the blob store, so restoring only the database is incomplete.

## Self-checks

```bash
curl -s http://127.0.0.1:7800/health/live      # process alive
curl -s http://127.0.0.1:7800/health/ready     # database readable
curl -s http://127.0.0.1:7800/api/session      # configured auth provider / login URL
curl -s http://127.0.0.1:7800/metrics | head   # Prometheus counts
. /etc/skein/env
curl -s -H "X-Skein-Token: $SKEIN_TOKEN" http://127.0.0.1:7800/internal/summary
curl -s -H "X-Skein-Token: $SKEIN_TOKEN" http://127.0.0.1:7800/internal/nodes   # online
curl -s -H "X-Skein-Token: $SKEIN_TOKEN" 'http://127.0.0.1:7800/internal/logs?level=warning&limit=20'
node deploy/scripts/console-smoke.mjs          # console smoke test
SKEIN_TOKEN=$SKEIN_TOKEN skein connector list   # connector credentials
SKEIN_TOKEN=$SKEIN_TOKEN skein node list        # per-node tokens (never shows secrets)
```

## What one real deployment looks like

[deploy-case-study.md](deploy-case-study.md): one control plane and one container node
serving several repositories, with SSO and draft PRs (all placeholders).
