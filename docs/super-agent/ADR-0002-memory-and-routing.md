# ADR-0002: Router / Conversation 的记忆边界与跨会话路由

- Status: **Proposed**
- Date: 2026-12-05
- Related: [README](README.md), [ADR-0001](ADR-0001-layers.md), [ADR-0003](ADR-0003-schema.md)

## Context

如果 Router 只是一个“按关键词把消息丢给会话”的转发器，它会失去跨渠道连续性；如果
Router 把所有会话的完整历史都放进自己的上下文，它会变成巨型中央大脑，上下文爆炸、
隐私边界消失、吞吐下降。问题不在“Router 要不要记忆”，而在**哪一层记住什么、跨层
怎么取用**。

另一个现实问题是：用户先问 A，再问 B，然后问一个同时涉及 A+B 的 C。系统需要一种
可解释、可审计、可权限控制的跨会话组合方式，而不是让一个 Worker 直接读所有会话。

## Decision

### 1. 记忆分层

| 层 | 保存什么 | 不保存什么 | 生命周期 |
|---|---|---|---|
| **Router memory** | 身份/角色、渠道与受众策略、Conversation 目录（标题/摘要/状态/开放问题/关联边/参与者）、全局承诺/偏好/约束 | 每个 Conversation 的完整 transcript、Worker 的原始工具调用 | 长期，跨会话 |
| **Conversation memory** | 消息、摘要、决策、事实、开放问题、约束、偏好、Thread 订阅、产物引用、参与者 | 其他 Conversation 的上下文 | 与 Conversation 同寿命 |
| **Worker working memory** | 当前任务上下文、工具结果、临时计划 | 长期记忆、其他 Conversation 细节 | 一次 Worker 执行 |
| **Artifact store** | diff、PR、报告、transcript、文件 | 路由/披露决策 | 长期，按引用访问 |

Router 的记忆是**目录 + 策略 + 全局承诺**，不是所有细节。Conversation 的记忆是
**任务上下文**，不是全局知识库。

### 2. Conversation 是图节点，不是树节点

`conversations` 之间用显式边连接：

- `derived_from`：C 由 A/B 派生；
- `related_to`：相关但不必继承权限；
- `supersedes`：新会话取代旧会话；
- `forked_from`：从某个消息/分支 fork；
- `merged_into`：重复会话合并。

图结构比严格树更适合跨任务问题；比全局池更容易做权限和 provenance。图只保存关系，
不自动复制内容。

### 3. 跨会话通过 Context Bundle，不通过共享原始 transcript

`Context Bundle` 是一次 Worker 执行的受控上下文切片：

```text
ContextBundle
  ├─ target_conversation_id
  ├─ purpose
  ├─ token_budget
  ├─ items[]:
  │    ├─ source_type: message | memory | artifact | ticket | pr | thread
  │    ├─ source_id
  │    ├─ snapshot_sha / version
  │    ├─ rank / reason
  │    └─ redaction
  └─ created_by / created_at
```

Worker 只能看到 Bundle 里的内容；默认不能访问其他 Conversation。需要更多上下文时，
Worker 通过 `context.request` 向 Conversation Controller 申请，Controller 重新做权限
检查和检索，再追加一个受控切片。

Bundle 里的每个条目都带来源和版本/快照，保证可追溯；不把 A/B 的整段 transcript
复制到 C。

### 4. A + B → C 的调度

当 Router 识别出 C 同时涉及 A、B：

1. Router 在 Conversation 目录/图里定位 A、B，检查发起人和渠道受众的权限。
2. Router 创建 C，写 `conversation_edges`：`C derived_from A/B`。
3. Conversation Controller 为 C 组装 Bundle：
   - 必选：A/B 的 pinned 决策、约束、开放问题、摘要；
   - 检索：按 relevance、recency、importance 选消息/产物；
   - 权限/脱敏：按 C 的可见性和当前渠道受众过滤。
4. C 可以并行拉起多个 Worker（例如一个分析 A、一个分析 B），每个 Worker 只拿自己的
   Bundle 切片；也可以由一个 Worker 拿 A+B 的合并 Bundle。
5. Worker 返回结果、产物引用、memory candidates；Controller 合并进 C 的记忆。
6. A/B 不被静默修改；如果 C 发现 A/B 需要修正，生成 `memory_proposal`，由 A/B 的
   owner 或人工在 Memory Inspector 确认。

这不是“让 C 直接读 A/B”，也不是“把 A/B 合并成一个新会话”；C 是一个带谱系边的新
Conversation。

### 5. 检索顺序与预算

1. Pinned / 必选：用户明确要求、决策、约束、开放问题。
2. 图邻居：`derived_from` / `related_to` / `supersedes` 的摘要。
3. 候选检索：关键词 + 向量 + 时间衰减 + importance。
4. 预算裁剪：先摘要，再原文；超出预算只留引用/摘要（inline & spill）。
5. 权限/脱敏：Conversation 可见性、渠道受众、字段级 redaction。

检索分数可以参考 Generative Agents 的 `relevance + recency + importance`；但它只是
Bundle 的一个来源，不是记忆本身。不要把“向量库”误当成“记忆架构”。

### 6. Router 的“薄”与“厚”

**薄在执行**：没有 shell、没有仓库写权限、没有 merge；不直接跑任务。

**厚在判断**：

- 判断这句话是回答、路由、组合还是分派；
- 判断哪个 Conversation 相关、哪个渠道的受众能看什么；
- 判断是否需要新建 Conversation / Worker / Ticket；
- 判断输出如何压缩、脱敏、适配渠道；
- 维护全局承诺和跨会话目录。

Router 的只读工具应当只有：

- `conversation.list` / `conversation.summarize` / `conversation.read`（权限 + 预算）；
- `conversation.create` / `conversation.link`；
- `worker.status`；
- `channel.reply`。

写操作通过 `worker.spawn` / `worker.steer` 交给 Conversation Controller，Router 不直接
写 Conversation 记忆。

### 7. 信息披露策略

Router 必须知道“什么话对什么人说”：

- Console 内部会话、GitHub 公开 PR、学院反馈来源的受众不同；
- Worker 的原始推理、工具调用、凭据、其他会话内容默认不输出；
- 输出前按渠道做格式化和 redaction；
- 跨会话引用必须带来源和权限；不能把 A 的私密内容拼进 GitHub 回复。

这是 Router 存在的重要理由之一；如果只是转发，披露策略就会散落在各个渠道里。

### 8. 人工修正记忆

Persistent Conversation 一定会有“记错了/记旧了/该忘了”的情况。控制面必须提供：

- **Memory Inspector**：按 Conversation 查看/编辑/置顶/删除记忆块；
  查看来源消息、版本 diff、谁在什么时候改了什么。
- **split / merge / fork**：会话跑偏时拆分；重复会话合并；从某条消息 fork。
- **redact / forget**：删除敏感内容，保留审计事件，不保留原文。
- **rebuild summary**：人工修正后重新生成摘要。
- **steer running workers**：通知正在运行的 Worker“上下文已修正”；不能热改已发送的
  模型上下文，只能让 Worker 在下一步使用新 Bundle。

所有写入走 `memory_versions`（block_id、version、before、after、actor、reason、时间）。
Worker 可以提交 `memory_candidates`，但不能直接写长期记忆；Conversation Controller
按策略提交，人工可覆盖。

### 9. 写入策略

默认只写：

- 用户确认的决策/偏好/约束；
- 可复用的事实、开放问题；
- 人工修正/驳回理由；
- Worker 结果中值得复用的摘要（不是完整 transcript）。

不默认写：每条消息、每个工具调用、每次推理。长期记忆要“少而准”，否则检索会被噪音
淹没。可以周期性做 reflection/consolidation，但必须保留来源和版本。

## Alternatives considered

### A. 严格树状组合

优点：谱系清晰、权限继承简单。缺点：跨分支问题难表达；父节点成为瓶颈；容易复制和
重复。适合“项目/子项目”的强包含关系，不适合所有跨会话问题。

### B. 全局公共池

优点：检索简单。缺点：隐私/权限难；上下文稀释；来源和版本容易丢；容易把不相关会话
拼进 Worker。适合只读的公共知识库，不适合作为默认记忆。

### C. 哑转发 Router

优点：实现简单。缺点：跨渠道连续性消失；披露策略散落；Router 退化成一个消息总线。
不满足 Super-agent 的“同一个 Agent”要求。

### D. 巨型中央大脑

优点：全局上下文最强。缺点：上下文爆炸、成本高、隐私边界消失、吞吐低。不可持续。

## Consequences

- 需要 `conversations`、`conversation_edges`、`context_bundles`、`memory_blocks`/
  `memory_versions` 等表；
- 需要 Context Broker/Conversation Controller 的实现和权限检查；
- Router 的提示词/工具需要严格限制，否则模型会越权读所有会话；
- 需要 Memory Inspector 和审计 UI；
- 需要为跨会话 Bundle 定义 token/延迟预算，否则一次 C=A+B 可能变成一次昂贵的全量检索。

## Open questions

- C 的默认权限：只读 A/B 摘要，还是可以读全文？建议默认摘要 + 显式授权全文。
- Bundle 的默认 token 预算和检索 top-k。
- Memory 的 TTL/归档策略；哪些内容必须人工确认。
- Router 目录的更新频率：每次消息、每个 Worker 结果，还是定期摘要。
- Conversation 的默认粒度（thread/ticket/project）和自动 split/merge 的触发条件。

## References

- [Anthropic: How we built our multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system)
- [OpenAI Agents SDK: Sessions](https://openai.github.io/openai-agents-python/sessions/)
- [LangGraph: Checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers)
- [Letta: Memory overview](https://docs.letta.com/guides/agents/memory)
- [Generative Agents (Park et al.)](https://arxiv.org/abs/2304.03442)
- [Blackboard Architecture for LLM Multi-Agent Systems](https://arxiv.org/abs/2507.01701)
