# 沙箱：限制 worker 在节点上的权限

> 实现：`services/node-agent/sandbox.mjs`。**默认关闭**；需要 `SANDBOX_ENABLED=1`，且节点是
> Linux、系统上有 `systemd-run`。关闭时 worker 直接以节点用户运行，隔离边界是节点/容器本身。

## 它做了什么

每次运行编码 Agent 时，node-agent 用 `systemd-run` 启动名为
`agent-<node-id>-<worker-id>`（会做字符清洗）的瞬态 unit：

- **身份** — `--uid=agent --gid=agent`；工作目录是该 worker 的 git worktree，`HOME` 是它自己的 HOME。
- **资源** — `MemoryMax=3G`、`MemoryHigh=2500M`、`MemorySwapMax=0`、`CPUQuota=150%`、
  `TasksMax=384`、`RuntimeMaxSec=3600`、`TimeoutStopSec=30`、`KillMode=control-group`。
- **文件系统** — `ProtectSystem=strict`、`ProtectHome=yes`，只有 worktree 与 worker HOME 是
  `ReadWritePaths`；`/tmp` 是 1 GiB tmpfs；`PrivateDevices=yes`、`PrivateIPC=yes`。
- **权限与内核面** — `NoNewPrivileges=yes`、空 `CapabilityBoundingSet=`、
  `RestrictNamespaces=yes`、`LockPersonality=yes`、`UMask=0077`、`ProtectKernelTunables`、
  `ProtectKernelModules`、`ProtectControlGroups`、`ProtectClock`、`ProtectHostname`、
  `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6`。

参数由 `buildSandboxArgs` 构造，测试见 `services/node-agent/test/sandbox.test.mjs`。

## 宿主准备

- 有 systemd、cgroup v2 和 `systemd-run` 的 Linux 主机。node-agent 会探测
  `systemd-run --version`；不存在时 `SANDBOX_ENABLED=1` 不生效，worker 直接运行，节点也不会
  上报 `sandbox` 能力。
- 存在名为 `agent` 的 systemd 服务用户（`--uid=agent --gid=agent`）。仓库克隆、worktree、
  worker HOME 以及 Agent 会写的配置/缓存目录必须对该用户可写——最简单的做法是让节点进程以
  `agent` 用户运行，或把克隆目录交给它。节点进程还需要有权限以该用户启动瞬态 unit。
- 把仓库克隆放在空间足够的卷上；沙箱不限制磁盘配额。
- 节点不内置网络白名单；如需限制网络，请在宿主机防火墙、nftables 或网络策略侧配置。

## 它做不到什么

1. 共享宿主内核（没有 gVisor）；内核或 LSM 漏洞仍可逃逸。
2. 没有 I/O 带宽限制、没有单机并发上限（用节点的 `MAX_WORKERS`）、没有磁盘容量/inode 配额。
3. 没有网络白名单或代理；宿主不额外限制时，worker 能访问节点能访问的一切。
4. 没有系统调用过滤；虽然限制了用户、能力和命名空间，内核漏洞仍是风险。**不要开
   `MemoryDenyWriteExecute`**，会杀 V8 JIT。
5. 不是 secretless：worker 继承节点 deploy key 与经白名单转发的模型网关环境变量。不要用它
   跑不可信仓库。
6. 默认关闭；忘了开就只有 L0（节点/容器边界）。

## 在代码里的位置

- `services/node-agent/sandbox.mjs`：构造 `systemd-run` 参数。
- `services/node-agent/node-agent.mjs`：仅当 `SANDBOX_ENABLED=1` 且 `sandboxSupported()` 为真时
  启用，并据此上报 `sandbox` 能力。
- 宿主没有完成准备就启用，worker 会因权限或路径问题启动失败。
