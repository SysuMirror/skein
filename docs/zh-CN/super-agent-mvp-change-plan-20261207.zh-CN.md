# Skein Super-agent MVP 改动计划（develop）

> **状态** 提案 · 2026-12-07
>
> **基线** `origin/develop@4800d96`（本 worktree `2ea6f4e`，代码与 4800d96 相同，仅少一个
> docs-only 提交），SQLite schema v4。
>
> **依据** `docs/zh-CN/architecture-mvp-20261207.zh-CN.md` §3/§4；
> `docs/super-agent/proposal.md` 与 `docs/super-agent/REVIEW-BRIEF.md`（随 `origin/develop`
> 合入可用）；[当前实现状态](../status.md)。
>
> **目标分支** `develop`。所有改动分支从 `develop` 切出、按里程碑合回 `develop`；
> `main` 不动。

---

## 0. 一页结论

1. **MVP 不引入统一 Conversation，也不做 ADR-0003 的完整 Schema v5。** 连续性由
   `Ticket + Thread + 工作记录`承接：讨论绑定、外部对象映射、授权决定各自一张小表。
2. **两条闭环分开完成**：P1 是 GitHub 单仓的连续交付；P2 是论坛反馈与受限服务恢复。
   P0 是真实试点放行，不新增产品面。
3. **每个阶段一次 additive 迁移，只有一个迁移所有者**：P0→v5，P1→v6，P2→v7。
   其他工作包只消费已建表，不得各自 `SCHEMA_VERSION + 1`。
4. **GitHub 入站用签名 webhook，不用 token 轮询**；事件先落库再投递；讨论绑定到
   `owner/repo#N`；已绑定且获权的评论走订阅直通，跳过语义模型但不跳过 ingress/权限/审计。
5. **P1 的六个实现包 + 一个集成门**；P2 的三个实现包 + 一个集成门。按 2–3 个编码 CLI
   并行，P1 约 4.5–6 周、P2 累计约 4.5–6.5 周；若串行则 P1 约 6–8.5 周、P2 约 7–9 周，
   会超出文档估算，见 §9。
6. 开工前需要拍板的六项集中在 §9.4（迁移版本策略、GitHub App 还是 PAT、回复目标规则、
   `rules` 模式 chat 切换时点、信任边界、Router 账本范围）。

---

## 1. 目标、范围与硬约束

### 1.1 阶段范围

| 阶段 | 本阶段交付 | 验收边界 | 估算 |
| --- | --- | --- | --- |
| **P0 · 工单交付试点** | 固定一个团队、仓库、节点与编码 CLI；标准配置验收真实分支、草稿 PR、候选 SHA、人工审批；复验慢 Git 与备份恢复 | A→B 两轮真实交付可重复；远端交付失败有明确可恢复状态；过期候选无法验收 | 2–5 工程日（本计划 4–6：多出 v5 迁移与恢复脚本） |
| **P1 · GitHub 单仓 Super-agent MVP** | 接 Issue、PR 评论与控制台；讨论绑定、持久收件、原地回复、待办；候选续办、授权决定、跟进上下文、换节点 | 两项工作并行；一路 Router 委派、一路原 PR 订阅直投；释放 Worker 后从候选 SHA 续办；重复事件只生效一次；结果回原讨论；模型不可用时明确操作可用 | 累计 2–4 周（本计划 4.5–6 周，见 §9） |
| **P2 · 论坛与服务恢复试点** | 一个论坛板块与上传路径；按证据归并反馈并交付修复；同一路径接业务探测与发布事件，在测试环境演练一种恢复动作；外部 PR 首版读取 diff 与已有 CI | 反馈进展回原讨论；恢复在观察窗口复查；结果未知先对账；生产先观察，单一预案完成权限/回退/升级验收后才启用动作 | 累计 4–6 周（本计划 4.5–6.5 周） |

### 1.2 复用与新增

**保留并复用**：Connector/Trigger 接入、`(source, external_id)` 幂等、Thread 归并、
确定性 admission、持久 dispatch、候选连续性与旧候选 409、节点反向 WebSocket、
节点回执 + 控制面独立复验、push 门、draft PR、人工验收、持久 outbox、控制台只读投影。

**新增**：GitHub 签名入站与讨论绑定、Router 决策账本与降级、授权决定与跨节点续办、
原讨论回复、控制台「待我处理」、服务目录/故障/预案/受限恢复、外部 PR 审阅。

### 1.3 明确不做（留给后续独立决策）

- 统一 Conversation / Dialogue / Context Bundle / memory_versions；
- ADR-0003 的完整 Schema v5 迁移与 Session/Thread 批量回填；
- 多租户、跨仓 ChangeSet、自动合入、自动批准；
- 直接运行不可信外部 PR 代码；通用集群处置；每 PR 临时环境；
- 完整的 `route/compose` 语义路由、向量检索、Memory Inspector。

### 1.4 硬约束

- 不破坏现有 `Ticket → Worker → 验证 → 人工验收` 闭环；新路径默认关闭或空转。
- 测试离线，外部系统全部 fake；真实环境证据来自试点/staging，不写进 CI 断言。
- 权限只在 `services/control/src/skein/access.py`，路由用 `require(...)`；不得在函数体内判角色。
- 每个新配置键都进 `.env.example` 与 `docs/configuration.md`，默认值复现旧行为。
- 不写真实域名、地址、凭据、内部 hostname；示例只用 `example.com` 与占位仓库。
- 迁移 additive、可重复、失败可回滚；升级前备份；旧二进制回滚必须恢复数据库快照。

---

## 2. 现状与差距

| 能力 | 现状（schema v4） | 差距 / 本计划落点 |
| --- | --- | --- |
| 入站与幂等 | `triggers.ingest` 统一四条路径，`(source, external_id)` 唯一，Thread 按 `(source, thread_key)` 归并 | 没有 GitHub Issue/PR 评论入站；触发器无 `event_type/audience/source_url`；靠 payload 传元数据 |
| 持久收件 | `triggers` 已持久化，重复提交返回原记录 | 没有“先把外部事件落库、再投递”的一等字段；事件与工作记录没有显式 `work_kind/work_id` |
| 讨论绑定 | `tickets.thread_id` + `subscriptions(thread_id, worker_id)`；直通取该 Thread 最新 active write 订阅 | 没有 PR 线程→来源 Issue/Ticket 的绑定；同一 Thread 可能有多个写者；无 DB 约束 |
| Router | `off / rules / model`；rules 按唯一在线 target 派工；model tick + chat 四个工具；`router_sessions/messages/turns` | 没有可校验/可重放的 `routing_decisions`；`router_turns.trigger_ids` 恒为空；模型失败与低置信不可见；rules 模式 chat 仍会调用模型 |
| 人工决定 | 验收绑定 candidate/dispatch/head，过期 409；决定只写 `audit` 自由文本 | 没有 `authorization_decisions`；续办不带最新授权决定；audit 无 `ticket_id` 列，卷宗无法按工单查 |
| 候选续办 | 释放 Worker 后 follow-up 从当前候选 `head_sha` 起新 Worker；`resume` 只带 `head_sha/branch` | 不检查候选是否可取得；换节点不 fetch；节点取不到 SHA 时事件已被消费；无重试上限与可见失败 |
| 原讨论回复 | outbox 持久化 `ticket.status/ticket.candidate` 回调，签名、退避、重启恢复 | 没有 GitHub 评论通道；没有稳定 delivery id/marker；没有 audience 过滤；重试可能重复评论 |
| 控制台 | 今日/态势/编队/流程/行动；工单详情含 candidate/receipt/review；SSE 2s | 首页不是「待我处理」；没有跨工作的决定聚合；工单页不显示来源讨论/决定时间线/跟进输入框 |
| 服务与恢复 | Watchdog 只读信号；无 incident/服务目录/预案/恢复执行器 | P2 全新：services、incidents、runbooks、recovery_actions、观察窗口、对账、升级 |
| 外部 PR 审阅 | forge 只建 draft PR；没有 diff/CI 读取 | P2 全新：external_prs、pr_reviews、head 绑定、新 head 失效、受控评论 |
| 数据库迁移 | `SCHEMA_VERSION=4`；`migrate()` 只接受 0/3/4；整份 `IF NOT EXISTS` 重建，无加列/备份/步骤表 | 多个包若各自 bump v5 会分叉；必须先定一个迁移所有者与一套版本策略 |

---

## 3. 关键设计决策（开工前拍板）

### D1. 迁移所有权与版本

- `SCHEMA_VERSION` 按阶段推进：**P0 → v5，P1 → v6，P2 → v7**。每个阶段只有一个 PR
  改 `db.migrate` / `SCHEMA_VERSION`；其他包只引用已建表。
- `migrate()` 接受 `0/3/4/vN`；高于当前版本报 `newer release`，未知旧版本报
  `older release`；文件库升级前用 SQLite online backup 写 `<db>.pre-vN-<ts>.bak`。
- v3 库走一段固定的 legacy 步骤 v3→v4（等价于现行行为：additive 建
  `control_verifications`），不依赖冻结 fixture；fixture 从 `schema_v4.sql` 起步。
- 引入 `schema_migrations(name PK, applied_at, detail)`，每个回填/修复步骤按 step name
  幂等，不以 `user_version < N` 作为唯一门。
- 冻结上一版 DDL fixture（`tests/fixtures/schema_v4.sql`、`schema_v5.sql`…），升级测试
  用真实旧库，不用“当前 SCHEMA + DROP”伪造旧库。
- ADR-0003 的“v5”是提案编号，不是本计划的 v5；本计划在文档中明确写“MVP 子集”，
  若未来采纳完整方案再重新编号。

**理由**：`user_version` 是单值，多包各自 bump 必然分叉；分阶段迁移让 P0 可以先行放行，
P1/P2 的设计不被提前冻结。

### D2. MVP 对象模型

- 保留 Ticket 作为编码工作的唯一交付/验收单元。
- 新增 `thread_links`（Thread ↔ 外部 Issue/PR 身份）、`thread_bindings`（Thread ↔ 工作记录，
  带单写者约束）、`authorization_decisions`（人工/系统授权决定）、`routing_decisions`
  （Router 决策审计）。
- **不新增** `conversations`、`conversation_messages`、`context_bundles`、`memory_blocks`、
  `work_messages`、`assignees`；跟进上下文用 `triggers + tickets.summary + decisions` 的引用，
  不复制整段对话。

**理由**：1207 文档 §2/§3 明确 MVP 用 Ticket/Thread/工作记录承接连续性；`work_messages`
会成为 `conversation_messages` 的变体。

### D3. GitHub 入站

- 使用部署级 **HMAC 签名 webhook**：`POST /api/v1/github/webhook`，校验
  `X-Hub-Signature-256` 后再解析 JSON；`SKEIN_GITHUB_WEBHOOK_SECRET` 为空时路由不注册（404）。
- 去重键仍是 `(source='github', external_id)`；`external_id` 由**已签名 body** 里的稳定对象
  id + `updated_at`/`head_sha` 生成，**不用**未签名的 `X-GitHub-Delivery` 作为去重键。
- `thread_key = owner/repo#N`（Issue 与 PR 共用编号空间，kind 由 `thread_links` 记录）。
- `audience` 仅当仓库公开且可见性为 public 时为 `public`，其余/未知一律 `private`（失败关闭）。
- `author_association ∈ OWNER/MEMBER/COLLABORATOR`（可配置）才可触发工作；其他评论落为
  `recorded / evidence_only`，不能建单、改范围或授权执行。
- 过滤 Bot/自身 login/正文含 `<!-- skein-delivery:` 前缀的回声（与 D5 实际发出的完整 marker
  一致，不要求匹配到具体 id）。
- `source='github'` 保留给 webhook 适配器：公开 connector API（`/api/v1/triggers`）拒绝该
  source，避免持有 connector key 的调用方绕过 HMAC 冒充 GitHub 事件；内部 machine 令牌
  仍可提交，用于测试/补偿。
- P1 只接 Issue 与 PR 评论/review；CI 事件留到 P2，与外部 PR 审阅共用一条读取路径。

### D4. 单写者与直通

- 同一 Thread 至多一个 active write binding；同一 Ticket 至多一个 active write subscription。
  服务层在同一 `BEGIN IMMEDIATE` 内先释放旧写者再激活新行，DB partial unique 兜底。
  **服务层改动（`channel.py` 的 `_on_worker_created`/`resume_ticket`/`_fail_dispatch`）
  与唯一索引在同一个 PR（WP-1）落地**：只加索引不改服务，正常 resume/nack 会撞
  `UNIQUE constraint failed`。
- 直通以 **Ticket 级写者**为准（`subscriptions.ticket_id` + worker `idle/busy`），不再只看
  Thread；PR 线程通过 `thread_bindings` 解析到同一 Ticket。同 Thread 多张 active 工单是既有
  行为（保留），消歧靠 binding 与 ticket 级订阅，不靠"每 Thread 一票"。
- 迁移先清洗存量重复 active write 订阅（按 thread_id、ticket_id 各保留最新一条，
  其余置 `released` 并写审计），再建唯一索引；不能直接建索引。

**理由**：现有代码可能留下重复 active 订阅；不先清洗，迁移与后续 worker 注册都会失败。
`subscriptions` 主键是 `(thread_id, worker_id)`，跨 ticket 复用同一 worker 也可能顶掉旧行，
清洗与释放逻辑必须同时看 thread 与 ticket 两个键。

### D5. 回复与 outbox 契约

- 新增 outbox kind `thread.reply`（渠道无关）。一行 outbox 的 `id` 就是稳定 delivery id；
  写入时带 `dedup_key = <source>:<thread_id>:<event>:<suffix>`。
- payload 至少包含：`target {provider, repo, number, thread_id, connector_id}`、`text`、
  `audience`、`delivery_id`、`dedup_key`、`event`。`connector_id` 为空表示 GitHub 原生通道；
  非空表示投给论坛等 connector 回调，drainer 必须按它选目标，不能静默 `no_callback_target`。
- GitHub 评论通道发送前先 `list_comments` 查 marker
  `<!-- skein-delivery:<outbox.id> -->`；命中则视为已送达，未知结果重试时不会重复评论。
- 公开文本只含 ticket code、状态、PR URL、短 SHA、节点验证结论；不含 summary、log_tail、
  dispatch/worker id 或内部证据。默认 `SKEIN_GITHUB_REPLY=0`，试点显式开启。
- 论坛等外部渠道复用签名 connector 回调：把 `thread.reply` 投给 connector，由 connector
  调论坛 API；核心不直接连论坛。
- 事件文案至少覆盖 `ticket.received / pr.opened / candidate.ready / review.approved /
  release.confirmed`；P2 论坛回复用 `proposed_fix / merged / release_confirmed` 三态，
  证据分别来自 PR 状态、发布事件和业务探测，不能凭人工口头推进。

**回复目标规则**（需确认）：事件回复到事件来源（PR 评论回 PR、Issue 评论回 Issue）；
状态推进在有 PR 时回 PR，否则回来源 Issue；同一 Thread 不双贴。

### D6. 控制台只有一个待办源

- `/internal/inbox` 是唯一「待我处理」读模型；SSE snapshot 内嵌同一份 `inbox`。
- Router 的 pending decisions 作为 `decision` 组卡片出现；不再单独做第二套待办页。
- 卡片只带稳定时间戳，不带 `age_s/generated_at`，避免 SSE 每 2 秒因时间流逝推帧。

### D7. 权限

在 `access.py` 新增 4 项，全部经 `require(...)`：

| 权限 | 角色 | HUMAN_ONLY | 用途 |
| --- | --- | --- | --- |
| `binding.manage` | admin | 否 | 手工绑定/解绑 Thread ↔ 工作 |
| `incident.manage` | admin | 否 | 创建/推进故障与服务目录 |
| `recovery.operate` | admin | 是 | 授权、对账、升级恢复动作 |
| `pr.review` | admin | 是 | 提交外部 PR 审阅结论 |

决定/账本的**读取**不新增权限：工单决定历史用既有 `read`；Router 账本明细属于 Agent 页，
用 `router.chat`（HUMAN_ONLY）。这样不需要为读路径做按 principal 过滤，也不存在
machine 绕过 HUMAN_ONLY 的第二套读法。写入决定仍只由 `ticket.review`、`recovery.operate`、
`pr.review` 等 HUMAN_ONLY 动作触发。

跟进复用 `ticket.operate`；outbox 重试复用 `connector.manage`；不改这两项已有矩阵。

### D8. P0 放行与特性开关

- P0 在 v5 上完成并打试点 tag；P1 的 v6 表在 P0 tag 之后合入，P1 行为默认关闭
  （webhook secret 空、`SKEIN_GITHUB_REPLY=0`、`SKEIN_ROUTER_RULES_CHAT=legacy`、
  Router 的默认行为不变）。
- `rules` 模式的 chat 行为变更是破坏性的：新增 `SKEIN_ROUTER_RULES_CHAT=legacy|deterministic`，
  默认 `legacy` 复现旧行为（仍调用模型）；文档推荐值 `deterministic`，试点确认后再切换。
- P0 的 `pr_error`/重试状态进 v5，不把“PR 创建失败”留在进程内。

---

## 4. 工作包

> 规模：S ≤1 工程日，M 2–5，L >1 周。每条都包含“交付 / 主要文件 / 验收”。
> 所有工作包只读/写本仓库，不连接真实服务器、仓库或 Pod。

### WP-0 · P0 试点联调与真实交付放行（M，P0）

**交付**
- 试点 profile 与验收清单：单团队/单仓库/单节点/单 CLI；控制面与节点 env 模板；
  preflight、A→B、过期候选、push 失败、PR 失败、慢 Git、备份恢复七节。
- 验收驱动器（stdlib-only）：`deploy/scripts/pilot_acceptance.py`，子命令
  `preflight / deliver / verify / followup / expect-stale`；输出 JSON 证据，不打印 token。
- 备份恢复：`deploy/scripts/restore-skein.py`，校验 manifest、`PRAGMA integrity_check`、
  行数与抽样 blob；目标已存在时先改名；拒绝在服务运行时恢复。
- 慢 Git：把结果采集改为可注入的异步 runner，`git push` 推送精确
  `<head_sha>:refs/heads/<branch>`；节点心跳与 cancel 不被大仓阻塞。
- 远端交付失败：`dispatches` 增加 `pr_error / pr_retry_count / pr_next_attempt_at`；
  失败可查询、可退避、重启后自动补建 PR；删除进程内重试。
- 真实节点 e2e：A→B 两轮、push 失败后重推、PR 500 后重启恢复、60s 慢 Git；CI 用 3s 版本。

**主要文件**
`docs/deployment-profiles/pilot.md`（新增）、`docs/pilot-acceptance.md`（新增）、
`deploy/scripts/pilot_acceptance.py`（新增）、`deploy/scripts/restore-skein.py`（新增）、
`services/node-agent/result-evidence.mjs`（新增）、`services/node-agent/node-agent.mjs`、
`services/control/src/skein/{db,channel,ui_api,api}.py`、
`services/console/src/{api.ts,views/TicketDetailView.vue}`、
`services/control/tests/{e2e_support.py,test_e2e_pilot_delivery.py,test_backup_restore.py,test_pilot_acceptance.py}`（新增/修改）。

**v5 数据**：`dispatches.pr_error TEXT`、`pr_retry_count INTEGER`、`pr_next_attempt_at REAL`。
**配置**：`SKEIN_MIGRATION_BACKUP` 默认 `0`（复现旧行为）；试点 profile 显式设为 `1`
（安装器只透传调用环境中的值，不默认写 1）；其余复用既有键，不新增行为开关。
**验收**：1207 §3 P0 全部；A→B 连续两遍；远端分支 HEAD = 回执 head = 候选 head；PR 为
draft、base 与配置一致、head 精确等于候选 SHA；真实维护者审批成功、机器令牌 403；旧候选 409；
push/PR 失败可恢复；慢 Git 心跳与 cancel 正常；备份恢复行数与 blob 一致。
**依赖**：无。

### WP-1 · P1 地基：v6 迁移、权限、配置与契约（M/L，P1）

**交付**
- 一个迁移 PR 完成 v5→v6：`thread_links`、`thread_bindings`、`authorization_decisions`、
  `routing_decisions`（复用 v5 已建的 `schema_migrations`）；`triggers/tickets/dispatches/audit/
  router_turns` 的 additive 列；唯一/部分索引；回填与清洗；冻结 `schema_v5.sql`。
- **单写者服务改动与索引同一个 PR**：`channel.py` 的 `_on_worker_created`、`resume_ticket`、
  `_fail_dispatch` 在同一事务内先释放旧 active write subscription 再激活新行；否则 v6 的
  `idx_subscriptions_one_writer_*` 会让正常 resume/nack 路径报唯一约束错误。
- `access.py` 新增 4 项权限与矩阵；实际路由在 WP-6/P2 各自 `require(...)` 接线。
- 新配置键进 `.env.example`、`docs/configuration.md`、`install-control.sh`；
  修既有缺口（`SKEIN_CONSOLE_DIR`、`SKEIN_VERIFIER_TIMEOUT/FETCH`、安装器漏的三个 GitHub 键）。
- 契约文档：`docs/schema-migrations.md`（新增）、`docs/architecture.md`、
  `docs/connectors.md`、`docs/status.md`、`docs/control-plane.md`。
- 测试：v5 fixture 升级保行、二次幂等、失败回滚、备份可打开、**fresh DB 直接建到 v6**、
  ADR-0003 表缺席、`test_config_docs` 键覆盖、单写者 resume/nack 回归。

**主要文件**：`services/control/src/skein/{db,access,api,config,__main__,channel}.py`、
`services/control/tests/{test_migrations,test_db,test_access,test_config,test_config_docs,
test_channel}.py`、
`deploy/scripts/install-control.sh`、`.env.example`、`docs/configuration.md`。

**验收**：v5→v6 只加表/列；旧数据逐字段保留；`make test` 离线全绿；新权限矩阵
machine/member/connector 断言通过；每个新键两处文档齐全；fresh DB 与 v4/v5 旧库都能到 v6；
正常 resume/nack 不触发订阅唯一索引。
**依赖**：WP-0（v5 必须先合入）。

### WP-2 · GitHub 签名入站与持久收件（M，P1）

**交付**
- 新模块 `github_webhook.py`：HMAC 验签、事件归一化、`external_id` 生成、回声过滤、
  repo 白名单、审计。
- 事件：`issues.opened/reopened/edited`、`issue_comment.created/edited`（含 PR 评论）、
  `pull_request_review_comment.created/edited`、`pull_request_review.submitted`、
  `pull_request.synchronize/closed`。CI 事件不在本包。
- `TriggerIn` 增加 `event_type/audience/source_url/channel_message_id/verified_by/
  work_kind/work_id`；`verified_by/work_kind/work_id` 只由内部适配器/ingest 设置，公开 API
  不接受。**`ingest` 保持同步、只落库**；webhook 路由在 `await ingest` 之后调用
  `await hub.deliver`，与现有 `public_api` 相同，避免 `triggers ↔ channel` 循环导入和重复投递。
- 公开 connector API 拒绝 `source='github'`（422），GitHub 事件只能走签名 webhook；
  machine 令牌仍可提交，用于测试/补偿。
- `admission.Event` 增加 `record_only`；未知/未授权事件落 `recorded / evidence_only`。
- `thread_links` 写入与 PR→来源 Issue 的懒绑定；`store.reply_target`。
- 可读投影：`/internal/triggers`、`/internal/threads/{id}`、ticket detail 的 `links`。

**主要文件**：`services/control/src/skein/{github_webhook,triggers,admission,store,public_api,
ui_api,api,config,__main__}.py`、
`services/control/tests/{test_github_webhook,test_admission,test_triggers,test_public_api,
test_ui_api}.py`。

**配置**：`SKEIN_GITHUB_WEBHOOK_SECRET`（空=关闭）、`SKEIN_GITHUB_BOT_LOGIN`、
`SKEIN_GITHUB_TRUSTED_ASSOCIATIONS=OWNER,MEMBER,COLLABORATOR`、
`SKEIN_GITHUB_WEBHOOK_RATE_LIMIT=600`。
**验收**：验签失败 401 且不落库；重复投递只一条 trigger；未授权评论只作证据；
Bot/自身/回声过滤；Issue/PR 评论解析到同一 Ticket；connector key 提交 `source=github`
被 422 拒绝；旧 connector API 重放语义不变。
**依赖**：WP-1。

### WP-3 · 讨论绑定、订阅直通与原地回复（M，P1）

**交付**
- `thread_bindings` 读写：`bind_thread/release_thread/active_binding/active_writer_for_ticket`；
  ingest 在同一事务内建绑定、解析工作。
- 消费 WP-1 的单写者基础：直通与 follow-up 只按 `ticket_id + worker_id` 判定
  （`review_followup_pending` 去掉 thread 谓词）；本包不重复实现订阅释放。
- 直通：`triggers` 使用 ticket 级写者；`_eligible_steer_dispatch` 按 ticket 匹配；
  PR 线程事件可投给持有该 Ticket 订阅的 Worker。
- 回复：新模块 `replies.py` + `notify.py` 的 `thread.reply`；GitHub `list_comments/
  create_comment`；marker 预查重；`delivery_id = outbox.id`；失败重试与手工重试；
  `target.connector_id` 非空时走 connector 回调而不是 GitHub。
- `_open_pr` 在记录 `pr_url` 的同一事务内创建 PR thread、写 `thread_links
  (kind='pull_request')`，并把 PR thread 绑定到来源 Ticket；冲突只记 `binding.conflict`
  审计、不抢占。`forge.PullRequest` 增加 `repo`（`owner/name`），否则 `thread_links.repo`
  与 UI 链接没有来源。
- 内部 API：`GET/POST/DELETE /internal/bindings`、`GET /internal/tickets/{id}` 的 bindings、
  `POST /internal/outbox/{id}/retry`。

**主要文件**：`services/control/src/skein/{store,triggers,channel,replies,notify,forge,
ui_api,api}.py`、
`services/control/tests/{test_bindings,test_triggers,test_notify,test_channel,test_api}.py`。
**配置**：`SKEIN_GITHUB_REPLY=0`。
**验收**：同一 Thread 单写者；直通只发一帧 steer；重复事件只一次；释放 Worker 后 follow-up
进入 resume；回复至多一条、含稳定 id/marker/audience；公开文本经 fake `create_comment`
断言不含 summary/log/内部 id；connector 目标缺失时 outbox 失败可见、不标 done；
旧 outbox 回调不变。
**依赖**：WP-2（同一垂直切片负责人，按 PR 串行合入）。

### WP-4 · Router 契约、决策账本与模型降级（M，P1）

**交付**
- `routing_decisions` 账本：`scope/action/args/reason/refs/state/validation_error/
  input_digest/input_excerpt(≤500)/replay_key`；partial unique `replay_key`。
- chat：用 v6 的 `router_turns.client_message_id` 做幂等（partial unique
  `(session_id, client_message_id)`）；一次只跑一个 turn；先记录再校验再执行；
  未知/过期引用拒绝；模型失败落 `pending_human/model_unavailable`。
- **启动清理**：用 `SKEIN_ROUTER_DECISION_STALE` 把超过阈值仍为 `running` 的 turn 标为
  `failed` 并释放单 turn 锁，避免崩溃后永久阻塞；不做完整 replay 端点。
- rules tick：预算过滤在 `LIMIT` 之前；只在 hub 接受后计数；0/多个 target 落一条去重
  `ask_human`；target 恢复后清理。
- model tick：每个动作一条 decision；低置信转 pending；不在批次内的 ticket 拒绝；
  失败去重进 pending。
- 模型不可用：`/status、/pending、/ticket、/dispatch、/cancel` 确定性命令在任何模型调用
  之前解析，返回 `{reply, actions, decisions, replayed}`；未知命令回帮助。
  `SKEIN_ROUTER_RULES_CHAT=legacy|deterministic` 控制 rules 模式的 chat 是否停止调用模型，
  默认 `legacy` 复现旧行为。
- 端点：`GET /internal/router/state`（`effective_mode/degraded_reason/last_model_error/
  pending_decisions/recorded_triggers`）、`GET /internal/routing/decisions`（`router.chat,
  human`，`?state=pending_human` 即待办明细）。**不新增** `/internal/routing/pending`：
  待办队列只有 `/internal/inbox`，本端点只是 drill-down。**不做** `POST /router/decide`、
  完整 replay 端点。

**主要文件**：`services/control/src/skein/{router,routing,config,api,summary}.py`、
`services/control/tests/{test_routing,test_routing_api,test_router,test_config}.py`。
**配置**：`SKEIN_ROUTER_MAX_BATCH=8`、`SKEIN_ROUTER_MIN_CONFIDENCE=0`、
`SKEIN_ROUTER_DECISION_STALE=600`、`SKEIN_ROUTER_RULES_CHAT=legacy`。
**验收**：同一 `trigger_id`/`client_message_id` 只一次动作；模型不可用时显式操作可用、
pending 可见；引用/权限/状态复核拒绝越权；旧 chat 响应字段兼容；崩溃留下的 running turn
在启动时清理；v6 迁移无 ALTER 回填。
**依赖**：WP-1；独占 `router.py/routing.py`，对 `api.py/config.py/summary.py` 的改动按
§7.1 的 PR 串行顺序合入，可与 WP-2/WP-3 并行。

### WP-5 · 工作记录、授权决定与跨节点续办（M，P1）

**交付**
- `authorization_decisions`：`record_decision / latest_authorization / decisions_for_work`；
  只记录决定，不做鉴权；review 成功在同一事务写一行；不缓存 `latest_authorization_id`
  （查询时按 head 校验）。
- Review：可选 `decision_id` 幂等键；绑定旧候选返回 409；`GET /internal/tickets/{id}/decisions`。
- Resume：`resume` payload 增加 `decision/decisions/context`；`dispatches` 保存
  `resume_decision_id/resume_trigger_id/resume_context`；节点持久化并在 `worker.created`
  回执 `decision_ids`。`resume_context` 只用于展示/提示，不作为权限或 head 的依据；
  权威字段仍是 `resume_head_sha/branch` 和 `authorization_decisions`。
- 候选可取得性：已推送+有分支→任意节点；否则只允许原节点；不可得返回
  `candidate_unavailable`，trigger 保持 resume。
- 节点 `ensureResumeHead`：本地对象缺失时 `git fetch --no-tags origin <branch>`，
  校验后 checkout 精确 SHA；失败 `resume_sha_unavailable / resume_checkout_failed`；
  控制面把 trigger 退回 resume，`resume_attempts` 上限 5 后 `resume_unavailable`。
- 订阅释放已由 WP-1 的单写者改动覆盖，本包不再重复实现；只依赖其保证。

**主要文件**：`services/control/src/skein/{store,channel,scheduler,triggers,ui_api,api,config}.py`、
`services/node-agent/{node-agent.mjs,state-file.mjs}`、
`services/control/tests/{test_work_decisions,test_resume_handover,test_candidate_continuity}.py`、
`services/node-agent/test/resume.test.mjs`。
**配置**：`SKEIN_RESUME_CONTEXT_ITEMS=5`。
**验收**：换节点/释放后 Ticket ID 不变；从当前候选 SHA 续办；最新授权决定随行；
旧候选 409；候选不可得可见、可重试、有上限；并发 deliver 只一个 dispatch。
**依赖**：WP-1；`channel.py` 部分在 WP-3 之后合入。

### WP-6 · 控制台「待我处理」与工单卷宗（M，P1）

**交付**
- `/internal/inbox`：四组卡片 `review / decision / blocked / disclosure`；稳定字段；
  counts 未截断；SSE snapshot 内嵌；`SKEIN_CONSOLE_INBOX_LIMIT=50`。
- 工单卷宗：来源 thread_key/source/链接、同 Thread 的 triggers 与其他工单、决定时间线、
  当前候选 SHA、节点/控制面验证、PR、跟进输入框。
- `POST /internal/tickets/{id}/followup`：`client_id` 幂等；用
  `source='console', external_id='<ticket_id>:<client_id>'` 复用 `(source, external_id)`
  唯一键，不新增列；经同一 `triggers.ingest`；review+候选转 resume；终态 409；
  传输不可用 503。
- Agent 页模型状态/降级横幅（消费 WP-4 的 state 字段）；Events 页显示 trigger payload
  （severity/labels/links）。
- P2 外部 PR 审阅页/卡：由 `SKEIN_PR_REVIEW` 开启，读取 `external-prs`，展示 diff/CI/head、
  提交 `pr.review`；与 WP-10 的 API 对齐（WP-6 只做 UI，不定义状态机）。
- 路由与深链保持不变：`/inbox`、`/today` 重定向、`/tickets/:id`。

**主要文件**：`services/control/src/skein/{inbox,ui_api,api,access}.py`、
`services/console/src/{views/HomeView.vue,views/TicketDetailView.vue,views/AgentView.vue,
views/EventsView.vue,views/ExternalPrView.vue,App.vue,api.ts,live.ts,labels.ts,
components/InboxCard.vue,components/FollowupComposer.vue}`、
`services/control/tests/{test_inbox,test_ui_api,test_api,test_stream,test_access}.py`。
**验收**：首页是「待我处理」；卡片用当前候选（与 review_evidence 一致）；两项工作同时可见；
跟进走直通或 resume、旧候选 409、同一 `client_id` 只建一条 trigger；模型不可用有阻塞卡；
披露失败可见；外部 PR 卡按 head 失效；`vue-tsc + vite build` 通过。
**依赖**：WP-1；需消费 WP-3/4/5 的字段（按合并顺序）；外部 PR 卡依赖 WP-10 的 API。

### WP-7 · P1 集成放行（S/M，P1）

**交付**：无新增代码；跨轨缺陷收口、联合验收、发布说明。
**验收**：1207 §4 最短放行用例连续两遍；两张工单并行（一张 Router 委派、一张 PR 订阅直投）；
模型关闭时显式操作可用；`rules` 模式保持 `legacy` 行为；公开回复经 fake `create_comment`
断言不含内部证据；connector key 不能伪造 `source=github`；v5→v6 旧库升级与 fresh DB 都
通过；`make test/lint/build-console/check-docs` 与 node-agent `npm test` 全绿。
**依赖**：WP-2…WP-6。

### WP-8 · 论坛 Connector、服务目录与故障记录（M/L，P2）

**交付**
- 论坛 connector（独立进程/示例，不写入核心）：单个支持板块、稳定事件 ID、讨论引用、
  作者、来源链接、回复能力；通过公开 API 提交 trigger；通过 connector 回调（
  `target.connector_id`）接收 `thread.reply` 并回贴原讨论。
- 服务目录：`services` 表 + `GET/POST/PATCH /internal/services`；服务 ID、负责人、环境、
  部署引用、仓库目标、健康检查、依赖；不写真实地址。
- 故障记录：`incidents` + `incident_events`；状态 `open → recovering → recovered /
  escalated / closed`；按 `(service, environment, fingerprint)` 归并活跃故障；
  论坛/健康/告警/发布事件作为证据。
- 讨论与修复的关联：工单增量字段 `tickets.service_id/reproduction/acceptance`（acceptance
  存 JSON 列表）；`incidents.ticket_id` 指向根因修复工单。论坛反馈只有在同一
  `(service_id, fingerprint)` 且证据（页面/错误签名/时间段）一致时才并入已有工单/故障，
  证据不足或冲突时新建并记录 `ambiguous`，不得强行归并。
- 证据不足时只问一个问题：`thread.reply` 同 Thread 去重；论坛状态用
  `proposed_fix / merged / release_confirmed` 三态，分别由候选/PR、PR merged、发布事件
  或探测推进。
- 健康/告警/发布入站：`service_events`（原始收件）→ incident 关联。
- `SKEIN_INCIDENTS=off|on`，默认 off；off 时路由 404。

**主要文件**：`services/connectors/forum/`（新增）、`services/control/src/skein/{services,
incidents,incidents_api,service_events}.py`（新增或并入 `api.py`）、`services/control/src/
skein/api.py`、`services/control/tests/{test_services,test_incidents,test_forum_connector}.py`。
**验收**：反馈→复现→候选→草稿 PR→回原讨论的端到端证据；重复反馈只归并一次；证据不足
保持独立并可见；工单带 service/reproduction/acceptance；故障→根因工单可追溯；三态由证据
推进；终端故障可复发；公开文本不含内部证据；GitHub 不参与也能启动。
**依赖**：WP-2（connector 模式）、v7 迁移（M5）、WP-9（故障/恢复联调）、WP-1。

### WP-9 · 受限恢复执行器、观察窗口与对账（L，P2）

**交付**
- v7 迁移（§5.4 的全部 P2 表与现有表加列，一次建齐；WP-8/10 只消费）。
- `runbooks` + `runbook_versions`：服务/环境、前置条件、动作、回退、升级、审批、
  观察窗口、尝试上限；enabled 版本不可原地改；一个 runbook 至少有一个可执行的
  `rollback` 动作，演练必须覆盖执行→回退。
- `recovery_actions` + `recovery_attempts`：`idempotency_key` 唯一；同一 target 在
  `authorized/executing/unknown` 只允许一个未结算动作；`action_kind ∈ execute|rollback`；
  重启后 executing→unknown；`reconcile` 前不重试；attempt 上限/人工暂停/前置不确定直接
  escalate。恢复的 authorize/reconcile/escalate 也写 `authorization_decisions`。
- 模式：`SKEIN_RECOVERY=off|observe|execute`，默认 off；observe 只计算资格并记录，
  不发外部写；execute 仅测试环境演练一种动作。
- 业务探测：runbook 的 observation 检查（命令/适配器），观察窗口内持续通过才
  `recovered`；任一失败重置；窗口结束仍失败 `escalated`。
- 执行器只持有配置动作的权限；适配器 env 白名单；不读 `SKEIN_TOKEN`/GitHub token。
- `GET/POST /internal/incidents/{id}/recovery`、`POST /internal/recovery/{id}/reconcile|escalate`；
  `recovery.operate` HUMAN_ONLY。

**主要文件**：`services/control/src/skein/{recovery,recovery_api,runbooks}.py`（新增）、
`services/control/src/skein/{db,api}.py`、`deploy/` 适配器示例、
`services/control/tests/{test_recovery,test_runbooks,test_migrations}.py`。
**配置**：`SKEIN_RECOVERY=off`、`SKEIN_RECOVERY_ADAPTER=command`、
`SKEIN_RECOVERY_COMMAND=`、`SKEIN_RECOVERY_TARGETS={}`、`SKEIN_RECOVERY_TIMEOUT=300`。
**验收**：off 无循环/无外部调用；observe execute=0；execute 一次写；重启 unknown 先对账；
并发单写；幂等键重放；观察窗口；升级证据；执行→回退演练（测试环境）成功；机器令牌 403。
**依赖**：WP-1（v6 契约）；本包负责 v7 迁移，可在 M1 后与 P1 并行。

### WP-10 · 外部 PR 审阅与两套部署配置（M，P2）

**交付**
- `external_prs` + `pr_reviews` + `artifacts`：绑定 repo/PR/head SHA；读取 diff 与已有 CI
  （不 clone/checkout/执行）；新 head 把旧结论标 `stale`；旧 head 批准 409；公开评论
  `SKEIN_PR_REVIEW_COMMENT=0` 默认关闭。
- 公开评论必须复用 WP-3 的 `replies.py` / `thread.reply`（含 marker、去重、重试、脱敏），
  不得在 `pr_review.py` 里直接调 forge 评论；否则同一评论会重复发送且绕过 outbox。
- 外部评论只作证据：不能建/改 ticket、不能派工、不能披露内部材料。
- 两套 deployment profile：github-only（独立于论坛/K8s）与 community-forum；
  从空环境按文档启动、smoke 通过。
- `SKEIN_PR_REVIEW=off|read`，默认 off；on 需要已配置 forge。

**主要文件**：`services/control/src/skein/{external_prs,pr_review,forge,replies,api}.py`、
`docs/deployment-profiles/{github-only,community-forum}.md`、
`services/control/tests/test_external_pr_review.py`。
**验收**：diff/CI 读取；新 head 失效；公开/私有受众；不执行 PR 代码；GitHub-only 独立启动；
公开评论至多一条且脱敏；Console 的外部 PR 卡可用；两套 profile 证据走查。
**依赖**：v7 迁移（M5）、WP-3（replies 契约）、WP-6（Console 卡片）；其余无。

### WP-11 · P2 集成放行（S/M，P2）

**交付**
- 论坛→修复→原讨论、恢复 observe/execute、外部 PR head/409 三条闭环联合验收；
  生产默认 off/observe；两套 deployment profile 的端到端证据走查与放行判定。
- 只读试点指标：扩展 `metrics.py` + `GET /internal/metrics/pilot`（或扩展现有
  `/internal/summary`），从 `audit/triggers/incidents/recovery_actions/external_prs` 计算
  样本量、反馈→有证据进展比例、渠道切换次数、误关联次数、恢复升级次数、重复业务动作数、
  impact→probe 通过时长；小样本显式标注，不把比例当结论。
- 联合降级验收：模型不可用 + 恢复 observe/execute 同时发生，显式命令、pending 卡片、
  恢复对账仍可用；权限、回滚、升级三类证据进入放行清单。

**主要文件**：`services/control/src/skein/{metrics,api}.py`、
`services/control/tests/test_metrics.py`、`docs/pilot-acceptance.md`。
**依赖**：WP-8/9/10。

---

## 5. 数据模型（统一后的迁移）

### 5.1 版本与所有权

| 版本 | 阶段 | 所有者 | 内容 |
| --- | --- | --- | --- |
| v5 | P0 | WP-0 | 迁移框架 + `dispatches` 三个 PR 重试列 |
| v6 | P1 | WP-1 | 绑定/决定/路由账本 + 现有表 additive 列 + 索引 + 回填 |
| v7 | P2 | P2 迁移所有者（由 WP-9 负责人兼任） | 一次创建 §5.4 的全部 P2 表与现有表加列；WP-8/9/10 只消费 |

每个版本一个迁移 PR；后者只在前者合入后开发，不得并行改 `user_version`。
`db.migrate()` 的 SCHEMA 按语句拆分，禁止在 `BEGIN IMMEDIATE` 事务内用
`connector.executescript`（它会隐式提交）；`PRAGMA table_info` 按位置取列名；
新列只带常量默认值；唯一/部分索引在 ALTER 和回填之后创建。

**fresh DB 与旧库是两条路径**：`user_version=0` 时直接执行最新基线 DDL（当前表 + 所有新列），
只记录 `schema_migrations` 步骤、不执行 ALTER；`user_version=3/4/...` 时从对应冻结 fixture
逐版本升级（ALTER → 回填 → 索引）。两条路径都跑到同一个 `SCHEMA_VERSION`，测试分别覆盖；
否则 fresh DB 会先建含新列的 `SCHEMA` 再 ALTER，报 duplicate column。

### 5.2 v5（P0）

```
ALTER dispatches: pr_error TEXT NOT NULL DEFAULT ''
                  pr_retry_count INTEGER NOT NULL DEFAULT 0
                  pr_next_attempt_at REAL NOT NULL DEFAULT 0
CREATE INDEX idx_dispatches_pr_pending ON dispatches(pr_next_attempt_at)
  WHERE state = 'done' AND pushed = 1 AND pr_url = ''
CREATE TABLE schema_migrations(name TEXT PRIMARY KEY, applied_at REAL, detail TEXT)
```

### 5.3 v6（P1）

**新表**

```
thread_links
  id TEXT PK, thread_id TEXT NOT NULL REFERENCES threads(id),
  source TEXT NOT NULL, repo TEXT NOT NULL,
  kind TEXT CHECK (kind IN ('issue','pull_request')), number INTEGER > 0,
  url TEXT DEFAULT '', audience TEXT DEFAULT '',
  created_at REAL, updated_at REAL,
  UNIQUE(source, repo, kind, number);
  INDEX(thread_id)

thread_bindings
  thread_id TEXT NOT NULL REFERENCES threads(id),
  work_kind TEXT NOT NULL DEFAULT 'ticket',  -- ticket|incident|external_pr
  work_id TEXT NOT NULL,
  mode TEXT CHECK (mode IN ('observe','write')) DEFAULT 'write',
  state TEXT CHECK (state IN ('active','released')) DEFAULT 'active',
  created_at REAL, released_at REAL,
  PRIMARY KEY(thread_id, work_kind, work_id);
  UNIQUE INDEX idx_thread_bindings_one_active_write
    ON thread_bindings(thread_id) WHERE state='active' AND mode='write';
  INDEX(work_kind, work_id, state)

authorization_decisions
  id TEXT PK, work_kind TEXT NOT NULL, work_id TEXT NOT NULL,
  kind TEXT NOT NULL,            -- review|dispatch|resume|cancel|binding|recovery|pr_review
  decision TEXT NOT NULL,        -- approve|reject|allow|deny|release|authorize|execute|reconcile|escalate
  actor TEXT DEFAULT '', actor_kind TEXT DEFAULT 'human',
  source TEXT DEFAULT '', source_trigger_id TEXT,
  candidate_id TEXT DEFAULT '', dispatch_id TEXT DEFAULT '', head_sha TEXT DEFAULT '',
  scope TEXT DEFAULT '', reason TEXT DEFAULT '', evidence TEXT DEFAULT '{}',
  policy_version TEXT DEFAULT '', version INTEGER NOT NULL, created_at REAL NOT NULL,
  UNIQUE(work_kind, work_id, version);
  INDEX(work_kind, work_id, created_at); INDEX(actor, created_at)

routing_decisions
  id TEXT PK, turn_id TEXT, scope TEXT, session_id TEXT, trigger_id TEXT,
  thread_id TEXT, ticket_id TEXT, dispatch_id TEXT, source TEXT, actor TEXT, audience TEXT,
  mode TEXT,                    -- rules|model|command|degraded
  action TEXT,                  -- answer|create|dispatch|cancel|ask_human|ignore
  args TEXT DEFAULT '{}', reason TEXT DEFAULT '', confidence REAL DEFAULT 0,
  input_digest TEXT DEFAULT '', input_excerpt TEXT DEFAULT '',
  refs TEXT DEFAULT '[]', state TEXT NOT NULL, validation_error TEXT DEFAULT '',
  result TEXT DEFAULT '{}', model TEXT DEFAULT '', replay_key TEXT DEFAULT '',
  created_at REAL, validated_at REAL, finished_at REAL;
  UNIQUE INDEX idx_routing_decisions_replay
    ON routing_decisions(replay_key) WHERE replay_key <> '';
  INDEX(session_id, created_at); INDEX(ticket_id, created_at);
  INDEX(trigger_id, created_at); INDEX(state, created_at)
```

**现有表加列**（全部常量默认，旧行不需要重写）

```
ALTER TABLE triggers ADD COLUMN event_type TEXT NOT NULL DEFAULT '';
ALTER TABLE triggers ADD COLUMN audience TEXT NOT NULL DEFAULT '';
ALTER TABLE triggers ADD COLUMN channel_message_id TEXT NOT NULL DEFAULT '';
ALTER TABLE triggers ADD COLUMN source_url TEXT NOT NULL DEFAULT '';
ALTER TABLE triggers ADD COLUMN verified_by TEXT NOT NULL DEFAULT '';
ALTER TABLE triggers ADD COLUMN work_kind TEXT NOT NULL DEFAULT '';
ALTER TABLE triggers ADD COLUMN work_id TEXT NOT NULL DEFAULT '';
ALTER TABLE triggers ADD COLUMN resume_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tickets ADD COLUMN origin_trigger_id TEXT NOT NULL DEFAULT '';
ALTER TABLE dispatches ADD COLUMN resume_decision_id TEXT NOT NULL DEFAULT '';
ALTER TABLE dispatches ADD COLUMN resume_trigger_id TEXT NOT NULL DEFAULT '';
ALTER TABLE dispatches ADD COLUMN resume_context TEXT NOT NULL DEFAULT '{}';
ALTER TABLE audit ADD COLUMN ticket_id TEXT NOT NULL DEFAULT '';
ALTER TABLE audit ADD COLUMN work_kind TEXT NOT NULL DEFAULT '';
ALTER TABLE audit ADD COLUMN work_id TEXT NOT NULL DEFAULT '';
ALTER TABLE router_turns ADD COLUMN client_message_id TEXT NOT NULL DEFAULT '';
```

`event_type` 是归一化事件名（如 `issues.opened`）；`channel_message_id` 存来源投递/评论 id
（仅审计）；`verified_by` 记录签名/凭据来源；`source_url` 是可点击 permalink；
`work_kind/work_id` 指向工作记录，旧行回填为 `ticket/<ticket_id>`。
`router_turns.client_message_id` 配合 partial unique
`(session_id, client_message_id) WHERE client_message_id <> ''` 做 chat 幂等。

**不变式与索引**

```
-- 每 ticket 至多一个 ready 候选（迁移先 supersede 多余 ready，并把
-- tickets.current_candidate_id 指向保留的那条）
CREATE UNIQUE INDEX idx_candidates_one_ready ON candidates(ticket_id) WHERE state='ready';

-- 同一 ticket / thread 至多一个 active write subscription
CREATE UNIQUE INDEX idx_subscriptions_one_writer_ticket
  ON subscriptions(ticket_id) WHERE state='active' AND mode='write';
CREATE UNIQUE INDEX idx_subscriptions_one_writer_thread
  ON subscriptions(thread_id) WHERE state='active' AND mode='write';
```

**不新增** `idx_tickets_one_active`：现有测试与行为允许同一 Thread 同时存在多张 active/
staged 工单（如 foreign follow-up、另一工单的迟到验证），加唯一索引会直接破坏既有用例。
直通消歧靠 `thread_bindings` 的单写者约束和 ticket 级订阅，不靠“每 Thread 一票”。

迁移先清洗重复 active write 订阅（按 `thread_id`、`ticket_id` 各保留最新且 worker
`idle/busy` 的一条，其余 `released` 并写审计），否则索引创建失败。清洗候选时同步更新
`tickets.current_candidate_id`，避免验收锚定到已 supersede 的候选；迁移输出的诊断
（重复订阅/候选清单）写入 `schema_migrations.detail`，供失败时人工修复。

**回填**

1. `thread_bindings`：每个 active ticket 建一条 `ticket` 绑定；同 thread 只保留最新
   active write；冲突写审计。
2. `triggers.work_kind/work_id`：`ticket_id` 非空的行回填。
3. `tickets.origin_trigger_id`：该 ticket 最早的 trigger。
4. `audit.ticket_id/work_kind/work_id`：分块解析 `detail` JSON；坏行留空。
5. `authorization_decisions`：从 `audit action='review'` 回填，`dec-<audit_id>`，
   按 work 递增 version；不回填 routing decisions。

### 5.4 v7（P2）

按 FK 顺序建表：

1. `services`（WP-8 所有）
2. `service_events`、`incidents`（WP-8）
3. `incident_events`（WP-8）
4. `runbooks`、`runbook_versions`（WP-9）
5. `recovery_actions`、`recovery_attempts`（WP-9）
6. `external_prs`、`pr_reviews`（WP-10）
7. `artifacts`（共享，WP-10 所有）

**现有表加列**（同一次 v7 迁移）

```
ALTER TABLE tickets ADD COLUMN service_id TEXT NOT NULL DEFAULT '';
ALTER TABLE tickets ADD COLUMN reproduction TEXT NOT NULL DEFAULT '';
ALTER TABLE tickets ADD COLUMN acceptance TEXT NOT NULL DEFAULT '[]';
```

`incidents` 是 v7 新建表，建表时直接含 `ticket_id TEXT NOT NULL DEFAULT ''`（指向根因
修复工单），不需要 ALTER。

关键约束：

- `services`: `UNIQUE(name)`；`incidents`: `UNIQUE(service_id, environment, fingerprint)
  WHERE fingerprint <> '' AND state IN ('open','recovering','escalated')`。
- `incident_events`: `UNIQUE(incident_id, kind, source, external_id)
  WHERE external_id <> ''`。
- `runbook_versions`: `PRIMARY KEY(runbook_id, version)`；`UNIQUE(runbook_id)
  WHERE state='enabled'`。
- `recovery_actions`: `UNIQUE(idempotency_key)`；`UNIQUE(target) WHERE state IN
  ('authorized','executing','unknown')`。
- `external_prs`: `UNIQUE(repo_slug, number)`；`pr_reviews`: `UNIQUE(external_pr_id, head_sha)`。
- `artifacts`: `UNIQUE(kind, sha256, work_kind, work_id) WHERE sha256 <> ''`。

**不建** `conversations`、`conversation_messages`、`conversation_participants`、
`conversation_threads`、`conversation_edges`、`context_bundles`、`context_bundle_items`、
`memory_blocks`、`memory_versions`、`sandboxes`、`work_messages`；不给现有表加
`conversation_id/sandbox_id/context_bundle_id`。迁移测试显式断言这些表和列不存在。

---

## 6. 接口、配置与权限

### 6.1 HTTP 端点

| 方法 | 路径 | 权限 | 阶段 | 用途 |
| --- | --- | --- | --- | --- |
| POST | `/api/v1/github/webhook` | HMAC | P1 | GitHub 签名入站；secret 空时 404 |
| POST | `/api/v1/triggers` | connector key | 既有 | 新增可选 `event_type/audience/source_url/channel_message_id`；拒绝 `source='github'` |
| GET | `/internal/router/state` | read | 既有 | WP-4 响应加字段（聚合对 member/machine 可见；明细查询仍需 `router.chat`） |
| GET | `/internal/inbox` | read | P1 | 待我处理四组卡片 |
| POST | `/internal/tickets/{id}/followup` | ticket.operate | P1 | 控制台跟进；client_id 幂等 |
| GET | `/internal/tickets/{id}/decisions` | read | P1 | 授权决定历史 |
| GET/POST/DELETE | `/internal/bindings` | read / binding.manage | P1 | 手工绑定/解绑 |
| GET | `/internal/routing/decisions` | router.chat, human | P1 | 决策账本查询（`?state=pending_human` 即待办明细；待办队列本身在 inbox） |
| POST | `/internal/outbox/{id}/retry` | connector.manage | P1 | 手工重试失败的回复/回调 |
| GET/POST/PATCH | `/internal/services` | read / incident.manage | P2 | 服务目录 |
| GET/POST/PATCH | `/internal/incidents` | read / incident.manage | P2 | 故障记录 |
| POST | `/internal/incidents/{id}/events` | incident.manage | P2 | 追加证据 |
| GET | `/internal/incidents/{id}/recovery` | incident.manage | P2 | 恢复动作列表（只读观测） |
| POST | `/internal/incidents/{id}/recovery` | recovery.operate, human | P2 | 创建恢复动作 |
| POST | `/internal/recovery/{id}/reconcile` | recovery.operate, human | P2 | 未知结果对账 |
| POST | `/internal/recovery/{id}/escalate` | recovery.operate, human | P2 | 升级 |
| GET | `/internal/external-prs` | read | P2 | 外部 PR 列表/详情 |
| POST | `/internal/external-prs/{id}/reviews` | pr.review, human | P2 | 提交审阅结论 |

未列出的既有端点行为不变；`GET /api/v1/tickets` 仍不返回 decisions/bindings/内部证据。

### 6.2 Outbox 契约

```text
kind:        thread.reply
dedup_key:   <source>:<thread_id>:<event>:<suffix>
payload: {
  target: {provider, repo, number, thread_id, connector_id},
  text, audience, delivery_id, dedup_key, event
}
delivery_id: outbox.id
marker:      <!-- skein-delivery:<outbox.id> -->
retry:       5s 起、指数退避、上限 10 次；done/failed 可查询
unknown:     发送异常后再查 marker；命中视为成功
```

### 6.3 Node 协议增量

```text
worker.create.resume: {
  head_sha, branch,
  decision: {id, kind, decision, head_sha},
  decisions: [...], context: {...}
}
worker.created: {..., decision_ids: [...]}
worker.create_failed: reason ∈ {
  resume_sha_unavailable, resume_checkout_failed, ...
}
```

节点必须 checkout 精确 `head_sha`，不能 checkout 分支；取不到时先 fetch 分支再校验对象。

### 6.4 配置键

| 键 | 默认 | 阶段 | 说明 |
| --- | --- | --- | --- |
| `SKEIN_MIGRATION_BACKUP` | `0` | P0 | 1 时升级前写 `<db>.pre-vN-<ts>.bak`，失败不迁移；试点 profile 显式设 1（显式安全例外，默认复现旧行为） |
| `SKEIN_GITHUB_WEBHOOK_SECRET` | 空 | P1 | 空=webhook 关闭；非空≥16 字符 |
| `SKEIN_GITHUB_BOT_LOGIN` | 空 | P1 | 过滤自身评论、识别 @提及 |
| `SKEIN_GITHUB_TRUSTED_ASSOCIATIONS` | `OWNER,MEMBER,COLLABORATOR` | P1 | 可触发工作的 association |
| `SKEIN_GITHUB_WEBHOOK_RATE_LIMIT` | `600` | P1 | 每来源 IP 每分钟 |
| `SKEIN_GITHUB_REPLY` | `0` | P1 | 是否回原 GitHub 讨论 |
| `SKEIN_CONSOLE_INBOX_LIMIT` | `50` | P1 | 每组卡片上限 1–200 |
| `SKEIN_ROUTER_MAX_BATCH` | `8` | P1 | 每 tick 最多 staged 工单 1–32 |
| `SKEIN_ROUTER_MIN_CONFIDENCE` | `0` | P1 | 低于阈值转 pending_human；0 不启用 |
| `SKEIN_ROUTER_DECISION_STALE` | `600` | P1 | stale 判定秒数；启动清理 running turn |
| `SKEIN_ROUTER_RULES_CHAT` | `legacy` | P1 | `legacy` 复现旧行为（chat 仍调模型）；`deterministic` 只用确定性命令 |
| `SKEIN_RESUME_CONTEXT_ITEMS` | `5` | P1 | 续办携带的决定/跟进引用条数 0–100 |
| `SKEIN_INCIDENTS` | `off` | P2 | off 时服务/故障路由 404 |
| `SKEIN_RECOVERY` | `off` | P2 | off / observe / execute |
| `SKEIN_RECOVERY_ADAPTER` | `command` | P2 | command / `module:<m>:<f>` |
| `SKEIN_RECOVERY_COMMAND` | 空 | P2 | execute 时的适配器命令模板 |
| `SKEIN_RECOVERY_TARGETS` | `{}` | P2 | target → 部署系统引用 |
| `SKEIN_RECOVERY_TIMEOUT` | `300` | P2 | 单次适配器调用超时秒 |
| `SKEIN_PR_REVIEW` | `off` | P2 | off / read；read 需 forge |
| `SKEIN_PR_REVIEW_COMMENT` | `0` | P2 | 1 才允许公开评论 |

所有默认值复现旧行为；`SKEIN_E2E_SLOW_GIT` 只由 e2e 测试读取，不进入 Config。

### 6.5 权限矩阵增量

见 §3 D7：新增 `binding.manage / incident.manage / recovery.operate / pr.review` 四项；
决定读取复用 `read`，Router 账本读取复用 `router.chat`（HUMAN_ONLY）。
新增路由不得在函数体内判角色；machine 对 `recovery.operate / pr.review / router.chat /
ticket.review` 返回 403 `sign_in_required`；connector 只能到 `/api/v1` 且不能提交
`source='github'`。

---

## 7. 实施顺序与里程碑

### 7.1 文件所有权（同一时间一个写者）

| 文件/目录 | 所有者顺序 |
| --- | --- |
| `db.py` | WP-0（v5）→ WP-1（v6）→ WP-9（v7，单一迁移 PR；WP-8/10 只消费） |
| `access.py` | WP-1（矩阵）→ WP-6（接线）；P2 路由的 `require(...)` 写在各模块内（见下），不动 `access.py` |
| `channel.py` | WP-0（PR 重试落库）→ WP-1（单写者释放）→ WP-3（直通消费）→ WP-5（续办） |
| `triggers.py` | WP-2 → WP-3 → WP-5（只读） |
| `store.py` | WP-2（thread_links/reply_target）→ WP-3（bindings）→ WP-5（decisions） |
| `notify.py` / `replies.py` | WP-3 → WP-10（复用 replies，不改 notify） |
| `router.py` / `routing.py` | WP-4 独占 |
| `ui_api.py` | WP-0（pr_error 展示）→ WP-2 → WP-3 → WP-5（决定时间线/续办）→ WP-6 |
| `inbox.py` | WP-6 |
| `forge.py` | WP-3（`PullRequest.repo`、PR 绑定）→ WP-10（diff/CI 读取） |
| `public_api.py` | WP-2（拒绝 `source=github`） |
| `api.py` | WP-0 → WP-2 → WP-3 → WP-4 → WP-5 → WP-6 → WP-8/9/10 → WP-11（全部按 PR 串行合入） |
| `metrics.py` / `summary.py` | WP-4（摘要）→ WP-11（试点指标） |
| `admission.py` / `scheduler.py` | WP-2 / WP-5（单一所有者） |
| `__main__.py` | WP-1 → WP-2 |
| `services/console/src/api.ts` | WP-0（pr_error 类型）→ WP-6（inbox/卷宗/外部 PR） |
| Console `views/` | WP-0（`TicketDetailView.vue` pr_error 展示）→ WP-6 独占（P1/P2 期间；`AgentView.vue` 只消费 WP-4 的 state 字段，不与 WP-4 同时改） |
| `node-agent.mjs` / `state-file.mjs` | WP-0（慢 Git/结果采集）→ WP-5（ensureResumeHead） |
| `config.py` / `.env.example` / `docs/configuration.md` | WP-0 → WP-1 → WP-2/4/5 → WP-9/10（各自新增键，PR 串行） |
| `install-control.sh` | WP-1 |
| `services/connectors/forum/` | WP-8 独占 |

P2 新模块 `services.py/incidents.py/incidents_api.py/service_events.py/runbooks.py/
recovery.py/recovery_api.py/external_prs.py/pr_review.py` 与各自测试分别由 WP-8/9/10
独占；§6.1 中这些包的路由 `require(...)` 接线写进各自模块内的 router 定义，`api.py`
只挂载（WP-8 的 `incidents_api.py` 若最终并入 `api.py`，则按上一行串行顺序合入）。

### 7.2 里程碑

| 里程碑 | 内容 | 估算 | 退出标准 |
| --- | --- | --- | --- |
| **M0 · P0 放行** | WP-0（v5） | 4–6d | A→B 两遍、push/PR 失败恢复、慢 Git、备份恢复、真实维护者审批；打试点 tag |
| **M1 · P1 地基** | WP-1（v6 + 单写者服务改动 + 权限） | 7–9d | v5→v6 升级保行、幂等、回滚、备份；fresh DB 直达 v6；权限/配置/文档/迁移测试全绿；正常 resume/nack 不撞唯一索引 |
| **M2 · GitHub 垂直切片** | WP-2 + WP-3（同一负责人，两个 PR） | 8–11d | 签名入站→绑定→直通→回复闭环；重复事件只一次；释放 Worker 后 resume |
| **M3 · P1 并行轨** | WP-4（Router）、WP-5（续办）、WP-6（控制台） | 5–7d / 5–7d / 4–6d | 各自验收；订阅释放已随 WP-1 合入 |
| **M4 · P1 集成门** | WP-7 | 2–3d | 1207 §4 最短放行用例两遍；两工作并行；模型关闭可用；全量回归 |
| **M5 · P2 恢复** | v7 迁移 + WP-9 | 9–12d | off/observe/execute；单写、对账、观察窗口、升级、回退演练 |
| **M6 · P2 论坛/故障** | WP-8（消费 v7） | 5–7d | 论坛→修复→原讨论；服务目录/故障归并；与恢复联调 |
| **M7 · P2 外部 PR** | WP-10（消费 v7） | 4–6d | diff/CI 读取；新 head 失效；两套 profile |
| **M8 · P2 集成门** | WP-11 | 2–3d | 三条闭环证据；生产默认 off/observe；周指标 |

### 7.3 并行度与关键路径

- 关键路径：`WP-0 → WP-1 → WP-2 → WP-3 → WP-5 → WP-7`。
- 可并行：`WP-4`（独占 `router.py/routing.py`，其余文件按 §7.1 串行）；`WP-6`（控制台）；
  `WP-9` 在 M1 后与 P1 并行；`WP-8` 在 WP-9 + WP-2 之后；`WP-10` 在 v7（M5）与
  WP-3/WP-6 之后（约 M5 后并行）。
- 换算口径：5 工程日/周。P1 并行关键路径 22–30 工程日 ≈ **4.5–6 周**（2–3 个编码 CLI；
  WP-2/3 合并、WP-4/5/6 并行）；串行 31–43 工程日 ≈ **6–8.5 周**。
- P2 累计约 **4.5–6.5 周**（WP-9 提前并行）；若严格排在 P1 之后约 7–9 周。

---

## 8. 测试与验收

### 8.1 离线测试矩阵

- **迁移**：fresh DB 直达最新版、v3→v4 legacy 步骤、v4→v5、v5→v6、v6→v7；冻结 fixture；
  二次幂等；注入 DDL 失败回滚；plain `sqlite3.connect`；备份可打开；ADR-0003 表缺席。
- **权限**：每项新权限的 member/admin/owner/machine/connector 单元格；新路由只用
  `require(...)`。
- **配置**：`test_config_docs.py` 从 `config.py` 提取所有 `SKEIN_*`，断言
  `.env.example` 与 `docs/configuration.md` 双向覆盖。
- **协议**：FakeWS/FakeNode 覆盖 register/create/created/dispatch/result/steer/release/
  cancel/reconnect；伪造帧、跨节点 worker_id、未注册帧拒绝。
- **幂等/重放**：同一 `(source, external_id)`、同一 `client_message_id`、同一
  `idempotency_key`、同一 `replay_key`；并发 deliver 只一次。
- **崩溃**：dispatch/result/review/PR/恢复动作在关键点中断后重启；无重复、无丢失。
- **离线 fake**：GitHub（HMAC/评论/diff/CI）、论坛、监控、部署系统、forge、verifier。
- **控制台**：`vue-tsc + vite build`；`console-smoke.mjs` 检查 inbox/详情键。
- **统一回归清单**：`test_public_api / test_api / test_router / test_db / test_triggers /
  test_admission / test_notify / test_channel / test_candidate_continuity /
  test_review_workflow / test_result_atomicity / test_stream` 在每个里程碑全绿；
  不允许各工作包自选子集。

### 8.2 阶段验收

| 阶段 | 验收（摘要） |
| --- | --- |
| P0 | 真实交付 A→B 两遍；旧候选 409；push/PR 失败可恢复；慢 Git；备份恢复；真实维护者审批签字 |
| P1 | 两项工作并行；一路 Router、一路订阅直投；释放 Worker 后新 Worker 从候选 SHA 续办；重复评论只一次；结果回原讨论且公开文本脱敏；模型不可用时显式操作可用；`test_stream` 精确键更新 |
| P2 | 论坛→复现→候选→草稿 PR→回原讨论；健康/发布事件→故障→observe/execute→观察窗口→对账/升级；外部 PR diff/CI、新 head 失效、旧 head 409；两套 profile 从空环境启动 |

### 8.3 真实环境证据

真实 GitHub 仓库、真实节点、论坛、K8s 与部署系统都不在 CI。P0/P1/P2 的放行证据来自
试点/staging，按 `docs/pilot-acceptance.md` 归档；CI 只证明离线契约与回归。

---

## 9. 风险与开放问题

### 9.1 排期风险

- 文档估算 P1 2–4 周；本计划 4.5–6 周（2–3 CLI，5 工程日/周）。主要原因是 v6 迁移
  （含单写者服务改动与 fresh-DB 路径）、GitHub 双向信道、订阅单写者与跨节点续办都在
  同一条链上。压缩点：WP-2+WP-3 合并为一个负责人（省 3–5 天）、WP-4 裁到最小账本、
  WP-6 只做只读投影与跟进。
- P2 4–6 周的估算只在 WP-9 与 P1 并行时成立；否则 7–9 周。
- P0 的 2–5 天估算不含 `restore-skein.py` 与 v5 迁移；本计划按 4–6 天。

### 9.2 外部环境风险

- 真实 GitHub webhook 需要公网可达；试点可用 GitHub App 或临时隧道，但仓库/凭据不得入 diff。
- GitHub PAT 的 `Issues: Write` 与 `Pull requests: Write` 范围需确认；引入 GitHub App 会
  增加安装/令牌缓存工作量。
- 论坛 connector、K8s 部署系统、业务探测都只能 fake + staging；真实适配器放行前必须演练。
- Windows worktree 不能跑真实 node/git e2e 与备份恢复脚本；放行证据以 Linux CI/试点主机为准。

### 9.3 迁移风险

- 旧二进制不认识新 `user_version`，回滚必须恢复备份；试点 profile 设
  `SKEIN_MIGRATION_BACKUP=1`，常规部署默认 0（复现旧行为）。
- 存量重复 active write 订阅/ready 候选会让唯一索引失败；迁移必须先清洗并把诊断写进
  `schema_migrations.detail`。同 Thread 多张 active 工单是既有行为（不建
  `idx_tickets_one_active`），直通消歧由 `thread_bindings` 承担。
- fresh DB 与旧库两条建库路径（§5.1）；漏掉 fresh 路径会在新装机时报 duplicate column。
- `executescript` 会隐式提交；迁移必须逐条执行并包在 `BEGIN IMMEDIATE` 事务内。
- `audit` 回填会更新 append-only 表一次；文档要写明这是唯一一次数据修复。

### 9.4 需要拍板

1. **迁移版本**：接受 P0→v5、P1→v6、P2→v7？还是把 P0 的 PR 重试列并入 v6，只做一次
   迁移？（本计划选前者，便于 P0 先放行。）
2. **GitHub 接入方式**：PAT 扩权还是 GitHub App？本计划按 webhook + PAT/App 均可实现，
   但回复评论需要 `Issues: Write` 或 App 权限。
3. **回复目标**：有 PR 时状态回 PR、否则回来源 Issue，是否接受？Issue 起单后开 PR 的
   首次回执是否要双贴？
4. **`rules` 模式 chat**：是否把默认切到 `SKEIN_ROUTER_RULES_CHAT=deterministic`
   （停止调用模型）？本计划默认 `legacy` 复现旧行为，试点确认后切换——需确认切换时点。
5. **信任边界**：`CONTRIBUTOR` 是否也只能作证据？本计划默认只有 OWNER/MEMBER/COLLABORATOR
   可触发工作。
6. **Router 账本范围**：是否接受 MVP 只做 `decisions` 查询 + 启动清理，不做 replay 端点
   与后台 reconcile？

---

## 10. 不做的事（再次明确）

- 统一 Conversation / Context Bundle / memory / work_messages；
- 完整 Schema v5、Session/Thread 批量回填；
- 多租户、跨仓 ChangeSet、自动合入、自动批准；
- 运行不可信外部 PR 代码、通用集群处置、每 PR 临时环境；
- 完整语义路由 `route/compose`、向量检索、Memory Inspector；
- 任何真实域名、地址、凭据、内部 hostname 进入核心代码或文档。

---

## 11. 交付清单

**新增（核心）**：`github_webhook.py`、`routing.py`、`replies.py`、`inbox.py`、
`services.py`/`incidents.py`/`incidents_api.py`、`service_events.py`、`runbooks.py`/
`recovery.py`/`recovery_api.py`、`external_prs.py`/`pr_review.py`；
`deploy/scripts/{pilot_acceptance.py,restore-skein.py}`；
`docs/schema-migrations.md`、`docs/deployment-profiles/{pilot,github-only,
community-forum}.md`、`docs/pilot-acceptance.md`；
`services/console/src/views/ExternalPrView.vue`；
对应测试文件与冻结 schema fixtures。

**修改（核心）**：`db.py`、`triggers.py`、`admission.py`、`store.py`、`channel.py`、
`notify.py`、`router.py`、`ui_api.py`、`api.py`、`access.py`、`config.py`、`__main__.py`、
`public_api.py`、`forge.py`、`scheduler.py`、`summary.py`、`metrics.py`；
`services/node-agent/node-agent.mjs`、`state-file.mjs`；
`services/console/src/` 的 inbox/卷宗/跟进/Agent/外部 PR 页；
`.env.example`、`docs/configuration.md`、`docs/architecture.md`、`docs/connectors.md`、
`docs/control-plane.md`、`docs/status.md`、`docs/deployment.md`、`docs/console.md`；
`deploy/scripts/install-control.sh`、`deploy/scripts/console-smoke.mjs`、CI/Makefile。

**基线前置**：先把 `origin/develop@4800d96` 合入（它带来 `docs/super-agent/proposal.md`、
`REVIEW-BRIEF.md` 与三个 ADR——中文 proposal 链接到它们）；再提交
`docs/zh-CN/architecture-mvp-20261207.zh-CN.md` 与 `docs/zh-CN/super-agent-proposal.md`
（它们是本计划的依据，当前不在 worktree 中）；否则 `make check-docs` 会因链接缺失失败。

---

## 12. 立即可执行的下一步

1. **合入文档基线**：`git merge --ff-only origin/develop`（或从 4800d96 切分支），
   提交 1207 架构文档与中文 proposal。
2. **拍板 §9.4 的六项**，尤其是迁移版本与 GitHub 接入方式。
3. **切 `feat/p0-pilot`**：先写 v5 迁移与 `schema_v4.sql` fixture，再做验收脚本、
   恢复脚本、慢 Git 异步化与 PR 重试状态。
4. **P0 放行打 tag**；之后切 `feat/p1-foundation` 做 v6，再开 GitHub 垂直切片。
