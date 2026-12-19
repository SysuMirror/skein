# Local development

Everything below runs end to end locally without touching a real credential. There is no
built-in login: a small mock auth service plays the role of the deployment's SSO.

## Option 1: mock external auth (default)

Terminal 1 — the fake identity system (sets a local `dev_sid` cookie and answers
`session/verify`):

```bash
node deploy/dev/mock-auth.mjs          # http://localhost:13099/login
```

Terminal 2 — the control plane, pointed at it:

```bash
cd services/control
PYTHONPATH=src \
SKEIN_DB=data/dev.db SKEIN_TOKEN=dev-token \
SKEIN_AUTH_PROVIDER=http \
SKEIN_AUTH_SESSION_COOKIE=dev_sid \
SKEIN_AUTH_VERIFY_URL=http://127.0.0.1:13099/session/verify \
SKEIN_AUTH_REVOKE_URL=http://127.0.0.1:13099/session/revoke \
SKEIN_AUTH_LOGIN_URL=http://localhost:13099/login \
SKEIN_AUTH_LOGOUT_URL=http://localhost:13099/logout \
python -m skein
```

Open `http://localhost:7800/console/`, click “使用外部账号登录”, choose admin / member /
outsider in the mock SSO, and you are back in the console. The mock has no real password and
is only for local development.

`services/control/dev.sh` (Linux/macOS) and `services/control/preview.bat` (Windows) start
both processes for you. Export `SKEIN_LLM_BASE`, `SKEIN_LLM_KEY` and `SKEIN_AGENT_MODEL`
before running them to give the Router a model.

## Option 2: trusted proxy headers

If you already run oauth2-proxy, Authelia, Cloudflare Access or a similar ingress, configure
the control plane with `SKEIN_AUTH_PROVIDER=headers` and send `X-Forwarded-User` (plus
optional email/name/groups/role headers). Do not enable this mode on a port that clients can
reach directly; anyone could spoof the headers. Set `SKEIN_AUTH_PROXY_SECRET` and have the
proxy send `X-Skein-Auth-Secret` as defense in depth.

## A local worker (optional)

To have work items actually executed on this machine, point the local worktree driver at a
git repository and a coding-agent CLI:

```bash
SKEIN_AGENT_WORKER=local \
SKEIN_AGENT_REPO=/path/to/your/repo \
SKEIN_AGENT_COMMAND='["claude","-p","{prompt}","--permission-mode","acceptEdits","--allowedTools","Bash,Edit,Write,Read,Glob,Grep"]' \
SKEIN_AGENT_ENV=ANTHROPIC_BASE_URL,ANTHROPIC_AUTH_TOKEN \
SKEIN_AGENT_VERIFY="make test" \
python -m skein
```

Each session gets its own worktree, branch and home directory under `worktrees/` next to
the database. See [docs/configuration.md](../../docs/configuration.md) for every worker key.

## The console bundle

The control plane serves `services/console/dist` itself. Rebuild it after changing the Vue
app:

```bash
cd services/console && npm ci && npm run build
```

For hot reload run `cd services/console && npm run dev`: vite serves
<http://localhost:5173/console/> and proxies `/internal`, `/api` and `/health` to the
control plane on :7800. For a static preview of the built bundle,
`node deploy/dev/preview-proxy.mjs <dist> http://127.0.0.1:7800 5173` proxies the API and
forwards the `dev_sid` cookie.

## Notes

- Machine-private scripts (with real keys) never go into the repository.
- Tests never need the network; external auth is faked.
- For a real deployment see [docs/deployment.md](../../docs/deployment.md) and
  [docs/authentication.md](../../docs/authentication.md).
