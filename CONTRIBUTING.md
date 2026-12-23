# Contributing

Thanks for your interest in Skein (雁阵 — the formation geese fly in; a *skein* is also a
coil of thread, which is what the core's Thread is named after).

This page covers the development loop, the repository layout, the commit and pull-request
conventions, and how changes flow through the long-lived branches.

## Ground rules

- Keep the core deployment-agnostic. No site names, domains, IP addresses or accounts in
  code, examples or docs — use `example.com` style placeholders.
- A login method goes through a provider (`services/control/src/skein/auth_providers/`) and
  answers only "who is this". What someone may do is decided by the permission matrix in
  `skein/access.py`, never by the provider.
- Extension points are listed in `docs/extending.md`; the core must stay fully usable with
  zero configuration.
- A component nobody consumes does not get built.

## Development setup

Requirements: Python 3.10+ and Node.js 22+.

```bash
make install          # control plane, editable, with dev extras
make test             # pytest
make lint             # ruff
make build-console    # vue-tsc typecheck + vite build
make run-control      # local control plane + mock external SSO on http://127.0.0.1:7800
```

The control plane serves the console at `/console/` itself, so build it once and open
<http://127.0.0.1:7800/console/>; `make run-control` starts a mock SSO so you can sign in.
There is no built-in login. Every deployment switch is listed with an explanation in
`.env.example`.

For local work against a fake identity provider, see `deploy/dev/README.md`.

## Repository layout

| Path | What lives there |
| --- | --- |
| `services/control/` | Control plane (Python/FastAPI): the Super Agent core under `src/skein/agent/`, the HTTP app, authentication, configuration |
| `services/console/` | Console (Vue 3 + naive-ui): 对话 / 工作项 / 记忆 / 流水 / 这是什么 |
| `deploy/` | systemd unit, installer, backup/restore, nginx template, docker demo, local dev helpers |
| `docs/` | Design and operator documentation (English; translations live in `docs/zh-CN/`) |

## Commits and pull requests

- Commit messages follow Conventional Commits: `type(scope): summary` with types `feat`,
  `fix`, `docs`, `refactor`, `test`, `chore`, `perf`, `ci`, `build`, `style`. One logical
  change per commit; keep refactors separate from behaviour changes.
- Work goes through a pull request. The base branch is `develop`: PRs into `develop` need
  no approval and deploy to the test environment. Merging `develop` into `main` needs one
  approval and is what a release is (see `docs/release-workflow.md`).
- A PR should include the tests for what it changes, a sentence on the failure mode it
  fixes, and before/after screenshots for UI changes.

## Tests

Run before pushing:

```bash
make test && make lint
make build-console
```

- Control plane: pytest under `services/control/tests/`. A new endpoint needs a test for
  the permission-matrix cell it lives in (who may call it, and who gets a 403) plus its
  failure path — upstream unreachable, bad input, duplicate submission.
- Anything that talks to an external service (identity provider, model gateway) is tested
  against a fake. **Tests must pass without network access**, and CI has none beyond the
  checkout.
- Schema changes: edit the fresh baseline in `skein/agent/store.py` and bump
  `SCHEMA_VERSION` when the shape changes. There are no in-place upgrades: an existing
  database from another release is refused and the data directory is discarded. Add a
  fresh-schema test for the new shape and keep the refusal test.

## Documentation

- `docs/` is English and authoritative. Chinese translations live in `docs/zh-CN/` and may
  lag; they say so at the top.
- New configuration keys are documented in `.env.example` and `docs/configuration.md` in
  the same PR that introduces them, and their default must reproduce the behaviour from
  before the key existed.
- `docs/architecture.md` is mirrored in `docs/architecture-map.html`; keep its module
  references pointing at files that exist (`tests/test_architecture_map.py` checks it).

## Security

Report vulnerabilities privately — see [SECURITY.md](SECURITY.md). Never commit
credentials; deployment secrets belong in the server's environment file (mode 600).
