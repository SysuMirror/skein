# ADR-0001: Router / Conversation / Worker / Execution Host 分层

- Status: **Proposed**
- Date: 2026-12-05
- Related: [README](README.md), [ADR-0002](ADR-0002-memory-and-routing.md), [ADR-0003](ADR-0003-schema.md)
- Supersedes: none (describes the target; current code remains `docs/architecture.md`)

## Context

当前 Skein 的中心对象是 Ticket。`Trigger → Thread → Ticket → Dispatch → node agent →
Worker` 这条链能交付，但它把四种职责压在两个对象上：

- Ticket 同时是任务、上下文、执行和验收；
- node agent 同时是节点守护进程、worker 宿主、本地状态存储和 agent runtime 启动器。

结果是：Console、GitHub、学院反馈没有统一入口；Router 只是可选旁路；Pod 重启会伤到
worktree/HOME/outbox；会话历史无法成为一个跨任务、跨渠道的持久实体。

Super-agent 的原始设计把系统分成 Router 层和 Worker 层：Router 负责人类交互和全局协调，
Worker 是上下文隔离的执行会话；进一步把计算、状态和执行环境分离，端侧只保留一个不保存
会话状态的 daemon。本 ADR 把这个模型落到 Skein 的对象上，并明确“Worker 不等于
node agent，也不等于 Claude Code”。

## Decision

### 1. 一个 Router

一个部署/团队一个 Router 实例。它是：

- 唯一的人类入口和全局序点；
- 全局记忆目录（Conversation 摘要、状态、开放问题、关联边、参与者）；
- 渠道/受众策略和信息披露策略；
- 任务分派者：`answer / route / compose / dispatch / ask_human / ignore`。

Router **不执行具体任务**：不跑 shell、不编辑仓库、不 merge；只通过受控工具读取
Conversation 目录/上下文切片，并通过 Conversation Controller 拉起 Worker。

### 2. Conversation 是持久上下文

Conversation 是系统的一等对象，不是 UI 的临时标签：

- 保存消息、摘要、决策、事实、开放问题、约束、偏好、Thread 订阅、参与者、产物引用；
- 可以对应 Console 的一个会话、GitHub 的一个 issue/PR thread，或一批学院反馈；
- 由 `conversation_threads` 持有 Thread 订阅，不把订阅绑在 Worker 上；
- 可以显式 `split` / `merge` / `fork`；有可见性和 ACL。

### 3. Conversation Controller 是控制面逻辑

Conversation 本身是数据 + 策略，不是一个直接面对用户的 Agent。控制面里有一个
Conversation Controller，负责：

- 组装 Context Bundle；
- 选择 Worker、Sandbox、Agent Runtime 和预算；
- 接收 Worker 的进度/结果/产物/memory candidates；
- 提交 Conversation 记忆，通知 Router 更新目录；
- 在人工修正记忆后通知运行中的 Worker（steer）或结束它们。

Controller 不是用户可见的“第二个 Router”；所有对外输出仍由 Router 统一生成。

### 4. Worker 是逻辑执行单元

Worker 是一次执行的逻辑记录/租约，绑定：

```text
Worker
  ├─ conversation_id
  ├─ task_spec
  ├─ context_bundle_id
  ├─ sandbox_id
  ├─ agent_runtime (claude-code / other)
  ├─ agent_session_id
  ├─ budget / permissions
  └─ state: queued → starting → running → collecting → done | failed | cancelled
```

一个 Conversation 可以并行多个 Worker；一个 Worker 只属于一个 Conversation。Worker
不保存长期记忆，不直接面向用户；它的 transcript 是审计产物，不是默认记忆。

### 5. Sandbox 是隔离边界

Worker 在 Sandbox 里执行。Sandbox 可以是：

- 容器；
- microVM；
- Kubernetes Job/Pod；
- 隔离的 `git worktree` + 进程（开发/低隔离级别）。

Sandbox 只承载工作区和一次执行；任务结束可销毁。Conversation 状态不在 Sandbox 里。

### 6. Agent Runtime 是 Claude Code 进程

Agent Runtime 是 Sandbox 里的 Claude Code（或其他 coding agent）进程，负责 ReAct loop、
工具调用和代码编辑。它不拥有跨任务记忆，不直接连用户；它只接收 Context Bundle 和
Task Spec，返回结果、产物和 memory candidates。

### 7. Execution Host 是基础设施层

Execution Host 是 node agent、K8s operator 或 runner。它负责：

- 向控制面注册自己的容量、repo target、sandbox provider；
- 创建、监控、回收 Sandbox；
- 启动/停止 Agent Runtime，转发事件和产物；
- 执行宿主级策略（镜像、资源限制、网络/凭据边界）。

Execution Host **不保存 Conversation 状态**，也不是 Worker。node agent 可以继续存在，
但它的语义从“有状态 worker 宿主”降为“sandbox host / endpoint daemon”。如果使用
K8s Job，Job/Operator 就是 Execution Host 的一种实现。

### 8. Ticket 是交付单元

Ticket 保留现有制度：候选、验证、人工验收、draft PR、自动部署。变化是：

- Ticket 由 Conversation/Worker 产出，不再是 Router 的记忆；
- `tickets.conversation_id` 记录来源；
- 一个 Conversation 可以产出多个 Ticket；
- Ticket 的 review 门仍然只允许人类通过，Skein 不 merge。

## Boundaries in one table

| 问题 | Router | Conversation | Worker | Sandbox / Host |
|---|---|---|---|---|
| 对用户说话 | 是 | 否（通过 Router） | 否 | 否 |
| 保存长期上下文 | 目录/策略/全局承诺 | 完整会话上下文 | 仅本次工作记忆 | 否 |
| 执行代码 | 否 | 否 | 通过 Agent Runtime | 提供环境 |
| 选择 Worker | 通过 Controller | Controller 决策 | 否 | 否 |
| Thread 订阅 | 观察全局 | 持有订阅 | 继承本次 Bundle | 否 |
| 生命周期 | 常驻 | 持久 | 一次执行 | Sandbox 一次性，Host 常驻 |
| 失败恢复 | 目录/承诺恢复 | 从 DB 恢复 | 可重建 | 重建 Sandbox |

## Why not the alternatives

### A. 让 node agent 直接当 Worker

这会把会话状态、执行状态和基础设施绑在一个 Pod 上；Pod 重启就丢会话，节点成为宠物，
也无法在同一节点上做真正的 per-worker 隔离。node agent 应该是 Host，不是 Worker。

### B. 让 Conversation 等于 Worker Session（论文的原始 Worker Session）

论文的 Worker Session 同时承载上下文和执行；本提案把它拆成 Conversation（持久上下文）
+ Worker（一次执行）。原因：

- 一个用户可见会话可能需要并行多个任务（修复、验证、检索）；
- 一个 GitHub PR 的评论可能在多个执行之间持续到来；
- 执行环境要可丢弃/可重建，而上下文要长期保留。

这是对论文模型的产品化拆分，不改变 Router/Worker 的核心约束。

### C. 让 Router 成为“所有上下文的大脑子”

把所有 transcript 塞进 Router 会让上下文爆炸、隐私边界消失、吞吐下降，最后回到单
Session 的瓶颈。Router 应持有目录和策略，细节在 Conversation；通过 Context Bundle
按需取用。

### D. 让 Conversation 自己直接回复用户

多个 Conversation 各自回复会造成渠道混乱；论文明确 Worker 不直接对用户输出，Router
统一回复。Conversation 只向 Router 提供摘要/建议。

## Consequences

### Positive

- Console/GitHub/反馈共享一个 Router，跨渠道连续；
- Conversation 成为可持久、可审计、可人工修正的上下文单元；
- Worker 可丢弃，Sandbox 可替换，Pod 重启不再等于会话丢失；
- Ticket 保持现有验收制度，迁移风险可控。

### Negative / costs

- 新增 Conversation、Context Bundle、Memory 等表和控制器；
- Router/Conversation/Worker 的边界需要严格实现，否则会退化成哑转发或巨型大脑；
- Context Bundle 的组装、权限、脱敏和预算需要额外工程；
- Worker 的工作区仍然是 ephemeral；未 commit 的工作会丢，需要 commit 策略或持久卷。

### Migration notes

- `workers` 表保留表名，语义改为逻辑 Worker；新增 `conversation_id`、`sandbox_id`、
  `context_bundle_id`、`agent_runtime`。
- `nodes` 继续表示 Execution Host；新增 `sandboxes` 表。
- 当前 `subscriptions`（thread-worker-ticket）迁移为 `conversation_threads`；过渡期可
  双写/兼容读。
- 现有 Ticket 闭环保持可用，直到 Conversation/Worker 路径通过验收。

## Open questions

- Router 的默认模型/规则配比；
- Conversation 的默认粒度（thread / ticket / project）；
- Sandbox provider 的默认组合与凭据/egress 策略；
- Worker 是否允许在同一 Conversation 内复用（resume）还是每次新建；
- Execution Host 的注册/心跳是否继续走当前 node channel，还是抽象成独立 `SandboxProvider` API。

## References

- [Super-agent 设计探索](README.md#12-参考资料)：双层 Router/Worker、订阅直通、
  计算/状态/环境分离。
- [Anthropic: How we built our multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system)
- [Anthropic: Building effective agents](https://www.anthropic.com/engineering/building-effective-agents)
- [OpenAI Agents SDK: Sessions](https://openai.github.io/openai-agents-python/sessions/)
- [LangGraph: Checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers)
