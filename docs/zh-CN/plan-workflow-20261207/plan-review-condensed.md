# review 1: needs_changes

计划整体覆盖了 architecture-mvp §3 的 P0/P1 主链和 P2 三条闭环、§4 最短放行用例，以及 proposal §5 的五个场景（有对应 WP）、两套 deployment profile 和周指标入口；估算差异已在 §9.1 明示（P0 4–6 vs 2–5，P1 3.5–5 vs 2–4，P2 4.5–6.5 vs 4–6），不是隐藏缺口。未发现 over-scope：§1.3/§10 明确排除统一 Conversation、完整 Schema v5、多租户、自动合入、运行不可信 PR 代码、通用集群处置和 work_messages，§5.4 还断言 ADR-0003 表缺席。主要问题集中在 P2 验收/数据模型缺口、周指标缺项、v7 迁移与文件所有权自相矛盾、GitHub connector 旁路，以及 resume、Router pending、外部 PR Console 和回复契约的职责覆盖不清，因此 needs_changes。

## 1.1 [high] §1.1 P2 验收边界；WP-9；WP-11；§8.2 P2
- problem: missing：architecture-mvp §3 第 92 行要求 P2 放行前完成“权限、回退和升级验收”。计划 WP-9 只把“回退”写成 runbook 字段（第 405–406 行）；WP-9 验收（第 417–418 行）只有 upgrade evidence、机器令牌 403 等，WP-11（第 441–444 行）和 §8.2 P2（第 763 行）也没有回退演练或回退证据。P2 的验收边界因此缺一项。
- fix: 在 WP-9 增加回退动作/前置条件与测试（测试环境执行回退，或至少验证回退路径和审批），并在 WP-11/§8.2 增加“权限/回退/升级”三项放行证据与生产启用 checklist。

## 1.2 [high] WP-8；§5.4 v7；proposal §2.1/§2.2
- problem: missing：proposal §2.1 step 3（第 45–47 行）要求确认缺陷创建或更新改进任务，并记录受影响服务、复现方法和验收条件；§2.2 step 4（第 63–64 行）要求服务恢复后保留关联的根因修复。计划 WP-8（第 375–395 行）只列 forum connector、services、incidents、service_events，§5.4 v7（第 576–582 行）没有 forum thread→Ticket、incident→Ticket 的关联，也没有 ticket 的 service/reproduction/acceptance 字段；WP-8 验收（第 392–394 行）却直接要求“反馈→复现→候选→草稿 PR”。重复反馈按证据归并的规则也未定义，只有“重复反馈只归并一次”的验收结论。
- fix: 在 v7 明确工作记录关联（如 incident_work_links 或 work_kind/work_id，tickets.service_id/reproduction/acceptance 或等价字段），定义 forum 反馈去重/归并证据规则及“归属不明单独保留”；WP-8/WP-11 增加复现证据和关联测试。

## 1.3 [medium] WP-11；proposal §5
- problem: missing：proposal §5（第 151–153 行）周指标要求记录 feedback→有证据进展时长、维护者主动追问或切换入口次数、错误关联、恢复升级，以及样本量和重复操作。WP-11（第 443–444 行）只列样本量、原讨论闭环率、每票人工介入次数、重复业务动作、impact→probe 通过时长，缺前四项（尤其 false correlations 和 recovery escalations）。
- fix: 扩展 WP-11 指标与数据落点，明确每个指标的采集事件和查询端点；至少补齐 feedback→evidenced progress、channel switches、false correlations、recovery escalations，并在验收中给出样例。

## 1.4 [medium] WP-4；WP-9；WP-11；§8.2
- problem: missing：proposal §5 第 5 个验收场景（第 150 行）要求 Router 模型不可用时显式状态/验收操作可用、符合条件的恢复动作仍按策略执行、未决模型工作可见。计划 WP-4（第 304–310 行）覆盖 /status、/pending 等命令和 pending 可见；WP-9 验收（第 417–418 行）与 WP-11 P2 验收（第 441–444 行）没有“模型不可用 + recovery”的联合用例，无法证明恢复路径不依赖 Router 模型。
- fix: 在 WP-11/§8.2 增加跨 P1/P2 验收：fake model failure 下，显式命令可用、pending 可见、observe/execute 的合格恢复动作按 runbook 执行；WP-9 验收注明不依赖 router 模型。

## 1.5 [high] §0；§3 D1；§5.1；§5.2；§7.1；§7.2；§7.3；WP-1；WP-9；WP-10
- problem: contradiction：§0（第 23–24 行）与 D1（第 95–96 行）说每个阶段只有一个迁移所有者；§5.1（第 457 行）却把 v7 标成 WP-9+WP-8+WP-10 三个 owner，§7.2 又拆成 WP-9=v7 第一批、WP-8/10=v7 第二批（第 720–722 行），§7.3 让 WP-10 在 M1 后并行（第 729 行），WP-9/WP-10 的依赖都写 WP-1（v7 迁移）（第 419/437 行），而 WP-1 只做 v6。另有 §5.2 第 472 行 v5 已创建 schema_migrations，WP-1 第 229 行的 v5→v6 交付又把 schema_migrations 列为 v6 内容。
- fix: 指定单一 v7 migration owner（WP-9 或专门迁移 WP），一次落地 v7 DDL，WP-8/9/10 只在其后做 feature PR；把 WP-9/WP-10 依赖改为该 owner，删除“第一批/第二批”或明确为 feature 批次。schema_migrations 固定在 v5 创建，WP-1 只消费/记录 step，从 v6 交付清单删除重建。

## 1.6 [high] §3 D3；§6.1；WP-2；services/control/src/skein/public_api.py
- problem: contradiction/security：D3（第 124–131 行）规定 GitHub 入站只走 HMAC webhook，验签后才解析，author_association 和回声过滤也在 github_webhook.py；但 §6.1（第 610 行）保留 /api/v1/triggers 并允许新增 event_type/audience/source_url，WP-2（第 269 行）只说“旧 connector API 重放语义不变”。现有 public_api.py 只校验 connector 的 source scope（第 173–181 行），* connector 可提交 source=github，绕过验签、association 和 Bot/回声过滤。
- fix: 在 /api/v1/triggers 拒绝 source=github（或任何要求 webhook 验签的 source），或在 admission 强制服务端 verified_by=github_webhook 且不可由请求体伪造；增加“connector 密钥不能伪造 GitHub 事件”的测试并写进 connectors 文档。

## 1.7 [high] §7.1；WP-2；WP-3；WP-4；WP-5；WP-6；WP-8
- problem: overlap/contradiction：§7.1（第 700–708 行）声称同一时间一个写者，但 WP-2 主要文件含 store.py 与 router.py（第 262 行；表中 store.py 首先由 WP-3，router.py 只归 WP-4），WP-4 含 db.py（第 312 行；v6 迁移只归 WP-1），WP-6 含 router.py（第 358 行），WP-8 又可能并入 api.py（第 390 行；表中 api.py 串行序列只到 WP-6）。此外 WP-3（第 278–279 行）与 WP-5（第 335 行）都把 resume_ticket 释放旧 Worker 订阅列为交付，同一逻辑有两个 owner。
- fix: 逐文件修正 §7.1 owner 链并移除越界文件：store.reply_target 归 WP-3、Router state 归 WP-4、WP-4 不碰 db.py、WP-6 不碰 router.py；P2 的 api.py/forge.py/access.py 明确 owner。resume_ticket 释放由 WP-3 的 single-writer foundation 实现一次，WP-5 只消费并删除重复交付。

## 1.8 [medium] §3 D6；WP-4；WP-6；§6.1
- problem: overlap：D6（第 163–166 行）说 /internal/inbox 是唯一“待我处理”读模型，Router pending 只作为 inbox 的 decision 组卡片；WP-4（第 307–309 行）又新增 GET /internal/routing/pending 与 pending_decisions，WP-6（第 349 行）有 inbox 四组，§6.1（第 616–617 行）同时列两个端点。计划未说明这是同一投影/过滤还是独立聚合，存在两套待办计数/排序的风险。
- fix: 把 /internal/routing/pending 定义为 inbox 同一查询/投影的筛选（或删除该端点），inbox 是唯一聚合器；测试两处 count/排序/权限一致。

## 1.9 [medium] WP-6；WP-10；proposal §2.3/§5.1
- problem: missing：proposal §2.3（第 70–73 行）要求维护者在 Console 查看并处理外部 PR 审阅，§5.1（第 155–157 行）要求一个 Console 待办/决定视图。计划 WP-10（第 421–437 行）只交付 GET /internal/external-prs 和 POST /internal/external-prs/{id}/reviews，WP-6（第 346–365 行）的 inbox 组、页面清单和验收都没有 external PR review 卡片、详情或操作入口。
- fix: 在 WP-6 inbox 的 review 组或独立 detail 加入 external PR review 卡片与操作，补 api.ts 类型和 console smoke；WP-10 与 WP-6 明确 UI owner/依赖。

## 1.10 [medium] §3 D5；WP-3；WP-8；WP-10
- problem: missing/overlap：proposal §2.1 step 4（第 48–49 行）要求论坛回执区分“已有修复提案、代码已合入、已有部署和健康证据确认的发布”，但 D5（第 155–159 行）的公开文本只有 ticket code、状态、PR URL、短 SHA、节点验证，WP-8 验收（第 392–394 行）只要求“公开文本不含内部证据”。另外 WP-10（第 424–426 行）的公开 PR 审阅评论只写 SKEIN_PR_REVIEW_COMMENT=0，主要文件不含 replies.py/notify.py，依赖只写 WP-1，未说明复用 D5 的 thread.reply/outbox marker/dedup；若直接 forge.create_comment 会绕过重试、去重和 audience 过滤。
- fix: 为论坛回执定义 proposed_fix/merged/release_confirmed 三态及证据来源（PR 状态、release/deploy 事件、health 探测）；WP-10 公开评论统一走 replies.py/thread.reply（同一 marker/dedup/retry），补依赖 WP-3 与重复发送测试；不允许评论则删除该配置。

## 1.11 [low] WP-0；§8.2 P0；architecture-mvp §3 P0
- problem: missing：architecture-mvp §3 第 90 行把“草稿 PR”列为 P0 验收内容；WP-0 验收（第 220–222 行）只断言 A→B、分支/回执/候选 HEAD、人工审批、旧候选 409、push/PR 失败恢复、慢 Git、备份，没有显式断言 PR 为 draft、base 分支正确、PR head=candidate head。
- fix: 在 pilot_acceptance.py verify 与 WP-0 acceptance 增加 PR isDraft/base/head 检查，并列入 §8.2 P0。

## 1.12 [low] §3 D8；WP-4；§1.4；§9.4
- problem: contradiction：D8（第 184–186 行）说 P1 默认关闭且“Router 行为不变”；WP-4（第 304–305 行）又明确“rules 模式 chat 不再调用模型”并自认行为变更，且没有新的配置键或默认 legacy 路径。这与 §1.4（第 64 行）“默认值复现旧行为”冲突；§9.4（第 804–807 行）仍把它列为待拍板。
- fix: 拍板前不要把该变更放入 WP-4 验收；若要保留，增加 SKEIN_ROUTER_RULES_CHAT=legacy|deterministic 默认 legacy，或单列为后续行为变更并更新 D8。

# review 2: needs_changes

评审对象为当前计划文件（sha256 0bf61db4…，860 行；代码基线 2ea6f4e/4800d96，schema v4）。计划对现状的描述基本准确：`db.migrate()` 接受 0/3/4、`subscriptions` 结构、triggers/tickets/dispatches/audit 现有列、channel 的订阅与 resume、router 的 chat/tick、notify 的 outbox、ui_api 的 ticket detail、access 的权限矩阵均已逐项核对。但当前版本不能直接进入 M1：v6 的单写者与单 active ticket 唯一索引和现有服务代码/统一回归测试冲突（用 v4 schema 加计划索引已复现 3 个失败用例：test_channel 的 late-steer、test_api 的 foreign-followup、test_ui_api 的 receipt 用例）；`decision.view` 的 HUMAN_ONLY 承诺被 `read` 路由与 SSE snapshot 绕过；chat `client_message_id` 没有 v6 存储列。另有 fresh DB 迁移路径、thread.reply outbox 路由字段、candidates 清洗指针、文件所有权/并行冲突等需修正。建议先解决 critical/high 项（索引顺序、权限口径、client_message_id 列），再排 M1。

## 2.1 [critical] §5.3 不变式与索引；§4 WP-1/WP-3；§7.2 M1
- problem: 计划在 WP-1 的 v6 迁移里创建 `idx_subscriptions_one_writer_ticket` 与 `idx_subscriptions_one_writer_thread`（计划第 556-560 行），但保证单写者的服务改动在 WP-3（第 277-279、704-707 行）。当前 `_on_worker_created` 的订阅 upsert 只按 `(thread_id, worker_id)` 去重（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/channel.py:575-581）；`resume_ticket` 创建新 worker 前不释放旧订阅（channel.py:423-540），`_on_nack` 把 worker 置 idle 后重派工也不释放（channel.py:1290-1301、1836-1859）。因此 v6 代码在正常的 resume/nack 重派工路径上会触发 `UNIQUE constraint failed: subscriptions.thread_id`。我用当前 v4 schema 加上计划的两个索引复现：`test_a_late_steer_for_an_older_dispatch_cannot_revise_the_newest` 在 `hub._on_worker_created` 处失败（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/tests/test_channel.py:1273-1295，错误来自 channel.py:575）。WP-1 验收要求 `make test` 全绿（计划第 243 行），但 WP-1 主要文件不含 channel.py/test_channel.py（第 239-241 行）。
- fix: 把 `_on_worker_created`/`resume_ticket`/`_fail_dispatch` 的“先释放旧写者”逻辑并入 v6 同一个 PR（WP-1 增加 channel.py 与相应 test_channel 用例），或把这两个唯一索引的创建推迟到 WP-3 的 PR 并用 `schema_migrations` step 幂等执行；在 service 修复合入前不要发布 v6。

## 2.2 [high] §5.3 不变式与索引；§8.1 统一回归
- problem: `idx_tickets_one_active`（计划第 552-554 行）与现有测试直接冲突：`test_foreign_followup_on_the_same_thread_does_not_block` 在同一 thread 插入第二张 `running` 工单（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/tests/test_api.py:579-590），`test_receipt_ignores_a_verification_recorded_for_another_ticket` 在同一 thread 插入第二张 `staged` 工单（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/tests/test_ui_api.py:156-166）。用 v4 schema 加该索引复现，两处 INSERT 都报 `UNIQUE constraint failed: tickets.thread_id`。WP-1 的 `make test` 全绿（计划第 243 行）和 §8.1 的 test_api 回归（第 756-758 行）因此无法达成；WP-1 主要文件也没有这两个测试（第 239-241 行）。另外，计划对存量重复 active ticket 只写“中止并给出诊断”（第 552 行），而迁移在 `build()` 启动时执行（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/__main__.py:54-55），中止意味着控制面无法启动，计划没有给出修复/恢复命令。
- fix: WP-1 同时修改这两个测试（把第二张工单放到独立 thread；或把“同 thread 多工单”改为显式允许并删除该索引），并在 §5.3 增加可执行的诊断/修复输出（列出冲突 thread 与 ticket，提供拒绝/取消或修复脚本）；若要保留该不变式，必须把测试修改纳入 WP-1 的文件列表。

## 2.3 [high] §3 D7；§6.1；§6.5
- problem: `decision.view` 被定义为 HUMAN_ONLY（计划第 172-178 行），§6.5 承诺 machine 对 `decision.view` 返回 403 `sign_in_required`（第 693-694 行）；但决策数据的读路径都使用 `read`：`GET /internal/tickets/{id}/decisions`（第 618 行）、`/internal/inbox` 的 decision 组（第 352、616 行），以及 WP-6 把“决定时间线”放进工单卷宗（第 354 行）和 SSE snapshot（第 164 行）。`read` 对 machine token 是放行的（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/access.py:39-54、81-89），工单详情/SSE 也是 `require(READ)`（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/ui_api.py:404-414、347-354），所以 machine 仍能读到决策，403 承诺失效；反过来若给工单详情加 `decision.view`，现有 machine 读详情的测试会 403（如 C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/tests/test_ui_api.py:25）。
- fix: 明确决策数据的唯一读入口：`/internal/tickets/{id}/decisions` 改为 `require(decision.view, human=True)`；inbox/snapshot 与工单详情按 principal 过滤 decision 组/字段，或明确把 `decision.view` 从 HUMAN_ONLY 移除并在 §3 D7/§6.5 改口径；补 machine/member/admin 的权限单元格测试。

## 2.4 [high] §4 WP-4；§5.3 现有表加列
- problem: WP-4 要求 chat 使用 `client_message_id` 幂等且“一次只跑一个 turn”（计划第 302 行），但 v6 的 additive 列只列了 triggers/tickets/dispatches/audit（第 532-540 行），`router_messages`/`router_turns` 没有 `client_message_id`（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/db.py:189-216）；`routing_decisions` 只有 per-decision 的 `replay_key` 唯一索引（第 516-529 行），无法在一个 chat turn 产生多条 decision 时做 turn 级去重。按当前 schema，这个幂等键无处持久化。
- fix: 在 v6 给 `router_messages`（或新的 chat request 表）加 `client_message_id` 并建唯一索引，或在 `router_turns` 加 turn 级唯一键；明确“同一 client_message_id 返回原 turn/原 decisions”的读写规则。若坚持用 `replay_key`，则规定一次 chat 只写一条 turn 级 decision，replay_key = `chat:<client_message_id>`。

## 2.5 [medium] §5.1 迁移机制；§5.2 v5
- problem: 当前 `migrate()` 对 user_version 0/3/4 都执行同一份 `SCHEMA`，再把版本设为最新（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/db.py:358-372）。计划把 v5/v6/v7 改成 ALTER/回填步骤（第 464-466、470-477 行），但没有定义 fresh DB 的路径。若把 `SCHEMA` 更新到 v5（含 `pr_error` 等列），fresh DB 会先由 `SCHEMA` 建出这些列，随后 `ALTER TABLE dispatches ADD COLUMN pr_error ...` 会报 `duplicate column name`；若保持 `SCHEMA` 为 v4 再逐版 ALTER，则必须明确这是约定，并让所有 fixture/测试一致。
- fix: 在 §5.1 明确 `migrate(0)`：fresh 用冻结的基线 + 从 0 依次执行全部 step，或 fresh 用最新 DDL 并按 `PRAGMA table_info` 跳过已存在列；增加一个 fresh DB 迁移测试，并说明 `SCHEMA_VERSION` 如何逐版递增。

## 2.6 [medium] §4 WP-2
- problem: WP-2 写“`ingest` 落库后调用 `hub.deliver`”（计划第 255-256 行），但 `triggers.ingest` 是同步函数（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/triggers.py:115），而 `channel.py` 在模块加载时 import triggers（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/channel.py:25）；在 triggers 内 import channel/hub 会形成循环导入。现有 HTTP 路由已经在 ingest 返回后 await `hub.deliver`（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/api.py:488、519；C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/public_api.py:219），在 ingest 内再调用会造成重复投递。
- fix: 保持 `ingest` 同步、只落库并返回 `IngestResult`；由 webhook 路由（或接受 hub 的 async 包装）在 ingest 之后调用 `hub.deliver`，并说明重复投递的幂等边界。

## 2.7 [medium] §7.1 文件所有权；§7.3 并行
- problem: 并行轨道存在未串行化的共享文件：(a) WP-2 在 router.py 增加 `recorded_triggers` 并把它列入主要文件（计划第 260-262 行），WP-4 又以 router.py 为唯一实现文件并与 WP-2/WP-3 并行（第 315、321、732 行），但 §7.1 只把 router.py 分配给 WP-4（第 709 行）；(b) WP-4 与 WP-6 都要改 `AgentView.vue`（第 313、358、362 行），该文件不在所有权表；(c) WP-4 主要文件包含 `db.py`（第 315 行），与“v6 只由 WP-1 建表/加列”（第 228-230、460 行）及 `db.py` 所有者顺序（第 704 行）矛盾；(d) `config.py`、`.env.example`、`docs/configuration.md`、`install-control.sh` 由 WP-0/1/2/4/5/9/10 同时追加键（第 219、232-233、265-267、317-318、344、419-420、686-687 行），不在所有权表，而 WP-4/WP-5 在 M3 并行；(e) WP-3 的 `_open_pr` 要建 `thread_links(kind='pull_request')` 需要 repo slug，但 `PullRequest` 只有 number/url/base（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/forge.py:54-60），forge.py 未在 WP-3 文件或 §7.1 中。
- fix: 删除 WP-2 对 router.py 的改动或把 WP-4 排到 WP-2 之后；把 AgentView.vue、config.py、.env.example、docs/configuration.md、install-control.sh、forge.py 加入 §7.1 并给出串行顺序（或规定每个 WP 只追加本包的键，WP-1 最后统一跑 `test_config_docs`）；从 WP-4 主要文件中删除 db.py。

## 2.8 [medium] §5.3 回填与清洗
- problem: 迁移清洗 `candidates` 只把多余 ready 置 `superseded`（计划第 549-550、563-564 行），但 `store.current_candidate` 只按 `tickets.current_candidate_id` join、不看 state（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/store.py:129-135）。如果 `current_candidate_id` 指向的是被 supersede 的旧 ready（计划保留的是更新的 ready），review_evidence 会继续以旧候选作为验收锚点，而唯一 ready 是另一行，验收/`idx_candidates_one_ready` 语义不一致。
- fix: 清洗时把 `tickets.current_candidate_id` 同步更新为保留的 ready 候选并写审计；增加一个“指针指向旧 ready”的迁移测试。

## 2.9 [medium] §3 D5；§6.2 Outbox 契约
- problem: `thread.reply` payload 只规定 `target {provider, repo, number, thread_id}`、text、audience、delivery_id、dedup_key（计划第 639-642 行），没有现有 drain 用来解析目标的 `connector_id`。`Notifier._deliver` 从 `payload['connector_id']` 解析 connector，取不到 target 就把行以 `state='done', last_error='no_callback_target'` 关闭（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/notify.py:276-300）；论坛 `thread.reply` 按此契约会被静默标记已送达，WP-8 的 connector 回调收不到消息。
- fix: 在 payload 中显式加入 `connector_id`（或 `target.connector_id`），并在 `flush_due`/`_deliver` 按 kind 分派 GitHub sender 与 connector callback；补一个论坛 `thread.reply` 的离线测试。

## 2.10 [medium] §4 WP-4；§8.1 崩溃
- problem: WP-4 要“一次只跑一个 turn”（计划第 302 行），现有 `router_turns` 有 `UNIQUE INDEX idx_router_one_running ... WHERE state='running'`（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/db.py:200-216），但 `_record_turn` 只在结束时插入 done/failed 行（C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/router.py:526-561）。若 WP-4 改为开始时插 running 行占用该索引，进程在模型调用中崩溃会留下永久 running 行，之后同一 session 的 chat 插入 running 会一直撞唯一索引；计划明确不做后台 reconcile（第 312 行），§8.1 崩溃清单也没有 router turn（第 753-754 行）。
- fix: 启动时把本进程遗留的 running turn 标为 failed（或按 started_at 超时清理），并列入崩溃测试；或者不使用 DB 唯一索引作为锁，改用进程内 asyncio lock + 可恢复状态。

## 2.11 [low] §7.3 并行度；WP-10
- problem: WP-10 依赖 v7 迁移（计划第 441 行），v7 在 M5 随 WP-9 合入（第 724 行），但 §7.3 说 `WP-10` 在 M1 后与 P1 并行（第 733 行）。按依赖关系，WP-10 在 M5 之前无法建表/开发，并行估算不成立。
- fix: 把 WP-10 的起始时间改到 M5 之后，或把 v7 迁移提前到 M1 后独立 PR；同步 §9.1 的 P2 并行估算。

## 2.12 [low] §6.4 配置；§1.4 硬约束
- problem: `SKEIN_MIGRATION_BACKUP` 默认 `1`（计划第 669 行，另见第 219、796 行），与计划 §1.4 及 AGENTS.md 的“每个新配置键的默认值复现旧行为”不一致：旧版本升级不会写 `<db>.pre-vN-<ts>.bak`。§6.4 末尾又声称“所有默认值复现旧行为”（第 689 行），自相矛盾。
- fix: 默认改为 `0`，由试点 profile/安装器显式设 `1`；或在 §6.4/§9.3 明确记录这是安全优先的例外，并调整“所有默认值复现旧行为”的表述。

# review 3: needs_changes

计划总体方向与 1207 目标文档一致，P0/P1/P2 的范围和大部分契约可执行；但当前版本仍有三个高严重度的执行问题：§7.1 的文件所有权表与 §4 主文件清单及 M3 并行假设矛盾，P1 的 3.5–5 周与 21–29 个工程日的里程碑/关键路径不自洽，以及回声过滤的 marker 与实际发出的 marker 不匹配。其余问题集中在契约和验收缺口：决策读取绕过 human-only 的 `decision.view`、`thread.reply` payload 缺少 connector 目标、P2 周指标无实现所有者、rules 模式 chat 行为变更与 D8 冲突、`public_api.py` 和 P2 端点接线无所有者、确定性命令入口未定义、配置键文档未按工作包分配、v6 加列缺少类型/默认值、基线文档漏掉 `docs/super-agent/proposal.md`、以及 P1 公开回复未验收脱敏。建议按各条 fix 做最小修订后再进入实现。

## 3.1 [high] §7.1 / WP-0 / WP-1 / WP-2 / WP-4 / WP-5
- problem: §7.1 声称『同一时间一个写者』，但与 §4 的主文件清单多处矛盾。证据：WP-0 主文件（计划 210-216 行）要改 `channel.py`、`ui_api.py`、`api.py`、`console/src/api.ts`、`node-agent.mjs`，而 §7.1（702-713 行）把它们的首个所有者分别写成 WP-3、WP-3、WP-2、WP-3、WP-5；WP-1 要改 `api.py`、`access.py`、`config.py`、`__main__.py`（239-241 行），表中 `api.py` 从 WP-2 开始且没有后三者；WP-2 要改 `store.py`、`ui_api.py`、`router.py`、`config.py`（262-263 行），表中 `store.py`/`ui_api.py` 从 WP-3 开始、`router.py` 归 WP-4；WP-4 主文件含 `db.py`、`api.py`、`config.py`、`summary.py`、`metrics.py`（315 行），却自称『只改 router.py 及独立新文件』；WP-5 主文件含 `triggers.py`（340 行），表中标『WP-5（只读）』，但 WP-5 交付要写 `resume_attempts`/`resume_unavailable`。另外 WP-4（313 行）与 WP-6（358 行）都交付『Agent 页降级横幅』，而 `AgentView.vue` 不在表中。按此表无法安全并行，M3 的 5–7 天也不成立。
- fix: 把 §7.1 改成完整且单一所有者的矩阵：WP-0 作为 `channel.py`/`ui_api.py`/`api.py`/`api.ts`/`node-agent.mjs` 的首个写者；WP-1 加入 `api.py`/`access.py`/`config.py`/`__main__.py`；WP-2 加入 `store.py`/`ui_api.py`/`router.py`/`config.py`；WP-4 加入 `db.py`/`api.py`/`config.py`；WP-5 的 `triggers.py` 改为可写；Agent 页只归一个 WP。若实际允许并行编辑，把『同一时间一个写者』改为『合并顺序』并说明分支策略。

## 3.2 [medium] §5.1 / §7.1 / WP-9 / §8.1
- problem: v7 的唯一所有者已在 §5.1（461 行）和 WP-9 交付（403 行）中写明由 WP-9 负责人兼任，但其余清单没有同步。证据：§7.1 的 `db.py` 行（704 行）仍写『WP-9/8/10（v7，单一迁移 PR）』，与 §5.1 的单一所有者矛盾；WP-9 的主要文件（417-418 行）只列 `recovery.py`/`recovery_api.py`/`runbooks.py`，测试只列 `test_recovery`/`test_runbooks`，没有 `db.py`、`schema_v6.sql` fixture 或 `test_migrations.py`；§8.1 的 v6→v7 迁移测试（743 行）因此没有工作包负责。
- fix: 把 §7.1 的 `db.py` v7 所有者改为 WP-9（或明确的 P2 迁移负责人），并把 `db.py`、`tests/fixtures/schema_v6.sql`、`test_migrations.py` 加入 WP-9 的主文件、测试和验收。

## 3.3 [high] §1.1 / §7.2 / §7.3 / §9.1
- problem: P1 的 3.5–5 周与计划自己的里程碑数字不一致。证据：§7.2（719-723 行）的 P1 里程碑相加为 M1 6–8d + M2 8–11d + M3 5–7d + M4 2–3d = 21–29 个工程日（按 5 天/周约 4.2–5.8 周），高于 §1.1（42 行）和 §9.1（780 行）的 3.5–5 周。§7.3（731 行）给出的关键路径 `WP-0 → WP-1 → WP-2 → WP-3 → WP-5 → WP-7` 还漏掉 WP-6（它消费 WP-3/4/5 的字段），并把 WP-5 串在 WP-3 之后；按此路径无法得到 3.5–5 周。若靠 M2 与 M3 重叠压缩，§7.2 没有说明 WP-4/5/6 在 M2 期间启动，而 §7.1 的 `api.py`/`api.ts` 单写者规则又限制这种并行。
- fix: 在 §7.2/§7.3 明确重叠窗口（WP-4 与 WP-5 非 `channel.py` 部分在 M2 期间启动，WP-6 在 WP-3/4/5 接口确定后启动），把 WP-6 纳入关键路径；若维持 3.5–5 周，给出逐周排期；否则把 P1 改为 4.5–6 周并同步 §1.1/§9.1。

## 3.4 [high] §3 D3 / §3 D5 / WP-2
- problem: 回声过滤的 marker 与实际发出的 marker 不一致。证据：D3（计划 132 行）说过滤正文含 `<!-- skein-delivery: -->` 的回声，但 D5（153 行）定义的实际 marker 是 `<!-- skein-delivery:<outbox.id> -->`；按字面实现的前缀检查永远匹配不到带 id 的回复，Skein 自己发的评论会被再次当作事件摄入，造成重复工单/回复循环，`SKEIN_GITHUB_BOT_LOGIN` 为空时尤其危险。WP-2 验收（268-269 行）只有『回声过滤』，没有用真实 marker 的用例。
- fix: 以 D5 为 marker 的唯一来源；D3/WP-2 改为匹配前缀 `<!-- skein-delivery:` 或匹配完整注释；在 WP-2 验收加一条：正文含 `<!-- skein-delivery:<id> -->` 的评论不落 trigger。

## 3.5 [medium] §3 D7 / §6.1 / §6.5 / §3 D6
- problem: 决策读取有两套权限，machine 可绕过 human-only 的 `decision.view`。证据：D7（计划 174 行）把 `decision.view` 定为 member + HUMAN_ONLY=是，§6.5（693-694 行）承诺 machine 对它返回 403 `sign_in_required`；但 §6.1 的 `GET /internal/tickets/{id}/decisions`（618 行）用 `read`，`GET /internal/inbox`（616 行）也用 `read`，而 D6（165 行）明确 inbox 含 Router 的 `decision` 组卡片。`access.py:39-49` 给 machine 的是 `read`，因此 machine token 能读到本应 human-only 的授权/路由决定。
- fix: 把 `/internal/tickets/{id}/decisions` 改为 `decision.view`（human），inbox 的 decision 组同样按 `decision.view` 过滤，或明确 machine 可读并修改 D7/§6.5 的口径；在 WP-1/WP-6 验收加 machine token 403 用例。

## 3.6 [medium] §3 D5 / §6.2 / WP-3
- problem: `thread.reply` 的 outbox 契约缺少现有 drainer 解析目标所需的字段。证据：§6.2（639-642 行）的 payload 只有 `target {provider, repo, number, thread_id}`、`text`、`audience`、`delivery_id`、`dedup_key`。现有 `Notifier._deliver`（`services/control/src/skein/notify.py:286-297`）只从 `payload['connector_id']` 解析回调目标；没有该字段就把行标成 `done`、`last_error='no_callback_target'`，照 §6.2 写的 `thread.reply` 行永远不会投给论坛 connector。
- fix: 在 payload 增加 `connector_id`（或明确的 callback URL/target），并在 D5/§6.2 说明 `thread.reply` 由哪个 drainer 处理；WP-3 验收加一条：论坛 connector 收到带 marker/delivery id 的回调，缺 connector 时保留可见失败而不是 `done`。

## 3.7 [medium] WP-11 / §8.2 / 1207 文档 107 行
- problem: P2 的试点周指标没有实现所有者。证据：WP-11（445-448 行）交付写『无新增代码』，但验收要求『样本量、原讨论闭环率、每票人工介入次数、重复业务动作、impact→probe 通过时长』可查询；§8.2（763-767 行）的 P2 验收没有这些指标。现有 `services/control/src/skein/metrics.py` 只输出当前表状态计数，`summary.py` 没有历史比率或时长，没有任何工作包定义公式、数据源、查询入口或测试。
- fix: 把指标查询作为 WP-11 的显式交付（或新增一个小工作包），定义每个指标的公式、数据来源、查询方式（`/metrics` 扩展或内部端点/CLI）和验收；同步 §8.2 与 §11。

## 3.8 [medium] §3 D8 / WP-4 / §9.4 第 4 项 / §1.4
- problem: D8 声称 P1 默认关闭且『Router 行为不变』，但 WP-4 明确会改变 rules 模式的 chat 行为。证据：D8（计划 184-185 行）写『P1 行为默认关闭……Router 行为不变』；WP-4（308-309 行）写『rules 模式 chat 不再调用模型（行为变更，见 §9）』。在 `SKEIN_ROUTER=rules` 且配置了 LLM 的现有部署中，这会无条件改变行为，违反 §1.4（64-67 行）『新路径默认关闭或空转、默认值复现旧行为』；§9.4 第 4 项只是把它列为待拍板，D8 仍然否认。
- fix: 要么新增 `SKEIN_ROUTER_RULES_CHAT=model|deterministic`（默认 `model` 复现旧行为）并写入 `.env.example`/`docs/configuration.md`，要么从 D8 删除『Router 行为不变』并在 §1.4/§9.1/§11 明确记录这次破坏性变更及其验收。

## 3.9 [medium] §6.1 / WP-2 / WP-8 / WP-9 / WP-10 / §7.1
- problem: 公开 API 字段和 P2 端点没有对应的文件所有者。证据：WP-2（255-256 行）要让 `POST /api/v1/triggers` 接受 `event_type/audience/source_url/channel_message_id`，但请求模型是 `services/control/src/skein/public_api.py:63-74` 的 `TriggerCreateIn`，测试是 `test_public_api.py`；两者都不在 WP-2 的主文件/测试清单（262-263 行），§7.1 也没有 `public_api.py`。WP-8/9/10 要新增 `/internal/services`、`/internal/incidents`、`/internal/recovery`、`/internal/external-prs`（§6.1 623-630 行），但 §7.1 的 `api.py` 所有者顺序止于 WP-6（711 行），WP-10 主文件（436-438 行）也没有 `api.py`；新 router 仍要在 `api.py` 的 `create_app` 中 include。
- fix: 把 `public_api.py`/`test_public_api.py` 加入 WP-2；把 `api.py` 的 P2 接线明确分配给 WP-8/9/10 或一个 P2 API 集成 PR，并写入各自主文件与验收。

## 3.10 [medium] WP-4 / §6.1 / §8.2
- problem: WP-4 的确定性命令没有定义入口，验收不可判定。证据：WP-4（308 行）说模型不可用时提供 `/status、/pending、/ticket、/dispatch、/cancel` 确定性命令，但没有说明入口和格式；现有 `POST /internal/router/chat` 在无模型时只返回 `_offline_reply`（`services/control/src/skein/router.py:596-602`），没有命令解析器；也没有说明这些命令是否受 `router.chat` 权限约束、返回什么。验收『模型不可用时显式操作可用』（319 行）因此没有明确的通过/失败条件。
- fix: 明确命令入口（在 `Router.chat` 模型调用前解析，或新增端点）、命令语法、返回字段和权限；在 WP-4/§8.2 加逐条命令测试（无模型、模型失败、未知命令）。

## 3.11 [medium] §1.4 / §6.4 / §7.1 / WP-1..WP-10
- problem: 新配置键的文档没有按工作包分配所有者。证据：§1.4（67 行）和 AGENTS.md 要求每个新配置键都写入 `.env.example` 与 `docs/configuration.md`；WP-1 在 M1 就说『新配置键进……』（232-233 行），但 P1/P2 的 20 多个键由 WP-2..10 引入，它们的主文件都没有 `.env.example`/`docs/configuration.md`/`install-control.sh`，§7.1（702-713 行）也没有这些文件。`test_config_docs.py` 当前不存在；若 WP-1 新增并在 M1 通过，后续工作包加键不补文档就会让它失败；若 WP-1 提前写未来键，又是在文档化未实现的行为。
- fix: 规定每个 WP 在自己 PR 内补 `.env.example`、`docs/configuration.md`（必要时 `install-control.sh`）和 `test_config_docs` 条目；或新增一个在 WP-10 之后的配置文档收口工作包；把这三个文件加入 §7.1 和相应验收。

## 3.12 [low] §5.3 / §5.2
- problem: v6 的『现有表加列』缺少类型和默认值。证据：§5.3（535-539 行）只列列名（`triggers` 的 `event_type/audience/...`、`tickets.origin_trigger_id`、`dispatches.resume_decision_id/resume_trigger_id/resume_context`、`audit.ticket_id/work_kind/work_id`），没有类型、默认值、NOT NULL 和索引；相比之下 §5.2 的 v5 给了完整的 `ALTER`（471-476 行），§5.4 给了约束。WP-1 的迁移无法按当前文本直接实现，也容易与 D1『新列只带常量默认值』不一致。
- fix: 像 §5.2 一样逐列写出 `ALTER TABLE ... ADD COLUMN name TYPE [NOT NULL] DEFAULT ...`，标明 `resume_context` 等 JSON 列的存储类型和默认值，并补索引说明。

## 3.13 [low] §11 / §12 / 计划头注
- problem: 基线文档清单漏了被中文 proposal 链接的 `docs/super-agent/proposal.md`。证据：§11（846-849 行）要求把 `docs/zh-CN/architecture-mvp-20261207.zh-CN.md` 和 `docs/zh-CN/super-agent-proposal.md` 随基线合入，否则 `make check-docs` 失败；但 `docs/zh-CN/super-agent-proposal.md` 第 8 行链接 `../super-agent/proposal.md`，而 `docs/super-agent/proposal.md` 在主仓库是未跟踪文件、在 `origin/develop@4800d96` 中不存在，§11 的基线清单没有它。只按 §11 提交两个中文文档，`make check-docs` 仍会在该链接上失败；计划头注（9 行）说它『合入 origin/develop 后可用』也与 4800d96 的事实不符。
- fix: 把 `docs/super-agent/proposal.md`（以及引用它的 `docs/README.md` 变更）加入 §11/§12 的基线提交；或删掉中文 proposal 中的英文链接并说明英文版另行合入。

## 3.14 [low] §3 D5 / WP-3 / WP-7
- problem: 公开回复的脱敏要求没有进入 P1 验收。证据：D5（154-155 行）规定公开文本只含 ticket code、状态、PR URL、短 SHA、节点验证结论，不含 summary、log_tail、dispatch/worker id 或内部证据；但 WP-3 验收（293-294 行）只检查『至多一条、含稳定 id/marker/audience』，没有任何断言检查 redaction。WP-8/WP-10 的验收（397、439 行）反而有『公开文本不含内部证据』；P1 的 GitHub 回复是第一个公开通道，缺少这条验收会在联调时漏掉泄露。
- fix: 在 WP-3（以及 WP-7 集成门）加 fake GitHub `create_comment` body 断言：只含允许字段，不含 summary/log_tail/dispatch id/worker id/内部证据；必要时在 `replies.py` 加显式 allowlist。
