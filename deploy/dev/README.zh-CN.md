# 本地联调

换机器或新同学上手时，按这里把控制面完整跑起来，不碰任何真实凭据。核心不内置登录，
用一个本地假鉴权服务模拟部署方的 SSO。

## 方式一：假外部鉴权（默认）

终端 1，假身份系统（种 `dev_sid` Cookie，提供 `session/verify`）：

```bash
node deploy/dev/mock-auth.mjs          # http://localhost:13099/login
```

终端 2，把控制面指向它：

```bash
cd services/control
PYTHONPATH=src \
SKEIN_DB=data/dev.db SKEIN_BLOB_ROOT=data/blobs SKEIN_TOKEN=dev-token \
SKEIN_NODE_TOKENS='{"node-local":"dev-node"}' \
SKEIN_AUTH_PROVIDER=http \
SKEIN_AUTH_SESSION_COOKIE=dev_sid \
SKEIN_AUTH_VERIFY_URL=http://127.0.0.1:13099/session/verify \
SKEIN_AUTH_REVOKE_URL=http://127.0.0.1:13099/session/revoke \
SKEIN_AUTH_LOGIN_URL=http://localhost:13099/login \
SKEIN_AUTH_LOGOUT_URL=http://localhost:13099/logout \
python -m skein
```

打开 `http://localhost:7800/console/`，点「使用外部账号登录」，在假 SSO 里选
admin / member / outsider 即可。假服务没有真实密码，只用于本地联调。

`services/control/dev.sh`（Linux/macOS）和 `services/control/preview.bat`（Windows）
会同时启动这两个进程。

## 方式二：反向代理身份头

如果已经有 oauth2-proxy、Authelia、Cloudflare Access 之类的入口，可以配置
`SKEIN_AUTH_PROVIDER=headers`，由代理注入 `X-Forwarded-User` 等头。这个模式只能在
「客户端无法直接访问控制面端口」时开启，否则任何人都能伪造身份。可再加
`SKEIN_AUTH_PROXY_SECRET`，让代理同时发送 `X-Skein-Auth-Secret`。

## 一个本地节点（可选）

要让工单真的被处理，还得有执行节点。最简单的办法是在同一台机器上再起一个 node-agent，
指向本机控制面，并准备一个本地仓库：

```bash
CONTROLLER_URL=ws://127.0.0.1:7800/api/agent/channel \
NODE_TOKEN=dev-node SKEIN_CONTROL_URL=http://127.0.0.1:7800 \
NODE_ID=node-local REPO_TARGETS=demo REPO_MAP='{"demo":"/path/to/your/repo"}' \
node services/node-agent/node-agent.mjs
```

节点需要的其余准备（编码 Agent 的模型网关配置、可推送的 deploy key）见
[deploy/pod/README.md](../pod/README.md)。节点令牌与主令牌是两把不同的凭据。

## 控制台

控制面自己挂载 `services/console/dist`。改了 Vue 之后重新构建：

```bash
cd services/console && npm ci && npm run build
```

需要用独立静态服务器时，`node deploy/dev/preview-proxy.mjs <dist> http://127.0.0.1:7800 5173`
会代理 API 并转发 `dev_sid` Cookie。

## 说明

- 机器私有的启动脚本（含真实密钥）不要入库。
- 测试不需要网络；外部鉴权用假实现。
- 正式部署见 [docs/deployment.md](../../docs/deployment.md) 和
  [docs/authentication.md](../../docs/authentication.md)。
