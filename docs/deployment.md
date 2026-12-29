# Deployment

One part: the **control plane** — one process, its SQLite database, the console it serves.
Workers run through one of three drivers: `local` on the same host, `container` on the same
host with OCI isolation (mount the repository and make the runtime socket available to the
service user), or `daemon` pointing at an edge daemon (`python -m skein.agent.daemon`) on a
worker machine. People sign in through your own identity system.

## Deploy script

The repository root includes a foreground `deploy.sh` for platforms that pull a checkout
and run a deploy script: it builds the console through
`deploy/scripts/build-console.sh` when `npm` is available and starts
`python -m skein serve`. Deployments that need extra processes, a private login gateway or
other site-specific logic set `SKEIN_DEPLOY_ENTRYPOINT` to an executable kept outside the
repository; `deploy.sh` runs it with the checkout path and leaves the open-source tree
untouched. `build-console.sh` takes the console directory and an optional lock-state file
kept outside a refreshed checkout; with that state file it reuses `node_modules` only while
the Vue toolchain and `package-lock.json` hash still match, otherwise it runs `npm ci`
before `npm run build`. See [configuration.md](configuration.md#core).

The build script fingerprints the console sources, build configuration, Node version,
Vite environment and installed bundle. On a cache hit it skips compilation. Otherwise
it builds in a temporary directory, verifies the entry assets, installs the assets and
replaces the index last. The previous generation of hashed chunks stays available to
open tabs. Keep the checkout stable for the entire build.

## Keeping one control process available through a rebuild

If the platform stops its deploy command **before** updating the checkout, a fast build
alone still leaves a gap. On a single Linux host, supervise the gateway and the control
process independently of the deploy command. Keep their launchers, the release directory
and the [release helper](../deploy/scripts/live_release.py) outside the checkout. Update
this copy separately when changing the helper. The default foreground script does not
install or restart a supervisor.

```text
HTTP → persistent gateway → shared request lock → one control process
                                                      ↑
hook → build → snapshot → warm imports → exclusive lock → switch → readiness + version
                                                      ↓ failure
                                                restore previous
```

1. Provision a private release directory on a filesystem with working `flock` and
   atomic renames. Call `stage(checkout, root, revision)` on a known good build.
   Initially point `root/current` at that directory. Resolve the link **once** per
   process start for both the Python import path and the console directory. Keep
   credentials, storage, project worktrees and dependencies outside snapshots.
   For a shorter handover on Linux, the existing supervised control command can
   run `serve_control(root, launch)`. Have the supervisor stop the whole process
   group. The launcher passes a private socket file descriptor to its child. That
   child imports the application, sends the byte `R`, then waits for `G` before
   opening storage, starting HTTP or recovering any work. EOF cancels the candidate.
   Keep the release directory private and read `.server.pid` to verify the actual
   child and its parent. The publisher uses this protocol automatically when the
   launcher is present. The original supervised restart remains the cold fallback.
2. Wrap the complete upstream exchange in `request_gate(root)` at the gateway.
   Wait before forwarding any request. Never replay a partially submitted operation.
3. Serialize publishers, build and stage the revision, then verify imports and the
   checkout revision. Call `activate` with a synchronous singleton `restart` and three
   probes. `running()` identifies the actual process's resolved snapshot independently
   of `current`. Return `None` only for a confirmed stop and raise on probe failure.
   `ready()` checks both `/health/ready` and `/console/`. `metrics()` reads the raw
   `/metrics` response. Probe the backend directly to avoid waiting on the gateway lock.
4. The helper checks for activity before and after taking the exclusive request lock.
   Retry a busy result (`BlockingIOError`). Investigate unreadable, duplicate, malformed
   or missing required gauges before retrying. Each required gauge must be zero.

   | Gauge | Activity |
   | --- | --- |
   | `skein_events_pending` | Events awaiting a turn |
   | `skein_events_processing` | Events claimed by a turn |
   | `skein_works_queued` | Work awaiting capacity |
   | `skein_operations_active` | Occupied Router and work locks plus tracked worker runs |

   Active work and session counts must also be zero when present. These signals
   overlap. For the first upgrade only, `legacy` may name the exact running snapshot
   missing both new gauges (`skein_events_processing` and `skein_operations_active`).
5. After restart the helper checks both readiness and the serving snapshot before
   updating `last-good`. On failure it attempts to restore the previous release under
   the lock. If a publisher was interrupted with the server stopped, recovery requires
   `last-good`. Retain that snapshot and set proxy timeouts above the cutover and
   rollback budgets. Plan database and dependency migrations separately.

## Docker compose

`docker-compose.yml` in the repository root is a working demo of that shape: `control` (the
API and the console) and `mock-auth` (a fake external SSO). Replace the demo tokens and the
mock auth with your own environment (`SKEIN_AUTH_*`, `SKEIN_LLM_*`, …), and drop
`mock-auth`. See [deploy/docker/README.md](../deploy/docker/README.md).

## systemd (recommended for a plain server)

Requirements: Python 3.10+ and Node 22+ to build the console, plus `git` and whatever coding
agent CLI your workers run.

```bash
git clone https://github.com/OWNER/skein.git /opt/skein
cd /opt/skein/services/console && npm ci && npm run build
sudo bash /opt/skein/deploy/scripts/install-control.sh
```

`install-control.sh` is idempotent and:

1. creates the data directory (`/var/lib/skein`, mode 700);
2. writes the environment file (`/etc/skein/env`, mode 600, previous copy kept as
   `.bak-<ts>`), generating `SKEIN_TOKEN` if you did not supply one;
3. installs `skein-control.service` from `deploy/systemd/` and starts it;
4. creates or updates the daily backup cron (03:17, 7 days kept), preserving other
   entries and stopping on a crontab read error;
5. checks `/health/live` and prints the configured authentication provider.

**A normal deployment sets `SKEIN_REQUIRE_AUTH=1`** (the installer's default) and must
provide an external authenticator in the calling environment; without one the installer
refuses to run:

```bash
sudo SKEIN_AUTH_PROVIDER=http \
     SKEIN_AUTH_SESSION_COOKIE=sid \
     SKEIN_AUTH_VERIFY_URL=https://sso.example.com/api/session/verify \
     SKEIN_AUTH_REVOKE_URL=https://sso.example.com/api/session/revoke \
     SKEIN_AUTH_VERIFY_FORMAT=form \
     SKEIN_AUTH_CLIENT_ID=… SKEIN_AUTH_CLIENT_SECRET=… \
     SKEIN_AUTH_LOGIN_URL=https://sso.example.com/login \
     SKEIN_AUTH_LOGOUT_URL=https://sso.example.com/logout \
     SKEIN_LLM_BASE=https://llm.example.com/v1 SKEIN_LLM_KEY=… SKEIN_AGENT_MODEL=… \
     bash /opt/skein/deploy/scripts/install-control.sh
```

The HTTP provider calls your SSO's session-verify API directly; no login form or user table
lives in Skein. `headers` and `module:` plugins are the other options. See
[authentication.md](authentication.md). A closed development install may pass
`SKEIN_REQUIRE_AUTH=0`.

Not using systemd? Run `python -m skein` yourself with the same variables. The console is
served by the control plane: if `services/console/dist` exists it is mounted at `/console/`
(`SKEIN_CONSOLE_DIR` points at it when the layout differs).

## Wheel with the built console

`make wheel` (or `bash deploy/scripts/build-wheel.sh`) builds the console, copies its
`dist/` into `services/control/src/skein/console_dist/dist`, and writes a self-contained
wheel under `wheelhouse/`. Installing that wheel gives `python -m skein` a console even when
no source checkout ships next to it; a separate `services/console/dist` still takes
precedence in a source checkout, and `SKEIN_CONSOLE_DIR` overrides both.

## Behind a reverse proxy

Start from `deploy/nginx/skein.conf`. The only requirement is a read timeout at least as
long as `SKEIN_CHAT_WAIT` (default 30 seconds): `POST /internal/agent/chat` waits for the
Router's reply (a reply that arrives after the timeout still lands in the conversation and
the console picks it up on its next poll). There are no server-sent events or WebSockets. If you use
`SKEIN_AUTH_PROVIDER=headers`, the proxy must strip client-supplied identity headers and
inject the configured ones (and `X-Skein-Auth-Secret` when `SKEIN_AUTH_PROXY_SECRET` is set),
and the control plane port must not be reachable directly.

## Kubernetes

The control plane needs **one replica** with a persistent volume for `SKEIN_DB` (and the
worker directory next to it, unless `SKEIN_AGENT_WORKTREES` points elsewhere); SQLite with
WAL is the single write point. Alternatively set `SKEIN_MYSQL_HOST`/`_PORT`/`_DATABASE`/
`_USER`/`_PASSWORD` to use one MySQL database (tables are prefixed per project); in that
mode `SKEIN_DB` still names the local data root for worktrees and project directories, and a
MySQL client/PyMySQL must be available. The same pod can run local or container workers when
`SKEIN_AGENT_WORKER=local|container` with a repository clone on the volume; give it `git`
and the agent CLI, and forward the agent's credentials by name with `SKEIN_AGENT_ENV` from a
Secret. With `SKEIN_AGENT_WORKER=daemon`, the pod only needs outbound access to each edge
daemon's URL; the repository and agent CLI stay on the worker machine.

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

The control plane creates the current schema only. On startup a fresh data directory is
initialized; an existing database from another release is refused with a message saying so.
There is no in-place schema upgrade: discard the old data directory (or restore a backup
into a fresh one) and start again. Roll back the code with git; to roll back the database,
stop the service and restore a backup with
[restore-skein.py](../deploy/scripts/restore-skein.py).

Console sign-in is owned by the external identity system, so upgrading Skein does not expire
anyone's SSO session.

## Backup

`deploy/scripts/backup-skein.sh` takes a consistent snapshot through SQLite's online backup
API (copying the file under WAL can be inconsistent). A fresh install with no database
prints a skip message and exits successfully.

```bash
SKEIN_DB=/var/lib/skein/skein.db SKEIN_BACKUP_DIR=/var/lib/skein/backups \
  bash deploy/scripts/backup-skein.sh
```

Each run writes `skein-<stamp>.db` and `skein-<stamp>.sha256`. Restore: stop
`skein-control` and run

```bash
python -I deploy/scripts/restore-skein.py --backup-dir /var/lib/skein/backups
```

The script verifies the manifest covers the selected backup and its checksum and the SQLite
integrity, refuses while the control plane answers at `--control-url` or while any other
process holds the database open (the WAL probe catches a running service even without
`--control-url`), moves the current database and its `-wal`/`-shm` aside as
`*.pre-restore-<ts>.bak`, restores the database and checks the result.

For the MySQL backend:

```bash
# SKEIN_MYSQL_* are read from the environment; writes mysql-<stamp>.json.gz + .sha256
SKEIN_BACKUP_DIR=/var/lib/skein/backups bash deploy/scripts/backup-mysql.py
python -I deploy/scripts/restore-mysql.py --backup-dir /var/lib/skein/backups --confirm
```

`backup-mysql.py` stores each table's `SHOW CREATE TABLE` DDL and non-generated rows;
`restore-mysql.py` verifies the manifest, recreates tables, and reinserts rows. Both accept
`--prefix` for a partial drill. `backup-mysql.py --include-dir DIR` (repeatable, or comma
separated in `SKEIN_BACKUP_INCLUDE_DIRS`) also archives application state directories such
as the deployment's `CKPT_DIR` in a companion `.files.tar.gz`, verified by the same sha256
manifest and restored by `restore-mysql.py`. In a container/pod, schedule them with a
persistent supervisor program rather than an ephemeral container crontab.

## Self-checks

```bash
curl -s http://127.0.0.1:7800/health/live      # process alive
curl -s http://127.0.0.1:7800/health/ready     # database readable
curl -s http://127.0.0.1:7800/api/session      # configured auth provider / login URL
curl -s http://127.0.0.1:7800/metrics | head   # Prometheus counts
. /etc/skein/env
curl -s -H "X-Skein-Token: $SKEIN_TOKEN" http://127.0.0.1:7800/internal/agent/state
curl -s -H "X-Skein-Token: $SKEIN_TOKEN" 'http://127.0.0.1:7800/internal/logs?level=warning&limit=20'
SKEIN_TOKEN=$SKEIN_TOKEN node deploy/scripts/console-smoke.mjs   # console/API smoke test
```
