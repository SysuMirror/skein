# Skein（雁阵）

[English](README.md) | [简体中文](README.zh-CN.md)

[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

**每一次 Agent 变更，都交付一个可验收的结果。**

Skein 是一个自托管的编码 Agent 控制面。任何事件——一条聊天消息、一个 issue、一条监控告警——都可以变成一张工单。一个 **Worker** 在隔离的 worktree 里修复它、推送分支；控制面运行仓库检查并把**回执（Receipt）**——执行命令、退出码、日志尾和 head SHA——附在变更上，再打开草稿 PR，带上分支、提交和 diffstat；人决定通过还是驳回。**没有任何东西会自己合入。**

Skein 不假设某一种来源。论坛、聊天、issue tracker、CI、监控告警都通过一个小型 **Connector（连接器）** 接入；核心只看到来源标签、幂等的外部编号、线索键和文本。同一个控制面可以服务社区论坛、只用 GitHub 的团队，或内部监控系统。

> **一个 Router，多个隔离 Worker。** Skein 的 Router（`off` / `rules` / `model`）与工单链并行；统一的 Thread 写绑定把跟进送回同一个 Worker，观察绑定让工单关注其他 Thread。下一步见 [ROADMAP.md](ROADMAP.md)。

## 它是什么，不是什么

| Skein 是 | Skein 不是 |
| --- | --- |
| 自托管、单租户的编码 Agent 控制面 | 多租户 SaaS 或托管 Agent 平台 |
| 来源无关的接入与路由层 | 通用工作流构建器、RPA、cron runner |
| 基于 git worktree 的隔离 Worker 编排器 | 编码 Agent harness、IDE、编辑器、模型 |
| 带证据、草稿 PR、人工闸门的交付层 | 自动合入/自动部署系统 |
| 通过一个 LLM 网关做到模型无关 | 模型网关或推理服务 |
| 连接器友好：接入你自己的来源 | 绑定某个论坛、聊天或 issue tracker |

## 它怎么工作

```text
来源 → Connector → Trigger → Thread → Ticket → Worker → Verification → Receipt → 人
```

- **来源（Source）**——事件从哪来：论坛、聊天、issue tracker、CI、监控、邮件。来源是策略标签，不是进程。
- **连接器（Connector）**——一个有自己作用域密钥的小适配器：验签、归一化、提交。它没有仓库写权限，也没有控制面主令牌。
- **触发（Trigger）**——一条幂等事件：`source` + `external_id`，有则带 `thread_key`。准入策略决定忽略、记录还是转成工单；设置 `SKEIN_ROUTER_INTAKE=1` 时，新 Thread 的事件可以等待 Router 的批量模型决策。
- **线索（Thread）**——对话身份：一个帖子、一个 PR、一个聊天话题。
- **工单（Ticket）**——人追踪的工作单元：来源、状态、交付。
- **Worker**——节点上的一个隔离编码会话：一个仓库、一个 worktree、一个分支；不直接对人说话，不合入。
- **验证 / 回执（Verification / Receipt）**——控制面运行仓库的检查，记录命令、退出码、日志尾和 head SHA；预览 URL 和沙箱证明等真正能产出时再加。
- **人**——通过或驳回。Skein 从不合入。

完整概念见 [docs/concepts.md](docs/concepts.md)，接入来源见 [docs/connectors.md](docs/connectors.md)。

## 五分钟看闭环

**内置 mock 编码 Agent，不需要模型 key：**

```bash
git clone https://github.com/OWNER/skein.git && cd skein
docker compose up --build
# 控制台：http://localhost:7800/console/   登录：在假 SSO 页选一个用户
docker compose logs -f demo                  # 一张单走完整条流水线
```

**或者从源码跑**（Python 3.10+、Node 22+）：

```bash
make install && make build-console
node deploy/dev/mock-auth.mjs &   # 假外部 SSO
services/control/dev.sh           # 控制台：http://127.0.0.1:7800/console/
```

**再接一个真正的节点**——一台装了编码 Agent（默认 Claude Code）并克隆了你的仓库的机器：

```bash
bash deploy/pod/setup.sh                  # 在节点上：环境检查、~/repos、起始环境文件
bash deploy/pod/install-supervisor.sh     # 让节点代理常驻
```

完整步骤见 [docs/quickstart.md](docs/quickstart.md)；节点细节见 [deploy/pod/README.md](deploy/pod/README.md)。

## 接入你的来源

Connector 就是任何能用自己凭证 POST JSON 的程序。参考路径是公共 API（[docs/connectors.md](docs/connectors.md)）；第一批连接器示例包括通用签名 webhook、GitHub、聊天、监控和社区论坛。**论坛只是一个示例，不是默认。**

```bash
skein connector issue --name community-bot --purpose "turns community posts into tickets"
curl -s -X POST $SKEIN_URL/api/v1/triggers \
  -H "Authorization: Bearer $SKEIN_CONNECTOR_KEY" -H "Content-Type: application/json" \
  -d '{"title":"Cannot upload avatars","source":"community","external_id":"post:42","mentioned":true}'
```

每个连接器有自己的作用域凭证，与控制面令牌分离。见 [docs/connectors.md](docs/connectors.md) 和 [部署配置示例](docs/deployment-profiles/README.md)。

## 核心概念

| 概念 | 是什么 |
| --- | --- |
| **来源 Source** | 事件从哪来，以及它的信任策略。不是进程。 |
| **连接器 Connector** | 有自己密钥、负责验签/归一化/提交的小适配器。 |
| **触发 Trigger** | 一条幂等事件；可以忽略、只记录，或变成工单。 |
| **线索 Thread** | 把触发和工单归到一起的对话身份。 |
| **工单 Ticket** | 人追踪的工作（`staged → assigned → running → review → done / rejected`）。 |
| **仓库目标 Repo target** | 节点服务的一个仓库：代码托管 slug、基础分支与本地克隆。 |
| **节点 Node** | 主动拨出连接控制面、运行 Worker 的机器；不需要入站端口。 |
| **Worker** | 一个隔离的编码会话：一个仓库、一个 worktree、一个分支。 |
| **验证 / 回执** | 控制面运行的检查，以及附在变更上的证据。 |
| **人** | 通过或驳回。Skein 从不合入。 |

## 文档

从 [docs/README.md](docs/README.md) 开始。推荐入口：

- [docs/concepts.md](docs/concepts.md) — 来源、连接器、触发、线索、工单、Worker、验证、回执
- [docs/connectors.md](docs/connectors.md) — 接入任意来源；公共 API、幂等、回调
- [docs/quickstart.md](docs/quickstart.md) — 演示、源码、真实节点、连接器
- [docs/architecture.md](docs/architecture.md) — 各部分的边界
- [docs/status.md](docs/status.md) — 已实现 / 原型 / 路线图
- [docs/deployment-profiles/](docs/deployment-profiles/README.md) — 社区论坛、只用 GitHub 的团队
- [ROADMAP.md](ROADMAP.md) — 公开路线图
- [docs/implementation-plan.md](docs/implementation-plan.md) — 工程落地计划

英文文档是权威；中文翻译可能滞后。

## 状态

早期公开版本（`0.1.0`）。工单 → 隔离 Worker → 草稿 PR 闭环已实现，包括连接器触发、Thread 绑定与直通、持久派工、验证回执和人工验收。Super Agent 主干也已实现：Router（`off` / `rules` / `model`）、语义准入（可选开启）、目录检索、Context Bundle、作用域记忆、Thread 观察、Watchdog 简报与发现、异步对话任务、节点能力匹配与排空。仍在路线图上：每变更临时验证、多仓变更集和默认强隔离。能力矩阵见 [docs/status.md](docs/status.md)，计划见 [ROADMAP.md](ROADMAP.md)。

## 安全

凭据只放在仓库之外的环境文件里。Worker 看不到控制面主令牌；连接器密钥与控制面令牌分离；每个请求都经过权限检查。核心不存密码、不签发登录会话；身份来自部署方配置的外部鉴权。限流、轮换和漏洞报告见 [SECURITY.md](SECURITY.md)；当前隔离级别和限制见 [docs/worker-runtime.md](docs/worker-runtime.md)。

## 贡献

开发循环、测试（必须离线通过）、提交规范和 `develop → main` 发布流程见 [CONTRIBUTING.md](CONTRIBUTING.md)。问题和想法见 [SUPPORT.md](SUPPORT.md)。项目遵循 [Contributor Covenant](CODE_OF_CONDUCT.md)。

## 许可证

[Apache-2.0](LICENSE)。
