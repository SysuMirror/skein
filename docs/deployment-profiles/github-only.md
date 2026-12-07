# Deployment profile: GitHub only

The smallest deployment that uses GitHub for inbound events and outbound draft pull
requests. It does not use a forum connector, Kubernetes, or the recovery executor.

Every host below is a placeholder. Nothing in this profile is a real domain, account
or credential.

## 1. Start from an empty environment

The control host has Python 3.10+ and a checkout of this repository. No `SKEIN_*`
variables are set yet. The listen address is `127.0.0.1:7800`. GitHub in this profile
is `https://github.example.com`.

Build the console once, from the repository root:

```bash
cd services/console && npm ci && npm run build
```

## 2. Environment keys

Put these in the calling environment before the installer. The installer writes them
to `/etc/skein/env` (mode 600). Comments in that file must be on their own line.

```text
SKEIN_HOST=127.0.0.1
SKEIN_PORT=7800
SKEIN_REQUIRE_AUTH=0
SKEIN_FORGE=github
SKEIN_GITHUB_TOKEN=<a placeholder token; never commit it>
SKEIN_GITHUB_API=https://github.example.com/api/v3
SKEIN_GITHUB_REPOS={"app":{"slug":"acme/app","base":"main"}}
SKEIN_GITHUB_WEBHOOK_SECRET=<a placeholder webhook secret>
SKEIN_GITHUB_REPLY=0
SKEIN_PR_REVIEW=off
SKEIN_PR_REVIEW_COMMENT=0
SKEIN_INCIDENTS=0
SKEIN_RECOVERY=off
```

`SKEIN_REQUIRE_AUTH=0` keeps this profile closed to browsers until you add an external
authenticator. The master token the installer generates still authenticates machines.
Meanings of every key are in [configuration.md](../configuration.md). `SKEIN_PR_REVIEW`
stays `off` here: external-PR review is optional and is not required for the smoke
below. Turning it to `read` needs the forge token above or the process refuses to start.

Do not set a forum connector, a recovery command, or a Kubernetes address.

## 3. Installer

From the repository root, with the variables above exported:

```bash
sudo bash deploy/scripts/install-control.sh
```

The script creates `/var/lib/skein`, writes `/etc/skein/env`, installs the systemd unit
and checks `/health/live`. Re-running it is safe. See [deployment.md](../deployment.md)
for the unit layout. This profile does not install a node, a forum process or a
recovery adapter.

## 4. Register the webhook

GitHub delivers signed events to the control plane. The secret is the env value, not
a row in the console.

1. On `https://github.example.com/acme/app`, open the repository webhook settings.
2. Payload URL: `http://127.0.0.1:7800/api/v1/github/webhook`.
3. Content type: `application/json`.
4. Secret: the same value as `SKEIN_GITHUB_WEBHOOK_SECRET`.
5. Events: Issues, Issue comments, Pull requests, Pull request reviews and Pull request
   review comments.
6. The repository slug must be the mapped `acme/app`. Any other repository is ignored.

`source=github` on the public connector API is rejected. Inbound GitHub traffic is this
webhook only. Outbound draft pull requests use `SKEIN_GITHUB_TOKEN`.

## 5. Smoke

```bash
curl -fsS http://127.0.0.1:7800/health/live
curl -fsS http://127.0.0.1:7800/api/session
curl -fsS -X POST http://127.0.0.1:7800/internal/triggers \
  -H "X-Skein-Token: <master token from /etc/skein/env>" \
  -H "Content-Type: application/json" \
  -d '{"source":"github","external_id":"smoke-1","thread_key":"acme/app#1","title":"Smoke","text":"Smoke trigger from the github-only profile","actor":"octocat"}'
```

`/health/live` returns `{"status":"ok"}`. `/api/session` returns the signed-out payload
when no authenticator is configured (`features.pr_review` is false while
`SKEIN_PR_REVIEW=off`). The trigger call returns a trigger id. A later signed
`pull_request` delivery from `github.example.com` is the real inbound path; the curl
above does not need GitHub to be reachable.
