# Docker demo

`docker compose up` from the repository root starts four things:

| Service | What it is |
| --- | --- |
| `mock-auth` | A fake external SSO on <http://localhost:13099/login>, so the console has a login |
| `control` | The control plane and the console at <http://localhost:7800/console/> |
| `node` | A real node agent with a **mock** coding agent, so no model key is needed |
| `demo` | A one-shot script: submits a ticket through the public API, dispatches it, follows it, and verifies the internal delivery receipt |

The demo plays the parts a human normally plays: the connector submits, the operator
dispatches, and then you watch the worker report back. Before exiting, `demo` inspects
`GET /internal/tickets/{ticket_id}` to confirm the dispatched ID and a non-empty commit SHA
match a passing verification (`exit_code: 0`) and a successful push to the local bare origin,
failing if the receipt is missing, failed, or mismatched. The ticket stays in `review` and
waits for a person — nothing auto-approves or merges itself, and no forge token is required.

## Watch it

```bash
docker compose up --build
# in another terminal
docker compose logs -f demo
```

Then open <http://localhost:7800/console/>, click “使用外部账号登录”, and choose a mock user
on the fake SSO page. You will see the ticket, its dispatch, the worker's commit, and the
delivery receipt. The master token in `docker-compose.yml` is for machines only; it is not a
human login.

## What is demo-only

- Both machine tokens, the connector key and the mock SSO are public: they are written in
  `docker-compose.yml`. Never reuse them outside this stack.
- `node` runs `deploy/docker/mock-agent.mjs` through a `claude` shim. It emits the same
  stream-json protocol as a real agent, fixes addition in the seeded calculator, and commits a ticket note
  on the fix branch. The node verifies positive and negative inputs with Python 3. The demo never calls
  a model. A production node runs a real coding agent — see `docs/worker-runtime.md`.
- `mock-auth` is a local fake of a UniSSO-style `session/verify` API. A real deployment
  points `SKEIN_AUTH_VERIFY_URL` at its own identity system.
- The repository the worker edits is created on the `node-repos` volume
  (`/srv/repos/app`, pushed to a bare origin next to it) so `git push` works without
  GitHub. PR creation stays off because no forge token is configured.
- The console link in the demo output uses `localhost`; inside the compose network the
  control plane is just `control`.

## Cleanup

```bash
docker compose down -v      # also removes both volumes (database, demo repository)
```

## Slow mirrors

The images use the default Debian, npm and PyPI sources. Where those are slow, pass a
mirror as a build argument; nothing in the repository changes:

```bash
APT_MIRROR=mirrors.example.com NPM_REGISTRY=registry.example.com PIP_INDEX_URL=https://pypi.example.com/simple docker compose build
```

## Reusing the images

`deploy/docker/Dockerfile.control` and `Dockerfile.node` are ordinary images: point them at
your own environment file (`-e SKEIN_AUTH_*`, a real `SKEIN_GITHUB_TOKEN`, …) and they are
the same binaries a systemd deployment runs. Nothing in the demo is compiled differently.
