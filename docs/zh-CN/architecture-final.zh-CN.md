# Skein 最终架构设计文档

**设计目标**是让同一个研发事项从首次报告、补充需求到人工验收都可追踪。人可以回到原讨论查看最新提交、验证来源和待决事项。Router 负责关联与对外沟通，Worker 在选定的仓库执行，人保留验收及合入权。

**实现基线**为 2026-12-02 核对的 `origin/develop` 提交 `202860c48de1414042212b01ea3748f09e9c273e`。当前代码在单团队范围内打通了建单、派工、节点回报，以及满足条件时创建草稿 PR。本文把当前行为写在「基线」处，图中的目标协议和验收条件供后续实现。设计依据是《Super-agent 设计探索：迈向更自主的 Agent 系统》§2–§8。缺陷证据与交付顺序分别见[基线评审](../reviews/2026-12-02-super-agent-review.zh-CN.md)和[迭代路线](roadmap-20261202.zh-CN.md)。

## 1. 从设计探索到 Skein 的取舍

**首轮实现，`codex/0.1x-delivery`。** 工单保持 `review` 时，有效写订阅允许留存 Worker 继续提交 B。详情页从同一 SQLite 快照读取工单、候选和历史，按工单、最新派工及当前 SHA 取证。同一提交多次检查取最新一条。确认框固定打开时看到的候选，批准和驳回都会重新核对显式提交的版本。旧客户端可继续只提交决定。B 推送失败时，B 的回执保留错误信息并隐藏上次推送的 PR 链接。[审批与回执](../../services/control/src/skein/store.py) · [详情读模型](../../services/control/src/skein/ui_api.py)

首轮结果在一个 SQLite 事务中写入派工、回执、Worker 和工单状态，节点在提交后收到 ACK。Forge 调用在提交后执行，跨系统故障时的补投和对账仍属于后续交付。[节点通道](../../services/control/src/skein/channel.py)

| 设计探索 | develop 基线 | Skein 的目标决策与判断依据 |
| --- | --- | --- |
| §2.1–2.2 让 Router 保持连续，让 Worker 并行 | Router 有持久消息和轮次。交互接口可在配置模型后执行一次模型调用、最多四个工具动作。后台 `off` 停止自动循环，`rules` 和 `model` 均仅在一个可用仓库目标时自动派工。人工可显式选仓。 | 每个共享权限范围先设一个逻辑 Router。它可查上下文、建单、派工、取消。单仓执行细节留在 Worker，写分支、开 PR、验收分属不同主体。多仓候选有歧义时保留工单及理由，请人选仓。 |
| §3.1–3.4 事件过滤、订阅直通、按需召回、提前行动 | 确定性准入、同源 Thread、订阅查找已接线。入口将 `in_allowlist` 固定为真。已完成首次派工后，留存 Worker 的跟进结果会被终态守卫挡住。 | 明确请求走确定性准入。对已有写订阅按事件 ID 直投，越界交回 Router。事件内联对象 ID 与摘要，历史转录按权限和预算读取。可选语义过滤只处理规则准入的候选。提前行动待预算与凭据隔离可验证后单独试行。 |
| §4.1–4.2 异步交互与原信道 | Router 对话在当前请求内返回。后台 Worker 结果写领域库，连接器状态回调尽力发送。SSE 可读快照。 | 委派后立即返回工单引用，后台结果作为新事件投递。首个双向信道能将 PR 评论归回原 Thread，并在需要决定或验收时回复。每次对外回复保留来源、目的和投递状态。 |
| §5.1–5.2 计算、状态与环境的分离 | 编码 CLI 在 Node Agent 所在主机运行。worktree、HOME、会话标识、未确认帧均有本地状态。控制面保存转录索引和内容寻址文件。 | 保留本地工具链与反向节点连接。先做到断线恢复、恢复已推送代码、追踪会话来源。换节点重开可延续 Thread 与代码版本，执行上下文能否完全恢复取决于适配器和已持久化材料。 |
| §6、§8.3–8.4 外部观测与上下文边界 | Watchdog 通过 HTTP 读取三类信号，可选提交触发。控制面后台任务 `repair` 执行超期派工回收。 | Watchdog 归并同一故障并发出运维事件。确定性回收由领域服务执行。进入外部信道的文本或模型输出均需经过相同的作用域与动作检查。跨团队共享须另建权限与凭据边界。 |

相关实现见 [Router](../../services/control/src/skein/router.py)、[准入与直通](../../services/control/src/skein/triggers.py)、[节点运行时](../../services/node-agent/node-agent.mjs)、[外部 Watchdog](../../services/control/src/skein/watchdog_agent.py)。

《设计探索》§7.1 用耗时工具替代编码，去掉直通后实验中的 Router 决定数约增加 30%，任务完成时间相近。§7.2 用真实 Router 模型与模拟 Worker 观察积压批处理。Skein 因此先测「固定输入回放下，每个有效跟进产生多少 Router 决定」，再用真实仓库测「从工作请求到可验收提交」的时延与质量。批大小、模型选型和分片时机由这两组数据决定。

DeepSeek 公开原型的《001 Domain model》区分了关联线索（Correlation）和事件订阅（Subscription）。Skein 采用这一边界。PR 中引用某张工单只提供可读的关联线索。实际投递还须有经核实的 Thread 映射、有效订阅与原有仓库权限。只读观察者可以看到授权范围内的变化，写权限只授予当前写订阅。公开原型的 README 将其范围限定在单仓。Skein 的跨仓协调属于自己的扩展。

## 2. 组件与信任边界

下图为目标架构。实线表示同步请求或事务访问，虚线表示持久事件、后台工作或通道消息。图中的独立验证器由控制面调度，运行在与编码 Worker 隔离的执行环境。前两个阶段沿用单实例 SQLite 和本地文件存储。

```mermaid
flowchart TB
    subgraph ext["外部渠道"]
        C["Issue、PR 评论或 IM 的连接器"]
    end
    subgraph control["控制面"]
        A["触发网关与确定性准入"]
        R["Router 与待决事件"]
        D["派工、写订阅与 Node Channel"]
        Q["交付候选、验证策略与人工验收 API"]
        O["可靠出站队列与 Forge 适配器"]
        DB[("领域库与会话索引")]
        U["按节点与 Worker 归属校验的上传 API"]
        BL[("转录与证据文件")]
    end
    subgraph execution["节点执行面"]
        N["Node Agent"]
        W["本地编码 Worker"]
        V["隔离的独立验证器 · 0.3"]
    end
    subgraph people["人类与外部服务"]
        H["已登录审阅者、控制台与外部身份源"]
        G["代码托管平台"]
        M["模型网关"]
        WD["外部 Watchdog"]
    end
    C -->|"边界 1 · 发布事件"| A
    A --> DB
    A -.->|"待选仓"| R
    A -.->|"已有写订阅"| D
    R --> D
    R --> M
    D --> DB
    D -.->|"边界 2 · 反向连接上的派工"| N
    N -.->|"进度、结果与确认"| D
    N -.->|"边界 3 · 启动与回收"| W
    N -->|"转录上传"| U
    U --> BL
    U --> DB
    W --> M
    N -->|"修复分支"| G
    D --> Q
    Q --> DB
    Q -.->|"指定提交与验证策略"| V
    V -->|"只读取得指定提交"| G
    V -.->|"独立回执"| Q
    Q -.->|"建草稿 PR、状态通知"| O
    O --> G
    O --> C
    H -->|"边界 4 · 人工验收"| Q
    H -->|"人工合入"| G
    WD -->|"内部 API 观测"| D
```

| 边界 | 基线能力与限制 | 目标契约 |
| --- | --- | --- |
| 1 · 连接器 → 控制面 | 公共接口校验连接器令牌、来源并限流。按固定来源读票。签发为 `*` 的连接器读路径仍按字面来源过滤。 | 认证来源、限制请求体、按连接器授权范围读写。来源消息提供内容和关联，授权主体由服务端确定。出站回调按允许目的与接收端身份投递。 |
| 2 · 节点 ↔ 控制面 | `node.register` 校验令牌与 `node_id`。转录上传检查 Worker 与工单归属。通道对非空 `worker_id` 作归属检查，部分帧仍需补齐对象绑定。 | 写帧须绑定当前节点、Worker、派工和对应触发。已释放 Worker 在重连时继续释放，已吊销令牌保持失效，迟到帧仅收敛确认与审计。 |
| 3 · 节点 → Worker / 验证器 | 独立 worktree、HOME 与环境白名单已存在。默认隔离由节点或外层容器承担，L1 需宿主支持。编码和验证在同一节点同一工作树。 | 宿主管理分支、取消、超时、进程与凭据。编码凭据限仓和用途。独立验证只读取指定提交，用受信策略运行于临时环境并以独立身份报告。 |
| 4 · 人、机器身份 → 内部 API | 权限矩阵将 `ticket.review` 和 `router.chat` 限于获权登录会话。审阅角色从 admin 起。节点及连接器有各自的入口。 | 授权统一在 `skein/access.py` 定义，各路由声明 `require(...)`。从信道回来的验收请求仍须识别人并验证权限，普通评论和 Watchdog 事件只驱动被授予的动作。合入由代码托管平台的人类权限控制。 |

各边界的校验见[公共 API](../../services/control/src/skein/public_api.py)、[通道处理](../../services/control/src/skein/channel.py)、[Worker 环境](../../services/node-agent/worker-env.mjs)、[权限矩阵](../../services/control/src/skein/access.py)。

## 3. 从首次报告到草稿 PR、跟进与人工验收

以下目标时序以单仓交付为例。首次派工前先落库已在基线实现。待决事件的可靠投递、随版本变动的审批、独立验证分别依赖第 6 节列出的阶段。

```mermaid
sequenceDiagram
    participant C as 原信道连接器
    participant P as 准入与领域库
    participant R as Router
    participant D as 派工与回执
    participant W as 节点与 Worker
    participant G as Forge
    participant V as 独立验证器
    participant H as 获权审阅者
    C->>P: 提交 source、external_id 和 thread_key
    P-->>C: 返回已持久化的触发与关联工单
    P-->>R: 未订阅的新事项
    R->>D: 选择仓库并派工
    alt 无可用节点
        D-->>R: 保留 staged 及未派原因
    else 已有节点
        D->>D: 事务写入 assigned、worker 与 pending dispatch
        D-->>W: worker.create，收到 worker.created 后下发 dispatch
        W-->>D: ack 或 progress
        alt 在途节点离线后超过心跳宽限，或派工长期无更新
            D->>D: repair 使旧派工失败、工单回 staged 并释放写权
            W-->>D: 重连后对账，重放可能的旧结果
            D-->>W: 审计并 ACK 迟到帧，回收旧 Worker
        else 编码失败或执行超时
            W-->>D: 按派工重放失败结果
            D->>D: 记录失败并将工单退回 staged
        else 编码完成
            W->>G: 尝试推送修复分支
            W-->>D: 上报 head、push 状态和节点验证
            D->>D: 原子记录本轮候选、回执与 review
            D-->>W: 持久化后 ACK
            opt 推送成功且启用 Forge 适配器
                D-->>G: 出站任务创建或找回草稿 PR
            end
            opt 启用独立验证且可信仓库可读到候选 SHA
                D-->>V: 拉取精确提交并按策略验证
                V-->>D: 独立身份、提交、策略与结果
            end
            opt push 失败
                D-->>C: 返回推送错误及待处理事项
            end
            opt 同一 Thread 在审阅期间有跟进
                C->>P: 新 external_id，已绑定的 Thread
                P-->>W: 经通道按 trigger_id 直投当前写订阅
                W-->>D: steer_applied 与本轮候选
                D-->>W: 幂等确认
                opt 本轮产生新提交且策略要求独立验证
                    D-->>V: 为新 SHA 重新请求验证
                    V-->>D: 报告新 SHA 对应的结论
                end
                D-->>C: 更新本轮回执和已有 PR 的状态
            end
            H->>D: 审阅候选并 approve 或 reject
            alt 请求通过时提交已变化或所需验证未满足
                D-->>H: 保持待审，返回当前候选或缺少的证据
            else 驳回或通过已提交
                D-->>W: 关闭写订阅、释放执行资源
                opt 已通过且决定合入
                    H->>G: 按代码托管平台的分支规则人工合入
                end
            end
        end
    end
```

**当前实现。** `collectResult` 在启用推送且存在提交时先尝试 push，再同步执行 `VERIFY_COMMAND`。编码成功的 `result.ok=true` 可同时伴随推送失败、验证失败或缺少验证。控制面写 dispatch 和节点回执，将工单迁移到 `review`，随后在有适配器、已推送且有分支时调用 Forge，最后回 `result.ack`。PR 地址、进入待审、人工通过是三个独立事实。验收接口当前既不检查 PR 地址，也不读取远端分支 HEAD。依据为 `services/node-agent/node-agent.mjs:338-367`、`services/control/src/skein/channel.py:495-545`、`services/control/src/skein/api.py:442-471`。

**恢复时间。** 节点在宽限内恢复时，控制面对账上报的 Worker 清单，可向仍有在途派工的空闲 Worker 补发 dispatch。节点收到注册确认后重放待确认结果。无可用节点时工单保持 `staged`。执行中节点断开后，恢复循环以 `last_seen` 而非断开时刻计宽限。在途派工的节点心跳超过 60 秒未更新，或派工 `updated_at` 超过 2 小时未更新，可被约每 15 秒运行的 `repair` 回收。验证耗时超过心跳窗口且触发回收时，迟到结果按终态处理。验证命令超时本身在当前节点会形成错误回执，若未被回收且编码成功，工单仍可进入 `review`。见 `services/control/src/skein/repair.py:16-62`、`services/control/src/skein/api.py:265-276`、`services/node-agent/node-agent.mjs:300-327`。

## 4. 状态、数据权威与验收规则

### 4.1 工单与派工分开收敛

图中 `staged`、`assigned`、`running`、`review`、`done`、`rejected` 是现有工单状态。人工分支的守卫按目标契约标注。控制面即使未收到 ack 也接受来自在途派工的成功结果，故保留 `assigned → review`。

```mermaid
stateDiagram-v2
    [*] --> staged
    staged --> assigned: 持久化派工
    assigned --> running: ack 或首个 progress
    assigned --> review: 成功结果先于 ack
    running --> review: 编码成功并记录候选
    assigned --> staged: 失败、取消或回收
    running --> staged: 失败、取消或回收
    review --> review: 接受跟进并替换候选
    review --> done: 有权的人通过当前候选
    review --> rejected: 有权的人驳回
    done --> [*]
    rejected --> [*]
```

- **Dispatch** 描述一次派工。正常状态为 `pending → created → dispatched → done`，失败写 `failed`。现有取消写 `failed` 及 `detail=cancelled`。首次运行的 `done` 保持不可逆，可以释放该次执行占用的容量。
- **Worker / Subscription** 描述可继续使用的执行会话与写入权。首次成功、开启留存后 Worker 为 `idle`，同一 Thread 可继续交给它。目标将每个新跟进单独持久化，按有效写订阅、仍开放的工单及轮次检查回报。某一时刻每个 Thread 至多一个活跃写订阅，替换 Worker 时撤销旧写入权。基线仅查询最新的一条，数据库尚无相应唯一约束。调度器按在途 dispatch 计容量，留存的 idle Worker 仍占用磁盘与本地会话，需单设留存配额和回收策略。
- **Trigger** 的 `recorded` 表示保留原事件，`routed` 表示与工单关联，`delivering` 表示选择直通目标。控制面须记录送达、执行、应用结果或退回的具体理由。目标在首次派工已 `done` 且工单仍为 `review` 时允许跟进，按 `trigger_id` 幂等完成。本轮尚在执行时，界面提示候选更新中。过期结果只能产生审计记录。
- **审批** 始终要求获权人类。基线默认开启 `SKEIN_REVIEW_REQUIRE_VERIFICATION`，查询工单最近一条验证，对 approve 和 reject 都生效。目标在 `review` 中允许直接驳回。通过时以人所见的预期候选版本条件更新，默认需符合验证策略。检查与状态转换同一事务提交。若新跟进已受理且未结束、版本已变或策略要求的回执缺失，通过请求保持待审。驳回可结束当前工作并撤销在途轮次的写权。验收审计同时记录实际生效的策略。远端分支可独立变更，最终合入须由 Forge 的分支规则核对实际提交。

当前转换和回执拼装分别见 `services/control/src/skein/channel.py:410-457`、`services/control/src/skein/channel.py:643-705`、`services/control/src/skein/api.py:442-471`、`services/control/src/skein/ui_api.py:149-172`。

### 4.2 哪一份状态能证明什么

| 数据权威 / 现有对象 | 能证明的事实 | 目标写入约束 |
| --- | --- | --- |
| 领域库 · `threads`、`triggers`、`tickets` | `(source, thread_key)` 关联同源讨论，`(source, external_id)` 标识一次输入，工单状态记录控制面的决定。 | 跨信道关联记录外部对象与 Thread 的显式映射及来源。不同系统中相同编号不自动归并。重复输入返回原结果，同一标识的冲突内容显式报错。 |
| 领域库 · `workers`、`subscriptions`、`dispatches`、`verifications` | 指出谁有执行权、哪个派工产生哪个节点回执。当前 `_receipt` 分别取最新派工和最新验证，两者可错配。 | 唯一候选至少用 `ticket_id + dispatch_id + 非空 head_sha` 标识。跟进再关联 `trigger_id` 与单调轮次，并可绑定验证策略版本。节点与独立 runner 各自署名。同一提交的重跑须标明次序和策略。展示与审核读取同一候选。 |
| 领域库 · Router 三表、`outbox`、`audit`、`llm_calls` | 记录对话、决策及已有审计。`router_turns` 有单会话 `running` 唯一索引，目前直接写终态。控制面 `outbox` 有表，现有状态回调走后台线程。 | 启动 Router 轮次时领取事件并记 `running`，完成时一次写决定及待投递事项。出站按目的和业务事件去重、记录尝试和错误、租约过期可重新领取，超出重试上限转人工处理。 |
| 会话索引与 Blob · `transcript_turns`、内容寻址文件 | `(worker_id, turn_index)` 定位一轮，摘要验证内容。转录上传可晚于结果到达。 | 先原子写完整文件，再提交索引。同键同摘要重试即返回，同键异摘要报冲突。恢复演练按索引核对文件与摘要。 |
| 节点本地状态 · worktree、HOME、待发帧与转录队列 | 节点可重连、重放部分结果、继续本地会话。未推送提交可能只在这台机器。 | 执行和推送前记录轮次，结果持久化后等待 ACK。回收前区分已推送、待重试、仅本地存在的材料。仅对可恢复的工作树自动按 TTL 回收。 |
| 代码托管平台 · 分支、提交与 PR | 可拉取的提交、远端分支与 PR 合入状态由 Forge 决定。控制面的 `pushed` 是节点上报值，`done` 是 Skein 人工通过。 | 需要独立验证时，从受信仓库拉取精确提交，保存仓库、SHA、策略、runner 身份、结果和证据索引。草稿 PR 的建立与更新均可单独重试，分支变化使此前验收依据待重新核对。 |

数据表和存储实现见[数据库定义](../../services/control/src/skein/db.py)、[转录索引与文件](../../services/control/src/skein/session_store.py)、[待确认节点帧](../../services/node-agent/outbox.mjs)、[状态回调](../../services/control/src/skein/notify.py)。

## 5. 重试、故障恢复与可证伪的结果

跨进程消息按至少一次投递设计。落库去重只能约束库内写入。Git push、创建 PR、运行模型和发送信道回复均可能在外部成功后、本地持久化确认前中断。Microsoft Learn《Durable Task Programming Model: Orchestrators, Activities, and Entities》的 Activities 一节也描述了此类重复执行窗口。这里借用这条交付语义，保留 Skein 现有的 SQLite 与反向通道。

| 故障窗口 | 基线观察 | 目标恢复与验收观测 |
| --- | --- | --- |
| 收到触发后、发 steer 前崩溃，或连接器重送 | `ingest` 带唯一键，但已有 `delivering` 行也会返回 `direct=True`。HTTP handler 据此再次推送。 | 触发和投递意图同事务写入，发送失败可重新领取。节点按 `trigger_id` 持久去重，控制面按同键提交一次结果。两次相同请求和一次断线后只出现一次有效跟进。 |
| 在途节点离线、取消后重连 | 重连对账释放未知 Worker，补发在途空闲 Worker 的 dispatch。已登记 Worker 按节点所报 busy/idle 被更新时，还没有排除库中已释放的情况。 | 重连带派工和已确认轮次，依领域库的有效归属决定补发、ACK 或释放。恢复后终态不复活，过时节点不可取得新写订阅。 |
| 验证过慢或子进程超时 | 验证目前用 `spawnSync`，会阻塞同进程心跳。编码的普通失败分支直接发送 result，未经过节点待确认文件。 | 验证与 Git 耗时操作异步执行。取消/超时后等待进程退出再清理，成功与失败均持久化结果。跨越心跳宽限的正常验证期间仍有心跳，一次失败只占一次派工。 |
| 已写 dispatch 终态，后续回执或 `review` 尚未写入即崩溃 | 连接启用 autocommit。首次成功处理有多次独立写入。重放已终态 result 时会直接 ACK。 | 在同一事务中写结果、回执、候选、工单迁移以及对外意图。事务完成后 ACK。示例断点放在事务提交后、发送 ACK 前，重启后同一候选和回执均只有一份。 |
| PR、推送或回调响应丢失 | 失败的 push 可保留 `push_error`。Forge 开单异常写 `pr_error` 审计。GitHub 适配器遇 422 会查询已有开放 PR。现有回调没有持久重试。 | 回查指定仓库、分支与目标基线后找回 PR。确认已有同一提交才视作推送成功。不确定的结果可见并待对账。回调使用稳定投递 ID，接收端可去重。无法确认时展示最后错误及人工重试入口。 |
| 数据、磁盘或执行节点不可用 | schema 版本为 2。旧库版本拒绝启动。备份脚本仅备份数据库。仅凭 SQLite 无法还原转录字节或未推送的工作树。 | 恢复包涵盖一致的 DB 快照及其引用的 Blob。演练恢复后校验文件摘要、工单状态、未决投递与代码引用。要支持已有部署升级时先提供迁移与回滚演练。 |

其中 0.1.x 先保证本地结果及审批事务完整，0.2 增加跨进程投递和出站意图的持久恢复。对应实现为 `services/control/src/skein/triggers.py:92-127`、`services/control/src/skein/public_api.py:218-226`、`services/control/src/skein/channel.py:138-188`、`services/control/src/skein/channel.py:446-540`、`services/control/src/skein/db.py:270-287`。已有测试覆盖终态拒绝迟到结果、重连补发、派工先落库等局部性质。上表的整条恢复轨迹是后续验收用例。[通道测试](../../services/control/tests/test_channel.py) · [回收测试](../../services/control/tests/test_repair.py) · [备份脚本](../../deploy/scripts/backup-skein.sh)

## 6. 按证据引入扩展

| 阶段 | 架构增量 | 可以推进下一步的证据 |
| --- | --- | --- |
| **0.1.x · 修通现有交付链** | 单进程 SQLite 写入明确事务所有权，节点异步运行验证并回报，留存跟进可以更新候选，审阅区分通过与驳回。修复演示镜像与验证命令的运行时依赖。 | 在离线假服务和真实本地节点分别走通首次提交、跟进、重放、退回和审批。验收者能指出通过的是哪个 SHA，失败验证可驳回，断线不会多出派工或 PR。 |
| **0.2 · 连续主干** | 同一工单只写一个仓库。支持从多个候选仓库选其一，按需召回、可靠 Router 收件与出站，以及首个真实双向信道。留存到期后可凭已推送分支重开。 | 同一讨论的一条评论可追到有效 Worker、变更提交和回信。活跃写订阅直通无需新增 Router 决定。仓库不明、执行已释放、发送失败都有可恢复状态。 |
| **0.3 · 可验证交付与多仓** | 独立 verifier（隔离 runner 或受信 CI）、凭据代理、有依赖顺序的 ChangeSet。每个仓库保有自己的派工、候选和 PR。临时预览由消费它的验收场景启用。 | 新 SHA 须取新证据。验证来源、策略与提交任一不匹配时通过操作被阻止。联合验收逐仓列明提交和依赖。失败可局部重试，跨仓合入由人安排。 |
| **0.4 · 规模化按需触发** | 多副本或租户隔离出现真实需求后，再评估 Postgres、对象存储、节点连接归属、分区队列及默认容器隔离。 | 用峰值事件重放、写锁等待、恢复时间或租户隔离要求说明瓶颈。需验证在新后端上相同的候选、审核与恢复契约仍成立。 |

容量先看 Router 的排队时延、每个有效跟进的模型决定数、心跳间隔、出站积压年龄，以及「产生候选 → 人工验收」的时长。Worker 数、转录行数或草稿 PR 数都不能单独量出人是否少花了时间。试点可补记每个已验收工单需要人重新提供上下文的次数，并与同类任务的人工派工基线比较。

### 接入新实现时沿用的契约

| 接入对象 | 当前实现入口 | 新实现应保留的行为 |
| --- | --- | --- |
| 身份源 | `Authenticator`，支持配置加载 Python provider。[加载器](../../services/control/src/skein/auth_providers/__init__.py) | 解析身份后，路由用控制面的权限矩阵决定动作。相同主体经不同 provider 登录应得到相同的操作权限。 |
| 外部信道 | 连接器调用公共 Trigger API。出站由通知通道发送。[入站](../../services/control/src/skein/public_api.py) · [出站](../../services/control/src/skein/notify.py) | 同一外部事件重送只产生一次业务效果。双向适配器保存可审计的回信目的，能区分自己的回复与人的新要求。 |
| Router 模型 | `ChatModel.complete`，控制面组装时注入。[模型协议](../../services/control/src/skein/llm.py) · [Router](../../services/control/src/skein/router.py) | 模型输出动作建议，控制面检查权限及工单状态。替换模型可用相同的事件序列比较决策和成本。 |
| 代码托管 | `ForgeClient` 有 GitHub 实现和替身契约测试。[适配器](../../services/control/src/skein/forge.py) · [测试](../../services/control/tests/test_forge.py) | 能识别仓库、解析目标分支、创建或找回草稿 PR。合入始终由有权的人在托管平台操作。 |
| 编码 Agent | 节点用 `CLAUDE_BIN` 启动兼容既有参数与 stream-json 的 CLI。[节点运行时](../../services/node-agent/node-agent.mjs) | 第二个适配器需证明会话续做、跟进、取消与结果回传。仅替换可执行文件路径不足以声称支持另一种协议。 |
| 验证后端 | 当前由节点执行 `VERIFY_COMMAND`，独立后端列入 0.3。[扩展设计](../extending.md) | 受信 runner 接收仓库、精确 SHA 与策略，报告独立身份和证据。现有节点回执保留其来源标记。 |
