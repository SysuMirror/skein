# Deployment profile: P0 delivery pilot

> The smallest real deployment: one team, one repository, one node, one coding CLI.
> Everything in this profile exists in the current release; it adds no product surface.
> Its purpose is to produce the acceptance evidence in [pilot-acceptance.md](../pilot-acceptance.md)
> before any of the P1 work lands.

## The situation

A fixed team pilot-proves the ticket → worker → verification → human review → draft PR
loop against a real repository, a real node, and a real forge, with backups and a
restore drill. Nothing is faked; nothing is public.

## Mapping

| Profile concept | Generic concept | Example value |
|---|---|---|
| The pilot repository | Repo target | `app` |
| The integration branch | Repo target `base` | `main` |
| The repository's test command | Verification | `npm test` |
| The node host | Node | `n-pilot` (one node, one worker) |
| The coding CLI | Agent | `claude` |
| A pilot operator | Roles | `owner` for review, master token for the driver |
| The forge | Draft PR | GitHub PAT with `repo` scope, draft PRs on |

## Environment

Control plane (`/etc/skein/env`, mode 600):

```text
SKEIN_DB=/srv/skein/skein.db
SKEIN_BLOB_ROOT=/srv/skein/blobs
SKEIN_TOKEN=<openssl rand -hex 32>
SKEIN_NODE_TOKENS={"n-pilot":"<skein node issue --node-id n-pilot>"}
SKEIN_CONTROL_URL=http://127.0.0.1:7800
SKEIN_REQUIRE_AUTH=1
# behind the team's authenticating proxy
SKEIN_AUTH_PROVIDER=headers
SKEIN_VERIFIER=local
SKEIN_VERIFIER_REPOS={"app":"/srv/skein/verify/app"}
SKEIN_VERIFIER_COMMAND=npm test
SKEIN_VERIFIER_FETCH=1
SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION=1
SKEIN_FORGE=github
SKEIN_GITHUB_TOKEN=<pat>
SKEIN_GITHUB_REPOS={"app":{"slug":"acme/app","base":"main"}}
# pilot safety net: copy the db before an upgrade
SKEIN_MIGRATION_BACKUP=1
```

Comments in this file must sit on their own line: systemd's `EnvironmentFile` parser only
recognises `#` at the start of a line, so an inline comment becomes part of the value.

Node (`NODE_STATE_DIR=/srv/skein-node`):

```text
SKEIN_CONTROL_URL=http://127.0.0.1:7800
NODE_TOKEN=<the node token issued above>
NODE_ID=n-pilot
REPO_TARGETS=app
REPO_MAP={"app":"/srv/skein-node/repos/app"}
CLAUDE_BIN=claude
# requires the verifier above
PUSH_BRANCH=1
VERIFY_COMMAND=npm test
MAX_WORKERS=1
```

No real domains, addresses or credentials belong in this file; the values above are
placeholders. The daily backup cron from [deployment.md](../deployment.md) runs as-is.

## What the pilot must show

The seven sections of [pilot-acceptance.md](../pilot-acceptance.md): preflight, two
A→B deliveries, a stale candidate, a push failure, a PR failure with restart recovery,
slow Git with live heartbeats, and the backup/restore drill. Run the driver from a
host that can reach the control plane:

```bash
export SKEIN_TOKEN=<master token>
python -I deploy/scripts/pilot_acceptance.py --base http://127.0.0.1:7800 preflight --node n-pilot --repo-target app
```

Archive each section's JSON output with the release evidence; CI cannot produce it.
