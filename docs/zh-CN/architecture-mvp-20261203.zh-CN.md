# Skein 当前架构与 Super-agent MVP 评估

**评估基线**　2026-12-03，`origin/develop@66fbe0dbc882166ee2a6a61b2707e2aa2f71574e`。范围为一个内部团队、一个试点仓库、由人验收。目标架构和长期路线沿用既有文档，本页记录当前代码、放行条件与剩余工期。[目标架构](architecture-final.zh-CN.md) · [迭代路线](roadmap-20261202.zh-CN.md)

## 结论

| 里程碑 | 当前判断 | 预计剩余 |
| --- | --- | --- |
| 可演示的工单交付 MVP | 已达到。可建单、派工、跟进、验证和人工验收，容器演示可离线复现。 | 已完成 |
| 单团队、单仓真实试点 | 核心闭环已有实现，需用正式部署打通真实 Worker、远端仓库、草稿 PR 与人工验收，并完成故障复验。 | 3–5 个工程日 |
| Super-agent MVP | 用户能留在原 Issue 或 PR 持续交代，系统可以在 Worker 更换后续办，并把新结果送回原讨论。 | 从当前基线累计约 3–5 周 |

工期按一名熟悉仓库的维护者统筹、编码 CLI 并行、试点仓库和测试身份已就绪估算。真实试点的估时覆盖发布前核验，持续试用的数据在放行后收集。

## 1. 当前架构

```mermaid
flowchart LR
    C["外部 Connector"] --> T["Trigger 准入与去重"]
    H["控制台用户"] --> T
    T --> K["Thread / Ticket"]
    K -->|"待派工单"| R["人工 / Router"]
    K -->|"有效写订阅"| W["留存 Worker"]
    R -->|"持久化派工，经节点通道下发"| W
    W -->|"提交、推送、节点验证"| E["候选 SHA / 回执"]
    E -->|"满足推送与 Forge 条件"| P["草稿 PR"]
    E --> A["人工验收"]
    P --> A
    A -->|"已验收或驳回"| O["状态回调 Outbox"]
    O --> C
```

- **控制面**使用 FastAPI、SQLite 和本地转录文件。Trigger 按 `(source, external_id)` 去重，Thread 按 `(source, thread_key)` 归并。有效写订阅可以把跟进直接送给留存 Worker。审批与详情按最新派工和当前 SHA 取证，过期确认返回 `409`。[准入与路由](../../services/control/src/skein/triggers.py) · [审批](../../services/control/src/skein/store.py)
- **Router**支持手工、规则和模型路径。模型主动轮扫描待派 Ticket，并在预算范围内选择动作。对话支持查工单并把结果交给模型生成答复。模型轮次已有会话与审计记录。[Router](../../services/control/src/skein/router.py)
- **节点执行面**经 WebSocket 反向连接，每个 Worker 使用独立 worktree 和 HOME。节点支持异步验证、结果持久化与重放，以及从同一节点上已经提交的工作恢复。建议试点使用专用节点或容器，节点回执保留其上报来源。[节点运行时](../../services/node-agent/node-agent.mjs) · [恢复实现](../../services/node-agent/recovery.mjs) · [隔离说明](sandbox.md)
- **对外交付**以 Git 分支、Forge PR 和候选回执为证据，由人验收和合入。状态回调已有签名、退避和失败记录。当前由手工派工和人工审阅入口触发状态回调，原讨论的投递地址、候选更新通知与回复仍需接入。[Forge](../../services/control/src/skein/forge.py) · [状态回调入口](../../services/control/src/skein/api.py#L532) · [回调实现](../../services/control/src/skein/notify.py)

## 2. 真实试点的放行条件

| 优先级 | 当前断点 | 验收结果 |
| --- | --- | --- |
| P0 · 远端交付 | 已复现节点本地验证通过、推送失败且没有 PR 时，人工审批仍可成功。标准 systemd 安装也未把 `SKEIN_GITHUB_REPOS` 写入运行环境。 | 按标准部署启动真实 Worker，远端分支的 HEAD、草稿 PR 的 HEAD 和审核候选 SHA 一致。试点要求交付 PR 时，远端异常保留为可恢复状态。 |
| P0 · 慢 Git | 检查命令已异步，推送与部分 worktree 操作仍同步，可能拖慢节点心跳。 | 在测试仓延迟 Git 操作超过 60 秒，健康节点不被误回收，取消有效。 |
| P0 · 可恢复部署 | 定时备份安装在无旧任务时有失败路径，现有备份仅复制 SQLite。 | 从空环境安装和恢复，核对工单、回执、转录索引及正文。 |
| P1 · 自动派工 | 模型路径先取固定批次再过滤预算，排在队首的超额来源可能长期遮住后面的合格工单。 | 用两个来源回放，满额来源不再妨碍另一来源派工。试点初期可使用人工派工，或在固定来源下使用规则派工。 |

[审批门禁](../../services/control/src/skein/store.py#L196) · [安装脚本](../../deploy/scripts/install-control.sh#L34) · [节点回收](../../services/control/src/skein/repair.py) · [备份脚本](../../deploy/scripts/backup-skein.sh) · [Router 批次](../../services/control/src/skein/router.py#L374)

当前已验证同一工单 A → B、在途重放、失败跟进保留上一提交。容器故障演练还覆盖控制面中断和节点已提交后中断，Forge 使用替身。真实模型已用于 Router 联调。本次评估重跑了交付、事务、Forge、回调和 Router 的 52 项针对性测试，均通过。真实试点的关键补证仍是目标仓库的一次完整生产形态交付。[首轮交付记录](handoff-20261202.zh-CN.md) · [中断演练与模型联调](handoff-20261202-iteration2.zh-CN.md#真实中断演练接续2026-12-03)

## 3. Super-agent MVP 的三个架构改进

### 3.1 第一个双向信道

先接 GitHub Issue 和 PR 评论。把已核实的仓库、Issue 和 PR 标识关联到同一 Thread。通过原讨论返回最新候选 SHA 和验证结论，过滤机器人自己的回复，对重复事件只执行一轮。现有 Connector、Forge 和回调机制可复用，优先补齐关联、回复地址与候选更新事件。[连接器契约](../connectors.md) · [GitHub 部署设想](../deployment-profiles/github-only.md)

### 3.2 统一跟进入口，让 Router 接住待决事件

把控制台、Connector 和 Router 的跟进交给同一投递路径。已复现 Router 对话复用 Thread 时，Trigger 可以停在 `delivering`，节点未收到 steer。有效订阅应直接投递。归属不明、要求扩大范围或需要人工确认的事件进入可恢复队列，记录关联 Trigger、判断、预算和停因。按工单权限读取所需的 Thread、回执和摘要，避免把不相关历史混进模型上下文。[Router 建单入口](../../services/control/src/skein/router.py#L173) · [现有投递逻辑](../../services/control/src/skein/channel.py#L1079)

### 3.3 把续办能力从 Worker 移到工单

在工单上记录最近可交付的分支、已确认的远端 SHA 和续办摘要，并补齐跟进轮的转录。Worker 被释放或失联后，下一任从这个 SHA 继续，通过同一写订阅约束保证旧 Worker 的迟到结果不能改候选。未推送的本地工作保留可诊断状态，由人决定如何接手。[节点恢复](../../services/node-agent/recovery.mjs) · [写订阅与通道](../../services/control/src/skein/channel.py)

上述顺序对应《Super-agent 设计探索：迈向更自主的 Agent 系统》的事件直通、原信道异步交互及状态与执行环境分离。DeepSeek 的公开原型也以单仓和原讨论答复为先。等首个闭环稳定，再以独立 CI 对候选 SHA 的验证结果作为扩大自动化范围的依据。跨仓 ChangeSet、多租户和规模化存储继续按路线图评估。[DeepSeek 公开原型](https://github.com/deepseek-ai/dsh-superagent-prototype) · [能力状态表](../status.md)

## 4. 下一版演示验收

1. 试点用户在已授权的 GitHub Issue 里下达任务。系统创建一张 Ticket，使用真实 Worker 推送 A 并开草稿 PR。
2. 用户在同一张 PR 评论修改要求。系统找到同一 Thread，并通过现有订阅处理。重复提交同一评论，远端只出现一轮新增交付。
3. 等 A 交付后释放 Worker，再让一条有效评论触发续办。新 Worker 从最近确认的远端 SHA 接手，并在原 PR 回复 B 的提交和验证结果。
4. 用旧候选确认得到 `409`。B 失败时可以驳回。B 通过且满足交付要求时，有权人可以验收。合入服从仓库自己的规则。
5. 试点记录原讨论闭环率、重复执行次数、故障恢复次数，以及每张票需要人工操作的次数。连同实际样本数报告，使后续迭代能比较改动前后的差异。

## 5. 2026-12-03 本轮进展

| 放行条件 | 已落地 | 仍需补证 |
| --- | --- | --- |
| 远端交付 | `SKEIN_REVIEW_REQUIRE_DELIVERY=1` 时 approve 要求成功推送；配置 Forge 时还要求已记录的 draft PR；systemd 安装补齐 `SKEIN_GITHUB_REPOS` | 真实仓库、真实远程的一次完整交付 |
| 慢 Git | 节点推送与 worktree add 改为异步 git 子进程，心跳与取消不被阻塞；1 秒 pre-receive hook 测试通过 | 60 秒延迟的真实节点演练 |
| 可恢复部署 | 备份同时包含 SQLite 与 blob，生成 sha256 清单；无数据库时成功跳过；安装 cron 传入 blob 路径 | 空环境安装 + 恢复演练 |
| 自动派工 | 模型 tick 先排除满额来源再取批次；双来源回放测试通过 | 真实模型下的双来源回放 |

当前回归：控制面 268 项、节点 46 项通过；Ruff、Console 构建、文档链接、shell 语法检查通过；Docker 单轮演示通过。

下一轮拆解、排期与验收标准见 [迭代计划-20261203.md](迭代计划-20261203.md)。
