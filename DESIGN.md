# Skein 2.0 重建设计：回到 Super Agent 架构

> 状态：**定稿 v1.0**（2026-12-23，用户确认）。位置：`rebuild/DESIGN.md`。配套流程图：`rebuild/docs/architecture-map.html`。
> 设计依据：Super Agent 原文《Super-agent 设计探索：迈向更自主的 Agent 系统》（五个模块、四个特征）、
> 本项目此前全部需求/反馈与实验记录（见 §13）。旧仓库代码只作参考，不复制旧实现；重建完成后用
> `rebuild/` 的内容整体覆盖旧代码。
>
> 2026-12-23 修订（按用户反馈）：把“会话”拆成三层——**对话**（用户 ↔ Router）、**项目会话**
> （Router ↔ Workers，例：用户说“改一个项目”，Router 路由到一个项目会话，里面可以有多个 Worker
> 执行不同工作项）、**Worker Session**（单个工作项的员工执行会话）；记忆可见域至少分为
> **全局记忆** 与 **会话记忆（项目会话）**，默认单用户多渠道入口，暂无权限级划分（见 §2、§4.9）。
>
> 2026-12-23 再修订：对话 ↔ 项目会话为**多对多**（一个项目会话可挂多个对话，一个对话也可挂多个
> 项目会话——Router 层就是为了让用户同时操控多个会话）；补充**及时上报与主动反馈**（§4.2.3）：
> Worker 及时向 Router 上报方案/进度/疑虑/阻塞，Router 主动把需要人决定或验收的事项推给合适的
> 对话/入口，其余保持安静——解决“人的注意力无法同时处理多个会话”的问题。
>
> 2026-12-23 架构自评优化（§0.1）：按 C4/arc42、ATAM 场景、DDD、事件驱动成熟模式与 SRE/安全实践
> 做了一轮自我批判：删掉无用的列和冗余的 driver.deliver，补上定时 Pulse（主动唤醒）、排队 steer
> （全双工不漏指令）、并发上限与 queued 状态、scope/验证硬门禁、记忆 pinned/去重/注入预算、路由优先级
> 与歧义处理、事件↔消息投影一致性；新增质量属性场景（§11.4）与 12 个关键 case 推演（§11.5）。

---

## 0. 一句话与设计原则

**Skein 是一个自托管的 Super Agent 控制面：一个持续在线的 Router 承接人的交互、事件的接入与任务的
分派；隔离的 Worker 在各自的工作区里执行；所有计划与交付都停在人的验收前，Skein 从不合入。**

原则（来自原文与本项目历史约束）：

1. **一个 Router、一个循环、一本账本、一份记忆**。Router 拆分只拆内部机制，不拆成多个竞争 Agent。
2. **Session 是系统的实现细节，不是用户的认知负担**。用户面对的是连续的 Thread / 对话与工作项；
   Worker 的内部会话对用户不可见。
3. **连续、高效、主动、持久**四条性质是验收标准，五个模块（双层架构、事件驱动、面向人的交互、
   计算/状态/环境分离、Watchdog）是支撑它们的结构。
4. **人审硬闸**：方案审批、提交验收只能由已登录的人（或 Router 在方案阶段按授权）决定；机器令牌不能
   执行人审与对话；验收只记录结论，永不自动合入。
5. **部署无关、权限单点、配置有文档、测试离线**：这是仓库的硬约束（AGENTS.md / CONTRIBUTING.md），
   重建同样遵守：diff 里不出现真实域名/地址/凭据/内部主机名；权限只在 `access.py` 解释并用
   `require(...)` 逐路由声明；每个新配置键写入 `.env.example` 与 `docs/configuration.md` 且默认值保持
   原行为；测试不访问网络（外部服务用假实现）。
6. **自包含、可验证、分阶段**：每个阶段都带测试、文档和可在本地实验环境复验的真实链路。

## 0.1 架构自评与本次优化（方法论 + 发现 → 改进）

**用的思考框架**（业界成熟实践；公开生态里的架构 skill 多是把这些清单化，本次按其原则逐条自评）：

- **C4 / arc42 视图思维**：上下文与容器视图（§3 + 流程图），再用关键场景的动态视图验证（§11.5）。
- **ATAM 质量属性场景**：每个场景写清“刺激 → 响应 → 衡量”（§11.4），避免只有功能没有质量约束。
- **DDD**：统一语言与限界上下文——对话、项目会话、Work、Worker Session、记忆、事件流各自边界清晰，
  不把 “Session” 混成一个词（§2）。
- **事件驱动与分布式系统模式**：幂等消费者（`UNIQUE(source, external_id)`）、状态与事件/账本同事务、
  DLQ + 重放（failed 事件 + `retry`）、批处理与背压（批量认领、并发上限、`queued`）、
  CQRS 投影（`events` 是队列/事实流，`messages` 是对话投影）、状态机守卫（`from_states` 冲突 409）、
  副作用只在状态写入成功后发生。
- **SRE / 安全**：单写者 WAL、可恢复启动、指标/日志/健康检查；最小权限、`HUMAN_ONLY`、不可信输入、
  凭据不进上下文与日志。

**自评发现与修正**（冗余 / 缺漏 / 不合理 → 改进）：

| # | 问题 | 类型 | 修正 |
| --- | --- | --- | --- |
| 1 | `events` 与 `messages` 双写语义不清，可能漂移 | 一致性 | 明确 `events` = 队列与事实流、`messages` = 对话投影；`message`/`notice` 事件与消息**同一事务**写入，事件 payload 带 `message_id`；其他事件在对话里只体现为 Router 回复或系统摘要 |
| 2 | `subscriptions.mode` 没有第二种真实模式；`reports.needs_decision` 可由 `kind` 推导 | 冗余 | 删除 `mode`、`needs_decision` 列；`plan`/`blocker` 需要决定，`progress` 不需要 |
| 3 | `WorkerDriver.deliver` 与 `steer` 对 Driver 是同一动作 | 冗余 | Driver 协议收敛为 `start / resume / steer / release`（+ 可选 `verify`）；直通与手动的差异只在核心的 `session_inbox` |
| 4 | 对话挂多个项目会话时上下文/记忆可能爆炸或串味 | 不合理 | **焦点项目会话**规则：上下文只展开显式 `@S-…` / 当前 Work 所属 / 活跃待办所在会话；其余只列 code+title；Worker brief 只带所属 Work 的项目会话记忆 |
| 5 | 路由歧义：直通订阅 / 多挂接对话 / 新项目各走哪条 | 缺漏 | §4.2.4 路由优先级：显式 `to_router` → 订阅直通 → Router → 项目会话归属（显式 code > 挂接 > search > 新建）；拿不准先问一句 |
| 6 | 用户不在、Worker 无进展时没有事件唤醒 Router | 缺漏（主动） | 新增确定性 **Pulse**（不调模型）：每 30s 检查到期事项，入队单个 `tick` 事件触发 Router 主动反馈；冷却/去重 |
| 7 | Worker 运行中 steer / 直通消息返回 409 `worker_busy`，指令丢失 | 缺漏（全双工） | `session_inbox` 队列：steer 与直通一律 202 入队；当前 run 结束后合并为下一轮输入；等待/验收阶段保留，取消时清空 |
| 8 | 多 Worker 并发改同一仓库无约束、分支基于旧 HEAD | 缺漏 | 全局并发上限 `SKEIN_AGENT_MAX_CONCURRENT`（默认 2）；超限 Work 置 `queued` 排队、槽释放 FIFO 提升；派工时 scope 重叠提示；提交记录 `base_sha`，验收页提示旧 HEAD |
| 9 | scope 只是标签，验证失败/越界也可能被通过 | 缺漏 | 提交时计算 `scope_check`（changed_files vs allow/deny）；有效验证 = rerun 优先；approve 在 failed 或 violated 时须显式 `override:true` + note 并记账，否则 409 `gate_blocked` |
| 10 | 记忆会重复、无限增长、注入不稳定 | 不合理 | 精确去重（同 scope/scope_id/归一化内容合并）；`pinned` 必内联；注入配额与每域软上限（超出拒绝并提示 forget，不自动删）；只记长期事实/偏好/决策 |
| 11 | Watchdog 与主动反馈职责重叠 | 冗余 | 边界：Pulse + Router + todos 负责业务时长与待办（常开）；Watchdog 只管存活/异常（无进展、失败风暴、WAL、重试风暴），finding 去重后经 todo/notice 提示一次 |
| 12 | 状态字段、账本、事件三者先后关系不明 | 一致性 | 状态表 = 当前事实，`decisions` = 只增审计；状态迁移、事件入队、账本同事务；Driver 调用等外部副作用只在提交事务之后 |
| 13 | 外部输入可能带凭据或提示词注入 | 安全 | 入口/上下文/日志做秘密模式脱敏；信道文本视为数据；Router 只有只读工具无 shell；Worker 在 worktree 内，scope/验证/人审兜底；事件按来源限流（Phase 3） |
| 14 | “对话挂多个项目会话”后直通边界不清 | 缺漏 | 直通只看 `thread ↔ worker_session` 订阅，与挂接哪些项目会话无关；挂接只影响上下文、记忆与归属 |
| 15 | 启动恢复没有覆盖 queued / 排队输入 | 偏缺 | 恢复时 queued Work 保留并在槽可用时提升；`session_inbox` 未消费项保留；processing 事件回队；丢失 Worker 会话失败回流 |

**优化后的边界一句话**：对话 = 人与 Router 的连续界面；项目会话 = Router 与 Workers 的项目边界
（与对话多对多）；Worker Session = 单个 Work 的隔离执行；事件流是队列/事实，消息是对话投影；
记忆按 `global / session / work` 可见域；主动反馈由 Pulse + Router 回合 + 跨会话待办完成；所有外部
副作用在状态与账本写入之后发生。

## 1. 为什么要重建

### 1.1 现状（develop@e083a4f）

当前 `services/control/src/skein/agent/`（约 5.6k 行 Python + 2.8k 行测试）是一个**可用的最小闭环**：

- 单一事件流 `events`（幂等 `(source, external_id)`）与单一 Router 回合（一批事件 → 一个 JSON：
  `replies` + `actions`，最多两轮只读 `search/inspect/recall`）。
- work 生命周期（`open → active → waiting → review → done / cancelled`）、plan-first 方案审批与
  `request_changes`、提交验收与 `request_changes`（同一 session 同分支重交）、验证结果与复验（rerun）。
- 后台 Worker 任务与 `worker_failed` 回流、`cancel_work`、自主预算（每客户请求 ≤ 6 次自主启动）、
  启动 `recover()`、作用域记忆、决策账本、turn 账本。
- `LocalWorktreeWorkerDriver`（每会话 worktree/分支/独立 home、OS-only 环境 + `SKEIN_AGENT_ENV`
  按名透传、`SKEIN_PLAN:` 解析、verify 命令、进程树清理、跨重启状态文件）。
- 外部鉴权（`http` / `headers` / `module:` 插件）、`access.py` 单一权限矩阵、HTTP API
  `/internal/agent/*`、重建后的控制台（对话/工作项/记忆/流水/这是什么）、健康检查/指标/日志/
  备份恢复/安装脚本/CI。
- 事件永久失败升级与重试（5 次后 `failed` + 一次性 `notice` + `retry` 接口 + 指标）。
- 真实链路验收通过：W-B0196E（实现接口）、W-BFD051（真实 Router 派工、人工 `request_changes` 退回、
  同 session 重交、人工通过）。

### 1.2 对照原文五个模块的差距

| 原文模块 | 当前实现 | 差距（重建要补的） |
| --- | --- | --- |
| §2 双层架构 | Router 单循环 + 本地 worktree Worker，已具雏形 | Worker 不能直接订阅 Thread；会话层只有一条固定 `console/primary`；Router 上下文取全局最近 12 条消息而非按会话；没有会话列表/新建/切换/归档 |
| §3 事件驱动 | 有事件流与 Router 语义判断；有只读工具 | 没有 Trigger 接入层与两级过滤（程序 Fast Path + 语义 Slow Path）；没有订阅与直通（Fast Path 路由）；Inline & Spill 与链式召回只做了截断 + 三个工具；没有投机执行 |
| §4 面向人的交互 | 对话同步等待最多 120 秒，超时 503 后靠轮询取回；只有一个控制台信道 | 不是真正的全双工：用户发消息被 HTTP 请求阻塞；没有异步对话任务/停止；没有多信道（IM/GitHub 等）输出规范与适配器 |
| §5 计算、状态、环境分离 | 单进程 + SQLite + 本机 worktree；`WorkerDriver` 是可替换边界 | 没有容器 Driver、没有远程 daemon（BYOM / 环境留在原地）；worker 与执行环境仍绑定在控制面主机 |
| §6 Watchdog | 只有 `recover()` 与 health/metrics/logs | 没有独立的外部控制回路，不能发现“无进展/偏离目标/长期卡住” |

### 1.3 设计目标

重建后应同时满足：

1. **会话层完整**：三层清楚——用户 ↔ Router 的多个**对话**（可新建、命名、切换、归档，全双工异步回复，
   有自己的上下文切片与滚动摘要，控制台有对话侧栏）；Router ↔ Workers 的**项目会话** `S-XXXXXX`
   （Router 把“改一个项目”这类请求路由进去，一个项目会话下多个 Work 由多个 Worker Session 并发执行，
   与对话/入口**多对多**挂接）；Worker 的**执行会话**保持内部隔离；Worker 及时上报、Router 主动反馈
   （§4.2.3），让用户不必逐个盯会话。
2. **事件驱动完整**：外部 Trigger 统一归一化入流；程序 Fast Path 过滤噪音；Thread ↔ Worker 多对多订阅
   与直通；Router 只处理未订阅的新事件与跨任务协调。
3. **上下文可管理**：Inline & Spill + 对象 ID 引用图 + 链式召回；上下文预算下保留最新、裁剪最旧、
   长文可续读；长会话有摘要。
4. **执行面可演进**：`WorkerDriver` 边界允许本机（已实现）、容器、远程 daemon 三种实现；控制面与
   执行环境解耦；凭据不进模型上下文。
5. **长期运行可靠**：Watchdog 外部控制回路；失败升级与重试；恢复；可观测。
6. **不丢已有能力**：§10.3 的 parity 清单逐项在新实现中有对应测试。

## 2. 术语对齐：Thread / Conversation / Router / Worker Session

原文强调“Session 是系统的实现细节”。重建后先把词澄清：

| 词 | 本设计中的含义 | 是否面向用户 |
| --- | --- | --- |
| **Channel（信道）** | 交互来源：控制台对话、IM 话题、GitHub PR 评论、CI webhook… | 用户熟悉的环境 |
| **Trigger（触发事件）** | 信道产生的半结构化事件（消息、评论、CI 结果…），带 `source + external_id + thread_key` | 否 |
| **Thread / Conversation（对话 / 线索）** | 用户 ↔ Router 的连续消息流；也承载外部信道的连续事件（一个 IM 话题、一个 PR 评论串）。控制台里叫“对话”，有标题、摘要、归档。**一个用户可同时有多个对话，一个对话也可挂多个项目会话。** | 是 |
| **Project Session（项目会话）** | Router ↔ Workers 的协作与记忆边界，编号 `S-XXXXXX`：一个项目/持续目标对应一个项目会话；里面可以有多个 Work，每个 Work 有自己的 Worker Session 并发执行；被 Router 路由、与对话/外部入口**多对多**挂接（多个对话可指向同一会话，同一对话也可同时涉及多个项目会话） | 是（对话头部/工作项/记忆里可见） |
| **Router（路由层 / 经理）** | 唯一的常驻全局层：承接人的交互、对话与项目会话的路由、记忆、分派与协调；不执行具体任务 | 是（人只和它说话） |
| **Work（工作项）** | 人追踪的交付单元 `W-XXXXXX`：属于某个项目会话；验收、范围、是否先出方案、状态 | 是 |
| **Worker Session（员工执行会话）** | 上下文隔离的执行会话：每个 Work 同时最多一个 live；项目会话里多个 Work 就对应多个 Worker Session 并行；内部实现细节 | 否 |
| **Subscription（订阅）** | Thread ↔ Worker Session 的多对多关系，决定后续事件直通还是走 Router | 否（可在工作项里看到） |
| **Report / Plan** | Worker 向上的汇报/方案（concern / proposal / blocker / plan） | 是（待决定） |
| **Submission** | Worker 提交的可验收变更：分支、head、改动文件、验证结果、可复验 | 是 |
| **Ledger（决策账本）** | 只增不改的操作与决定记录 | 是（流水） |

一句话：**“会话”有三层，不要混成一个词**：

- **对话（Conversation / Thread）**：用户 ↔ Router。用户说“帮我改一下项目 X”，这句话发生在某个对话里；
  对话保存消息、标题、摘要、归档。用户可以同时开多个对话（比如“前端 bug 清理”“后端性能”“项目 X
  发布准备”），Router 层负责让用户同时操控它们。
- **项目会话（Project Session）**：Router ↔ Workers。Router 把这句请求**路由到一个项目会话** `S-XXXXXX`
  （没有就新建，已有就挂接）；该会话持有这个项目的目标、摘要、**会话记忆**、关联的 Works，以及并发
  执行这些 Works 的多个 Worker Session。**对话 ↔ 项目会话是多对多**：多个对话可以挂在同一个项目会话上
  （一起推进同一个项目）；同一个对话也可以同时挂多个项目会话（一句话同时涉及多个项目时）。不同入口
  （控制台、反馈、论坛自动捕捉）通过对话或直接归属进入项目会话。
- **Worker Session**：单个 Work 的员工执行会话，上下文隔离；同一个项目会话里不同 Work 由不同 Worker
  并行执行（一个 Work 同时只有一个 live Worker，不会多个 Worker 抢同一个 Work）。

这仍然不违反原文“Session 是系统实现细节”：对话和项目会话是产品对象（连续性与协作边界）；只有
Worker Session 是内部执行细节。Router 仍是一个常驻循环——项目会话不是第二个 Router，不是独立 Agent。

## 3. 目标架构总览

```
人（Client / Owner）
   │  控制台对话（Thread）· 审批 · 验收
   ▼
Console ──/internal/agent/*──▶ 对话层 Conversation / Thread（用户 ↔ Router）
                                    │  messages · title · summary · archive
                                    │  异步回复 / 增量拉取 / 全双工
外部信道（IM / GitHub / 站内反馈 / 论坛自动捕捉 / CI / webhook）
   │  适配器归一化为 Trigger（Phase 3）
   ▼
接入层 Ingress：幂等入流 ── Fast Path 程序过滤 ──▶ events（单一事件流）
                                                       │
                        ┌──────────────────────────────┴──────────────────────────────┐
                        │ 已订阅 Thread（Fast Path）                                 │ 未订阅 / 指令类
                        ▼                                                             ▼
                订阅直通：session_inbox → steer                        Router 层（单循环 · 经理）
                （多对多 Thread ↔ Worker Session）                        ├─ Context Bundle（Inline & Spill + 链式召回）
                                                                          ├─ 只读工具 search / inspect / recall
                                                                          ├─ 动作 create_session / use_session /
                                                                          │   create_work / dispatch / decide_report /
                                                                          │   steer / cancel / remember
                                                                          └─ 自主预算 + 失败升级 + 账本
                                                                                       │ 路由到项目会话
                                                                                       ▼
                                                                  项目会话 Project Session（S-XXXXXX，Router ↔ Workers）
                                                                   │  目标 · 摘要 · 会话记忆（session scope）
                                                                   │  多个 Work → 各自一个 Worker Session 并发
                                                                   ▼
                                          Work（W-XXXXXX）→ 方案闸门 → Worker Session → 提交闸门
                                                                    │ WorkerDriver 协议
                                                                    ▼
                                                        执行面：Local / Container / Remote daemon
                                                        状态：AgentStore（SQLite WAL、fresh-only）
                                                        记忆：global（全局）· session（项目会话）· work（工作项）
                                                        外部：模型网关 · 外部身份系统 · Watchdog
```

完整节点与连线见 `rebuild/docs/architecture-map.html`（可点击节点看职责）。

## 4. 分层设计

### 4.1 接入层与事件（Trigger）

**目标**：任何来源的事件以同一种形状进入唯一事件流；噪音在调用模型前被程序筛掉；已归属的事件不再
打扰 Router。

**事件信封**（`POST /internal/agent/events` 与适配器内部使用）：

```json
{
  "source": "ci | github | im | console | api | system | worker",
  "external_id": "唯一幂等 id",
  "thread_key": "同一串事件共用的线索键（默认 default；控制台对话用会话 id）",
  "thread_title": "可选，首次建 Thread 时用",
  "actor": "人类/系统标识（由鉴权身份给出，不由请求体伪造）",
  "kind": "message | trigger",
  "text": "正文",
  "payload": {}
}
```

- 幂等键 `(source, external_id)`：重放返回已有事件并标记 duplicate。
- `source='worker'` 保留给核心写入（report / submission / worker_failed），外部请求拒绝。
- 事件类型：`message`（人发的对话消息，带 thread）、`trigger`（外部信道事件，带 thread）、
  `report`、`submission`、`worker_failed`、`work_filed`、`notice`，以及内部 `tick`（Pulse 生成的定时
  提醒，不对客户显示；见 §4.3）。
- 每个事件状态 `pending → processing → done | ignored | failed`；`failed` 事件可由
  `POST /internal/agent/events/{id}/retry` 重新入队（重置 attempts、作废未处理的失败 notice）。
- **投影规则**：`events` 是队列与事实流；`messages` 是对话投影。`message`（人发消息）与 `notice`
  （系统通知）事件与对应 `messages` 行**同一事务**写入，事件 payload 带 `message_id`；Router 的回复只写
  `messages`（`role=assistant`）并记 `reply` 决策；外部 `trigger` 留在事件流，除非 Router 回复才出现
  在对话里。任何列表/上下文都以这两张表的这一约定为准，不允许只写一边。
- **入口脱敏与限流**：入库前对 `text`/`payload` 的明显秘密模式（`Bearer …`、`sk-…`、长 hex token、
  `password=` 等）做脱敏替换（保留长度提示），避免进入模型上下文、记忆与日志；按 source 的事件速率
  限制在 Phase 3 由适配器/入口执行（`SKEIN_INTAKE_RULES` 可配）。

**两级过滤（原文 3.1）**：

1. **程序层 Fast Path**（确定性、调用模型前）：按来源/群组/白名单/关键词的配置化准入，动作三选一：
   `ignore`（直接忽略，仅记录） / `candidate`（交给 Router 语义判断） / `process`（作为明显工作请求，
   直接进入 Router 的 create_work 语境） 。默认：控制台与人发的 `message` 一律处理；外部来源默认
   `candidate`；配置为空时保持“全部交给 Router 判断”的旧行为。配置键见 §8（默认关闭/中性）。
2. **语义层 Slow Path**：Router 在同一个回合内判断 Trigger 是否需要行动：需要则 `create_work` /
   `dispatch_work` / `steer_worker` / `remember`，不需要则保持安静（事件标记 `ignored`，决策账本记
   `ignore` 理由）。不新增独立的过滤 Agent。

**接入边界**：外部适配器（IM / GitHub / CI webhook / 站内反馈按钮 / 论坛自动捕捉，Phase 3）是控制面
之外的小程序，用机器令牌调用 `/internal/agent/events`；核心不内置任何厂商域名、字段或协议；适配器的
回复通过拉取会话消息（`GET /internal/agent/threads/{id}/messages?after=`）或可选回调实现，核心保持
信道无关。

**默认单用户、多渠道入口**：当前默认一个用户在用一个 Skein 实例，只是可能从不同入口进来——控制台
对话、产品内的反馈功能、自动捕捉的论坛帖子、CI/监控事件等。入口只影响 Channel/source 与回复格式，
共享同一份全局记忆与同一套项目会话；暂不做按入口/按用户的记忆权限隔离（身份认证仍保留外部鉴权与
角色矩阵，作为运维与未来多用户的基础）。反馈与自动捕捉到的消息由 Router 判断归属：归到已有项目会话
（可多对多挂接），或新建项目会话/保持未归属；需要人回应时按 §4.2.3 主动反馈。

### 4.2 会话层：对话（人 ↔ Router）与项目会话（Router ↔ Workers）

**目标**：用户面对的是连续、可切换的多个对话；Router 把讨论/请求路由到对应的项目会话；一个项目
会话里可以有多个 Work，由多个 Worker Session 并发执行；上下文跨消息、跨对话、跨入口连续；交互全双工。

#### 4.2.1 对话（Conversation / Thread，人 ↔ Router）

**模型**：

- `threads`：`id`、`channel`（`console` / `feedback` / 外部来源名）、`external_key`、`title`、
  `summary`、`summary_upto_message_id`、`archived_at`、`created_at`、`updated_at`、`last_message_at`。
  `UNIQUE(channel, external_key)`。控制台新建对话 → `channel='console'`、`external_key` 为随机 key；
  反馈等入口也可建一个 thread，归属由 Router 决定。
- `messages`：`id`、`thread_id`、`role`（`user` / `assistant` / `system`）、`author`、`content`、
  `channel`、`event_id`、`created_at`。索引 `(thread_id, created_at)`、`(event_id)`。
- **对话 ↔ 项目会话多对多**：`thread_sessions(thread_id, session_id, created_at)`，
  `UNIQUE(thread_id, session_id)`；活动的挂接关系即可见性/上下文/记忆的通道。一个对话可以挂 0 个、
  1 个或多个项目会话；一个项目会话也可被多个对话挂接。
- 外部信道的 Thread 仍以 `(source, thread_key)` 标识；控制台对话、IM 话题、PR 评论串都是 Thread。
- Router 按对话里的请求/事件做路由：`use_session` 把当前对话挂接到已有项目会话（可挂多个，不替换原有
  挂接；显式 `detach` 才解除）；`create_session` 新建项目会话并挂接；也可以先不挂接（闲聊/探索）。

**会话管理 API**（详见 §6）：

- 列表：`GET /internal/agent/threads?limit=&include_archived=` → 标题、消息数、最后活跃时间、是否归档。
- 新建：`POST /internal/agent/threads` `{title?}` → `{thread}`（自动生成标题：首条用户消息前 40 字）。
- 重命名/归档：`PATCH /internal/agent/threads/{id}` `{title?, archived?}`。
- 消息：`GET /internal/agent/threads/{id}/messages?limit=&after=&before=`（分页，返回 `pending_events`
  或由 `GET /threads/{id}` 给当前待回复状态）。
- 发消息：`POST /internal/agent/threads/{id}/messages` `{text}` → **202** `{event_id, message_id}`，
  立即返回；Router 在下一回合处理，回复作为 `assistant` 消息落到同一 Thread。
- 兼容：`POST /internal/agent/chat` `{message, thread_key?}` 保留为“等待回复”的便捷接口，最多等待
  可配置的短超时（默认 30 秒；超时返回 202/事件状态并继续在后台处理，不再返回 503 错误）。

**全双工交互（原文 4.1）**：

- 发送不被等待阻塞：HTTP 接受消息即返回；Router 循环异步处理。连续多条用户消息在同一 Thread 且尚未
  被认领时，按批处理合并进同一个 Router 回合（与原文批处理一致）。
- 控制台显示“已发送 / Router 处理中 / 已回复”状态：发送后乐观显示用户消息；轮询 `after=<last_id>`
  增量取回复；标签页隐藏时暂停轮询。控制台新建对话后自动选中；侧栏按 `last_message_at` 排序。
- 停止：Router 回合本身是短交互，不提供“停止 Router 回合”；对 Worker 的停止走 `cancel_work`
  或 `steer_worker`。若某次回复超时未到，界面保持“处理中”并可刷新，不会丢消息。
- 系统通知（`notice`，如自主预算耗尽、事件永久失败、Watchdog 发现）作为 `system` 消息出现在
  所属 Thread 并进入账本。

#### 4.2.2 项目会话（Project Session，Router ↔ Workers）

**模型**：

- `project_sessions`：`id`、`code`（`S-XXXXXX`）、`title`、`goal`、`summary`、`status`
  （`active` / `archived`）、`created_at`、`updated_at`、`last_active_at`。
- 一个项目会话包含：多个 Work（`works.session_id`，必填）、这些 Work 各自的 Worker Session（每 Work
  同时最多一个 live）、关联的对话/外部线索（经 `thread_sessions` 多对多挂接）、订阅
  （`subscriptions`）、以及**会话记忆**（`memories.scope = 'session'`）。
- **路由规则（例：用户说“改一下项目 X”）**：
  1. 用户在某个对话里说这句话；Router 判断它属于哪个项目/持续目标：能匹配已有项目会话就
     `use_session`（把当前对话**挂接**过去；对话与项目会话是多对多，不解除它与别的项目会话的挂接），
     否则 `create_session(title, goal)` 新建一个 `S-XXXXXX` 并挂接。
  2. 一句话同时涉及多个项目时，Router 可以把当前对话同时挂到多个项目会话，并分别 `create_work`
     / 回复；多个项目会话之间互不干扰，各自有独立记忆与 Work 列表。
  3. Router 在项目会话内 `create_work(session=S-…)` 或 `dispatch_work`；每个 Work 有独立的 Worker
     Session 去执行（可并行多个）；也可以只有对话/调研而暂时不建 Work。
  4. 之后同一项目的另一个对话、反馈入口或论坛捕捉事件，经 Router（或显式 `session` 参数）挂接到
     同一个项目会话，共享它的目标、摘要与记忆；不会因为换了对话就丢上下文。挂接解除（detach）只影响
     该对话的可见范围，项目会话、Works 与记忆保留。
- **不是第二个 Router**：项目会话是工作、记忆与路由的边界；认领事件、调用模型、做决定、记账的仍是
  同一个 Router 循环（单记忆/单账本）。多个 Worker 之间不直接对话；跨 Work 的协调由 Router 在项目
  会话内中转。
- **可见性**：对话头部显示挂接的项目会话标签（可多个，`S-…` 标题，可点击看会话摘要/Works/记忆，
  也可添加/解除挂接）；工作项列表可按项目会话筛选；记忆页按 `global / session / work` 作用域管理。
- 生命周期：`active → archived`（归档后不再接收自动路由与 Worker，仍可读；人工可恢复）。项目会话
  的 `summary` 由 Router 维护性摘要更新（与对话滚动摘要同一机制），它的显式记忆见 §4.9。

**按对话/项目会话的上下文（与 4.6 配合）**：

- Router 的上下文 Bundle 中 `messages` 取**当前批次事件所在 Thread** 的最近 N 条（默认 12，可配置）
  而不是全局最近 12 条；Thread 的 `summary` 覆盖的消息用摘要代替；其他 Thread 只能经 `search` /
  `inspect` / `recall` 按需召回（链式召回）。
- 若当前 Thread 或事件属于某个项目会话，Bundle 还带入该会话的 `title/goal/summary`、该会话下最近的
  Works 与会话记忆（`scope='session'`）；项目会话的上下文与单个对话的上下文相互独立但通过 `session_id`
  关联。
- **滚动摘要**：当一个 Thread 的消息超过阈值（默认 30 条）时，Router 层执行一次维护性摘要（同一
  模型客户端、同一账本记 `summarize_thread`，不是新 Agent）：生成 `summary` 并记录
  `summary_upto_message_id`；之后上下文 = 摘要 + 未覆盖的最近消息。摘要失败不影响正常回合（退回纯裁剪）。
  项目会话的 `summary` 用同一机制按会话内事件/决策更新。
- 会话与工作项：`works.session_id` 指向项目会话，`works.thread_id` 指向发起它的 Thread；对话页可看到
  本对话/项目会话创建的工作项并可跳转；工作项详情可跳回发起对话与项目会话。

#### 4.2.3 及时上报与主动反馈（Worker → Router → 对话）

原文：Worker 不直接对人类说话，而是向 Router 汇报状态与结论，由 Router 统一向用户回复；“主动”指
系统持续观察并推进值得处理的事项，不需要介入时保持安静——目的正是把人的注意力从“逐个盯会话”解
放出来，让用户在多个对话/项目会话之间只需处理被主动推上来的决策与验收。

- **Worker 及时上报**：Worker 运行中不只交最终提交，还通过 `worker_report` 及时上报：
  `plan`（方案，plan-first）、`progress`（关键阶段完成/有实质进展）、`concern`（疑虑/风险）、
  `proposal`（提议）、`blocker`（阻塞/需要决定）。上报写入 `reports` 与账本并发 `report` 事件给
  Router；`progress` 不要求立即决定，`plan/blocker/proposal` 需要 Router 或人处理。
- **Router 主动反馈**：Router 每个回合（以及有事件被认领时）除了回复当前批次，还扫描：新增的
  report、等待决定的 plan、待验收的 submission、`worker_failed`、长时间无进展的 Work、notice
  （预算耗尽/事件失败）、Watchdog finding。Router 判断“客户现在需要知道/决定什么”，在**相关对话**
  里主动发一条简洁回复（带项目会话 `S-…`、工作项 `W-…`、下一步或需要的决定）；与客户无关的中间
  进度只记入台账（工作项时间线/流水），保持安静、不刷屏。
- **跨对话的待办汇总**：用户同时操控多个对话/项目会话时，Router 把需要客户处理的事项（待决定上报、
  待验收提交、阻塞、失败）汇总为控制台“待办/待决定”角标与单一摘要列表（按用户聚合，跨会话），
  每条指向 `S-…`/`W-…` 并深链到对应对话；用户不必逐个打开会话寻找哪里需要自己。
- **主动但不打扰**：默认只有“需要决策 / 验收 / 失败 / 明确请求”才产生面向客户的消息；IM 等信道
  沿用 ≤100 词低打扰规范；同一事项不重复催促（用 decisions 幂等/去重，处理完自动从未结待办消失）；
  项目会话挂接多个对话时，同一反馈只发给最相关的对话（或待办列表），避免每个对话都刷一遍。
- **入口一致**：控制台对话、反馈功能、论坛捕捉入口收到的是同一份 Router 主动反馈；外部入口由适配器
  把对应对话的新 `assistant` 消息或待办变化投递出去。

**订阅与直通（原文 3.2，Phase 2）**：

- 表 `subscriptions(id, thread_id, session_id, status, created_at, updated_at)`（只表达直通订阅，无 mode），
  活跃订阅 `UNIQUE(thread_id, session_id)`；一个 Worker 可订阅多个 Thread，一个 Thread 可被多个
  Worker 订阅（多对多）。
- 触发规则：
  - 未订阅的 Thread 事件 → `pending`，由 Router 认领（Slow Path）。
  - 已订阅 Thread 的新事件（`trigger` 或 `message`）→ 程序直接投递给订阅它的活跃 Worker
    （写 `session_inbox` 排队；空闲时启动下一轮 `driver.steer`），并写入账本 `direct_through`，
    事件状态 `done`；
    Router 不需要为它开回合（但仍能通过上下文/工具看到，保持全局可知）。
  - 人的显式“对 Router 说”标记（例如控制台输入框的 `to_router: true` 或 `/router` 前缀）总是走
    Router，不被直通；对已被直通的 Thread 里 Router 的余下职责是：接收 Worker 上报、回复验收结论、
    跨任务协调。
  - 直通事件若超出 Worker 当前任务范围，Worker 可上报或由 Router 取消订阅并重新分派。
- 订阅生命周期：`dispatch_work` 时默认把该 Worker 订阅到工作项来源 Thread；提交/释放/取消时释放订阅；
  Router 动作 `subscribe` / `unsubscribe` 供显式管理（或由 `steer_worker`/`cancel_work` 隐含）。
- 多 Worker 冲突：同一个 PR/话题 Thread 下的新事件同时送到所有订阅 Worker（各自收到同一文本），
  它们各自汇报给 Router，由 Router 协调（避免点对点通信）。

#### 4.2.4 事件路由优先级与歧义处理

对每个新事件按以下顺序决定谁处理（结果写 `decisions`，便于审计）：

1. **显式标记**：控制台/适配器把消息标为 `to_router: true`（或 `/router` 前缀）→ 始终交给 Router，
   不走订阅直通。
2. **订阅直通（Fast Path）**：该 Thread 上有活跃订阅（至少一个 live Worker Session 订阅了它）且事件是
   follow-up 类型（`trigger` 或普通对话消息）→ 投递到所有订阅 Worker 的 `session_inbox`（运行中排队，
   空闲则启动下一轮）；事件 `done`，账本记 `direct_through`。**订阅只由 Work 来源 Thread 或外部 topic
   建立，与对话挂接了哪些项目会话无关**——项目会话不改变事件去向。
3. **Router（Slow Path）**：其余事件（未订阅、`notice`、`report`/`submission`/`worker_failed`、
   explicit `to_router`、对话第一条消息等）进入 Router 批次。
4. **项目会话归属**（Router 内部）：显式出现的 `S-XXXXXX` 代码优先 → 当前对话挂接的项目会话（若只有
   一个）→ 用 `search`/`inspect` 按标题/目标/Works/记忆匹配已有项目会话 → 确属项目工作且都没有时
   `create_session`；对话挂了多个项目会话且内容无法判断时，Router 先问一句（不建 Work）；内容明显指向
   多个项目时分别挂接/建 Work。
5. **经济学**：同一事件只会被一个层级处理（直通就不再让 Router 为它开回合；Router 仍能在上下文/工具
   中看到它）；拿不准时宁可问一句或只记待办，不猜着建项。

**Project Session 匹配/合并**：Router 自动匹配（显式 code > 挂接 > search）；人工可在控制台/HTTP 改名、
归档、挂接/解除对话；会话合并/拆分放 Phase 2（迁移 Works、`thread_sessions`、memories、summary 并在
账本记 `session_merged`）。

### 4.3 Router 层

**一个常驻 Router 循环**（保持历史反馈：单循环、单记忆、单账本，不拆多个 Agent）：

1. **认领**：每次取最多 8 条 `pending` 且到期的未订阅事件（先到先得、含重试 backoff 字段）。
2. **上下文**：`build_router_context` 组装有界 Bundle：
   - `events`：本批事件（含 id、source、type、thread_id、actor、text 截断、payload 截断、created_at）；
   - `threads`/`messages`：本批涉及的 Thread 摘要 + 最近消息（按 Thread）；
   - `works`：最近/未完成的工作项（最新优先；超预算先丢最旧的）；
   - `sessions`：当前对话挂接的项目会话（code/title 全列；**焦点项目会话**展开 goal/summary/最近 Works/
     会话记忆——焦点 = 消息显式 `@S-…`、当前 Work 所属、或存在待办/待决定的挂接会话；最多展开 3 个，
     其余只列摘要）；以及最近活跃项目会话列表（code/title）；
   - `open_reports`：待决定的方案/汇报；
   - `memories`：当前可见的最近记忆（global + 当前项目会话 + 当前工作项的 work 记忆）；
   - `recent_decisions`：最近决策摘要；
   - `budget`、`truncated`、`refs`（链式召回的 ID 清单）。
   总字符预算默认 12k（`DEFAULT_MAX_CHARS`），超预算按确定性顺序裁剪并标记 `truncated`。
3. **模型回合**：给出一个 JSON object：`{"replies": [...], "actions": [...]}`。
   - 空回复重试一次；非 JSON 散文修复一次（明确要求只返回 JSON）；仍失败则 `fail_turn`：
     事件回 `pending`，指数退避（2^attempts，上限 60s）。
   - 失败达到 5 次（`MAX_EVENT_ATTEMPTS`）：事件置 `failed`，写入 `event_failed` 决策，发一次性
     `notice` 请 Router 向客户解释；`notice` 本身永久重试，避免通知风暴；`retry` 接口恢复事件。
   - 只读工具轮：模型可以先只发 `search` / `inspect` / `recall`（最多 2 轮、每轮最多 4 个），结果
     回填后再次调用模型；超过轮数的只读工具调用以 `read_round_limit` 拒绝。工具调用与结果都记账。
4. **动作**：`create_session`（title、goal，返回 `S-…` 并挂接当前对话）、`use_session`（把当前对话/
   事件挂接到已有项目会话）、`create_work`（可带 `session`、`dispatch`、`plan_first`、`acceptance`、
   `scope`；缺省继承当前对话的项目会话，没有则自动建一个）、`dispatch_work`、`decide_report`
   （approve / request_changes / reject，仅方案/汇报）、`steer_worker`、`cancel_work`、`remember`
   （可带 `scope=global|session|work` 与 `scope_id`，`session` 可用 `S-…`）。动作在
   `apply_router_action` 统一执行、统一记账；
   单个动作失败写 `ok:false` 并回报给模型（下一轮可自行修正）。
5. **回复与账本**：`replies` 按 event_id 写 `messages(role=assistant)` 并记 `reply` 决策；未知事件/
   空回复记错误。所有 turn 写 `turns`（模型、token、状态、错误）。Router 的回复不限于被 @：每回合
   也根据待决定上报、待验收提交、阻塞与失败，按 §4.2.3 主动向相关对话发消息/更新待办。
6. **回复规范（原文 4.2）**：系统提示带信道规范：控制台简洁、结论先行、给出工作项编号与下一步；
   外部 IM 信道 ≤ 100 词且低打扰；GitHub/邮件等异步信道结构化（背景、改动、验证）。回复格式由
   Thread 的 `channel` 决定，核心不调厂商 API。
7. **自主预算**：一个客户请求（消息、直接建项或被 Router 采纳的 Trigger）最多支付 6 次 Router
   自主启动（建单并派工、派工、方案批准/request_changes、steer 各计一次）；用尽后以
   `autonomy_budget_exhausted` 拒绝并发出一次性 `notice`，直到客户再次发言；人的直接决定不受限。
8. **恢复**：启动 `recover()` 把崩溃时 `processing` 的回合事件退回队列，把丢失的活跃会话标记失败、
   工作项回 `open`，并通知 Router；`queued` 的工作项保留并在槽可用时提升；`session_inbox` 未消费项
   保留；`processing` 的 turn 标 failed。
9. **定时 Pulse（确定性调度，不调用模型）**：受 `TaskSupervisor` 托管的后台循环，每
   `SKEIN_PULSE_INTERVAL`（默认 30s）检查：待决定的方案/上报、待验收提交超过阈值未处理、活跃 Worker
   长时间没有 `progress`、失败事件 / `worker_failed` 积压、`queued` Work 与可用槽位、应关闭的会话。
   有可报告事项且当前没有未处理的 `tick` 时，入队**一个** `tick` 事件（source=`system`，payload 为
   到期摘要；同一事项在 `SKEIN_FEEDBACK_COOLDOWN` 内不重复，去重键=事项 id）。Router 像普通批次一样
   处理 `tick`，只在判定需要客户处理时按 §4.2.3 主动反馈，否则保持安静并只记待办。Pulse 失败只记日志，
   下一个周期重试，不影响主循环。

**路由（谁处理事件）**：见 §4.2.4；实现顺序：`ingest` 落库事件 → 若匹配活跃直通订阅则
`route_direct`（入 `session_inbox` + 记账 + 标记 done），否则留 `pending` 等 Router 批量认领。

### 4.4 Work 与 Worker 层

与当前实现保持一致并保留以下已验证行为：

- **Work**：`W-XXXXXX`、所属项目会话 `session_id`（必填）、来源 Thread `thread_id`、标题、摘要、
  验收列表（≤20 条/每条 ≤500 字）、scope（allow/deny 路径模式）、`plan_first`、状态
  `open → queued → active → waiting → review → done / cancelled`（`queued` = 派工已受理但并发槽已满，
  尚无 Worker Session；槽释放后 FIFO 提升为 `active`；可取消）。
- **Worker Session**：每个 Work 最多一个 live（`active/waiting/submitted`），状态到 `released` /
  `failed` 结束；同一 session 贯穿方案、修订、实施、重交（不换人）。
- **来源**：`dispatch_work` 时创建或复用；`plan-first` 先由 Worker 产出 `kind='plan'` 的 Report
  （带 `proposal` JSON：分析、步骤、文件、风险、验证），工作与会话进入 `waiting`；批准后
  `driver.resume(..., decision="approve")` 实施；`request_changes`（必填 note）→ Report `revising`、
  工作与会话回 `active`、同一 Worker 重新出方案；`reject` 取消工作并释放。Worker 在运行中还会及时
  提交 `progress` / `concern` / `proposal` / `blocker` 上报（`core.worker_report`），进入待办与
  Router 主动反馈（§4.2.3）；`plan` 与 `blocker` 需要决定，`progress` 仅记录与轻量提示。
- **提交**：Worker 实现后由 `worker_submit` 落库（分支、head、改动文件、验证结果、摘要、`base_sha`、
  `scope_check`），会话置 `submitted`、工作置 `review`，发 `submission` 事件给 Router 告知客户。
- **验收**：人（`work.review`，HUMAN_ONLY）决定：`approve` → `done` 并释放 worktree（分支保留，**不合入**）；
  `reject` → 取消；`request_changes`（必填 note）→ submission `revising`、工作/会话回 `active`、
  同一 Worker 被 `steer` 按 note 在同一分支重交。
- **范围与验证门禁**：提交前在 worktree 运行 `SKEIN_AGENT_VERIFY`，记录 state/command/exit_code/log_tail；
  同时核心对 `changed_files` 按 Work 的 scope（allow/deny glob）计算
  `scope_check = {state: passed|violated|skipped, violations: [...]}`；两者随提交保存。验收人可触发
  `POST /works/{ref}/verify` 重新验证（`work.operate`），新结果存 `verification.rerun`（含 actor/time）
  并记 `verify` 决策，不覆盖原报告；Driver 未实现 `verify` 时返回 503 `worker_verify_not_supported`。
  **门禁规则**：有效验证 = 有 rerun 用最新 rerun，否则原验证；`approve` 默认要求有效验证为 `passed`
  （`skipped` 仅警告）且 scope 为 `passed`（无 scope 规则时 `skipped` 放行）；若有效验证为 `failed` 或
  scope 为 `violated`，必须显式 `override: true` 且带 note，账本记 `gate_overrides`，否则 409
  `gate_blocked`。Router 在验收前主动提示这些风险（§4.2.3）。
- **后台运行**：dispatch / 方案决定 / 退回 / steer 启动受追踪的 asyncio 任务，不阻塞 Router；
  异常 → 关闭该会话 open 上报 → session `failed` → 工作回 `open` → `worker_failed` 事件带连续失败
  次数；`cancel_work` 先置状态再取消（不计失败）；关闭时取消并等待在飞任务、释放 worktree。
- **并发容量与排队**：全局并发 Worker 上限 `SKEIN_AGENT_MAX_CONCURRENT`（默认 2；1=串行）。
  `dispatch_work` 在已满时不创建会话，把 Work 置 `queued`（记 `work_queued` 决策）；任何 Worker 任务
  结束后核心按 FIFO 提升最旧的 `queued` Work 进入 `active`；`cancel_work` 可取消 `queued` Work；
  `state` 暴露 `queued_works`。Router 也可选择暂不派工（保持 `open`）。
- **冲突、基线与合并**：同一项目会话里多个 Work 可以并行（各自 worktree/分支，从派工时的 `HEAD` 切出）。
  `dispatch_work` 返回与当前活跃 Work 的 scope 重叠提示（`overlap_with`，不阻断）；提交记录 `base_sha`；
  若 `base_sha` 落后于仓库当前 HEAD，验收页提示“基于旧 HEAD”，由人决定重交或手动合并。重依赖的任务由
  Router 用 scope/顺序自行串行化（`depends_on` 可放 Phase 2）。
- **排队输入（full-duplex steer）**：`steer_worker` 与直通 `deliver` 不再以 `worker_busy` 失败——
  写入 `session_inbox(session_id, text, source_event_id, kind, created_at, delivered_at)` 并返回 202；
  当前 run 结束后，若会话仍 `active` 且 inbox 有未消费项，核心把它们合并为下一轮输入调用
  `driver.steer(...)`；`waiting`/`submitted` 时保留在 inbox，恢复/重交/决策后再送达；取消或释放会话时
  清空未消费项并记 `inbox_dropped`。`cancel_work` 仍是硬停止。
- **WorkerDriver 协议**（`agent/worker.py`）：

  ```python
  class WorkerDriver(Protocol):
      async def start(self, session, work) -> None: ...
      async def resume(self, session, work, report, decision, note) -> None: ...
      async def steer(self, session, work, text) -> None: ...     # 任何后续指令（手动 steer / 直通都走这里）
      async def release(self, session, work, reason) -> None: ...
      async def verify(self, session, work) -> dict: ...          # 可选：待验收时复验
  ```

  回调仍只有 `core.worker_report(...)` 与 `core.worker_submit(...)`；Driver 不直接写数据库，也不做
  并发调度（并发、排队与 inbox 都在核心）。
- **Worker 隔离**：每个 Worker 有独立上下文/提示词/工作目录；不直接与人类交互；所有对外回复经 Router。
  Worker 可以在内部使用 subagent / 团队，这对 Router 透明（不改变核心）。Worker 的任务 brief 带上
  所属 Work 的验收/scope 与**所属项目会话的记忆**（`scope='session'` 的有界摘要，见 §4.9），使同一项目
  会话里的不同 Worker 遵守相同的项目约束；Worker 自己不写记忆，只向上汇报，由 Router 决定是否记住。

### 4.5 执行面：计算、状态与环境的分离（原文 §5，分阶段）

- **状态**：仍在 `AgentStore`（SQLite WAL、单写者、短 `BEGIN IMMEDIATE`），重建后 schema 从
  `SCHEMA_VERSION = 1` 起（fresh-only，异版本库拒绝）。表结构见 §5。
- **计算**：Router 循环与 Worker 驱动在控制面进程内；SQLite 单写者决定单副本部署（与现状一致）。
  架构上 `WorkerDriver` 与 `AgentStore` 是边界，未来可替换。并发上限、`queued` 排队、`session_inbox`
  与 Pulse 都由核心负责，Driver 只执行单次 start/resume/steer/release/verify。
- **环境**：
  - Phase 1（重建即具备）：`LocalWorktreeWorkerDriver` —— 本机 git worktree（分支
    `agent/{code}-{sid8}`）、每 session 独立 home、OS-only 环境 + `SKEIN_AGENT_ENV` 按名透传、
    `SKEIN_PLAN:` 解析、验证、进程树终止、sidecar 状态跨重启。**是卫生隔离，不是安全沙箱**，只用于
    可信仓库。
  - Phase 3：容器 Driver（`SKEIN_AGENT_WORKER=container`）——同一协议，容器内工作区/进程/网络隔离，
    挂载仓库克隆，验证与 agent 都在容器内跑；控制面只拿结果与 diff 摘要。
  - Phase 3/4：远程 daemon Driver —— 端侧无状态 daemon（出站连接、不保存会话状态、只执行命令与
    访问本地环境）+ 云端 Router/状态；节点令牌按节点签发/吊销；支持间歇在线与 BYOM；对应原文
    “环境留在原地、按需读取上下文”。Worker 与 daemon 协议不暴露控制面凭据。
- **凭据边界**：控制面令牌永不进入 Worker 进程环境或模型上下文；Worker 需要的模型/工具凭据按名透传
  （`SKEIN_AGENT_ENV`）或按 session 注入；daemon 模式由端侧环境持有本地凭据，云端只发任务文本。

### 4.6 上下文组织：Inline & Spill 与链式召回（原文 3.3）

- **对象 ID 图**：Event、Thread（对话）、Project Session（项目会话）、Message、Work、Worker Session、
  Report、Submission、Memory、Decision 都有稳定 ID；引用关系：
  - event → thread_id / project_session_id / work_id / report_id / submission_id（按 payload）
  - thread → message ids（最近）、project_session_ids（多对多 via thread_sessions）、订阅的 worker session ids
  - project session → work codes、thread ids、memory ids、worker session ids
  - work → project_session_id、worker session ids、report ids、latest submission id
  - report → work_id / worker session id；submission → work_id / worker session id
- **Inline（默认注入）**：最小信息开始 —— 摘要 + ID；紧密关联对象附 ID 与短摘要；消息附线程上下文
  摘要与最近消息；报告附 proposal 摘要；工作项附验收/scope；超出长度的文本截断为 `…` 并保留引用 ID。
- **Spill（窗口之外）**：长文本、旧消息、长 proposal、完整验证日志不内联，模型用只读工具按需取回：
  - `search`：按词搜工作项（可加状态过滤）与记忆（可选扩展搜消息/Thread 摘要）；
  - `inspect`：按 ID 取一个对象的完整视图（work/report/submission/session/event/thread），
    返回值内联下一跳 ID 与摘要；
  - `recall`：按词与作用域取记忆；返回结果同样带下一跳 ID。
  工具最多两轮、每轮最多 4 个调用；每个调用与结果都记入账本。
- **预算算法**（继承已修复的行为）：Bundle 按字符预算；裁剪顺序为最旧的 works / open_reports /
  messages / memories / recent_decisions 先丢，**保留最新工作项**；事件本身不丢（payload 截到
  600 字符并保留小键，超长文本截断）；最后 `actual_chars`、`truncated` 如实记录。
- **焦点与配额**：对话挂多个项目会话时，只有焦点项目会话（显式 `@S-…` / 当前 Work 所属 / 有待办；
  最多 3 个）展开 summary/Works/会话记忆，其余只列 `S-… + 标题`；记忆内联默认 ≤12 条（pinned 优先，
  再按最近/相关），`recall` 工具最多 10 条；Worker brief 的会话记忆 ≤10 条 / 约 1.5k 字符。
- **一致性**：Bundle 只读同一 SQLite 快照；`events` 与 `messages` 的投影规则见 §4.1（message/notice
  同事务写；Router 回复只写 messages + decisions）。
- **会话摘要**：见 §4.2；摘要与未覆盖消息一起构成当前 Thread 的上下文。

### 4.7 Watchdog 外部控制回路（原文 §6，Phase 3）

- 独立于主循环的定时任务（同一进程内受 `TaskSupervisor` 托管的 asyncio 循环即可，不要求单独进程，
  保持单副本）；默认关闭，`SKEIN_WATCHDOG=enabled` 开启。
- **与 Pulse/Router 的边界**：业务性的“到期/待办/该反馈了”由 Pulse + Router + todos 负责（常开）；
  Watchdog 只负责存活与异常（长时间无 progress 的 Worker、僵死会话、连续失败、事件重试风暴、
  数据库/WAL 异常、liveness 探测），发现写入 findings；同一 key 只提示一次，通过 todo/notice 进入
  Router 的主动反馈（§4.2.3），避免重复打扰。
- **输入（brief，脱敏、无凭据）**：核心状态（loop running、driver、pending/failed events、
  workers、open reports、works 计数）、长时间 `active` 无进展的会话、连续失败的 Worker、超过阈值
  未处理的方案/提交、最近失败事件与决策、资源/数据库大小等。
- **确定性检查**：卡住的工作项、僵尸会话、失败事件积压、连续 worker_failed、事件重试风暴、
  数据库 WAL 膨胀等 → 写入 `findings`（key 去重，`open/resolved`，可栈分析）。
- **可选模型研判**（`SKEIN_WATCHDOG_MODEL` 或复用网关，默认不启用）：对 brief 与 findings 生成
  摘要、严重度与建议；**只允许**写 finding 或 `file_work`/`note`，不能审批、不能取消、不能改权限、
  不能绕过人审。模型调用同样记 `decisions`（actor=`watchdog`）。
- **出口**：`GET /internal/agent/watchdog/brief`、`GET /internal/agent/watchdog/findings`（`read`），
  `PATCH /internal/agent/watchdog/findings/{id}` 标记解决（`work.operate`）；控制台在“流水/关于”与
  待办列表展示未解决 findings；重要 finding 可写一条 `notice`，由 Router 按 §4.2.3 主动告知客户。
- 维护者可以用自然语言问它（Phase 3 后可选：一个只读对话入口）；本阶段先保证“发现与记录”，
  不自动修改主系统配置（提示词/规则变更留人工）。

### 4.8 面向人的交互（原文 §4）

- **全双工**：见 §4.2（异步接受消息、异步回复、增量拉取、处理中状态、标签页隐藏暂停轮询）。
  Worker 的长任务本身在后台任务里跑，不阻塞 Router。
- **主动反馈与多会话注意力**：见 §4.2.3——Router 把多个对话/项目会话里需要人处理的事主动推上来，
  其余保持安静，并用跨会话待办列表集中呈现。
- **多信道规范**：Router 提示词按信道给出输出要求（控制台简洁、IM ≤100 词、异步信道结构化）；
  Thread 记录 `channel`；外部适配器按拉取/回调把 Router 回复投到对应信道。
- **控制台的交互对象是 Thread，不是 LLM Session**：用户不需要理解 Worker Session、上下文窗口或
  Token；工作项、方案、提交、记忆、流水都可点开看到背后的对象。

### 4.9 记忆（重点设计）

记忆是 Router 跨对话、跨入口保持连续性的核心。可见域至少分为**全局记忆**与**会话记忆**（绑定项目
会话），另有可选的**工作项记忆**作为细粒度补充：

| 作用域 | 绑定 | 可见范围（注入上下文 / 可被 recall） | 典型内容 |
| --- | --- | --- | --- |
| `global` 全局记忆 | 整个实例 | 所有对话、所有项目会话、所有入口（控制台 / 反馈 / 论坛捕捉…） | 用户偏好、跨项目规则（“先出方案再动手”“回复简洁”） |
| `session` 会话记忆 | 一个项目会话 `S-XXXXXX` | 仅该会话：Router 处理该会话相关事件时、该会话内所有 Work 的 Worker brief；其他会话不可见 | 项目目标、架构约束、已确认的决策、评审意见、避坑记录 |
| `work` 工作项记忆（可选） | 一个 Work `W-XXXXXX` | 仅该 Work 的 Router 上下文与 Worker brief | 单项任务的特定约束、被退回原因 |

- **可见域即边界**：`recall`、上下文组装、Worker brief 都按当前对话/项目会话/工作项过滤——会话 A 的
  记忆不会出现在会话 B 的上下文里，除非它被写成 `global`。这是上下文隔离（防串味），不是权限级隔离。
- **默认单用户、多入口**：目前默认一个用户使用一个实例，通过控制台、反馈功能、自动论坛捕捉等不同
  入口进入；这些入口共享同一份全局记忆与同一套项目会话（Router 负责归属到项目会话）。暂不做按用户/
  按入口的记忆权限级划分；表结构保留 `source`（写入来源/事件/入口）与 `created_by`，未来要加权限或
  多用户时可在不破坏现有数据的前提下叠加 owner/ACL。
- **字段**：`memories(id, scope global|session|work, scope_id, content, tags, source, created_by,
  pinned INT DEFAULT 0, created_at, updated_at)`；`scope_id` 必填（session 用 `S-…` 或 id，work 用
  `W-…` 或 id；global 为空）。
- **写入**：Router 动作 `remember`（`scope`、`scope_id`、`content`、`tags`、`pinned`）；人通过 HTTP /
  控制台记忆页新增/置顶；Router 根据 Worker 上报、验收意见、对话中明确的事实/偏好决定记到哪个域。
  `remember` / `forget` 都写入决策账本（谁、何时、来源事件）。提示词规则：只记长期有效的事实、偏好、
  约束与已确认决策；不记临时进度、不记凭据。
- **去重与上限**：同一 `scope + scope_id` 下归一化内容相同的 `remember` 视为更新（合并 tags/置顶，刷新
  `updated_at`，不新增行，账本记 `memory_updated`）；每域软上限 500 条，超出时 `remember` 返回 422
  `memory_scope_full` 并提示先 forget（不自动删除）。
- **召回与注入（可见域 + 配额）**：
  - Router 上下文内联当前可见域里的记忆，默认 ≤12 条：`pinned` 优先，再按最近/相关（global、焦点项目
    会话、当前 Work）；Worker brief 只注入**所属 Work 的项目会话记忆**（≤10 条 / 约 1.5k 字符，pinned
    优先），不注入其他会话与全局中与任务无关的条目。若对话挂了多个项目会话，默认只注入焦点项目会话
    （显式 `@S-…` / 当前 Work 所属 / 有待办）的记忆；其余会话记忆需显式提及或 `recall(scope=session,
    scope_id=…)` 才可取。
  - `recall` 工具按关键词 + 作用域检索（最多 10 条），默认范围为「global + 焦点会话 + 当前 Work」；
    返回带 ID、scope、pinned 的条目供链式展开。
- **摘要 vs 记忆**：对话摘要、项目会话摘要是系统自动压缩的临时上下文（可被重建）；`memories` 是显式
  的长期笔记（可检索、可审计、可忘记）。项目会话摘要写入 `project_sessions.summary`，不混入记忆。
- **管理**：`GET /internal/agent/memories?query=&scope=&scope_id=&pinned=`、`POST /internal/agent/memories`
  （`memory.manage`，可带 `pinned`）、`PATCH /internal/agent/memories/{id}`（改内容/置顶/标签）、
  `DELETE /internal/agent/memories/{id}`；控制台记忆页按作用域筛选（全局 / 会话 / 工作项）、置顶、忘记；
  会话详情展示该会话记忆。冲突提醒（同 scope 语义相近/矛盾）可放 Phase 2；过期时间（`expires_at`）暂不做。

### 4.10 自主预算与失败升级

- 预算与失败升级沿用当前已验证实现；新增事件按 Thread 记录预算来源（同一客户请求内跨 Thread 的
  Trigger 各自计预算，避免外部消息耗尽客户预算）。
- `notice` 事件分三类：`autonomy_budget_exhausted`、`event_failed`、`watchdog_finding`（Phase 3）；
  全部以 `system` 消息出现在对应会话并进入账本。

## 5. 数据模型（`AgentStore`，fresh-only schema v1）

重建后 schema 从 v1 重新开始（`SCHEMA_VERSION = 1`）；旧库不迁移（fresh-only，启动拒绝异版本并
提示丢弃）。所有多行写在一个短 `BEGIN IMMEDIATE` 事务；不在等待模型/Worker 时持事务。

```sql
project_sessions(
  id TEXT PK, code TEXT UNIQUE, title TEXT, goal TEXT DEFAULT '', summary TEXT DEFAULT '',
  status TEXT CHECK IN ('active','archived'), created_at REAL, updated_at REAL, last_active_at REAL
);
threads(
  id TEXT PK, channel TEXT, external_key TEXT, title TEXT DEFAULT '',
  summary TEXT DEFAULT '', summary_upto_message_id TEXT DEFAULT '',
  archived_at REAL NULL, created_at REAL, updated_at REAL, last_message_at REAL,
  UNIQUE(channel, external_key)
);
thread_sessions(                     -- 对话 ↔ 项目会话 多对多
  thread_id TEXT REFERENCES threads(id), session_id TEXT REFERENCES project_sessions(id),
  created_at REAL, UNIQUE(thread_id, session_id)
);
messages(
  id TEXT PK, thread_id TEXT REFERENCES threads(id), role TEXT CHECK IN ('user','assistant','system'),
  author TEXT DEFAULT '', content TEXT, channel TEXT DEFAULT '', event_id TEXT DEFAULT '', created_at REAL
);
events(
  id TEXT PK, source TEXT, external_id TEXT, type TEXT, thread_id TEXT REFERENCES threads(id),
  actor TEXT DEFAULT '', text TEXT DEFAULT '', payload TEXT DEFAULT '{}',
  status TEXT CHECK IN ('pending','processing','done','ignored','failed'),
  attempts INT DEFAULT 0, available_at REAL, batch_id TEXT DEFAULT '', created_at REAL, updated_at REAL,
  processed_at REAL NULL, UNIQUE(source, external_id)
);
works(
  id TEXT PK, code TEXT UNIQUE, session_id TEXT NOT NULL REFERENCES project_sessions(id),
  thread_id TEXT REFERENCES threads(id), title TEXT, summary TEXT DEFAULT '',
  status TEXT CHECK IN ('open','queued','active','waiting','review','done','cancelled'),
  acceptance TEXT DEFAULT '[]', scope TEXT DEFAULT '{}', plan_first INT DEFAULT 0,
  origin_event_id TEXT DEFAULT '', created_at REAL, updated_at REAL
);
worker_sessions(                      -- 原 sessions 表改名，避免与会话层混淆
  id TEXT PK, work_id TEXT REFERENCES works(id),
  status TEXT CHECK IN ('active','waiting','submitted','released','failed'),
  branch TEXT DEFAULT '', head_sha TEXT DEFAULT '', summary TEXT DEFAULT '', created_at REAL, updated_at REAL
);
subscriptions(
  id TEXT PK, thread_id TEXT REFERENCES threads(id),
  session_id TEXT REFERENCES worker_sessions(id),   -- 订阅到 Worker Session（不是项目会话）
  status TEXT DEFAULT 'active', created_at REAL, updated_at REAL
);
session_inbox(                        -- 排队输入：运行中的 steer / 直通 follow-up
  id TEXT PK, session_id TEXT REFERENCES worker_sessions(id), source_event_id TEXT DEFAULT '',
  kind TEXT CHECK IN ('steer','direct'), text TEXT, created_at REAL, delivered_at REAL NULL
);
reports(
  id TEXT PK, work_id TEXT REFERENCES works(id), session_id TEXT REFERENCES worker_sessions(id),
  kind TEXT CHECK IN ('plan','progress','concern','proposal','blocker'), summary TEXT,
  proposal TEXT DEFAULT '{}',
  status TEXT CHECK IN ('open','approved','rejected','revising'),
  decision TEXT DEFAULT '', decision_note TEXT DEFAULT '', decided_by TEXT DEFAULT '', decided_at REAL NULL,
  created_at REAL, updated_at REAL
);
submissions(
  id TEXT PK, work_id TEXT REFERENCES works(id), session_id TEXT REFERENCES worker_sessions(id),
  branch TEXT DEFAULT '', head_sha TEXT DEFAULT '', base_sha TEXT DEFAULT '',
  changed_files TEXT DEFAULT '[]', verification TEXT DEFAULT '{}',
  scope_check TEXT DEFAULT '{}', summary TEXT DEFAULT '',
  status TEXT CHECK IN ('pending','revising','approved','rejected'),
  reviewed_by TEXT DEFAULT '', review_note TEXT DEFAULT '', review_override INT DEFAULT 0,
  reviewed_at REAL NULL, created_at REAL, updated_at REAL
);
memories(id TEXT PK, scope TEXT CHECK IN ('global','session','work'), scope_id TEXT DEFAULT '',
  content TEXT, tags TEXT DEFAULT '[]', source TEXT DEFAULT '', created_by TEXT DEFAULT '',
  pinned INT DEFAULT 0, created_at REAL, updated_at REAL);
decisions(id TEXT PK, turn_id TEXT DEFAULT '', event_id TEXT DEFAULT '', work_id TEXT DEFAULT '',
  session_id TEXT DEFAULT '', report_id TEXT DEFAULT '', actor TEXT, action TEXT,
  args TEXT DEFAULT '{}', result TEXT DEFAULT '{}', created_at REAL);
turns(id TEXT PK, batch_id TEXT, event_ids TEXT DEFAULT '[]', model TEXT DEFAULT '',
  status TEXT DEFAULT 'running', prompt_tokens INT DEFAULT 0, completion_tokens INT DEFAULT 0,
  error TEXT DEFAULT '', created_at REAL, finished_at REAL NULL);
watchdog_findings(id TEXT PK, key TEXT UNIQUE, severity TEXT DEFAULT 'info',
  status TEXT DEFAULT 'open', summary TEXT, detail TEXT DEFAULT '{}',
  created_at REAL, updated_at REAL, resolved_at REAL NULL);        -- Phase 3
agent_meta(key TEXT PK, value TEXT);                               -- schema_version = 1
```

**不变量 / 索引**：

- 幂等事件 `UNIQUE(source, external_id)`；Thread `UNIQUE(channel, external_key)`。
- 单 live worker session / work：partial unique `worker_sessions(work_id) WHERE status IN ('active','waiting','submitted')`。
- 单 open plan / work：partial unique `reports(work_id) WHERE kind='plan' AND status='open'`。
- 单 pending submission / work：partial unique `submissions(work_id) WHERE status='pending'`。
- 活跃订阅唯一：partial unique `subscriptions(thread_id, session_id) WHERE status='active'`。
- 索引：`events(status, available_at)`、`events(thread_id, created_at)`、`messages(thread_id, created_at)`、
  `messages(event_id)`、`works(status, updated_at)`、`works(session_id, status)`、
  `thread_sessions(session_id, thread_id)`、`threads(last_message_at)`、`memories(scope, scope_id)`、
  `session_inbox(session_id, created_at)`、`decisions(work_id, created_at)`。
- 状态迁移带 `from_states` 守卫（冲突返回 409，不覆盖）。
- **事务与投影**：状态迁移、事件入队、账本记录在同一 `BEGIN IMMEDIATE` 事务；`message`/`notice` 事件与
  `messages` 投影同事务写（§4.1）；Driver 调用等外部副作用只在事务提交后发生。
- **排队输入**：`session_inbox` 未消费项（`delivered_at IS NULL`）在会话 `active` 且 Worker 空闲时取走并
  置 `delivered_at`；取消/释放时删除并记 `inbox_dropped`。

**生命周期**：

| 对象 | 状态 |
| --- | --- |
| Conversation（Thread） | active → archived（可恢复）；可挂接 0…N 个 Project Session（多对多） |
| Project Session | active → archived（可恢复） |
| Event | pending → processing → done / ignored / failed；failed → retry → pending |
| Work | open → queued（槽满等待）→ active → waiting（方案）→ review（提交）→ done / cancelled；Worker 失败回 open |
| Worker Session | active / waiting / submitted / released / failed |
| Report | open → approved / rejected / revising |
| Submission | pending → revising → pending … → approved / rejected |
| Finding（Phase 3） | open → resolved |

## 6. HTTP API 与权限

所有请求体用 `StrictModel`（未知字段 422）；领域错误映射 404（`*_not_found`）、409（冲突，如
`work_not_open`、`submission_already_resolved`、`gate_blocked`、`no_active_worker`）、422（校验）、
503（worker 未配置 / 不支持复验 / 依赖不可用）。`steer` 排队与 `queued` 是正常 200/202 语义，不再用
`worker_busy` 拒绝。全部路由逐一声明 `require(...)`。

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| GET | `/health/live`, `/health/ready` | — | 存活 / 存储可用 |
| GET | `/metrics` | — | Prometheus 计数（works/sessions/reports/submissions/events/failed_events/queued/turns/uptime） |
| GET | `/api/session` | — | 外部鉴权状态、用户、权限（未登录返回 provider/login_url/logout_url） |
| POST | `/api/session/logout` | — | 撤销上游会话并返回 logout URL |
| GET | `/internal/logs` | `read` | 近日志环（limit/level/component） |
| GET | `/internal/agent/state` | `read` | loop、driver、model、pending/failed events、workers、queued_works、open_reports、works 计数 |
| **对话层（Thread，新）** | | | |
| GET | `/internal/agent/threads` | `read` | 会话列表（标题、消息数、last_message_at、archived） |
| POST | `/internal/agent/threads` | `agent.chat`（已登录人） | 新建控制台会话 `{title?}` |
| GET | `/internal/agent/threads/{id}` | `read` | 会话详情（含 summary、pending_events、挂接的项目会话列表） |
| PATCH | `/internal/agent/threads/{id}` | `agent.chat` | 重命名 / 归档 / 恢复 |
| GET | `/internal/agent/threads/{id}/messages` | `read` | 消息分页（limit / after / before，按时间升序返回） |
| POST | `/internal/agent/threads/{id}/messages` | `agent.chat` | 发消息，**202** `{event_id, message_id}`，异步回复 |
| POST | `/internal/agent/chat` | `agent.chat` | 兼容便捷接口：发消息并最多等待 `wait` 秒（默认 30）；超时返回事件状态，不报错 |
| **项目会话（新）** | | | |
| GET | `/internal/agent/sessions` | `read` | 项目会话列表（?thread=&status=；code、标题、goal、摘要、Works 数、关联对话数、最后活跃） |
| POST | `/internal/agent/sessions` | `work.operate` | 人工新建项目会话 `{title, goal?, thread_id?}` → `S-XXXXXX`（带 thread 时同时挂接） |
| GET | `/internal/agent/sessions/{ref}` | `read` | 项目会话详情：目标、摘要、Works、关联对话列表、会话记忆 |
| PATCH | `/internal/agent/sessions/{ref}` | `work.operate` | 重命名 / 改目标 / 归档 / 恢复 |
| POST | `/internal/agent/sessions/{ref}/threads` | `work.operate` | 把对话挂接到项目会话 `{thread_id}`（多对多，幂等） |
| DELETE | `/internal/agent/sessions/{ref}/threads/{thread_id}` | `work.operate` | 解除挂接（不动项目会话、Works 与记忆） |
| GET | `/internal/agent/todos` | `read` | 跨对话待办汇总：待决定上报、待验收提交、阻塞、失败（按用户聚合，指向 `S-…`/`W-…`/对话 id） |
| **事件与账本** | | | |
| GET | `/internal/agent/events` | `read` | 最新事件（limit） |
| POST | `/internal/agent/events` | `work.file` | 事件入口（幂等；`source='worker'` 拒绝；外部 Trigger 走这里） |
| POST | `/internal/agent/events/{id}/retry` | `work.operate` | 失败事件重新入队（重置 attempts、作废旧失败 notice） |
| GET | `/internal/agent/decisions` | `read` | 最新决策或某工作项时间线（?work=） |
| **工作项与验收** | | | |
| GET | `/internal/agent/works` | `read` | 工作项（?status=&session=&limit=） |
| POST | `/internal/agent/works` | `work.file` | 直接建项（默认 plan_first=true；`session` 可指定项目会话，缺省归属当前对话的会话或自动新建） |
| GET | `/internal/agent/works/{ref}` | `read` | 详情：sessions、reports、latest_submission、decisions |
| POST | `/internal/agent/works/{ref}/dispatch` | `work.operate` | 派工（仅 open；同时建立来源 Thread 订阅；并发槽满时 200 返回 `work_status: "queued"`、`session_id: ""`） |
| POST | `/internal/agent/works/{ref}/steer` | `work.operate` | 指示 Worker：**202** 入队 `session_inbox`（运行中/等待/验收阶段排队；无活跃会话 409 `no_active_worker`） |
| POST | `/internal/agent/works/{ref}/cancel` | `work.operate` | 取消工作并停止运行（open/queued/active/waiting/review 均可；不计失败；清空未消费 inbox） |
| POST | `/internal/agent/works/{ref}/verify` | `work.operate` | 复验待验收提交（`verification.rerun`） |
| POST | `/internal/agent/works/{ref}/review` | `work.review`（已登录人） | 验收提交 approve / reject / request_changes（后两者 note 规则；有效验证 failed 或 scope violated 时 approve 必须 `override: true` + note，否则 409 `gate_blocked`） |
| GET | `/internal/agent/reports` | `read` | 待决定上报/方案 |
| POST | `/internal/agent/reports/{id}/decision` | `work.review`（已登录人） | 决定上报：approve / reject / request_changes（仅 plan） |
| **记忆** | | | |
| GET/POST | `/internal/agent/memories` | `read` / `memory.manage` | 检索（?query=&scope=global\|session\|work&scope_id=&pinned=）/ 新增（session/work 必须带 scope_id；可带 `pinned`；同域同内容去重更新） |
| PATCH | `/internal/agent/memories/{id}` | `memory.manage` | 改内容 / 置顶 / 标签 |
| DELETE | `/internal/agent/memories/{id}` | `memory.manage` | 忘记 |
| **Watchdog（Phase 3）** | | | |
| GET | `/internal/agent/watchdog/brief` | `read` | 脱敏状态快照 |
| GET | `/internal/agent/watchdog/findings` | `read` | findings 列表（open/resolved） |
| PATCH | `/internal/agent/watchdog/findings/{id}` | `work.operate` | 标记解决 |
| GET | `/console/` | — | 静态控制台（构建产物） |

**权限矩阵（`skein/access.py`，唯一解释处）**：

| 权限 | Member | Admin/Owner | 机器令牌（master） |
| --- | --- | --- | --- |
| `read` | ✓ | ✓ | ✓ |
| `work.file`（建项、事件入口） | ✓ | ✓ | ✓ |
| `work.operate`（派工/指示/取消/复验/重试/订阅/finding 解决） | | ✓ | ✓ |
| `memory.manage` | | ✓ | ✓ |
| `work.review`（方案/上报决定、提交验收） | | ✓ | 永不可（`HUMAN_ONLY`） |
| `agent.chat`（会话新建/改名/归档、发消息） | | ✓ | 永不可（`HUMAN_ONLY`） |

- 鉴权：`SKEIN_TOKEN` 是机器凭据（`/internal/*`），不是人的登录；人由外部认证器（`http` 会话校验
  API、`headers` 可信反代、`module:` 插件）解析为 `Principal`（owner/admin/member）；无内置登录/密码。
- `/api/session` 解析可选身份；`/internal/*` 需要身份；其余公开（health/metrics/console/docs）。

## 7. 控制台设计

用当前已验证的 Vue 3 + naive-ui + 新视觉令牌（靛蓝、亮/暗、可折叠侧栏、响应式）重建，围绕会话层：

| 路由 | 页面 | 内容与交互 |
| --- | --- | --- |
| `/chat`, `/chat/:threadId?` | 对话 | 左侧对话列表（新建、重命名、归档、最近活跃排序，带待办角标）；主区消息流（user/assistant/system，乐观发送 + “处理中” + 增量轮询 + 隐藏标签页暂停）；对话头部显示挂接的项目会话标签（可多个，`S-…` 标题，点击展开摘要/Works/会话记忆，可添加/解除挂接）；输入框（发送；可选“对 Router 说”标记）；右栏核心状态、待办汇总、最新工作项；新对话默认 `/chat` |
| `/works`, `/works/:ref?` | 工作项 | 状态（含排队中）与项目会话筛选、新建（验收/scope/plan_first/session）、待决定上报条（批准/退回/驳回）、详情（验收、scope、派工/指示（运行中排队提示）/取消、方案/提交卡含验证/复验/「重新验证」/scope 检查与越界文件/base_sha 旧基线提示、退回修改、会话/账本、来源对话与项目会话链接；验证失败或越界时「通过验收」需勾选 override 并写 note） |
| `/memories` | 记忆 | 按作用域筛选（全局 / 会话 / 工作项）检索、新增、置顶、忘记；会话作用域带 `S-…` 选择 |
| `/activity` | 流水 | 事件（失败事件「重试」）、决策账本、未解决 Watchdog findings（Phase 3） |
| `/about` | 这是什么 | 产品与保证（登录前可读） |

- 权限按钮按 `permissions` 隐藏，服务端仍再判一次；驾驶台空状态给下一步指引。
- 会话是用户面的对象；控制台不出现 Worker Session 管理界面（工作项详情里只展示会话轨迹/账本）。

## 8. 配置、运维与部署

**配置**（`config.py` 单入口；全部写入 `.env.example` 与 `docs/configuration.md`；默认保持原行为）：

| 组 | 键（沿用） | 新键（重建新增，默认关闭/中性） |
| --- | --- | --- |
| 核心 | `SKEIN_DB`、`SKEIN_HOST`、`SKEIN_PORT`、`SKEIN_TOKEN`、`SKEIN_CONSOLE_DIR`、`SKEIN_DOCS`、`SKEIN_LOG_FORMAT` | — |
| 鉴权 | `SKEIN_REQUIRE_AUTH`、`SKEIN_AUTH_*`（25 个） | — |
| 模型 | `SKEIN_LLM_BASE`、`SKEIN_LLM_KEY`、`SKEIN_AGENT_MODEL`、`SKEIN_LLM_MAX_TOKENS`、`SKEIN_LLM_EXTRA_BODY` | — |
| Worker | `SKEIN_AGENT_WORKER`（off/local）、`SKEIN_AGENT_REPO`、`SKEIN_AGENT_WORKTREES`、`SKEIN_AGENT_COMMAND`、`SKEIN_AGENT_VERIFY`、`SKEIN_AGENT_ENV`、`SKEIN_AGENT_TIMEOUT`、`SKEIN_AGENT_VERIFY_TIMEOUT` | `SKEIN_AGENT_MAX_CONCURRENT`（默认 2；1=串行；超限 `queued`）；`container` 驱动（Phase 3）：`SKEIN_AGENT_CONTAINER_IMAGE`、`SKEIN_AGENT_CONTAINER_*`；远程 daemon（Phase 3/4）：`SKEIN_AGENT_DAEMON_*` |
| 会话/上下文 | — | `SKEIN_CHAT_WAIT`（默认 30s，`/chat` 等待上限）、`SKEIN_THREAD_MESSAGES`（上下文内最近消息数，默认 12）、`SKEIN_THREAD_SUMMARY_AFTER`（摘要阈值，默认 30，0 关闭）、`SKEIN_MEMORY_INLINE`（上下文内联记忆条数，默认 12） |
| 主动反馈 | — | `SKEIN_PULSE_INTERVAL`（Pulse 周期，默认 30s；0 关闭 Pulse）、`SKEIN_FEEDBACK_COOLDOWN`（同一事项提醒冷却，默认 300s）、`SKEIN_WAITING_REMIND_AFTER`（待决定/待验收/无进展提醒阈值，默认 600s） |
| 事件过滤（Phase 3） | — | `SKEIN_INTAKE_RULES`（JSON：按 source 的 ignore/candidate/process 规则，默认空=全交给 Router） |
| Watchdog（Phase 3） | — | `SKEIN_WATCHDOG`（off/on，默认 off）、`SKEIN_WATCHDOG_INTERVAL`、`SKEIN_WATCHDOG_MODEL`（可选模型研判，空=仅确定性检查） |

**运维**：单进程 + 单 SQLite 文件；`/health/live`、`/health/ready`、`/metrics`（含
`skein_events_failed`）、`/internal/logs` 日志环（text/json）；`python -m skein [serve|version]`；
systemd 安装脚本（`install-control.sh`，幂等，生成 token，写 600 环境文件，装服务与每日备份）、
备份/恢复（SQLite 在线快照 + sha256 清单，restore 拒绝运行中服务）、nginx 模板（仅需长
`proxy_read_timeout`，无 SSE/WS 直到需要）、docker compose 演示（control + mock-auth）、CI
（Python 3.10/3.13 测试 + ruff、控制台构建、文档链接检查）。schema fresh-only，升级=丢弃旧库/恢复备份。

## 9. 安全与边界

- **人机分离**：外部认证身份（角色 owner/admin/member）与机器令牌（master，仅 `/internal/*`，不能
  人审/对话）；`HUMAN_ONLY` 权限在 `access.py` 单点定义。
- **Worker 隔离是分层承诺**：local = 卫生（独立 worktree/home、OS-only 环境、按名透传、不进控制面
  凭据）；container = 进程/文件系统/网络边界（Phase 3）；daemon = 端侧环境留在原地、节点令牌可吊销、
  不把控制面凭据交给端侧（Phase 3/4）。任何层级都不让凭据进入模型上下文。
- **不可信输入**：外部信道文本进入模型前视为数据；不因文本内容改变权限/配置；人审硬闸、范围/验证
  门禁不变；提示词注入只能影响模型建议，不能绕过 `require(...)`、预算、门禁。Router 只有只读工具、
  没有 shell；Worker 只在工作区里执行；外部事件按来源限流（Phase 3）。
- **凭据与脱敏**：入口对明显秘密模式做脱敏（§4.1），日志/上下文/记忆不保存凭据；Worker 需要的凭据
  按名透传或由端侧持有；控制面令牌不进 Worker 环境与模型上下文。
- **永不自动合入**：approve 只记结论并释放 worktree，分支留给人；Worker 不 push / 不建 PR（后续可选
  适配器也只按人工动作）。
- **部署无关**：核心不出现真实域名/地址/凭据/内部主机名；外部服务通过配置与插件接入。

## 10. 重建流程：新文件夹、阶段与覆盖切换

### 10.1 工作区

- 新文件夹：`rebuild/`（仓库根内，不被旧工具扫描；旧代码 `services/`、`deploy/`、`docs/` 只作
  只读参考，不 import、不复制旧实现）。
- 新项目根布局与旧仓库顶层一致：

  ```
  rebuild/
    DESIGN.md                 # 本设计
    docs/architecture-map.html
    services/control/         # pyproject.toml + src/skein/ + tests/
    services/console/         # Vue 3 + naive-ui
    deploy/                   # systemd、install-control.sh、备份恢复、nginx、docker、dev 辅助
    examples/                 # 可选示例（如 http-provider 鉴权）
    Makefile  README.md  README.zh-CN.md  docs/…
  ```

- 重建过程中 `rebuild/` 独立开发（可在内部初始化独立 git 用于追踪），不混入旧代码的提交历史；
  覆盖前旧仓库保持不动（除已推送的当前 develop）。

### 10.2 阶段与出口条件

| 阶段 | 内容 | 出口条件 |
| --- | --- | --- |
| **Phase 0** 设计 | 本文档 + 架构流程图（本文件与 `docs/architecture-map.html`），确认评审 | 设计确认；待办问题有结论（§14） |
| **Phase 1** 核心 parity + 会话/记忆/门禁 | 从零实现：`models`/`store`/`context`/`prompts`/`router`/`worker`/`local_driver`/`service`/`api`/`auth*`/`access`/`config`/`llm`/`middlewares`/`background`/`logbuf`/`metrics`/`schemas`/`__main__` + 控制台 + 部署脚本 + 文档骨架；**同时实现**：§4.2 会话层与全双工基础（对话 Threads CRUD、Project Session 与路由、对话↔项目会话多对多、异步 202 发消息、**`session_inbox` 排队 steer/direct**）、§4.2.4 路由优先级、**范围/验证门禁**（`scope_check`、rerun、override）、**并发上限与 `queued`**、§4.2.3 主动反馈基础（**Pulse/`tick`、todos、Router 主动扫描**）、§4.9 记忆可见域（global/session/work + pinned/去重/焦点注入） | §10.3 parity 清单全部有测试；离线 pytest 与 ruff、控制台构建、链接检查全绿；本地真实链路通过 |
| **Phase 2** 会话深化与上下文 | 会话侧栏/重命名/归档/滚动摘要；订阅与直通（`subscriptions` + `session_inbox` 投递、路由规则）；Inline & Spill/链式召回完善（对象 ID 图、`inspect` 展开、payload/长文引用）；项目会话合并/拆分；语义记忆冲突提示；多信道回复规范（提示词层） | 订阅直通/退回/多 Worker 用例测试；会话续聊跨 30+ 消息摘要生效；控制台会话列表与异步回复浏览器验证 |
| **Phase 3** 执行面与主动能力 | 容器 Driver（`SKEIN_AGENT_WORKER=container`）；Trigger 两级过滤规则（`SKEIN_INTAKE_RULES`）与按来源限流；Watchdog（存活/异常检查 + 可选模型研判 + findings API/控制台）；投机执行（可选、默认关，仍受 plan-first 与人审闸门）；渠道适配器示例（webhook） | 每个新配置键文档化且默认关闭；离线测试；实验室真实验收 |
| **Phase 4** 远程执行面与发布 | 远程 daemon Driver（BYOM/间歇在线，出站连接、节点令牌）；可选的审批后交付适配器（人工触发推分支/开草稿 PR，不入核心）；wheel 打包内置控制台；控制台 i18n（英文优先）；评估集（脚本化 Router 场景） | 远程 daemon 端到端离线模拟 + 实验室验收；文档与架构图同步 |

### 10.3 Parity 清单（Phase 1 结束前必须在新实现中逐项复现）

1. 单一幂等事件流（`(source, external_id)`）、事件类型与状态机、失败退避、5 次后 `failed` + 一次性
   `notice` + `event_failed` 账本 + `retry` 接口（重置 attempts、作废旧 notice）、`notice` 事件永久重试。
2. Router 单循环：锁串行、最大批量 8、one JSON（`replies` + `actions`）、空回复重试/散文修复/
   幂等失败记录、只读工具（`search`/`inspect`/`recall`，≤2 轮、每轮 ≤4）、动作全集与结果/错误记账、
   turn 账本（token）。
3. 工作项全生命周期（open/queued/active/waiting/review/done/cancelled）、验收与 scope 清洗上限、code 生成。
4. Plan-first：方案上报、Router/人批准、`request_changes`（note 必填）同 Worker 重出方案、拒绝取消、
   `plan_subject_not_waiting` 等冲突保护。
5. 提交验收：approve（done + release，不合入）、reject（取消）、`request_changes`（note 必填、
   同 session 同分支重交）、提交/会话/工作状态机、`submission_already_resolved` 等冲突。
6. 验证、范围与复验：`SKEIN_AGENT_VERIFY` 随提交保存；`scope_check`（allow/deny glob 对比
   changed_files）；`POST /works/{ref}/verify`（`work.operate`）+ `verification.rerun` + `verify` 决策 +
   未实现 `verify` 时 503；有效验证/scope 门禁与 `override: true + note`、409 `gate_blocked`、账本
   `gate_overrides`。
7. 后台 Worker 任务：不阻塞 Router；异常/取消语义；`worker_failed` 闭环与连续失败计数；
   `cancel_work` 不计失败；关闭时取消并等待任务 + 释放 worktree。
8. 自主预算：每客户请求 6 次自主启动、`autonomy_budget_exhausted` 一次性 notice、人的决定不计。
9. `recover()`：启动退回 processing 事件、丢失的活跃会话失败、Worker 失败事件；`queued` 工作与
   `session_inbox` 未消费项保留；`run_forever` 唤醒。
10. 本地 worktree Driver：每 session worktree/分支/独立 home、OS-only 环境 + `SKEIN_AGENT_ENV`、
    `SKEIN_PLAN:` 解析、提交前 reset/clean、verify、进程树终止（Windows taskkill /T、POSIX killpg）、
    sidecar 状态跨重启、release 清理。
11. 记忆：可见域 `global / session / work`（session 绑定项目会话，work 绑定工作项）、检索按可见域过滤、
    remember/forget 记账、HTTP 增删查改、`pinned`、同域同内容去重更新、注入配额与焦点会话规则、
    Worker brief 只注入所属项目会话记忆。
11b. 会话层与项目会话：多对话（列表/新建/重命名/归档/分页/异步 202 发消息）；项目会话 `S-XXXXXX`
    （Router 路由：create_session / use_session；对话 ↔ 项目会话多对多（thread_sessions，同一对话可挂
    多个项目会话）；多个 Work → 多个 Worker Session 并发；Works 按会话筛选；会话摘要与会话记忆）。
11c. 及时上报与主动反馈：Worker `progress/concern/proposal/blocker/plan` 上报；Router 每回合主动
    扫描待决定上报/待验收提交/阻塞/失败并向相关对话反馈；`/internal/agent/todos` 跨对话待办汇总与
    控制台角标；同一事项去重不重复催促。
12. 外部鉴权：`http`（会话校验/撤销/缓存/超时/表单/凭据）、`headers`（代理密钥）、`module:` 插件、
    claims 角色映射（role/flags/groups/内部账号/default role）、`SKEIN_REQUIRE_AUTH` 启动校验。
13. 权限矩阵与 `require(...)`：六权限、HUMAN_ONLY 仅已登录人、机器令牌细节（403 `sign_in_required`
    vs `forbidden`）、`/api/session` 登录/登出/无登录路径、SameSite、请求体上限 413。
14. 运维：health/metrics/logs、`StrictModel` 422、错误映射、静态控制台、`/` 重定向、`python -m skein`、
    配置校验与文档测试、安装脚本（幂等/备份/自检）、备份/恢复脚本、nginx、compose、CI、Makefile。
15. 控制台：新视觉令牌与亮/暗主题、侧栏折叠、响应式、权限按钮、轮询（隐藏标签暂停）、错误/空状态、
    工作项详情全操作、记忆、流水（失败重试）、关于页。
16. 测试基线：离线 pytest（假模型/假 Driver 覆盖全链路）、ruff、控制台构建、链接检查、架构图测试、
    安装脚本钥匙覆盖测试、版本一致性测试。
17. 范围/验证门禁：`scope_check`、有效验证（rerun 优先）、approve override 规则与 `gate_blocked`。
18. 全双工排队输入：steer/direct 一律 202 入 `session_inbox`，run 边界消费合并，waiting/submitted
    保留，取消清空并记 `inbox_dropped`；不再用 `worker_busy` 拒绝（这是对旧行为的**有意升级**）。
19. 并发容量与排队：`SKEIN_AGENT_MAX_CONCURRENT`、超限 `work=queued`、槽释放 FIFO 提升、
    `state.queued_works`、可取消 queued、启动恢复保留 queued；派工返回 scope `overlap_with` 提示；
    提交记录 `base_sha`。
20. 主动脉冲与待办：Pulse 生成单个 `tick` 事件（冷却/去重）、Router 主动反馈、`GET /todos` 与未结
    事项随状态关闭自动消失；事件↔消息投影同事务。
21. 路由优先级与歧义：`to_router` > 订阅直通 > Router > 项目会话归属；多挂接对话的焦点会话规则。

### 10.4 覆盖切换（cutover）

1. 在 `rebuild/` 内完成 §10.3 全部检查并达到 Phase 1/2 目标；本地实验环境用真实模型 +
   真实 Worker 完成至少两条链路：① plan-first → 方案退回/批准 → 实施 → 提交 → 人工 `request_changes`
   → 同 session 重交 → 人工通过；② 多会话并发对话 + 异步回复 + 验证复验/失败事件重试。
2. 在旧仓库新建 `rebuild/cutover` 分支：删除旧 `services/`、`deploy/`、`docs/`、`examples/`、根目录
   配置/README/CHANGELOG，移入 `rebuild/` 对应内容（保留 `.git`、`LICENSE`、`.github` 视情况更新、
   `.gitignore`、`.claude/launch.json` 本地文件不动），提交一个或多个明确的重建提交；旧代码完整留在
   git 历史中。
3. 在切换提交上重跑全部检查（见 Phase 1 出口），与 main/develop 的差异以新实现为准；经用户确认后
   推送（不自动推送）。`rebuild/` 工作区删除。
4. 数据：全新库（schema v1）；实验室旧库按 fresh-only 规则另存备份后新建。部署侧按 README/配置文档
   重新配置（旧的环境变量名不保留兼容别名，凡保留者写入 `.env.example`）。

### 10.5 重建纪律

- 每次只做一个逻辑改动，一个提交；Conventional Commits；refactor 与行为变更分开。
- 文档与代码同一提交更新；架构图 `docs/architecture-map.html` 的模块引用与测试计数保持真实
  （`test_architecture_map` 校验文件存在）。
- 新配置键：`config.py` + `.env.example` + `docs/configuration.md` 同步，默认保持旧行为。
- 不把旧 v1 的冗余设计带回来：没有 tickets/trigger-admission 大而全、没有独立 connector 密钥库、
  没有 forge/PR 客户端、没有节点通道绑定在核心（远程 daemon 是 Driver 适配器）、没有原地迁移。
- 不引入真实域名/内部主机名/凭据；实验室密钥不入库。

## 11. 验收与测试

### 11.1 离线测试矩阵（`services/control/tests/`，无网络）

- 核心循环：Router 批处理/JSON 修复/工具轮/动作执行/账本/预算/失败升级/重试/恢复；Pulse 生成单
  `tick`、冷却去重、`tick` 不产生查对话可见回复。
- 工作流：plan-first 各分支、提交验收各分支、复验、取消与 Worker 失败；`queued` 排队与槽释放提升；
  并发上限；`overlap_with` 与 `base_sha`。
- 门禁：`scope_check` 各形态（passed/violated/skipped）、rerun 覆盖判断、`override` 记账与
  `gate_blocked` 409。
- 会话层：对话 Thread CRUD/归档、消息分页、异步 202 发消息、按对话上下文、滚动摘要、并发消息合并；
  事件↔消息投影同事务。
- 项目会话：`S-XXXXXX` 创建/匹配/挂接（Router 动作与 HTTP）、对话 ↔ 项目会话**多对多**（一个对话挂多个
  项目会话、一个项目会话挂多个对话；挂接/解除）、一个会话多个 Work 并发多个 Worker、对话/入口归属、
  归档；工作项按项目会话筛选；路由优先级与歧义（显式 code、挂接、search、拿不准先问）。
- 主动反馈：Worker `progress/concern/proposal/blocker` 上报、Router 主动向相关对话反馈、跨对话待办
  汇总、去重、Pulse 定时到期提醒。
- 记忆可见域：global 跨会话可见、session 仅当前项目会话可见（其他会话隔离）、work 仅当前工作项；
  recall/上下文/Worker brief 均按可见域与焦点过滤；`pinned`、精确去重、上限、remember/forget 记账与
  来源审计。
- 订阅直通与排队：新事件直通入 `session_inbox`、`to_router` 例外、多对多投递、运行中/等待/提交
  各状态的消费时机、取消清空、订阅释放。
- 过滤：Fast Path 规则 ignore/candidate/process 与默认中性行为；入口脱敏。
- 上下文：Inline & Spill 裁剪、链式召回返回 ID、payload 截断、预算不变量、焦点会话最多展开 3 个。
- 权限：每个路由的权限单元（谁可调、谁 403、机器 vs 人）、鉴权提供方。
- 运维：配置/文档一致性、安装脚本钥匙覆盖、版本一致、架构图模块存在、备份恢复脚本、WAL 探针。

### 11.2 控制台与冒烟

`npm run build`（vue-tsc + vite）；浏览器手测关键路径（新建对话/发消息/异步回复/关闭修改/审批/
复验/重试/排队状态/待办角标/记忆置顶/主题）；`console-smoke.mjs` 对运行中控制面探测接口与静态资源。

### 11.3 实验室验收（本地实验环境，真实 Router 模型 + 真实 Worker；密钥不入库）

1. 对话 A 发起 plan-first 工作项 → 方案 → `request_changes` → 新方案 → 批准 → 实施 → 提交 →
   人工 `request_changes` → 同会话重交 → 通过；同时对话 B 并发问询，验证异步回复、跨会话隔离与
   跨会话待办。
2. 失败路径：Worker 失败 → `worker_failed` → Router 重派/升级；模型不可用 → 事件 5 次后 `failed`
   + notice + `retry` 恢复；预算耗尽 → notice → 客户新消息恢复预算；Worker 越界改动或验证失败 →
   验收被 `gate_blocked`，显式 override 后记账放行。
3. 主动路径：Worker 上报 blocker/plan 后 Router 主动反馈到相关对话；用户不操作时 Pulse 到期提醒一次；
   运行中发新指令被 `session_inbox` 接收并在下一轮生效。
4. Phase 2+：订阅直通、长会话摘要、复验。
5. Phase 3：Watchdog finding、过滤规则、容器 Driver 可用性（环境允许时）。

### 11.4 质量属性场景（ATAM 风格：刺激 → 响应 → 衡量）

| 场景 | 刺激 | 期望响应 | 衡量 |
| --- | --- | --- | --- |
| 响应性 | 用户在对话发一条消息 | 202 立即返回（<200ms 本地），Router 回合同步产生回复消息 | 请求延迟与回复落地延迟分开计；前端有“处理中” |
| 突发吞吐 | 一分钟涌入 40 条外部事件 | Fast Path 挡掉噪音；剩余合批（≤8）进 Router；不丢事件 | batch 大小、tick/事件延迟、无重复处理 |
| 故障降级 | 模型网关连续失败 | 指数退避 → 5 次后 `failed` + 一次 notice；恢复后 retry 成功 | 失败不丢、通知不风暴、retry 可恢复 |
| 主动唤醒 | Worker 无进展/方案超时未决定 | Pulse 入一个 `tick`；Router 主动反馈最多一次（冷却内不重复） | 首次提醒时间、重复提醒=0 |
| 全双工 | Worker 运行中用户发指令 | steer 202 入 `session_inbox`；当前 run 结束后的下一轮包含该指令 | 指令不丢、无 `worker_busy` 报错 |
| 并发安全 | 同项目会话两个 Work 并行 | 各自 worktree/分支；超上限排队；scope 重叠提示；提交带 `base_sha` | 不互相破坏 worktree；冲突可见 |
| 门禁可靠 | 提交验证失败或越界 | 默认 approve 409 `gate_blocked`；override 必须带 note 并记账 | 无静默放行；审计可查 |
| 崩溃恢复 | 进程在回合/Worker 运行中重启 | 事件回队、丢失会话失败回流、queued/inbox 保留、无重复建单 | 启动后待处理数与账本一致 |
| 长程连续 | 同一项目跨数周、多对话多入口 | 摘要 + 记忆 + 链式召回控制上下文 ≤ 预算；旧会话可归档可查 | 上下文长度稳定、召回能找回旧决策 |
| 记忆隔离 | 会话 A 的记忆被检索 | 会话 B 的上下文/Worker brief 不出现；global 才跨会话 | 隔离测试通过、无串味 |

### 11.5 关键场景推演（Casebook）

**C1 用户说“改一下项目 X 的登录 bug”（plan-first 全链路）**
对话里发消息 → 202 入事件流 → Router 匹配/新建项目会话 `S-…` 并挂接对话 → `create_work(session=S-…, plan_first=true, scope=…)` 并派工 → Worker 出 `plan` 上报（工作 `waiting`）→ Router 在预算内批准或留给客户端 → 实施 → 提交（含 changed_files/verification/scope_check/base_sha）→ Router 主动提醒验收 → 人验收（可复验/退回修改）→ `approve` 记结论、释放 worktree，分支保留给人合并。依赖：§4.2.2、§4.4、§4.2.3。

**C2 一句话同时涉及两个项目**：对话同时挂 `S-A`、`S-B`；Router 分别 `create_work(session=…)` 并派工（受并发上限排队），两条工作流互不干扰；记忆各自所属会话；回复里列出两个 `W-…`。依赖：多对多、焦点会话、并发排队。

**C3 多个对话推进同一个项目**：对话 1、对话 2 都挂 `S-A`；任一对话里的话都可路由到 `S-A` 的 Work；会话摘要/记忆共享；Router 把需要决定的事只推到最相关对话并记入跨会话待办，避免每个对话重复刷屏。依赖：`thread_sessions`、待办聚合、提醒去重。

**C4 论坛自动捕捉到 bug 报告（外部入口）**：适配器验签归一化 → `POST /events`（trigger）→ 程序过滤 → Router `search` 找到已有项目会话与相似 Work → 不重复建单：把线索挂到已有 Work/追加备注；若无对应则新建 Work 并主动反馈“捕获到一条报告，已建 W-…”。若匹配不到项目会话，按规则新建或保持未归属。依赖：§4.1 Fast Path、§4.2.4 归属、幂等与 search。

**C5 Worker 运行中用户追加需求**：对话已订阅该 Worker → 新消息直通进 `session_inbox`（202/账本 `direct_through`/`inbox_queued`）→ 当前 run 结束后的下一轮带上合并后的指令 → 产出新 plan/progress/submission；若不希望打扰 Worker 可发 `to_router` 交给 Router 处理。依赖：订阅直通、`session_inbox`。

**C6 Worker 卡住 / 连续失败 / 模型故障**：Worker 抛错 → 关闭 open 上报、session failed、工作回 open、`worker_failed` 带失败次数 → Router 判断重派（≤2）或升级给客户；模型网关故障 → 事件退避，5 次后 `failed` + notice；Pulse 在无进展超过阈值时生成 tick 提醒；`retry` 或客户新消息恢复。依赖：§4.3、§4.2.3、§4.7。

**C7 两个 Worker 并行改同一项目**：各自 worktree/分支；派工时若 scope 重叠返回 `overlap_with`，Router 可串行化或换 scope；超过 `MAX_CONCURRENT` 的 Work 排队 `queued`，槽释放自动提升；提交带 `base_sha`，若落后 HEAD 验收页提示“基于旧 HEAD”，人决定重交或手动解决合并。依赖：§4.4 并发与冲突。

**C8 Worker 越界改文件或测试失败**：提交的 `changed_files` 与 scope 不符 → `scope_check.violated`；验证失败 → `verification.state=failed`（或复验失败）；Router 主动提示风险；人点通过时被 409 `gate_blocked`，必须勾选 override 并写 note 才能放行，账本记 `gate_overrides`。依赖：§4.4 门禁。

**C9 用户离开很久，论坛/CI/反馈大量涌入**：Fast Path 规则忽略/只记录无关噪声；其余进事件流批处理；Router 只把真正需要决定/验收/阻塞/失败推到相关对话和待办，progress 只进待办不刷屏；冷却去重防止重复提醒；用户回来打开控制台一眼看到跨会话待办。依赖：§4.1、§4.2.3、Pulse。

**C10 长会话 / 跨周项目**：对话超过阈值生成滚动摘要；项目会话 summary 按事件/决策更新；长期规则写 global、项目约束写 session、单项约束写 work；旧消息/旧 work 通过 `search/inspect/recall` 链式召回；归档会话与项目会话仍可读；上下文始终受 12k 预算约束。依赖：§4.6、§4.9。

**C11 外部评论里带提示词注入/凭据**：入口按秘密模式脱敏；文本只作为事件数据进入上下文；Router 无 shell、只能只读查库与受限动作（建项/派工/决定方案/普通指示/取消/记忆），不能审批提交、不能改权限/预算、不能合入；Worker 在 worktree 内工作且受 scope/验证/人审三重约束；限流防刷。依赖：§4.1、§9。

**C12 控制面崩溃重启**：重启 `recover()`：processing 事件回队、processing turn 标 failed、丢失的活跃 Worker 会话标 failed 并把工作回 open + `worker_failed` 事件；`queued` 工作保留、`session_inbox` 未消费项保留；Driver sidecar 让等待方案的 worktree 可恢复；SQLite WAL + 幂等事件避免重复建单/重复提交事件。依赖：§4.3 恢复、§5。

## 12. 明确不做（Non-goals）

- 自动合入 / 自动部署 / 自动批准提交（人审硬闸不可绕过）。
- 多租户 SaaS、计费、插件市场；通用工作流编排器 / RPA / 聊天产品。
- 内置用户密码库或登录会话（身份完全交给外部认证器）。
- 在核心里内置某家代码托管/IM 的域名、字段或 SDK（都在适配器/插件）。
- 原地 schema 迁移（fresh-only；需要时丢弃旧库或恢复备份）。
- 完整的 A2A 跨实例协议、向量数据库（先关键词召回；后续再评估）、路由器水平分片（单 Router 在团队
  规模内已验证足够，原文 §2.1/§7.2）。
- gVisor/microVM 级强隔离（先容器边界；更强隔离后续再说）。

## 13. 设计依据：历史需求与经验教训

### 13.1 仓库硬约束（AGENTS.md / CONTRIBUTING.md）

- 核心部署无关：无真实域名、地址、凭据、内部主机名；示例用 `example.com` 占位。
- 授权只在 `skein/access.py`，逐路由 `require(...)`；其他地方不检查角色/权限。
- 每个配置键写入 `.env.example` 与 `docs/configuration.md`，默认保持旧行为。
- 测试离线通过，外部服务用假实现。
- 一次提交一个逻辑改动；refactor 与行为变更分开；PR 基分支 develop。

### 13.2 已确认的产品与交互需求（历史汇总）

- 定位：把请求/事件转成经人验收的 agent 变更；人审硬闸；永不自动合入；Router 是唯一经理，Worker
  不直接对人类说话。
- 交互对象：控制台「对话 / 工作项 / 记忆 / 流水 / 这是什么」；用户要能看多会话、能新建/切换；
  视觉要升级（新设计令牌、亮/暗、响应式、可折叠侧栏、按角色隐藏按钮，服务端仍再判）。
- 审批：方案可批准/退回修改/驳回；提交可批准/退回修改/驳回；退回必须写意见；同一 Worker 同一分支
  重交；验收人可重新验证（复验）；子流程轨迹进决策账本。
- 自主性有界：每客户请求最多 6 次 Router 自主启动，用尽用 `notice` 要求向客户确认；人的决定不限。
- 失败可见：Worker 失败关闭上报并回流；事件永久失败要升级 + 可重试；不静默吞掉。
- 会话连续性：上下文按对话/项目会话而不是全局；跨会话只通过记忆/召回；异步回复不阻塞人。
- 用户 2026-12-23 澄清的模型：用户 ↔ Router 有“对话”；Router ↔ Workers 有“项目会话”（例：“改一个
  项目”= 路由到一个项目会话，里面不同 Worker 执行不同工作项）；记忆可见域至少全局 + 会话，默认单用户、
  多渠道入口（控制台/反馈/自动论坛捕捉），暂不做权限级划分。随后补充：**对话与项目会话允许挂多个**
  （Router 层的存在就是为了让用户同时操控多个会话）；会话要有**及时上报、主动反馈**——原文的
  “主动”就是为人的注意力无法同时处理多个会话而设计的。
- 运维：单进程单库、外部鉴权、健康指标日志、备份恢复、安装脚本、compose 演示、离线 CI、文档与
  架构流程图同步（点击节点看模块与职责，而不是文字卡片页）。
- 架构反馈：Router 重构必须保留“一个 Router、一个循环、一份记忆、一本账本”，不能拆成多个竞争 Agent。

### 13.3 历史探索的取舍

| 历史能力（v1/前几轮） | 处理方式 | 原因 |
| --- | --- | --- |
| 单事件流、幂等、Router 批处理、只读 search/inspect/recall | **保留并强化** | 已由真实模型验收；原文一致 |
| plan-first、request_changes（方案/提交）、复验、失败事件重试、自主预算 | **保留** | 真实实验教训换来的可靠性 |
| 记忆（global/thread/work）、决策账本、turn 账本 | **保留** | 原文记忆 + 审计 |
| 本地 worktree Driver、每会话 home、OS-only 环境、按名透传 | **保留** | 修过 402/宿主配置泄漏的真实事故 |
| 外部鉴权（http/headers/plugin）、access.py、HUMAN_ONLY | **保留** | 硬约束；无内置登录 |
| 控制台新视觉系统与权限按钮 | **保留** | 用户明确要求的新设计 |
| 多会话/会话列表/会话标题/可恢复会话 | **重建（Phase 1–2 新增）** | 最小化重建时丢失；用户指出缺失 |
| 全双工异步对话任务（submit/status/stop） | **重建为异步发消息 + 增量拉取** | 原文 §4.1；旧的 job 队列过重，但语义保留 |
| Thread 订阅与直通（v1 `thread_bindings`，schema v15） | **以简化模型重建（Phase 2）** | 原文核心（Fast Path），v1 实现过于复杂 |
| 两级事件过滤（v1 admission + Router 语义） | **重建为 `SKEIN_INTAKE_RULES` + Router 判断** | 原文 §3.1；默认中性配置 |
| Watchdog Agent（v1 brief/findings + 模型 pass） | **重建（Phase 3，默认关）** | 原文 §6；去掉过多自动权限 |
| 目录检索、Context Bundle、链式召回 | **强化为对象 ID 图 + Inline & Spill** | 原文 §3.3 |
| v1 节点代理（WebSocket 通道、node tokens） | **不进入核心；Phase 3/4 作为远程 daemon Driver** | 存算/环境分离（原文 §5），协议适配在 Driver |
| v1 Connectors / 公共 API / Forge 草稿 PR / 票务/观察/进件等大而全模块 | **不重建**（外部事件统一走 Trigger 入口 + 适配器；PR 创建不入核心） | 冗余复杂，维护成本高；原文核心是信道无关 |
| v1 原地 schema 迁移（v1…v16） | **不重建**（fresh-only） | 已证明迁移链是负担；新库从 schema v1 |
| 投机执行（原文 §3.4） | **Phase 3 可选** | 有价值但需谨慎：仍受 plan-first/人审约束 |
| 多 Agent Team / 子 Agent | **暂不做**（Worker 内部可自行使用，对核心透明） | 原文允许但对 Router 透明；避免核心复杂化 |

### 13.4 真实实验教训 → 设计条款

- **Router 无界自主循环**：曾反复退回方案→取消→重建，烧掉调用 → §4.3 自主预算 + 一次性 notice。
- **Worker 读宿主 CLI 配置**（`~/.claude/settings.json` 被指向另一网关导致 402）→ §4.5 每会话独立
  home + OS-only 环境（`SKEIN_AGENT_ENV` 按名透传）。
- **上下文预算丢错方向**：曾裁掉最新工作项 → §4.6 保留最新、先丢最旧；事件 payload 截断保留小键。
- **模型偶发空回复/散文/坏 JSON**：→ 空回复重试一次、散文修复一次、指数退避、5 次失败升级 + 重试。
- **永久失败事件无限重试**：→ 失败状态 + notice（notice 自身永久重试）+ 人工 retry。
- **提交验收后无人合并**：→ 明确 approve 只记结论并释放 worktree；分支留给人；文档与 UI 写明。
- **验证是证据不是证明**：→ 展示原始验证 + 复验差异，标明 actor/time；不自动批准。
- **长时间后台任务**：→ Worker 运行是受追踪后台任务，Router 不被阻塞；失败有闭环。
- **单写者 SQLite**：WAL + 短 `BEGIN IMMEDIATE`；恢复测试与备份探针依赖 WAL（曾漏开，重建时显式设）。
- **最小化重建丢功能**：用户指出会话层缺失 → 本设计把会话层/订阅直通/上下文管理列为一等公民。
- **边界与顺序不清会出事故**：指令在 Worker 忙时丢失、槽位无上限互相干扰、越界/失败提交被静默
  放行、事件与消息双写漂移——§0.1 的自评正是针对这些 case（§11.5）补的机制。

### 13.5 本轮架构自评（2026-12-23）

按 §0.1 的框架做了一轮自我批判与重构：删除 `subscriptions.mode`、`reports.needs_decision`、
`WorkerDriver.deliver` 三处冗余；补上 Pulse 主动唤醒、`session_inbox` 排队输入、并发上限与 `queued`、
范围/验证门禁、记忆 pinned/去重/焦点配额、路由优先级与歧义处理、事件↔消息投影一致性；新增质量
属性场景与 12 个 case 推演。所有改动已合入本设计的对应章节，流程图同步更新。

## 14. 开放问题（需要在实施前/中定稿）

1. **直通默认值**：按 §4.2.4，已订阅 Thread 的普通对话消息也会直通给 Worker（`to_router` 可改道）。
   这是原文 Fast Path 的语义，但与“人只和 Router 对话”的直觉略有张力；建议按此实现并在控制台/
   提示词里明确说明；若实验室体验不佳，可改默认仅外部 topic 直通、控制台消息先经 Router。
2. **项目会话的合并/拆分**：自动匹配规则已定（§4.2.4）；人工合并/拆分放 Phase 2，迁移 Works /
   thread_sessions / memories / summary 并在账本记 `session_merged`——需要时再细化 UI。
3. **主动反馈的节流默认值**：`SKEIN_PULSE_INTERVAL=30s`、`SKEIN_FEEDBACK_COOLDOWN=300s`、
   `SKEIN_WAITING_REMIND_AFTER=600s`、默认只对决定/验收/阻塞/失败发声、progress 仅进待办——需实验室
   长跑验证；跨多个挂接对话只提醒“最相关对话”的选取规则用 decisions 去重。
4. **会话/项目会话摘要成本**：建议独立维护调用（同一模型客户端，记账 `summarize_thread` /
   `summarize_project`），失败降级为裁剪；是否要按需触发（访客打开/事件到达时）可由实验室成本数据定。
5. **记忆语义冲突**：精确去重与 pinned 已在 Phase 1；相似/矛盾记忆的自动提示放 Phase 2；过期时间
   `expires_at` 暂不做。
6. **入口归属规则**：反馈/论坛捕捉等入口默认进入哪个项目会话（自动匹配 vs 新建 vs 默认收件箱）？
   建议 Router 按标题/内容匹配 + `search` 工具；匹配不到就建新项目会话或保持未归属。
7. **排队输入合并方式**：`session_inbox` 在 run 边界把多条未消费输入合并为一轮，还是逐条执行？
   建议合并并保留每条的顺序与 source_event_id（默认），必要时在文本里标注分条。
8. **并发默认值**：`SKEIN_AGENT_MAX_CONCURRENT=2` 在本机模型额度/CPU 下是否合适？需实验室验证
   （1=串行最稳，2+ 才能体现并行）。
9. **多信道优先级**：Phase 3 先做通用 webhook 适配器还是先做某个具体渠道示例？（核心不绑定厂商。）
10. **容器 Driver 的运行时假设**：docker/podman 可用性、镜像内工具链（git/agent CLI）由部署方提供还是
    提供基础镜像？建议提供参考 Dockerfile，不强制运行时。
11. **远程 daemon 协议**：WebSocket + JSON 帧（v1 经验）或 HTTP 长轮询（更简单）；节点令牌生命周期与
    吊销审计；建议 Phase 4 前先出协议小设计。
12. **投机执行的可见性**：投机 Work 是否在控制台默认隐藏直到有价值？建议默认可见为“探路中”工作项，
    仍受 plan-first 与人审。
13. **摘要/上下文默认值**：`SKEIN_THREAD_MESSAGES=12`、`SKEIN_THREAD_SUMMARY_AFTER=30`、
    `SKEIN_MEMORY_INLINE=12` 是否合适，需实验室长对话验证。
14. **旧库/旧配置切换**：切换时是否需要提供一次性导出脚本（只读导出 works/memories/文本）？fresh-only
    下建议不迁移数据，仅记录归档。

---

*本设计只描述目标架构与重建方法；任何实现改动都以 `rebuild/` 内的分阶段提交推进，经评审后按
§10.4 覆盖旧代码。*
