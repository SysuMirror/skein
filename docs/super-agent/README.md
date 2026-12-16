# Super Agent 架构提案：Router / Conversation / Worker

> Status: **Proposed** · 2026-12-05
>
> 这是中文提案工作稿，不是实现状态。当前实现仍以
> [docs/status.md](../status.md) 和 [docs/architecture.md](../architecture.md) 为准。
>
> 细节决策：
> [ADR-0001 分层与执行宿主](ADR-0001-layers.md) ·
> [ADR-0002 记忆与跨会话路由](ADR-0002-memory-and-routing.md) ·
> [ADR-0003 Schema v5](ADR-0003-schema.md)
>
> 完整评审简报（交给另一位思考者的长文）：
> [REVIEW-BRIEF.md](REVIEW-BRIEF.md)
>
> 用 Skein 在本地迭代一个真实项目的实验记录（问题、修复与未解决项）：
> [local-experiment-2026-12-16.md](local-experiment-2026-12-16.md)

## 1. 结论

Skein 现在是一个“工单交付系统”：Trigger 进入 Thread，Thread 变成 Ticket，Ticket 派给
node agent，node agent 跑 coding agent，最后验证和人工验收。这个闭环是对的，但它的中心对象
是 Ticket，不是“一个跨渠道、持续存在的 Agent”。

目标模型把中心对象换成 **Conversation**：

1. **一个 Router**：所有渠道、所有人类交互先到同一个 Router。它是全局序点、记忆目录、
   信息披露策略和任务分派者，但不执行具体任务。
2. **多个 Conversation**：Console 可以开多个会话，GitHub 的一个 issue/PR 是一条会话，
   学院反馈的一批内容也可以是一条会话。Conversation 是持久上下文，不是执行环境。
3. **多个 Worker**：一个 Conversation 可以并行多个 Worker；Worker 是逻辑执行单元，
   在沙箱里跑 Claude Code（或其他 agent runtime），上下文隔离、可丢弃、可重建。
4. **Sandbox / Execution Host**：node agent 或 K8s Job 只是沙箱宿主/执行宿主，
   负责创建和回收沙箱、启动 agent runtime；它不保存会话状态，也不是 Worker。
5. **Ticket 保留**：Ticket 从“系统中心”降为“交付/验收单元”。候选、验证、人工验收、
   draft PR、自动部署仍然是原来的制度。
6. **GitHub 是双面的**：既是消息面（issue/PR/review/CI 事件），也是代码面（push、
   draft PR、review）。学院反馈是周期性的消息面，不是另一套系统。
7. **跨会话不是树或池的二选一**：采用 **Conversation Graph + 显式 Context Bundle +
   按需检索**。默认不共享原始 transcript；跨会话只传有来源、有权限、有预算的上下文切片。

## 2. 当前架构：Ticket 是中心

```text
Console（近端）        GitHub（远端，仅 PR）      学院反馈（周期）
       \                     |                       /
        Trigger  →  Thread  →  Ticket  ←  Router（可选旁路）
                                  ↓
                    ChannelHub → node-agent（有状态）→ Worker
                                  ↓
                    Verification → Human review → GitHub PR
```

当前代码里能直接看到的约束：

- `router.py` 是可选模块：`off / rules / model`，主要做聊天和规则派单，不在所有消息的
  主路径上。
- `triggers.ingest()` 把 Trigger 归一到 Thread/Ticket；`subscriptions` 只服务于
  ticket follow-up/steer，不是通用的 Conversation ↔ Thread 订阅。
- GitHub 目前只通过 `forge.py` 开 draft PR；issue/PR 评论还没有成为输入事件
  （`docs/connectors.md` 把 GitHub issues/PR comments 标为 Roadmap）。
- `node-agent` 是常驻、有状态的执行宿主：本地保存 worktree、HOME、`node-state.json`、
  `pending-frames.json`；Pod 重启会打断执行状态。
- `Ticket` 同时承担任务、上下文、执行和验收四种角色；没有 Conversation 这一层。

这带来三个结构性问题：

1. **消息面不统一**：Console、GitHub、学院反馈各有各的入口，Router 不在中间。
2. **会话不是一等公民**：Console 可以开多个页面，但底层没有持久的 Conversation；
   跨渠道的连续上下文只能靠人记。
3. **执行状态和会话状态混在一起**：node agent 既管沙箱又管 worker 本地状态，
   Pod 重启就会伤到本来应该持久的会话。

## 3. 目标架构

```text
Console（近端）       GitHub（远端）       学院反馈（周期）
        \                 |                   /
                 Router（唯一全局序点）
                /          |            \
       Conversation A   Conversation B   Conversation C
         /      \          /      \          ...
      Worker  Worker    Worker  Worker    （沙箱，可丢弃）
                              ↓
       Ticket → Verification → Human → Draft PR / Auto-deploy
                              ↓
                Control DB / blobs（持久状态）
```

垂直方向是“距离/层次”：

```text
0  消息面       Console · GitHub · Feedback
1  Router       全局记忆目录 · 披露策略 · 路由
2  Conversation 持久上下文 · Thread 订阅 · 参与者
3  Worker       逻辑执行 · 沙箱 · Claude Code
4  交付         Ticket · 验证 · 人工验收 · PR/部署
5  状态         Control DB · blobs · 审计
```

### 3.1 对象定义

| 对象 | 是什么 | 明确不做什么 |
|---|---|---|
| **Channel** | 一个消息面适配器：Console、GitHub、学院反馈、未来的 IM/邮件 | 不做路由、不保存会话、不执行业务逻辑 |
| **Router** | 一个部署/团队一个全局入口；全局记忆目录、渠道策略、任务分派、信息披露 | 不跑 shell、不改代码、不直接执行任务 |
| **Conversation** | 持久上下文容器：消息、目标、决策、记忆块、Thread 订阅、参与者、产物引用 | 不直接和用户对话；不拥有沙箱 |
| **Conversation Controller** | 控制面里的会话协调逻辑：组装 Context Bundle、拉起/回收 Worker、提交记忆 | 不是用户可见 Agent；不替代 Router 的对外回复 |
| **Worker** | 一次逻辑执行：绑定 Conversation、任务、Sandbox、Agent Runtime、预算、权限 | 不保存长期记忆；不直接向用户输出 |
| **Sandbox** | 隔离执行环境：容器、microVM、K8s Job 或隔离 worktree+进程 | 不保存会话；不承担路由 |
| **Execution Host** | node agent / K8s operator / runner；创建、监控、回收 Sandbox，启动 Claude Code | 不是 Worker；不保存会话；不决定任务 |
| **Agent Runtime** | 沙箱里的 Claude Code（或其他 coding agent）进程，跑 ReAct loop | 不拥有跨任务记忆；不直接连用户 |
| **Ticket** | 交付/验收单元：候选、验证、人工验收、draft PR、自动部署 | 不是 Router 的记忆；不是 Conversation 的替代品 |

**一句话区分**：Conversation 是“记得什么”，Worker 是“这次谁在干活”，Sandbox 是“在哪干”，
Execution Host 是“谁管这个沙箱”，Router 是“谁决定这句话该去哪、该怎么说”。

### 3.2 GitHub 与学院反馈

GitHub 在目标模型里有两个角色，必须分开：

- **消息面**：issue/PR/review/CI 事件通过 GitHub Channel Adapter 归一成事件；Thread key
  例如 `owner/repo#42`；Router 可以看到，已订阅的 Conversation 可以直通。
- **代码面**：Worker 在沙箱里 commit/push，forge 开 draft PR；人工验收后才允许合并/
  自动部署。消息面的评论和代码面的 PR 不是同一个权限边界。

学院反馈是一条 **periodic channel**：采集器定期把一批反馈作为一个事件/批次送进 Router；
Router 可以创建一个 Conversation、拆成多个 Worker，或只更新一个已有 Conversation。
它不是“另一个控制面”，也不应该绕过 Router 直接写 Ticket。

## 4. 一次请求怎么走

### 4.1 Console 里的一次对话

```text
Console 用户消息
  → Console Channel Adapter
  → Router：判断是回答、路由到已有 Conversation，还是新建 Conversation
  → Conversation Controller：组装 Context Bundle
  → Worker：沙箱里跑 Claude Code
  → 进度/结果回到 Conversation
  → Conversation 提交记忆摘要；Router 生成面向用户的回复
```

Router 只看到 Conversation 的目录摘要和按权限取回的上下文切片；它不把 Worker 的完整
transcript 放进自己的窗口。

### 4.2 GitHub 上的一条 PR 评论

```text
PR 评论 / review / CI
  → GitHub Channel Adapter（thread = repo#42）
  → 已订阅：直通 Conversation B（必要时唤醒/拉起 Worker）
  → 未订阅：先到 Router；Router 决定是否创建/绑定 Conversation
  → Conversation 更新上下文；Worker 产出变更/Ticket
  → Router 以 GitHub 适合的格式回复；forge 更新 draft PR
```

订阅关系在 `conversation_threads`，不在 Worker 上。Worker 只是当前执行者；Worker 被回收后，
Conversation 仍然订阅这条 Thread。

### 4.3 一次工单交付

```text
Conversation 决定需要一次代码变更
  → Conversation Controller 创建 Worker + Sandbox
  → Worker 领取 Task + Context Bundle
  → Claude Code 编辑、commit、push（按权限）
  → Verification / control verification
  → Ticket 进入人工验收
  → 通过 / 驳回；Skein 不 merge
```

Ticket 仍保留现有状态机、候选绑定、验证和 review 门。变化只是：Ticket 的创建者是
Conversation/Worker，Ticket 不再是 Router 的记忆载体。

## 5. Router 与 Conversation 的边界

这是本设计最重要的边界。**Router 不是“把所有 transcript 塞进一个巨大上下文”的中央大脑；
它是一个很薄的执行层 + 很厚的判断层。**

可以把 Router 想成同一个人的“前台人格”：无论你是在 Console、GitHub 还是反馈渠道里说话，
背后都是同一个 Router、同一套全局记忆；但它知道每个渠道的受众不同，知道哪些话能说、
哪些信息只能留在内部。**“同一个 Agent”不等于“把所有话说给所有人听”。**

### 5.1 Router 应该有的

- **身份与受众**：谁在说话、来自哪个渠道、这个渠道的受众是谁、哪些信息能说。
- **全局记忆目录**：Conversation 的标题、状态、摘要、开放问题、关联边、参与者；
  不是所有消息的全文。
- **全局承诺/偏好**：跨会话的决策、用户偏好、组织约束、未完成承诺。
- **路由与分派**：`answer` / `route` / `compose` / `dispatch` / `ask_human` / `ignore`。
- **信息披露**：把内部 Worker 结果压缩成适合当前渠道的回复；默认不输出原始推理、
  工具调用、凭据、其他会话的隐私内容。
- **只读工具**：`conversation.list`、`conversation.summarize`、`conversation.read`
  （按权限/预算）、`conversation.create`、`conversation.link`、`worker.status`。
- **分派工具**：`worker.spawn`（通过 Conversation Controller）、`worker.steer`。

### 5.2 Router 不应该有的

- 不跑 Bash、不编辑仓库、不 merge。
- 不直接保存某个任务的完整消息历史；详细上下文在 Conversation。
- 不默认跨 Conversation 读取；跨会话必须走 Context Bundle 和权限检查。
- 不直接把 Worker 的输出贴给用户；必须经过 Router 的渠道格式化/披露策略。

### 5.3 Conversation 应该有的

- 消息、摘要、决策、事实、开放问题、约束、偏好等记忆块。
- Thread 订阅（`conversation_threads`）、参与者、可见性/ACL。
- Worker 列表、Sandbox 绑定、Ticket/PR/产物引用。
- Conversation Controller：组装 Context Bundle、选择 Worker、提交记忆、通知 Router。

Conversation **不直接面对用户**；它对 Router 负责，Worker 对它负责。

### 5.4 两种错误设计

- **哑转发 Router**：只按关键词把消息丢给会话，没有全局记忆/披露策略。结果是跨渠道
  连续性消失，Router 退化成一个路由器。
- **巨型中央大脑**：Router 把所有会话历史都放进来。上下文爆炸、隐私边界消失、吞吐
  下降，最后又回到单 Session 的瓶颈。

本提案选中间态：**Router 持有目录和策略，Conversation 持有细节，Context Bundle 负责
按需搬运。**

## 6. 跨会话：A + B → C

用户先问 A（Conversation A），再问 B（Conversation B），然后问一个同时涉及 A+B 的 C。
这不是简单的“选一个会话继续”，而是需要 **跨会话上下文组合**。

### 6.1 不是三选一

| 方案 | 优点 | 问题 |
|---|---|---|
| 严格树状组合 | 谱系清晰，权限容易继承 | 跨分支问题难表达；容易复制/重复；父节点成为瓶颈 |
| 全局公共池 | 检索简单，任何会话都能查 | 隐私/权限难；上下文稀释；来源和版本容易丢 |
| **Conversation Graph + Context Bundle** | 显式关系 + 最小权限 + 可追溯 | 需要额外的图/索引/组装逻辑 |

推荐第三种：**Conversation 是图节点，Context Bundle 是一次执行的受控上下文切片。**

### 6.2 C = A + B 的流程

1. Router 收到 C 的意图，检索 Conversation 目录/图，找到 A、B。
2. Router 检查权限：C 的发起人是否有权读取 A/B 的相关内容；不同渠道的受众是否允许。
3. Router 创建 C，写 `conversation_edges`：`C derived_from A`、`C derived_from B`。
4. Conversation Controller 为 C 创建 Context Bundle：
   - 必选：A/B 的 pinned 决策、开放问题、约束、摘要；
   - 检索：按 relevance / recency / importance 选消息和产物；
   - 每条都带来源 ID、版本/快照 hash、脱敏标记；不复制整段 transcript。
5. C 可以并行拉起两个 Worker：一个分析 A，一个分析 B；它们在各自沙箱里工作，
   只看到自己的 Context Bundle 切片。
6. Worker 返回结果、产物引用、memory candidates；C 的 Controller 合并并写入 C 的记忆；
   A/B 不被静默修改。
7. 如果 C 发现 A/B 里有错误，生成一个 **memory proposal**（带来源和理由），
   由 A/B 的 owner 或人工在 Memory Inspector 里确认，而不是直接改写。
8. Router 把 C 的结论按当前渠道输出；目录里更新 C 的摘要和与 A/B 的边。

这就是“闻讯补记录”的正确形态：**按需检索 + 显式引用 + 写回带 provenance 的记忆笔记**，
不是把 A/B 的原始上下文复制到 C，也不是让所有 Agent 共享一个无边界的大池子。

### 6.3 检索与预算

Context Bundle 的组装按以下顺序：

1. **Pinned / 必选**：决策、约束、开放问题、用户明确要求带上的内容。
2. **图邻居**：`derived_from`、`related_to`、`supersedes` 的摘要。
3. **检索候选**：关键词/向量召回 + 时间衰减 + importance 评分。
4. **预算裁剪**：先摘要，再原文；超出 token 预算的内容只保留引用/摘要（inline & spill）。
5. **权限/脱敏**：按渠道受众、Conversation 可见性、字段级 redaction 过滤。

可以参考 Generative Agents 的 retrieval 组合（relevance、recency、importance）和
Anthropic 多 Agent 系统的“子 Agent 返回压缩发现、文件系统保留产物”的做法，但不要
把向量检索当成记忆本身；检索只是 Bundle 的一个来源。

## 7. 记忆与人工修正

### 7.1 四层记忆

| 层 | 内容 | 生命周期 |
|---|---|---|
| Router memory | 身份、渠道策略、Conversation 目录、全局承诺/偏好 | 长期，跨会话 |
| Conversation memory | 消息、摘要、决策、事实、开放问题、约束、Thread 订阅 | 与 Conversation 同寿命 |
| Worker working memory | 当前任务的临时上下文、工具结果 | 一次 Worker 执行 |
| Artifact store | diff、PR、报告、transcript、文件 | 长期，按引用访问 |

### 7.2 写入策略

不是每条消息都进长期记忆。Conversation Controller 只提交：

- 用户明确确认的决策/偏好；
- 可复用的事实、约束、开放问题；
- 人工修正/驳回的理由；
- 任务结果中值得复用的摘要（不是完整 transcript）。

Worker 可以返回 `memory_candidates`，但**不能直接提交**；由 Conversation Controller
按策略写入，人工可以在 Memory Inspector 里修改。所有写入进 `memory_versions` 审计。

### 7.3 人工修正

控制面需要提供一个 Conversation 的 **Memory Inspector**：

- 查看/编辑/置顶/删除记忆块；查看来源消息和版本 diff。
- `split`：一个会话跑偏时，把相关消息拆成新 Conversation。
- `merge`：重复会话合并，保留来源边。
- `fork from message`：从某条消息开新分支。
- `redact` / `forget`：删除敏感内容，保留审计（不保留原文）。
- `rebuild summary`：人工修正后重新生成摘要。
- 运行中的 Worker：通过 steer 通知“上下文已修正”；不能热改已发出的模型上下文。

权限：owner/admin 可编辑；member 只能编辑自己创建的会话或提交建议；所有编辑记
`memory_versions`（actor、reason、before/after、时间）。

## 8. Worker 与 Execution Host 的关系

用户指出的问题很关键：**我们是在沙箱里直接跑 Claude Code，所以 Execution Host 不是
Agent Runtime，也不是 Worker。**

```text
Conversation
  └─ Worker（逻辑执行记录/租约）
       ├─ Context Bundle（这次执行看到的上下文）
       ├─ Sandbox（隔离环境：容器 / microVM / K8s Job / worktree+进程）
       │    └─ Agent Runtime（Claude Code 进程，跑 ReAct loop）
       └─ Execution Host（node agent / K8s operator：创建/监控/回收 Sandbox）
```

- **Worker** 是逻辑对象：一次任务、一个 Conversation、一个 Context Bundle、一个 Sandbox、
  一个 Agent Runtime session、预算和权限。
- **Sandbox** 是隔离边界；它可以在任务结束后销毁。
- **Agent Runtime** 是 Claude Code 本身；它只负责执行，不拥有跨任务记忆。
- **Execution Host** 是基础设施层：node agent 或 K8s operator。它管理沙箱生命周期、
  启动/停止 Claude Code、转发事件和产物；它不保存 Conversation 状态。

Conversation 和 Worker 的契约可以压缩成四行：

| 方向 | 传什么 |
|---|---|
| Conversation → Worker | `task_spec`、`context_bundle`、工具/权限、预算、Deadline |
| Worker → Conversation | 进度、结果、产物引用、`memory_candidates`、开放问题 |
| Conversation → Router | 摘要、状态变化、需要人决策的点、跨会话请求 |
| Router → Conversation | 新事件/意图、渠道受众、是否直通、期望的输出约束 |

Worker 不把完整 transcript 回灌给 Conversation；Conversation 只提交经过筛选的记忆和
产物引用。这样 Conversation 不会变成第二个巨型上下文。

因此，node agent 不需要“驻场”保存会话；它只需要稳定地提供沙箱和执行能力。Pod 重启
不再是会话丢失，只是这次 Sandbox 丢失；Conversation 可以从 Control DB 重新拉起新的
Worker/Sandbox。未 commit 的工作区内容仍然会丢，这是沙箱模型的代价；需要时用 PVC
或要求 Worker 尽早 commit。

## 9. 数据与状态

三份真相不变，但归属更清楚：

| 真相 | 内容 | 位置 |
|---|---|---|
| 领域状态 | Router 目录、Conversations、messages、memory blocks、workers、tickets、candidates、verifications | Control DB（SQLite） |
| Session/产物 | transcript、diff、报告、文件 | 内容寻址 blob + `artifacts` 表 |
| 代码 | 分支、PR、review | GitHub 等代码托管平台 |

新增的核心表（完整定义见 [ADR-0003](ADR-0003-schema.md)）：

- `conversations`、`conversation_messages`、`conversation_participants`
- `conversation_threads`、`conversation_edges`
- `context_bundles`、`context_bundle_items`
- `memory_blocks`、`memory_versions`
- `workers`（语义改为逻辑 Worker，补 `conversation_id` / `sandbox_id` / `context_bundle_id`）
- `sandboxes`、`artifacts`
- `tickets.conversation_id`、`triggers.conversation_id`

`node-agent` 不拥有新表；它只上报 `nodes`/`sandboxes`/`workers` 的状态。

## 10. 落地顺序

不要一次性重写。建议按这个顺序：

1. **ADR + Schema v5**：先定 Router/Conversation/Worker 边界和表，不写新 UI。
2. **Conversation 存储/记忆/版本**：`conversations`、messages、memory blocks、
   Context Bundle 的读写和审计。
3. **Router 目录与分派**：全局目录、`answer/route/compose/dispatch`、披露策略；
   先把 Console 消息接进来。
4. **Conversation Controller + Worker 生命周期**：Context Bundle 组装、Worker/Sandbox
   创建、结果回收、记忆提交。
5. **Execution Host 适配**：node agent 降级为 sandbox host；K8s Job 作为另一种实现；
   把 worktree/HOME 从“会话状态”降为“沙箱工作区”。
6. **Console Memory Inspector** 和 Conversation 视图。
7. **GitHub Channel + 学院反馈 Channel**：入站事件、Thread 订阅、直通、出站评论。
8. **Ticket 投影**：把 Ticket 从主对象改为 Conversation 的交付产物；保留现有验收门。

每一步都可以独立验收；在第 4 步之前，现有 Ticket 闭环继续工作，不切换生产路径。

## 11. 开放问题

- **一个 Router 还是多个？** 本提案默认一个部署/团队一个 Router；规模扩大时 Router
  内部再分片，但入口仍是一个。分片的记忆连续性需要单独设计。
- **Conversation 的粒度**：一条 Thread？一个 Ticket？一个项目？建议默认“Thread/任务”，
  允许显式 `merge/split`，不要按 UI 标签自动切。
- **跨会话权限**：C 读取 A/B 的默认策略是什么？建议默认只读摘要 + 显式授权全文。
- **记忆写入门槛**：哪些内容自动写、哪些需要人工确认？建议决策/约束自动，事实/偏好
  可自动但可审计，敏感内容必须人工。
- **Sandbox provider**：容器、microVM、K8s Job、worktree+systemd-run 的默认组合；
  需要和凭据/egress 策略一起定。
- **Router 的“轻”与“厚”**：何时用规则、何时用模型；是否需要 Router 专用小模型。
- **自动部署**：只允许人工验收/合并后触发；agent push 不应直接触发共享环境部署。

## 12. 参考资料

- Anthropic, [How we built our multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system)：
  orchestrator-worker、子 Agent 上下文隔离、产物/外部记忆、token 成本与失败模式。
- Anthropic, [Building effective agents](https://www.anthropic.com/engineering/building-effective-agents)：
  workflows vs agents，orchestrator-workers 与 routing 模式。
- OpenAI Agents SDK, [Sessions](https://openai.github.io/openai-agents-python/sessions/)：
  session 历史持久化、`pop_item` 修正、`clear_session`、分支/压缩。
- LangGraph, [Checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers)：
  thread 级 checkpoint、恢复、time travel、human-in-the-loop。
- Letta, [Memory overview](https://docs.letta.com/guides/agents/memory) 与
  [Letta concepts](https://docs.letta.com/concepts/letta/)：
  core memory blocks、shared blocks、archival/recall、可编辑记忆。
- Park et al., [Generative Agents](https://arxiv.org/abs/2304.03442)：
  memory stream、relevance/recency/importance 检索、reflection。
- Han & Zhang, [Exploring Advanced LLM Multi-Agent Systems Based on Blackboard Architecture](https://arxiv.org/abs/2507.01701)：
  共享黑板、内容驱动路由、跨 Agent 上下文。
- Super-agent 设计探索（团队原文）：双层 Router/Worker、订阅直通、Inline & Spill、
  计算/状态/环境分离、Watchdog。
