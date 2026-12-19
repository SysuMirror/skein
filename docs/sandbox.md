# Sandbox: limiting what a worker can do on a node

> Implementation: `services/node-agent/sandbox.mjs`. **Off by default**; enabled with
> `SANDBOX_ENABLED=1` on Linux when `systemd-run` is available. Without it a worker runs as
> the node's user, and the node/container itself is the isolation boundary.

## What it does

For each agent run, the node agent wraps the coding agent in a `systemd-run` transient unit
named `agent-<node-id>-<worker-id>` (sanitized) with:

- **Identity** — `--uid=agent --gid=agent`; the working directory is the worker's git
  worktree and `HOME` is the worker's HOME directory.
- **Resources** — `MemoryMax=3G`, `MemoryHigh=2500M`, `MemorySwapMax=0`, `CPUQuota=150%`,
  `TasksMax=384`, `RuntimeMaxSec=3600`, `TimeoutStopSec=30`, `KillMode=control-group`.
- **Filesystem** — `ProtectSystem=strict`, `ProtectHome=yes`, only the worktree and worker
  HOME are `ReadWritePaths`; `/tmp` is a 1 GiB tmpfs; `PrivateDevices=yes`, `PrivateIPC=yes`.
- **Privileges and kernel surface** — `NoNewPrivileges=yes`, empty
  `CapabilityBoundingSet=`, `RestrictNamespaces=yes`, `LockPersonality=yes`, `UMask=0077`,
  `ProtectKernelTunables`, `ProtectKernelModules`, `ProtectControlGroups`, `ProtectClock`,
  `ProtectHostname`, `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6`.

Arguments are built by `buildSandboxArgs` and tested in
`services/node-agent/test/sandbox.test.mjs`.

## Host preparation

- A Linux host with systemd, cgroup v2 and `systemd-run` on `PATH`. The node agent probes
  `systemd-run --version`; when it is missing, `SANDBOX_ENABLED=1` has no effect and workers
  run directly (and the node does not advertise the `sandbox` capability).
- A systemd service user named `agent` (`--uid=agent --gid=agent`). The clone, worktree,
  worker HOME and any config/cache directories the agent writes must be writable by that
  user — running the node as `agent`, or giving it ownership of the clone tree, is the
  simplest setup. The node process must also be allowed to start transient units for that
  user.
- Keep clones on a volume with enough room. The sandbox does not enforce a disk quota.
- No network allow list is built in: if workers must be restricted, apply host firewall,
  nftables or network-policy rules outside Skein.

## What it does not do

1. It shares the host kernel (no gVisor); a kernel or LSM bug can escape.
2. There is no I/O bandwidth limit, no per-host concurrency cap (use `MAX_WORKERS` on the
   node), and no disk capacity/inode quota.
3. It does not install a network allow list or proxy; a worker can reach whatever the host
   can reach unless the host restricts it.
4. There is no syscall filter; capabilities, namespaces and the user are restricted, but
   kernel bugs remain a risk. Do not enable `MemoryDenyWriteExecute` — it kills V8's JIT.
5. It is not secretless: a worker inherits the node's deploy key and the forwarded
   model-gateway environment variables. Do not run untrusted repositories this way.
6. Off by default; forgetting to enable it means L0 only (the node/container boundary).

## Where this lives in the code

- `services/node-agent/sandbox.mjs` builds the `systemd-run` arguments.
- `services/node-agent/node-agent.mjs` enables it only when `SANDBOX_ENABLED=1` and
  `sandboxSupported()` is true, and advertises the `sandbox` capability accordingly.
- Enabling it without the host preparation makes workers fail on permissions or paths.
