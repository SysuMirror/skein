# 雁阵 Skein

[English](README.md) | [简体中文](README.zh-CN.md)

[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

**每一次 agent 改动都带着可验收的提交。**

Skein 是自托管的编码 Agent **Super Agent 控制面**。人是甲方；一个常驻的 **Router** 是经理；
**Worker Session** 是员工。人在**对话**里对 Router 说话，Router 把工作路由到**项目会话**，
员工把方案、进展、阻塞与提交都上报回同一个经理；每一次提交都由人验收、退回修改或驳回。
默认仅记录验收结论。启用[预览和交付](docs/delivery.md)后，人可打开当前版本的独立预览，批准合入集成分支，再单独确认生产发布。

> **一个 Router，三层会话。** 对话（人 ↔ Router）可以挂接多个项目会话（Router ↔ Workers），
> 项目会话管工作项、会话记忆与订阅；单一事件流与单一决策账本。

## 它是什么，不是什么

| Skein 是 | Skein 不是 |
| --- | --- |
| 自托管、单租户的编码 Agent 控制面 | 多租户 SaaS 或托管的 Agent 平台 |
| 把请求与员工上报变成决定的单一 Router | 多个竞争 Agent 的组织图，或聊天产品 |
| 调度本地 worktree / 容器 / 端侧 daemon 员工的编排器 | 编码 Agent 本身、IDE、编辑器或模型 |
| 带待办、角标与 Pulse 提醒的主动工作台 | 打扰人的通知机器；需要人处理时才开口 |
| 带方案、提交、验证、范围与 override 门禁的验收台 | 自动合并/自动部署系统 |
| 通过一个 OpenAI 兼容网关做到模型无关 | 模型网关或推理服务 |
| 通过外部认证器自带身份系统 | 密码库或登录服务 |

## 工作方式

```text
人 ◀── 对话 / 待办 / 验收 ──▶ 控制台
                                 │
                        单一事件流（路由优先级：
                  to_router → 订阅直通 → Router）
                                 │
                           Router（单一经理）
                    对话 ↔ 项目会话（多对多）
                                 │
                                 ▼
                          工作项（W-XXXXXX）
                                 │
                Worker Session（本地 worktree · 容器 · 远程 daemon）
                                 │
            上报：plan / progress / concern / proposal / blocker
                                 │
             提交 + 验证 + scope 检查 ──▶ 人审硬闸
                                 │
            批准 / 退回修改 / 驳回（可选独立预览和交付）
```

- **对话（Thread）** — 人 ↔ Router 的连续会话；可新建/重命名/归档、异步 `202` 发消息、
  滚动摘要，并可同时挂接多个项目会话；`/router` 前缀或 `to_router` 强制走 Router。
- **项目会话** — `S-XXXXXX`，项目内 Works、会话记忆与订阅的边界；支持合并与拆分。
- **Router** — 一个常驻经理，批量认领事件（含 Pulse 的确定性 `tick`），返回一个 JSON
  （`replies` + `actions`），有界上下文与只读 `search` / `inspect` / `recall` 工具。
- **工作项** — 人追踪的单元（`W-XXXXXX`）：验收标准、scope、`plan_first`；
  状态 `open → queued → active → waiting → review → done / cancelled`。
- **订阅直通与排队指示** — 已订阅对话的后续消息直接进入员工收件箱；`steer` 与直通 202 入
  `session_inbox`，在下一次运行边界合并消费，不再 409 `worker_busy`。
- **及时上报与主动反馈** — 员工上报/失败/超时汇总为跨对话待办；Pulse 每对话至多一个
  `tick`，按冷却与账本去重。
- **门禁** — 验证（可复验，rerun 优先）与 `scope_check`；验证失败或越界时 approve 必须
  `override: true` + note，并记 `gate_overrides`。启用交付后禁止跳过检查，基线变化会退回原执行者重新提交。
- **记忆** — `global` / `session` / `work` 可见域、置顶优先、精确去重、软上限，
  Worker brief 只注入所属项目会话记忆。
- **执行驱动** — `local` 本机 worktree、`container` 一次性容器（默认网络 `none`）、
  `daemon` 无状态端侧节点（每节点 bearer 令牌）。
- **入口过滤** — 幂等事件、`SKEIN_INTAKE_RULES` 程序层过滤、按来源限流、入库前脱敏。
- **Watchdog** — 可选的确定性存活/异常检查与可选模型研判，控制台流水页展示 findings。

完整词表见 [docs/concepts.md](docs/concepts.md)（英文）；重建设计见 [DESIGN.md](DESIGN.md)。

## 五分钟上手

**用 mock 身份提供方看控制台**（不需要模型密钥即可登录）：

```bash
git clone https://github.com/OWNER/skein.git && cd skein
docker compose up --build
# 控制台：http://localhost:7800/console/   登录：点 mock SSO
```

**或从源码运行**（Python 3.10+，Node 22+）：

```bash
make install && make build-console
services/control/dev.sh           # mock 外部 SSO + 控制面，控制台 :7800/console/
```

**接入模型与真实员工**：设置 `SKEIN_LLM_BASE`、`SKEIN_LLM_KEY`、`SKEIN_AGENT_MODEL`、
`SKEIN_AGENT_WORKER=local`、`SKEIN_AGENT_REPO`、`SKEIN_AGENT_COMMAND`（或选
`container` / `daemon`，见 [`.env.example`](.env.example)）。完整步骤：
[docs/quickstart.md](docs/quickstart.md)。

## 核心概念

| 概念 | 是什么 |
| --- | --- |
| **Router** | 唯一的常驻经理；每回合对一批事件返回一个 JSON。 |
| **事件** | 单一幂等流的一行：message、trigger、report、submission、worker_failed、work_filed、notice、tick。 |
| **对话（Thread）** | 人 ↔ Router 的会话，可挂接多个项目会话。 |
| **项目会话** | Router ↔ Workers 的边界（`S-XXXXXX`），拥有 Works、会话记忆与订阅。 |
| **工作项** | 人追踪的单元（`W-XXXXXX`）：验收标准、scope、状态。 |
| **Worker Session** | 每个工作项至多一个 live 员工，独立工作区与分支。 |
| **上报** | 员工向上的 plan、progress、concern、proposal、blocker。 |
| **提交** | 带验证与 scope 检查的分支，等待人验收。 |
| **决策账本** | Router 与人做过的一切，只增不改。 |
| **记忆** | 分域持久笔记：global / 项目会话 / 工作项。 |
| **人审硬闸** | 人验收每次提交，合入与发布分别确认。 |

## 架构

```text
services/control     控制面（Python/FastAPI），单进程、单 SQLite
  ├─ agent/          Super Agent 核心：事件流、Router 循环、存储、执行驱动、daemon
  ├─ api.py          health、metrics、session、/internal/agent/*、静态控制台
  └─ auth_providers/ 外部身份：http 会话校验、可信反代头、插件
services/console     控制台（Vue 3 + naive-ui）：对话 / 工作项 / 记忆 / 流水 / 这是什么
deploy/              systemd、安装脚本、备份恢复、nginx 模板、docker 演示
docs/                运维与设计文档（英文权威；中文翻译在 docs/zh-CN）
```

三个事实来源：Super Agent 存储（SQLite）、员工改动的仓库（分支）、存储里的决策账本。
改架构前请先读 [docs/architecture.md](docs/architecture.md) 与 [DESIGN.md](DESIGN.md)。

## 配置概览

所有开关都可选；全不设时机器仍可用 master token 认证，但没人能登录控制台。常见项：

| 键 | 用途 |
| --- | --- |
| `SKEIN_DB` | 核心 SQLite 数据库（fresh-only schema v1） |
| `SKEIN_TOKEN` | master token：机器访问 `/internal/*`；**不是**人的登录 |
| `SKEIN_AUTH_*` | 外部身份：HTTP 会话校验、可信反代头或插件 |
| `SKEIN_LLM_BASE`、`SKEIN_LLM_KEY`、`SKEIN_AGENT_MODEL` | Router 的模型网关与模型 |
| `SKEIN_AGENT_WORKER`、`SKEIN_AGENT_REPO`、`SKEIN_AGENT_COMMAND` | 执行驱动（`off`/`local`/`container`/`daemon`）与编码 Agent CLI |
| `SKEIN_AGENT_ENV`、`SKEIN_AGENT_VERIFY` | 按名透传给 Agent 的变量；验证命令 |
| `SKEIN_AGENT_MAX_CONCURRENT`、`SKEIN_PULSE_INTERVAL`、`SKEIN_WATCHDOG` | 并发与排队、Pulse 提醒、Watchdog 检查 |
| `SKEIN_INTAKE_RULES`、`SKEIN_INTAKE_RATE_LIMIT` | 事件入口过滤与按来源限流 |

带注释的清单见 [`.env.example`](.env.example)，参考手册见
[docs/configuration.md](docs/configuration.md)。

## 文档

从 [docs/README.md](docs/README.md) 开始。常用入口：

- [docs/concepts.md](docs/concepts.md) — 概念词表
- [docs/quickstart.md](docs/quickstart.md) — compose 演示、源码运行、真实员工、HTTP API
- [docs/architecture.md](docs/architecture.md) — 组件与边界
- [docs/console.md](docs/console.md) — 控制台页面与角色可见范围
- [docs/status.md](docs/status.md) — 已实现 / 路线图
- [docs/authentication.md](docs/authentication.md) — 外部身份与权限矩阵
- [docs/deployment.md](docs/deployment.md) — 安装、升级、备份、自检
- [docs/configuration.md](docs/configuration.md) — 全部配置键
- [docs/extending.md](docs/extending.md) — 认证器、模型网关、WorkerDriver、daemon
- [ROADMAP.md](ROADMAP.md) — 路线图

英文文档权威；中文翻译见 [docs/zh-CN/](docs/zh-CN/README.md)，可能滞后。

## 状态

`2.0.0` 是重建后的控制面：三层会话、异步对话、订阅直通与排队指示、主动反馈与待办、
并发排队、验证/范围门禁与 override、分域置顶记忆、滚动摘要、local/container/daemon 驱动、
入口过滤与限流、脱敏、Watchdog findings，以及围绕对话重建的控制台。仍在路线图：控制台
英文优先的 i18n、独立 Router 评估运行器。详见 [docs/status.md](docs/status.md) 与
[ROADMAP.md](ROADMAP.md)。

## 安全

凭据只放在仓库外的环境文件（600）。Worker 从 OS-only 环境（local）或仅按名透传的环境
（container/daemon）与独立 home 启动，控制面令牌永不继承；权限在单一矩阵里对每个请求
生效。漏洞报告见 [SECURITY.md](SECURITY.md)。

## 贡献

[CONTRIBUTING.md](CONTRIBUTING.md) 说明开发循环、测试（必须离线通过）、提交与
`develop → main` 发布流程。问题与想法见 [SUPPORT.md](SUPPORT.md)。本项目遵循
[Contributor Covenant](CODE_OF_CONDUCT.md)。

## 许可证

[Apache-2.0](LICENSE)。
