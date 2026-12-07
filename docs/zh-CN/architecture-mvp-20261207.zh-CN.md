# Skein 当前架构、目标架构与 MVP 评估

**评估日期**　2026-12-07。**代码基线**　`origin/develop@4800d96a24fbb2e0af93eeee8a112dbfeb6e88d2`，SQLite schema v4。目标部分采用当前 Super-agent 提案中的两条闭环。GitHub 单仓用于验证连续交付，论坛上传用于验证反馈修复与服务恢复。部署现场须用试点记录核验。[实现状态](../status.md) · [架构评审简报](../super-agent/REVIEW-BRIEF.md)

## 1. 当前架构

```mermaid
flowchart LR
    I["外部 Connector · 控制台"] --> T["Trigger 准入与去重"]
    T --> K["Thread · Ticket · 候选"]
    K --> D["人工或 Router 派工"]
    K -->|"有效写订阅"| W["留存 Worker"]
    D -->|"节点反向 WebSocket"| W
    W -->|"提交 · 节点验证 · 可选推送"| C["记录交付候选"]
    C -->|"配置后调度"| V["控制面独立验证"]
    C -->|"已推送且匹配 Forge"| F["草稿 PR"]
    C --> H["按当前候选人工验收"]
    V --> H
    F --> H
    H --> O["签名状态回调 Outbox"]
    O --> I
```

| 模块 | 已实现的能力 | 目前的使用边界 |
| --- | --- | --- |
| 接入与调度 | Connector 按来源提交可去重的 Trigger。Thread 归并跟进。Router 支持规则或模型派工，模型批次先排除超预算来源。 | 主动轮主要扫描待派工单。原讨论的映射、答复地址和候选更新通知由接入层补齐。 |
| 执行与续办 | Node Agent 在隔离 worktree 和 HOME 中运行编码 CLI。有效订阅直投留存 Worker。Worker 被释放后，后续轮可从当前候选提交创建新 Worker。 | 后继节点须可取得该提交。试点还要验证换节点后，代码和最新授权决定能一起恢复。 |
| 验证与交付 | 保存节点回执和控制面独立验证结果。人工验收绑定候选，旧版本确认返回 409。开启交付门禁时要求推送成功，配置 Forge 时验收还要求已记录的 PR。 | `PUSH_BRANCH=1` 的节点注册要求配置独立验证及相应审批门禁。节点收集结果时仍可先推送，控制面随后复验；逐次推送前批准须另有流程。当前本地验证器在控制宿主执行受信候选。 |
| 恢复与反馈 | 派工、候选、回执、Outbox 和审计写入 SQLite，转录内容另存。节点支持结果重放与本机中断恢复。安装与备份脚本已覆盖 Forge 映射和转录 Blob。 | 现有 Outbox 投递工单状态。Watchdog 可观察控制面和节点相关信号并建单，受管业务的故障处置有待集成。 |

本版已包含 12 月 3 日后合入的候选续办、独立验证、慢 Git 修复、部署与备份补齐、Router 批次修复。本次重跑候选续办和验证器等 6 个用例，以及启用 `SKEIN_E2E=1` 的节点端到端用例，均通过。端到端用例使用真实 Node Agent、测试 Git 仓和模拟编码程序，覆盖正常修复和节点报告通过但控制面验证失败。实际团队仓与真实 Forge 的全链路需要单独验收。[候选续办用例](../../services/control/tests/test_candidate_continuity.py) · [节点端到端用例](../../services/control/tests/test_e2e_real_node.py) · [验证配置](../configuration.md#independent-verification) · [安装与备份](../../deploy/scripts/install-control.sh)

## 2. 目标架构 · Super-agent 的 Router / Worker 双层

用户在控制台、GitHub 或论坛接触同一个逻辑 Router。Router 持续接收事件、维护工作之间的关系、决定需要谁处理。同一时间可以有多个独立 Worker 会话，各自持有任务范围和执行上下文。持久状态保存工作和决定，节点提供仓库、工具链和沙箱。

```mermaid
flowchart TB
    H["维护者 · 控制台 / GitHub / 论坛"]
    M["外部 Watchdog · 探测 / 告警 / 发布"]

    subgraph ROUTER["第一层 · Router 层"]
        I["事件收件与规则准入"]
        R["协调循环 · 关联任务 / 委派 / 请求人决策"]
        I -->|"新任务或需要判断"| R
    end

    subgraph WORKERS["第二层 · 多个 Worker 会话并行"]
        direction LR
        W1["Worker 会话 A · 修改代码"]
        W2["Worker 会话 B · 审阅 PR"]
        W3["Worker 会话 C · 诊断故障"]
    end

    S[("持久状态<br/>工作 / 订阅 / 决定 / 证据")]
    E["执行宿主 · 仓库 / worktree / 工具链 / 沙箱"]
    A["Worker 回报 · 进度 / 求助 / 结果<br/>以新事件回到 Router"]
    O["原渠道回复 · Outbox · 待我处理"]

    H -->|"请求、跟进、人工决定"| I
    M -->|"信号入队"| I
    I -->|"即时确认"| O
    I -->|"已获权且命中订阅 · 直投"| WORKERS
    R -->|"带范围与上下文异步委派"| WORKERS
    R <-->|"按权限读写"| S
    WORKERS -->|"在节点执行"| E
    WORKERS -->|"异步回报"| A
    A -->|"更新证据后回复或升级"| O

    classDef coordinator fill:#e8f3ff,stroke:#4775a5,color:#162c46
    classDef executor fill:#e5f7ee,stroke:#48846b,color:#163c2f
    classDef storage fill:#fff4db,stroke:#a17a33,color:#4c3916
    class I,R,A,O coordinator
    class W1,W2,W3 executor
    class S,E storage
```

- **Router 与 Worker 的分工**　Router 负责接待、协调、委派和汇报。Worker 执行一项有明确授权的工作。启动后台工作后，入口立即回执并继续接收指令。Worker 的进度、求助和结果以新事件返回，已知工作上的获权跟进经订阅直接送达对应 Worker，无需再做一次模型路由。
- **计算、状态和环境分离**　Router 循环及各 Worker 会话推进计算。控制面持久化讨论绑定、授权决定、订阅、最近候选和证据。Worker 经控制面按权限取得必要上下文并提交证据。执行宿主持有 worktree、工具链与沙箱。换节点时以可取得的候选 SHA、最新授权决定和必要摘要接手。
- **两条试点闭环共用该架构**　代码交付使用 Ticket、候选验证和 Forge，维护者按当前 SHA 验收。服务恢复使用故障记录和独立的受限恢复执行器，按已启用的预案检查前置条件，通过现有部署系统执行与对账。外部 Watchdog 将观测送入事件流，恢复后用同一业务探测复查。

*走读一轮*　维护者从 GitHub 让 A 修上传问题，Router 接单委派后立即回执。与此同时，B 继续审阅另一张 PR。维护者随后在 A 的 PR 补充要求，事件落库后按授权绑定直投 A，B 继续工作。A 完成后，结果回到事件流，带候选 SHA 的回执发回原 PR。如 A 已释放，新 Worker 从持久状态续办，原任务和讨论映射保留。

MVP 用 Ticket、Thread 和工作记录承接连续性。Router / Worker 逻辑分层、引用式上下文和事件快路径沿用既有设计。统一 Conversation 实体和完整 Schema v5 迁移留在后续设计。论坛与 Kubernetes 的接入属于部署适配器。[双层架构 ADR](../super-agent/ADR-0001-layers.md) · [记忆与路由 ADR](../super-agent/ADR-0002-memory-and-routing.md) · [DeepSeek 研究原型](https://github.com/deepseek-ai/dsh-superagent-prototype)

## 3. 调整范围

| 顺序 | 本阶段交付 | 验收边界 |
| --- | --- | --- |
| P0 · 工单交付试点 | 固定一个团队、仓库、节点与编码 CLI。按标准配置验收真实分支、草稿 PR、候选 SHA 和人工审批；复验慢 Git 与备份恢复。 | A → B 的两轮真实交付可重复。远端交付失败仍有明确可恢复状态，过期候选无法验收。 |
| P1 · GitHub 单仓 Super-agent MVP | 接 Issue、PR 评论与控制台。加入讨论绑定、持久收件、原地回复和待办。复用候选续办，补齐授权决定、跟进上下文和换节点测试。 | 至少两项工作同时推进。一路经 Router 委派，另一路在原 PR 通过订阅直投。释放原 Worker 后，新 Worker 从可取得的候选 SHA 续办。重复事件只生效一次，结果回到原讨论。模型不可用时，明确操作仍可执行，依赖判断的事项可见。 |
| P2 · 论坛与服务恢复试点 | 接一个论坛板块和一条上传路径。按证据归并反馈并交付修复；同一路径接业务探测和发布事件，在测试环境演练一种恢复动作。外部 PR 首版读取 diff 与已有 CI 结果。 | 反馈进展回原讨论，恢复在观察窗口复查，结果未知时先对账。生产先观察，选择单一预案并完成权限、回退和升级验收后再启用动作。 |

复用现有 SQLite、授权入口、节点通道、候选验证与人工验收。跨仓 ChangeSet、多租户、会话全量迁移、自动合入、直接运行不可信外部 PR、通用集群处置留给后续独立决策。当前本地验证器适用于受信试点仓，外部代码执行需要单独的隔离能力。[权限模型](permission-model.md) · [验证边界](../configuration.md#independent-verification)

## 4. MVP 评估

| 里程碑 | 当前判断 | 从当前基线起的估算 |
| --- | --- | --- |
| 可演示的工单交付 MVP | **已具备。** 本地可复现建单、派工、验证、候选续办与人工验收。 | 已达到 |
| 单团队、单仓真实试点 | **进入发布前联调。** 核心实现已落地，主要差真实部署验收与故障演练。 | **2–5 个工程日** |
| GitHub 单仓 Super-agent MVP | **现有交付链可直接复用。** 主要差第一个双向信道、持久收件与回复、受权限约束的上下文续办。 | **累计 2–4 周** |
| 论坛反馈与服务恢复试点 | **两条闭环均需验收。** 还需论坛 Connector、业务探测、故障记录与一个受限恢复适配器。 | **累计 4–6 周** |

以上是排期估算。按一名熟悉仓库的维护者统筹、编码 CLI 并行，且试点仓、测试身份、论坛接口与测试环境可用计算。最后一档覆盖测试环境恢复与生产观察准备。生产自动恢复以独立放行验收为准。

**最短放行用例**　从一张授权 Issue 开始，由真实 Worker 交付 A，在原 PR 留言追改。释放旧 Worker 后续办 B。重放同一评论，确认只新增一次执行和一次交付。远端 PR 的 HEAD、独立验证和审批指向 B，尝试批准 A 返回 409。试点再按周记录样本量、原讨论闭环率、每票人工介入次数和重复业务动作。对服务恢复另记从发现用户影响到探测持续通过的时长。
