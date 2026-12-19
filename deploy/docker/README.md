# Docker demo

`docker compose up` from the repository root starts two things:

| Service | What it is |
| --- | --- |
| `mock-auth` | A fake external SSO on <http://localhost:13099/login>, so the console has a login |
| `control` | The control plane and the console at <http://localhost:7800/console/> |

## Watch it

```bash
docker compose up --build
```

Then open <http://localhost:7800/console/>, click “使用外部账号登录”, and choose a mock
user (管理员 / 普通成员 / 外部用户) on the fake SSO page. You land in the console: file a work
item, browse the streams, read 这是什么. The master token in `docker-compose.yml` is for
machines only; it is not a human login.

## Adding the Router and workers

The compose file passes `SKEIN_LLM_BASE`, `SKEIN_LLM_KEY` and `SKEIN_AGENT_MODEL` through
from your shell. With them the Router answers in 对话 and can create and dispatch work.
To let workers actually run, the control plane needs the local worktree driver: a git
repository and a coding-agent CLI in its container (`SKEIN_AGENT_WORKER=local`,
`SKEIN_AGENT_REPO`, `SKEIN_AGENT_COMMAND`, `SKEIN_AGENT_ENV`, `SKEIN_AGENT_VERIFY` — see
[docs/configuration.md](../../docs/configuration.md)). Extend `Dockerfile.control` with the
CLI you use, or run the control plane from source on a host that has it
([docs/quickstart.md](../../docs/quickstart.md)).

## What is demo-only

- The master token and the mock SSO are public: they are written in `docker-compose.yml`.
  Never reuse them outside this stack.
- `mock-auth` is a local fake of a session-verify API. A real deployment points
  `SKEIN_AUTH_VERIFY_URL` at its own identity system.
- The mock users are `admin` (value `true` on `is_admin`), `member` and `outsider`
  (not internal).

## Cleanup

```bash
docker compose down -v      # also removes the database volume
```

## Slow mirrors

The images use the default npm and PyPI sources. Where those are slow, pass a mirror as a
build argument; nothing in the repository changes:

```bash
NPM_REGISTRY=registry.example.com PIP_INDEX_URL=https://pypi.example.com/simple docker compose build
```

## Reusing the image

`deploy/docker/Dockerfile.control` is an ordinary image: point it at your own environment
file (`-e SKEIN_AUTH_*`, `-e SKEIN_LLM_*`, …) and it is the same binary a systemd deployment
runs. Nothing in the demo is compiled differently.
