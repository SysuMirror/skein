# 本地端到端实验：用 Skein 迭代一个真实小项目

> 状态：实验记录 · 2026-12-16。本页已脱敏：没有真实域名、账号或仓库地址。
> 结论先行：**闭环是通的，弱模型 + 真实仓库会把每一处“靠约定”的地方撞开。** 本轮一共暴露
> 30 多个问题，其中 17 处已经修在代码里（第 4 节），其余列在第 5 节。

## 1. 实验设置

- Skein 控制面 + 一个节点，目标仓库的 `origin` 指向本地 bare 仓库：分支会真的被推送，
  但不推到远端、不开真实 PR。
- Coding 模型：一个小的量化 Qwen4 级模型，经一个同时支持 OpenAI 与 Anthropic Messages
  协议的网关；agent runtime 是 Claude Code。Router 用同一个模型。
- 目标项目：React + FastAPI 的十人狼人杀（规则引擎是纯 Python，带 pytest）。它自身的基线
  是红的：一套测试挂起、五个测试失败、按 README 新装依赖会直接收集报错。
- 我扮演用户，从五个渠道提需求：控制台手工工单、Router 对话、公开 API（论坛连接器）、
  签名 GitHub webhook、工单运行中的 follow-up。

## 2. 结果一览

| 需求 | 渠道 | 结果 | 用时 |
| --- | --- | --- | --- |
| 新增一行 Markdown（冒烟） | 控制台 | 完成；此前因一个误导性的 `402` 连续失败 4 次 | 19 分钟 |
| 血月规则（中等特性，约 10 个文件） | Router 对话 | 3 次超时，被失败封顶扣留给人 | 3 × 8 分钟 |
| `/health` 暴露一个开关（最小） | 控制台 + 结构化验收 + 运行中 steer | 完成，节点与控制面双重验证通过，实测通过 | 137 秒 |
| README 加一行 | Router 建单 + 点名派工 | 完成，实测通过 | 82 秒 |
| 女巫不能毒自己救过的人 | 论坛连接器 + 原帖里两条评审跟进 | 完成；撤回越界的前端改动后通过，实测通过 | 174 秒 + 两次跟进 |
| 白痴角色 | GitHub webhook，可信作者 | 被 Router 误派，人工取消；工单仍在等人处理 | — |
| 同一 issue 下不可信作者的“越权”评论 | GitHub webhook，`NONE` | 只记为证据，没有建单，也没有改动任何工单 | — |

范围小、带结构化验收、有硬边界的工单 1–3 分钟完成；同一个模型在没有边界的冒烟工单上花了
19 分钟，在中等特性上三倍预算也做不完。

## 3. 走通了什么

- **五个入口都汇到同一条链路**：手工工单、Router 建单、连接器、GitHub 评论、follow-up。
  可信作者建单并绑定 issue，不可信作者只留证据。
- **交付与验证**：worker 在独立 worktree 提交、推送分支；节点跑验证命令，控制面在一次性
  worktree 里对同一个 head 再跑一遍，两张回执分开存。
- **原渠道的“请修改”**：在论坛原帖回复评审意见，保留的 worker 40 秒内撤回了前端改动并
  新增一个提交；新候选重新过了双重验证，然后才批准。
- **人审是硬闸**：机器令牌审批是 403，只有登录的人能批准，决定写入账本。
- **Context Bundle** 能把一张工单的简述、交付状态、路由决定和整条讨论串起来，Router 的
  状态问答现在就靠它。

## 4. 暴露的问题与已落地的修复

### Worker 与执行环境

| 问题 | 现象 | 修复 |
| --- | --- | --- |
| Windows 上 worker 没有自己的 profile | 只下发 `HOME` 时 Claude Code 找不到配置目录，没有使用下发的网关变量，报一个假的 `402 Insufficient Balance` | `workerProcessEnvironment` 同时下发 `USERPROFILE` |
| 杀掉 agent 后留下孤儿进程 | Git-bash 与 pytest 进程在超时和节点关停后继续运行，worktree 删不掉 | 按 worker HOME 匹配并 `taskkill /T` 整棵进程树 |
| 超时的结果文案是旁白 | 回执写的是 agent 的最后一句“Now append the tests…”，不是超时 | 失败时报告真实原因与时长 |
| 超时等于丢掉已完成的工作 | 两次尝试里实现与验证都已完成，只是没来得及提交 | `WORKER_SALVAGE_ON_TIMEOUT=1`：对 worktree 原样跑验证，通过才提交并注明未完成 |
| 提示词没有验收标准和验证命令 | agent 跑全量测试、装依赖、`sleep` 等通知，一行 md 用了 19 分钟 | 派工携带验收标准、复现步骤、精确验证命令和范围规则 |
| 工具白名单是前缀匹配 | 被拒后，agent 把允许的验证命令放在前面、把额外文件追加在后面 | `WORKER_STRICT_TOOLS=1`：验证命令经一个忽略参数的包装脚本执行 |
| 没有 git 身份 | 模型自己从历史里找一个作者 | worker 默认带 `Skein Worker` 身份（可覆盖） |
| 超时不可配 | 只有写死的 20 分钟 / 10 分钟 | `WORKER_TASK_TIMEOUT_MS`、`WORKER_VERIFY_TIMEOUT_MS` |

### Router

| 问题 | 现象 | 修复 |
| --- | --- | --- |
| 不容忍工具调用的形状 | 参数平铺时被当成空参数，回复却说“已建单并派工” | `tool_call()` 兼容平铺参数；有动作失败就返回确定性的结果，不采用模型的叙述 |
| 思考型模型打穿 JSON 协议 | 真实提示词下 3 次里 2 次返回空内容，1 次返回 `<tool_call>` 文本 | `SKEIN_LLM_MAX_TOKENS`、`SKEIN_LLM_EXTRA_BODY`；解析器容错；空回复重试一次 |
| 状态问题得到 “I do not have a reply.” | 模型不给 JSON 时 Router 什么也不做 | 消息里点名的工单一定被 inspect，并用 Context Bundle 生成确定性回答 |
| **派了没点名的工单** | 让它建一张 README 工单并派出，它把另一张在场的工单派了出去 | 对话里派工/取消只作用于用户点名的工单或本轮新建的工单，否则等人确认；回复追加真实动作记录 |
| 一轮里“建单 + 派工”做不到 | 模型生成派工参数时还不知道新工单编号 | 允许用本轮刚建工单的 thread_key 引用 |
| 准入没建票也报成功 | 摘要太短被记账，动作却返回成功 | 没建出票就返回 `ticket_not_created` |
| 主动派工无限重试 | 失败后每 30 秒再派一次，90 秒 4 个 worker | 退避 + 失败封顶，之后落一条待人处理的决策 |

### 接入与评审

| 问题 | 现象 | 修复 |
| --- | --- | --- |
| 公开 API 静默丢字段 | 正文字段名写错时内容被丢弃，工单与 steer 只剩标题，而 steer 仍记为“已应用” | `text` 作为 `description` 的别名被接受 |
| 一条“无需改动”的续办把交付改成“未推送” | head 没变却在回执里显示未推送，会挡住要求交付的验收 | head 相同时保持已推送 |

## 5. 还没解决的问题（按优先级）

1. **范围约束没有硬执行。** 工单写明“不要改前端”，worker 仍改了两个前端文件和一个文档，
   而验证命令只覆盖后端，这些改动完全没有被验证过。需要：可机器读取的路径白名单/黑名单，
   越界改动在提交前被拦下或至少在回执里标红；前端改动自动触发类型检查或构建。
2. **“请修改”不是一等评审结论。** 评审人只能在原帖回复，工单始终保持可批准状态；拒绝则
   直接关闭工单。需要 `request_changes`：记录到决策账本、把工单置为“修改中”、关联到具体
   候选 head，并让收件箱出现一张“等修改”的卡片。
3. **steer“已应用”不等于“已满足”。** 两条跟进都记为 `done`，而 worker 实际什么也没做。
   需要逐条跟进的接受/拒绝结果，以及“要求修改但候选没变”时的显式信号。
4. **弱模型的预算与拆分。** 中等特性三倍时间仍做不完。需要按工单的时间与 token 预算、
   超时前的“收尾并提交”提醒、以及 Router 把大需求拆成小工单的能力。
5. **回执只显示最后一轮的 diff。** 续办之后回执里的提交与 diffstat 是那一轮的，不是候选相对
   基线的累计改动。评审界面应始终展示候选的完整 diff。
6. **仓库基线体检。** 目标仓库的全量测试本来就挂起，但直到第一个 agent 卡住 10 分钟才有人
   知道。登记仓库时应先在基线提交上跑一次验证并记录“全量测试是否能在限时内结束”。
7. **工单级的验证与权限。** 验证命令、超时、工具权限都是节点级的，不能按工单覆盖。
8. **字段命名不一致是连接器作者的坑。** `description` / `text`、`requester` / `actor` 在不同
   入口含义相同、名字不同，错了也不会报错。应当统一，并对未知字段返回 422。
9. **可观测性。** 连续失败只在 signals 里各记一条，收件箱和日志都不聚合；一条命令卡 10 分钟
   时进度条没有任何“疑似卡住”的提示；决策卡片只有原因代码，没有失败原文和建议动作。
10. **从 GitHub 评论建的工单用 issue 标题当标题**，真正的需求留在摘要里。
11. **批量确认没有出口。**“把待派的工单都派出去”会被逐张扣留，只能一张张点名确认。

> 同日后续修复：本节 11 项与实验中的主要 bug 已全部落地——第 1 项范围约束硬执行（`scope`
> allow/deny 路径规则、回执标红、验收硬闸）、第 2 项 `request_changes`、第 3 项逐条跟进结果
> 与接受/拒绝、第 4 项按工单预算（`execution` 覆盖、`token_budget`、可选收尾提醒）与
> Router `split_ticket` 拆分、第 5 项累计 diff、第 6 项仓库基线体检（`BASELINE_COMMAND`）、
> 第 7 项工单级验证/超时/工具覆盖、第 8 项未知字段 422 与字段别名统一、第 9 项扣留详情与
> 卡住信号、第 10 项 GitHub 评论标题、第 11 项 `/dispatch all`；手动派工接口的参数与报错
> 顺序、Router 建单的结构化验收标准也已修。仅第 1 项提到的“前端改动自动类型检查或构建”可
> 通过工单级 `execution.verify_command` 指定，尚未做成按路径自动触发。

## 6. 复现要点

1. 控制面用 `headers` 认证即可扮演用户；节点、控制面的 env 文件放在仓库之外。
2. 目标仓库克隆两份：一份给节点，一份给控制面做独立验证；`origin` 指向本地 bare 仓库。
3. 用一个虚拟环境装目标项目的依赖，并把它放在控制面与节点的 `PATH` 前面——验证命令在
   两侧用的是同一个解释器。
4. 先在基线提交上手动跑一遍验证命令，确认它是绿的、并且能在限时内结束，再开始派工。
5. `WORKER_STRICT_TOOLS=1`，并让验证命令只覆盖快速、稳定的那部分测试。
6. 网关若默认开启思考，用 `SKEIN_LLM_EXTRA_BODY` 关掉，并把 `SKEIN_LLM_MAX_TOKENS`
   调到能装下回答的大小。

## 7. 第二轮实测（同日，新功能落地后）

- **拆分到交付**：Router 把一张“骑士角色”需求拆成 3 个子工单（各自带验收标准、
  路径范围和 `execution` 覆盖），父工单变为 `split`；三个子工单全部批准为 `done`。
- **基线体检**：节点注册即得到 `verify=passed`、`full=timeout`（全量测试 120 秒超时），
  结果进入 Context Bundle 的 `repo` 切片和工单回执；手动重探会刷新记录。
- **预算与收尾**：180 秒总预算的子工单在 120 秒时收到收尾提示，60 秒内提交并通过验证；
  30 秒的小预算轮次按预期中止。实测暴露并修掉了一个计量缺陷：流式 `assistant` 事件里的
  usage 只是部分 `message_start` 值且按内容块重复，按它累加会严重低估真实用量；现在按
  消息 id 合并 CLI transcript 的完整 usage 与流式 usage，续办轮次只计本轮。
- **评审与范围**：`request_changes` 评论直接交给保留的 worker 完成修改（两次分别新增
  提交并重新通过双边验证），`changes` 收件箱在等待修改时出现、新 head 后清空，跟进
  记为 `changed` 并接受评审结论；把范围临时收窄后批准返回 `409 scope_violation`，恢复
  后成功。
- **继续实测又修两处**：`/dispatch all` 在节点容量已满时把被拒绝（`no_node`）的工单也
  算作已派发，回复改为列入 “Not dispatched” 并带上原因；带 `@bot` 提及的 GitHub 评论
  标题原先保留了提及与 Markdown 标记，现在会先剥离开头的提及和标记再取需求首行。

## 8. 第三轮实测：继续迭代目标项目（2026-12-18）

- **猎人**（`SK-81FC69AF`）：补验收标准、只改后端的范围与快速验证命令后，约 4 分钟
  （含收尾提醒）通过双边验证；目标仓库里已有部分猎人实现，worker 补了 5 个规则测试并
  清理了死代码，人工复跑通过后批准。
- **血月规则**（`SK-E5981F54`，此前两次 8 分钟超时）：缩小验证命令到两个规则测试文件、
  给 6 分钟预算并写清验收标准后，约 4.5 分钟完成（8 个后端文件），但 worker 把新测试
  写到了一个不在验证命令里的新文件，节点与控制面验证都没有跑到它；评审手动复跑全部
  9 个新测试和其他快速测试才确认通过。worker 提示词已补上“把新测试放进验证命令已运行
  的文件里”，避免再次出现“验证过了但新测试没跑”。
- **白痴角色**（`SK-86F5852B`，从零新增）：同样的范围与执行覆盖下约 2.6 分钟一次完成
  （4 个文件），测试写进已有测试文件并全部经过双边验证；人工复跑 57 个快速测试通过后
  批准。三条工单最终都为 `done`。

## 9. 把目标项目当作线上服务，狼人杀与 Skein 往复迭代（2026-12-18）

- 把已批准的修复分支合成一个部署分支并快进到目标仓库 `master`（模拟人工合并上线），
  在本地启动目标服务的 HTTP/WebSocket 端口，另写了自动对弈机器人探测线上流程。
- 线上/回归里连续暴露、并由 Skein 修复的缺陷：复盘与 trace 接口缺 token 时跳过鉴权
  泄露全部身份；血月夜全狼提名同一目标时没有第二刀；`health` 与 AI 相关测试与现有接口
  不一致；完整一局模拟测试因猎人开枪后未推进子阶段而死循环；白痴角色规则已实现却没有
  进入发牌（新增可选开关 `idiot_enabled` / `IDIOT_ENABLED`，默认关闭，开启时替换一名
  平民）。其中测试修复的第一版被评审以 `request_changes` 打回——worker 用 mock 伪造了
  “未配置即抛错”的测试，修订版才在 LLM 客户端里补上真实的空 key 检查。
- 线上开启血月与白痴开关后，目标项目全量测试 101 项通过、1 项跳过，自动对弈二十余局
  均正常结束。Skein 自身同步迭代了三轮：暂存工单可直接关闭为 `rejected`（控制台
  「关闭这张」、review API、`/cancel`，并在关闭时清掉挂起的 Router 确认）；随后把
  `/internal/tickets/{id}/cancel` 与 Router `/cancel` 的暂存关闭行为统一。

## 10. 再模拟三轮、清理冗余与架构图同步（2026-12-18）

- **场景一：论坛连接器报错 + 超时兜底**。通过公开 API 提交白痴翻牌后仍等待投票 60 秒
  的问题；worker 在 4 分钟预算内没来得及收尾，节点按验证结果回收 worktree 并如实标注
  “超时后保留”，修复与 3 个新测试仍然完整，双边验证通过后合并上线。
- **场景二：运营边界探测**。发现并修掉三处边界行为：对 `done/rejected/split` 工单
  `PATCH` 仍可改写元数据（现在 409 `ticket_closed`）、未知工单 `cancel` 返回 409 而不是
  404、Router `/cancel` 在没有可取消对象时回复 `ok`（现在 `no_live_dispatch`）。
- **场景三：失败与陈旧状态**。用 10k token 预算触发 worker 自动中止，工单正确回到
  `staged` 并可用新关闭能力清理；收件箱暴露两张早已完成的工单仍挂着 `pending_human`
  确认卡片——Router 暂停时不会清理过期确认，且只扫 `dispatch_blocked`。现在暂停的
  tick 也会清理过期 `dispatch_confirm` / `split_ticket_confirm` / `cancel_confirm`。
- **冗余清理**：静态扫描未发现未引用函数、导入或常量；去重了重复的 JSON 解析容错
  （统一用 `db.json_object` / `db.json_list`）、合并两份相同的 safe-int 辅助为
  `db.safe_int`，并把重复的暂存关闭调用收进 `store.close_staged_ticket`。目标项目这轮
  后的全量测试为 114 项通过、1 项跳过。

## 11. 以 Super-agent 原文为纲的迭代 1：Router 语义准入（2026-12-19）

- 在保留确定性 Fast Path（来源/mention/长度/allowlist）与单写者直通、跟进、续办不变的前
  提下，新增可选的语义 Slow Path `SKEIN_ROUTER_INTAKE=1`（默认关闭）：新 Thread 的
  `PROCESS` 事件以 `state=queued` 进入队列；model 模式的 Router 每次 tick 最多取
  `SKEIN_ROUTER_MAX_BATCH` 条排队事件，一次模型调用逐条决定 `ticket` / `record` /
  `ignore`，写入 `routing_decisions`（`scope=intake`）与 `intake` Router turn；`ticket`
  决策可携带经校验的 title/summary/acceptance/scope/execution 并创建或并入 Ticket；
  非法/缺失决策回退建票，模型失败保留队列并挂 `model_unavailable:intake` 决定，退避
  后重试。
- 狼人杀线上实验：论坛里一条“周末聚餐通知”被语义准入判为 `ignore`；一条自然语言的
  “白痴存活时四神死光被误判狼人胜利”反馈被 Router 自动整理为带验收标准、`backend/**`
  范围与测试要求的工单，随后 Router 主动 tick 自动派工，worker 约 1 分钟修复
  `GOD_ROLES` 缺失 IDIOT 的问题并双重验证通过后合并。目标仓库全量测试 116 passed /
  1 skipped。
- 实验中发现给模型的示例包含非法的 `token_budget: 0`，会让模型生成的 execution 校验
  失败并丢掉其中的 verify_command；已从提示词移除并忽略空/零字段。

## 12. 以 Super-agent 原文为纲的迭代 2：Router 目录检索与串行回想链（2026-12-19）

- 给 Router 的 chat 工具增加 `search`：`context.search_directory` 在工单目录中跨 Thread
  检索工单代码/标题/摘要、Thread key 与触发事件文本/payload，按词 AND 匹配（不要求相邻），
  支持 `status` 过滤与 `limit≤10`，返回脱敏摘要、Thread key、触发次数、相关工单号与引用，
  不返回整份 Context Bundle。
- 对话中的只读工具结果（`inspect` / `search`）从“只回填一次”扩展为最多两轮有界 follow-up：
  模型可先 `search` 再对命中的工单 `inspect` 后作答；follow-up 轮只执行只读工具，模型若在
  后续轮提出 `dispatch`/`cancel` 等副作用动作会被忽略；模型未给最终回复时用目录/工单结果
  生成确定性回答。
- 继续保持职责边界：`search` 是持久化行上的有界关键词查询，不是向量记忆库或第二份会话存储；
  后续迭代仍待补 Conversation/记忆、全双工中途接管与独立 Watcdog 控制环等原文能力。

## 13. 以 Super-agent 原文为纲的迭代 3：Watchdog Agent 控制回路（2026-12-19）

- 独立 Watchdog 进程仍不打开领域库：控制面新增 `GET /internal/watchdog/brief`，返回有界
  脱敏快照（确定性信号、活跃派工及最后进度、24h 内失败派工、开放 findings）；
  `watchdog_findings`（schema v11）持久化外部 findings，按 `dedup_key` 在 open 期间幂等，
  `POST /internal/watchdog/findings/{id}/resolve` 以 resolved/ignored 关闭，创建与关闭都写审计。
- `SKEIN_WATCHDOG_AGENT=1`（默认关闭）时，外部 Watchdog 每轮把 brief 交给模型
  （`SKEIN_WATCHDOG_MODEL`，缺省用 `SKEIN_ROUTER_MODEL`），模型只能提出 `note` 或
  `file_ticket`：前者仅落 findings，后者在新建 finding 时额外打开一条 `watchdog` trigger；
  模型不能取消派工、改提示词或直接写数据库。发现并修正 brief 的 `recent_failed` 未按 24h
  过滤、把历史失败反复交给模型的问题。
- 狼人杀功能验证（每轮 3 个独立工单，node 提升到 3 个并发 worker 后并行执行，人工审查合并）：
  - `SK-EB839848` AI 预言家验人结果滞后一夜：首次 90 万 token 预算耗尽仍未收尾，提高到
    250 万后完成；`_submit_seer` 改为当夜即时判定并写入玩家记忆/私信，补 3 个测试；
    验证通过后合并 `75d9621`。
  - `SK-7A76EF91` 策略库 payload 与 library_id 校验：拒绝缺字段/数值错误的策略条目（不改文件）
    和含 `..` 或路径分隔符的 library_id，补 158 行测试；合并 `9aa6e38`。
  - `SK-6EC23BB6` `VOTE_RESULT` 广播时机与平票语义：改到日结算之后广播一次，
    `eliminated_seat` 与 `is_tie` 与真实计票一致，补 109 行测试；合并 `08fd947`。
  合并后目标仓库全量测试 129 passed / 1 skipped，重启线上服务 `/health` 正常。
- 实测：活跃派工期间用本地模型跑一次 Watchdog agent，成功读取 brief（含活跃派工最后进度）
  并通过 findings API 落库、清理；迭代 1 代码、测试与架构图/文档已同步。

## 14. 以 Super-agent 原文为纲的迭代 4：Router 持久记忆与链式召回（2026-12-19）

- 新增 `memories`（schema v12）显式持久记忆：作用域 global / thread / ticket，内容落库前脱敏，
  支持 key 幂等更新、tags/refs/confidence、可选 TTL、软删除与审计；`GET/POST/DELETE
  /internal/memories`（写操作 `memory.manage`）与 Router 工具共用同一存储。
- Router chat 增加 `remember` / `recall` / `forget`：`recall` 只读、可加入最多两轮的有界
  follow-up 链（先 recall 再 inspect/search），follow-up 轮仍忽略 remember/forget 等副作用
  动作；Context Bundle 新增 memory 切片，最多内联 5 条 global/ticket/thread 记忆。
- 实测发现 `recall` 原先按全部查询词 AND 匹配，混合语言/含未命中词的查询（如“werewolf
  验证命令 偏好”）会漏掉已存记忆；改为按命中词数排序的宽松匹配（仍限定作用域/标签/TTL，
  通配符转义保留），补测试后 Router 实测成功召回并回答。后台两轮实测：记忆写入、Context
  Bundle memory 切片、recall 对话均通过。
- 狼人杀功能验证（3 个工单并行）：
  - `SK-EFD94EFC` 狼人 AI 提名落到狼人座位：解析/兜底与引擎均拒绝狼人目标，补 128 行测试；
    合并 `f3cd574`。
  - `SK-EBEE8512` REST `/actions` 与 `/advance` 缺少 token 与人类座位校验：缺失/错误 token
    与冒用其他座位返回 403，补 87 行测试；合并 `5ca521d`。
  - `SK-5879DBF7` 畸形 WebSocket payload 导致连接崩溃：返回 `ERROR INVALID_PAYLOAD` 且连接
    保持、状态和等待项不变，补 128 行测试；合并 `a7e8621`。
  合并后目标仓库全量测试 139 passed / 1 skipped。
- 另一张 `SK-93281702`（每日公屏记忆压缩）worker 在 2.2M token 预算耗尽未完成，已关闭并留待
  后续轮次用更高预算/更聚焦说明重试。

## 15. 以 Super-agent 原文为纲的迭代 5：Thread 观察订阅与多对多事件路由（2026-12-19）

- 复用 `thread_bindings` 的 `observe` 模式实现多对多关注：一张 Ticket 可通过
  `POST /internal/tickets/{id}/subscriptions` 关注多个其他 Thread（最多 50 个观察者），
  不争抢目标 Thread 的唯一 active write 槽；`GET/DELETE .../subscriptions` 管理，
  `GET /internal/tickets/{id}/observations` 读取观察台账。
- 新增 `thread_observations`（schema v13）：每个非 ignored 的 trigger 在 ingest 同一事务里
  为每个观察者 Ticket 记录一条去重观察；Context Bundle 新增 observation 切片，dispatch
  payload 带 `ticket.observations`，node worker prompt 以只读上下文方式内联最近 5 条观察。
- 实测：暂停 Router 后将已完成的 `SK-58A2F25A` 关注到旧工单 Thread，原线程的新 trigger
  被记录进观察台账并出现在 Context Bundle（标题、文本、引用齐全）；退订后不再接收新观察。
  过程中确认跨来源相同 `thread_key` 会解析到不同 Thread：订阅 API 以 `thread_id`（或
  `source + thread_key`）定位，避免歧义。
- 狼人杀功能验证（3 个工单）：
  - `SK-61430D22` AI 信念更新硬化：畸形字段忽略、座位只保留存活非自己整数、嫌疑人/信任
    列表互斥、“我不是狼”不再误判；合并 `9873dea`。
  - `SK-0867ED7A` AI 猎人死亡开枪：选择存活非自己目标并结算，目标死亡且消耗开枪机会；
    合并 `88205e9`。
  - `SK-F8F4B140` 每日公屏记忆压缩（`SK-93281702` 上次 2.2M token 预算耗尽后的重试）：
    夜结算后按规则摘要追加历史天摘要、推进游标且不重复；450 万 token 预算下完成，合并
    `2282495`。
  合并后目标仓库全量测试 155 passed / 1 skipped，重启线上服务健康。

## 16. 以 Super-agent 原文为纲的迭代 6：全双工异步 Router 对话任务（2026-12-19）

- 新增 `router_chat_jobs`（schema v14）持久队列与 `chat_jobs.py`：
  `POST /internal/router/chat/async` 立即返回 202 与 job_id（相同 `client_message_id` 幂等），
  Router 后台队列在会话没有 running turn 时按序消费一个任务并把 reply/actions/tools 写回；
  `GET /internal/router/jobs[/{id}]` 查询，`POST /internal/router/jobs/{id}/stop` 立即取消排队
  任务或取消运行中的 asyncio 任务并清理半写的 running turn；启动 sweep 与持久队列使重启后
  任务可继续。控制面 `recovery_tasks` 纳入队列循环并在 shutdown 取消。
- 实测：前端的同步 `/internal/router/chat` 保留不变，异步接口提交真实模型任务后返回
  queued，后台消费为 done 且中文回复正确；同会话排队的第二条任务在运行中被 stop 后状态
  `cancelled`。
- 狼人杀功能验证（3 个工单）：
  - `SK-88C2F344` 投票前 LLM 信念更新接线：补齐 `LlmPipeline` belief-update 方法并写入 trace，
    `submit_vote` 对非狼 AI 更新并落 `belief_by_seat`，失败静默降级；合并 `ebe64fc`。
  - `SK-799560CF` 被拒绝的人类夜间行动误报成功：`_apply_night_payload` 检查 `ApplyResult.ok`，
    拒绝时返回 `success=false` 与原因且仍可继续输入；合并 `dd4ca3a`。
  - `SK-A7BC1120` 人类预言家验人结果写入私域频道：补 append_private_message，使状态视图、
    复盘与 `private_messages` 仅对本人可见；合并 `1a8f6be`。
  合并后目标仓库全量测试 167 passed / 1 skipped，重启线上服务健康。

## 17. 以 Super-agent 原文为纲的迭代 7：执行环境能力选址与节点排空（2026-12-19）

- 计算/状态/环境分离进一步落到生产：工单 `execution` 增加 `required_capabilities`（最多 8 个
  slug，可循环去重并出现在执行描述里）；节点注册广播 `steer/reuse/verify`，启用基线探测时
  加 `baseline`，启用沙箱时加 `sandbox`。`scheduler.pick_node` 过滤在线、接受目标、容量未满
  且具备全部所需能力的节点；存在在线目标节点但能力不足时 dispatch/resume 返回
  `no_capable_node` 与缺失能力列表；resume 同样遵守能力约束。
- 节点排空：`POST /internal/nodes/{id}/drain` 与 `/resume`（`node.manage`，机器令牌可用）把
  节点状态切为 `draining` / `online`；draining 节点不被新派工选中，但连接和在途 worker
  继续运行；心跳 `touch` 与重注册 `upsert_node` 都保留 `draining` 操作者意图，恢复后待下一次
  心跳刷新 `last_seen`；两次状态变更均写审计。
- 实测：lab 节点注册能力为 `steer/reuse/verify/baseline`；drain/resume 状态切换正确；创建
  `required_capabilities=["sandbox"]` 的探测票，派工返回 `no_capable_node` 并列出缺失能力，
  随后关闭探测票。
- 狼人杀功能验证（3 个工单）：
  - `SK-0F9E0C1D` 白痴角色后端策略与提示词补齐：新增 `backend/data/strategies/idiot.json`，
    在 `library_store` 与 `strategy_library` 角色映射注册 `idiot`，prompt 标签为白痴；合并
    `45c9c9e`。
  - `SK-798106E8` 存活人类狼人每夜收到一次 `WOLF_KILL_RESULT`：修复广播时机，非狼/死亡狼
    不收且同夜不重复；合并 `6e87d5d`。
  - `SK-8D7C812E` 发言回合断线后 `DAY_SPEECH` 死锁：捕获取消并清理悬挂 speech 状态，重连
    后重播 `SPEAK_TURN_START`、人类发言推进索引、AI 发言只记录一次；首次 2.6M token 预算
    耗尽后提高到 5M 并简化说明，第二次完成；合并 `99003bb`。
  合并后目标仓库全量测试 177 passed / 1 skipped，Skein 控制面全量 967 passed / 6 skipped，
  node-agent 81 passed，重启后的控制面、节点与目标线上服务均健康。
