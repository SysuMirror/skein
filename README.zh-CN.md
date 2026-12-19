# Skein（雁阵）

[English](README.md) | [简体中文](README.zh-CN.md)

[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

**每一次 Agent 变更，都交付一个可验收的结果。**

Skein 是一个自托管的编码 Agent **超级代理（Super Agent）控制面**。人是客户，唯一的
**Router** 是经理，**Worker 会话**是员工。客户说的话——一条对话消息、一个直接提交的
工作项、集成推来的事件——都会变成工作。Worker 在独立的 git worktree 里调研，需要时先
提交方案，再实现并提交分支，附带验证结果。人决定通过、退回修改或驳回。**没有任何东西
会自己合入**，也没有任何提交会在没有人参与时被接受。

> **一个 Router，多个隔离的 Worker。** 一条持久事件流、一本决策账本：对话、方案、提交
> 和失败都到达同一个经理。

## 它是什么，不是什么

| Skein 是 | Skein 不是 |
| --- | --- |
| 自托管、单租户的编码 Agent 控制面 | 多租户 SaaS 或托管 Agent 平台 |
| 把请求和员工汇报变成决策的一个 Router | 多个独立 Agent 的架构图，也不是聊天产品 |
| 在隔离 git worktree 中运行 Worker 的编排器 | 编码 Agent harness、IDE、编辑器或模型 |
| 带方案、提交与证据的验收工作台 | 自动合入/自动部署系统 |
| 通过 OpenAI 兼容网关做到模型无关 | 模型网关或推理服务 |
| 通过外部鉴权接入自有身份体系 | 密码库或登录服务 |

## 它怎么工作

```text
人 ◀── 对话 / 决策 / 验收 ──▶ 控制台
                                │
                            单一事件流
                                │
                          Router（经理）
                        规划 · 派工 · 答复
                                │
              派单 ──▶ Worker 会话（独立 worktree、独立分支）
                                │
        方案汇报（等待）──▶ 实现 ──▶ 提交（附验证结果）
                                │
              人：通过 / 退回修改 / 驳回   （Skein 从不合入）
```

- **Router** —— 唯一的经理。认领一批事件（对话消息、员工汇报、提交、失败、直接提交的
  工作、系统通知），回复并执行一小组动作；需要时先用只读工具查询。
- **工作项（Work）** —— 人追踪的单元（`W-XXXXXX`）：验收标准、范围、是否先出方案，
  状态 `open → active → waiting → review → done / cancelled`。
- **Worker 会话** —— 一个编码 Agent 在独立的 git worktree、分支和自己的 home 目录中工作；
  向上汇报方案、提交变更，不直接对人说话，从不合入。
- **提交（Submission）** —— 分支、head、改动文件、Worker 说明与**验证结果**。人决定通过、
  退回修改（同一个 Worker 在同一分支上重做）或驳回。
- **决策账本** —— 每一次回复、动作、工具调用、决定与验收，只增不改。

完整词汇见 [docs/concepts.md](docs/concepts.md)。

## 五分钟看闭环

**用假身份服务看控制台**（不需要模型 key 即可登录）：

```bash
git clone https://github.com/OWNER/skein.git && cd skein
docker compose up --build
# 控制台：http://localhost:7800/console/   登录：在假 SSO 页选一个用户
```

**或者从源码跑**（Python 3.10+、Node 22+）：

```bash
make install && make build-console
services/control/dev.sh           # 假外部 SSO + 控制面，控制台在 :7800/console/
```

**再给它一个模型和真实 Worker**：设置 `SKEIN_LLM_BASE`、`SKEIN_LLM_KEY`、
`SKEIN_AGENT_MODEL`、`SKEIN_AGENT_WORKER=local`、`SKEIN_AGENT_REPO`、
`SKEIN_AGENT_COMMAND`（见 [`.env.example`](.env.example)）。完整步骤见
[docs/quickstart.md](docs/quickstart.md)。

## 核心概念

| 概念 | 是什么 |
| --- | --- |
| **Router** | 唯一的持久经理；每回合对一批事件输出一个 JSON。 |
| **事件 Event** | 单一事件流里的一条幂等记录：消息、汇报、提交、失败、建项、通知。 |
| **线索 Thread** | 对话范围；控制台使用一条主线。 |
| **工作项 Work** | 人追踪的单元（`W-XXXXXX`），带验收、范围和状态。 |
| **会话 / Worker** | Worker 与工作项的一次合作：独立 worktree 与分支里的编码 Agent。 |
| **汇报 Report** | 等待决定的方案、疑虑、提议或阻碍。 |
| **提交 Submission** | 带验证结果、等待人验收的分支。 |
| **决策账本** | Router 和人做过的一切的只增不改记录。 |
| **记忆 Memory** | Router 记住与回忆的作用域笔记。 |
| **人工闸门** | 人决定方案并验收每一次提交。Skein 从不合入。 |

## 文档

从 [docs/README.md](docs/README.md) 开始。推荐入口：

- [docs/concepts.md](docs/concepts.md) — 核心概念
- [docs/quickstart.md](docs/quickstart.md) — 演示、源码、真实 Worker、HTTP API
- [docs/architecture.md](docs/architecture.md) — 架构与边界
- [docs/console.md](docs/console.md) — 控制台页面与权限
- [docs/status.md](docs/status.md) — 已实现 / 路线图
- [docs/authentication.md](docs/authentication.md) — 外部鉴权与权限矩阵
- [docs/deployment.md](docs/deployment.md) — 部署、升级、备份、自检
- [docs/configuration.md](docs/configuration.md) — 全部环境变量
- [docs/extending.md](docs/extending.md) — 鉴权、模型网关、Worker 驱动、编码 Agent
- [ROADMAP.md](ROADMAP.md) — 公开路线图

英文文档是权威；中文翻译可能滞后。

## 状态

早期公开版本（`0.1.0`）。超级代理核心即控制面：单一事件流、带只读规划工具的 Router
回合、可退回修改的方案先行、后台 Worker 运行、支持 `request_changes` 的提交验收、
自主预算、本地 worktree Worker 驱动、带权限矩阵的 HTTP API，以及围绕它重建的控制台。
上一代核心（工单、连接器、节点代理、Forge 客户端）已全部移除。仍在路线图上：容器或远程
Worker 驱动、每变更临时验证、多仓变更。能力矩阵见 [docs/status.md](docs/status.md)，
计划见 [ROADMAP.md](ROADMAP.md)。

## 安全

凭据只放在仓库之外的环境文件里。Worker 从仅含操作系统变量的环境启动并使用独立 home
目录，不会继承控制面令牌。每个请求都经同一权限矩阵检查。漏洞报告见 [SECURITY.md](SECURITY.md)。

## 贡献

开发循环、测试（必须离线通过）、提交规范和 `develop → main` 发布流程见 [CONTRIBUTING.md](CONTRIBUTING.md)。问题和想法见 [SUPPORT.md](SUPPORT.md)。项目遵循 [Contributor Covenant](CODE_OF_CONDUCT.md)。

## 许可证

[Apache-2.0](LICENSE)。
