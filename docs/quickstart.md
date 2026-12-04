# Quickstart

Three ways in, shortest first. All of them end with a ticket, a worker's fix and a human
decision — that loop is the whole product. There is no built-in login; every path uses an
external authenticator (the compose demo and local dev include a mock one).

## A. Watch the loop in five minutes (docker compose)

```bash
git clone https://github.com/OWNER/skein.git && cd skein
docker compose up --build
```

That starts the control plane with the console at <http://localhost:7800/console/>, a node
running a **mock** coding agent (no model key needed), a mock SSO service, and a one-shot
demo script that submits a ticket through the public API, dispatches it and follows it to
`review`:

```bash
docker compose logs -f demo
```

Open the console, click the external login button, choose a mock user, and watch the ticket,
the dispatch and the worker's commit. The demo credentials are public; see
[deploy/docker/README.md](../deploy/docker/README.md) before reusing anything from it.

## B. Run it from source

Requirements: Python 3.10+ and Node 22+.

```bash
make install          # control plane, editable, with dev extras
make build-console    # vue-tsc + vite → services/console/dist
node deploy/dev/mock-auth.mjs &   # fake external SSO on :13099
services/control/dev.sh           # control plane on :7800
```

Open <http://localhost:7800/console/>, click “使用外部账号登录”, pick a mock user, and you are
in. `GET /api/session` reports the configured provider (`http` in this setup). The master
token in the environment is for machines only.

Create a ticket in the console (**需求 → 建单**) or with the API, then dispatch it — but
without a node there is nothing to dispatch to, which is what C is for next.

## C. Connect a node and do a real one

A node needs a machine reachable *from* it to the control plane, Node 22+, a coding agent
(Claude Code by default) and a clone of the repository it serves. On the node:

```bash
# 1. install: creates ~/repos, checks node, writes a starting env file
bash deploy/pod/setup.sh

# 2. clone the repository the node will fix, with a deploy key that can push
git clone git@github.com:example-org/example-app.git ~/repos/app

# 3. on the control plane, issue a token bound to this node id:
#    skein node issue --node-id node-1
# 4. point the agent at the control plane
cat > ~/node-agent.env <<'ENV'
CONTROLLER_URL=wss://skein.example.com/api/agent/channel
SKEIN_CONTROL_URL=https://skein.example.com
NODE_TOKEN=<the snt_… token issued for node-1>
NODE_ID=node-1
REPO_TARGETS=app
REPO_MAP={"app":"/home/agent/repos/app"}
MAX_WORKERS=1
# Keep push off until the control plane has independent verification and the review gate
# enabled; the control rejects a pushing node otherwise.
PUSH_BRANCH=0
VERIFY_COMMAND=make test
ENV

# 5. keep it running across reboots and crashes
bash deploy/pod/install-supervisor.sh
```

The node shows up under **运行 → 节点** within a few seconds. Now:

1. **需求 → 建单**: "Fix the off-by-one in the pagination helper".
2. **派单**, pick the repository target `app`.
3. The worker creates a worktree, edits, commits, pushes; the console shows progress and
   then the delivery receipt with the branch, commits, diffstat, verification command and
   exit code — and, with a GitHub token configured, a draft PR.
4. **通过 / 驳回** — the human gate. Nothing was merged; the draft PR is yours to finish.

Details and the traps are in [deploy/pod/README.md](../deploy/pod/README.md) and
[worker-runtime.md](worker-runtime.md).

## D. Connect a source

A **connector** is a small program that turns an event from any source — a chat, an issue
tracker, a forum, a CI job, a monitoring alert — into a trigger. It has its own credential;
it is not the master token.

```bash
skein connector issue --name community-bot --purpose "turns community posts into tickets"
# → skein_ct_… (shown once)

curl -s -X POST https://skein.example.com/api/v1/triggers \
  -H "Authorization: Bearer $SKEIN_CONNECTOR_KEY" \
  -H "Content-Type: application/json" \
  -d '{"title":"Cannot upload avatars","source":"community","external_id":"post:42","thread_key":"post:42","requester":"community:278","mentioned":true}'
```

A forum is one example, not the default. The connector guide is
[connectors.md](connectors.md); deployment examples are in
[deployment-profiles/](deployment-profiles/README.md).

## Where to go next

| You want to… | Read |
| --- | --- |
| Learn the concepts first | [concepts.md](concepts.md) |
| Connect your own source | [connectors.md](connectors.md) |
| See a deployment example | [deployment-profiles/](deployment-profiles/README.md) |
| Know what is implemented | [status.md](status.md) |
| Understand the pieces and their boundaries | [architecture.md](architecture.md) |
| Connect your own identity system | [authentication.md](authentication.md) |
| Deploy for real (systemd, docker, a K8s pod) | [deployment.md](deployment.md) |
| Know what every switch does | [configuration.md](configuration.md) |
| Add a provider, code host, model gateway, notifier | [extending.md](extending.md) |
| Know what the platform is for (and not for) | [product.md](product.md) |
| See the roadmap and the engineering plan | [../ROADMAP.md](../ROADMAP.md), [implementation-plan.md](implementation-plan.md) |
