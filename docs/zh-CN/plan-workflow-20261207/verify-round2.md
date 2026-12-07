## a2e29bf1f67ae5fe6 ok=True
1. [low] WP-9 定义了 `GET/POST /internal/incidents/{id}/recovery` 两个方法
   - plan: docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:475(WP-9)与 §6.1 表(719-721 行)
   - reality: §6.1 端点表只列了 POST 行(719 行,权限 recovery.operate, human);GET 变体在整份计划中没有任何权限指定(对比:同表其余 16 行全部有权限列)。这是计划内部缺口,代码尚不存在(P2 新端点)。
   - fix: 在 §6.1 表为 `GET /internal/incidents/{id}/recovery` 补一行并指定权限(若恢复状态属只读观测,用 read;若视为恢复操作的一部分,用 recovery.operate, human),与 WP-9 的 GET/POST 表述对齐。
2. [low] WP-4 把 `GET /internal/router/state` 列为本包交付端点,响应新增 effective_mode/degraded_reason/last_model_error/pending_decisions/recorded_triggers;§6.1 表未列该端点,且表尾(725 行)称『未列出的既有端点行为不变』
   - plan: docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:352-353(WP-4)对比 725 行(§6.1 表尾)与 193-196 行(D7)
   - reality: 该端点是既有的:services/control/src/skein/api.py:450 `@app.get("/internal/router/state", dependencies=[require(READ)])`,今天 read 级(member 与 machine 均可访问,READ 不在 HUMAN_ONLY 中,access.py:40,52)。计划全文未说明 WP-4 扩展后该端点权限是否维持 read。注意 D7(193-196 行)的理由是『不存在 machine 绕过 HUMAN_ONLY 的第二套读法』——账本明细用 router.chat 成立,但 machine 今天就能读 /internal/router/state,WP-4 之后它会带出 pending_decisions/last_model_error 聚合信息。聚合与明细分层是可辩护的设计,但计划应显式写明,而不是留空。
   - fix: 在 §6.1 或 D7 显式声明 `GET /internal/router/state` 维持 require(READ)(聚合字段对 member/machine 可见、明细仍需 router.chat),并把它与 725 行『未列出的既有端点行为不变』的关系写清(或直接在表中补行标注『既有,响应加字段』,与 POST /api/v1/triggers 的列法一致)。

## a420f9a4cc7dcdd88 ok=False
1. [low] D1："migrate() 接受 0/3/4/vN"；§5.1："user_version=3/4/... 时从对应冻结 fixture 逐版本升级（ALTER → 回填 → 索引）"；冻结 fixture 列表为 "tests/fixtures/schema_v4.sql、schema_v5.sql…"（D1 101-102 行），§8.1 迁移测试矩阵只列 "fresh DB 直达最新版、v4→v5、v5→v6、v6→v7"（853 行）。
   - plan: docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md D1（97 行）与 §5.1（541 行）
   - reality: 计划一方面要求新 migrate() 继续接受 user_version=3（与现行 services/control/src/skein/db.py:366 `if current not in (0, 3, SCHEMA_VERSION)` 一致），另一方面把旧库升级改为"从对应冻结 fixture 逐版本升级"，但冻结 fixture 从 schema_v4.sql 起步、测试矩阵也没有任何 v3 升级用例——user_version=3 的库在新方案下没有"对应"的 fixture 或定义好的升级步骤。现行代码对 v3 的处理依赖 db.py:361-363 文档所述的"IF NOT EXISTS 整份重建"（db.py:370 `conn.executescript(SCHEMA)`），而这一机制正是新设计要替换掉的；替换后 v3 路径悬空。其余四项核查全部通过：§5.3 v6 全部 ALTER 列在 db.py 的 CREATE TABLE（triggers 30-48 行、tickets 52-68 行、dispatches 90-111 行、audit 232-238 行、router_turns 200-214 行）中均不存在；idx_subscriptions_one_writer_ticket/thread 引用的 ticket_id/thread_id/mode/state 在 db.py:134-138 全部真实，索引可建（清洗后）；subscriptions 主键确为 (thread_id, worker_id)（db.py:141），D4 153 行的说法正确；全文无残留的"每 Thread 一张 active 工单"不变式（D4 147-148 行、§5.3 651-653 行、§9.3 909-911 行均一致保留多 active 工单）；channel.py 三函数 _on_worker_created（542 行，订阅 upsert 575-581 行）/resume_ticket（423 行）/_fail_dispatch（1836-1859 行）均按计划名称存在，retain_workers 默认 True（config.py:71、268；channel.py:83）下 _settle_worker 不释放订阅（channel.py:821-822）、_on_nack 不释放订阅（channel.py:1290-1301），正常 resume/nack 撞新索引的失败模式真实成立。
   - fix: 在 D1 的冻结 fixture 清单中补一行 schema_v3.sql（或在 §5.1 明确 v3→v4 是一段固定步骤：仅 additive 建 control_verifications，等价于现行 db.py:361-363 的行为），并在 §8.1 迁移测试矩阵补一条 v3→v5（或 v3→最新）升级用例；否则把 D1 的接受集合收窄为 0/4/vN 并在 §2 说明 v3 库需先升到 v4。

## a6852687ab30e28bd ok=True

## acf857fa9aff54dae ok=False
1. [medium] WP-0 配置段称默认为 0，但『试点 profile 与安装脚本』都显式设为 1；而 §6.4(L762)只说『试点 profile 显式设 1（显式安全例外，默认复现旧行为）』，§9.3(L907-908)说『试点 profile 设 SKEIN_MIGRATION_BACKUP=1，常规部署默认 0』——三处中只有 L240 把 =1 归到安装脚本。
   - plan: docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:240（WP-0 配置段）
   - reality: 计划内三处自相矛盾：L240『试点 profile 与安装脚本显式设为 1』 vs L762（§6.4，仅试点 profile 设 1） vs L908（§9.3，『常规部署默认 0』）。代码侧：deploy/scripts/install-control.sh:1-8 表明它是常规部署的通用安装器（'A normal deployment sets SKEIN_REQUIRE_AUTH=1...'），其 OPTIONAL 键列表（install-control.sh:38-56）目前不含 SKEIN_MIGRATION_BACKUP，而 WP-1（L258）会把新键写进该安装器；若按 L240 让安装器写 1，常规装出来即为 1，直接违反 L908『常规部署默认 0』及 §1.4 L67『默认值复现旧行为』硬约束。这像是上一轮『默认 1』方案的残留措辞。
   - fix: 把 L240 改为与 §6.4/§9.3 一致：仅『试点 profile 显式设 1』；若确需安装器参与，明确写『安装器只透传调用环境中的值、不默认写 1，试点安装时由试点 profile 提供 1』。
2. [medium] WP-8 声明 v7 之后工单带三个增量列、incidents 带 ticket_id，且 WP-8/WP-10『只消费』v7 不自建表；WP-9 只泛称 v7 含『现有表加列』。
   - plan: docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:441-443（WP-8 交付）与 :462（WP-9）、:670-698（§5.4）
   - reality: 全文档检索 service_id/reproduction/acceptance：这些列只出现在 WP-8 的 L441-443 与验收 L455；§5.4（L670-698）只列 11 张新表的建表顺序、约束与『不建』清单，没有任何 ALTER TABLE tickets，也没有 incidents 列定义（约束 L684 仅 UNIQUE(service_id, environment, fingerprint)，无 ticket_id）；§5.1 的 v7 行（L533）也只说『一次创建 §5.4 的全部 P2 表』。WP-9 L462 仅一句泛化的『与现有表加列』。对比 §5.3 v6（L610-635）把每条加列写成完整 DDL——文档自身惯例是迁移节枚举加列，v7 破例漏掉。代码侧 tickets 是既有表（services/control/src/skein/db.py:18 SCHEMA_VERSION = 4，tickets 建于现 SCHEMA）。在 D1『其他工作包只消费已建表、不得各自 SCHEMA_VERSION + 1』的规则下，若 v7 按 §5.4 一次建齐时漏掉这三列，WP-8 没有合规补救途径。recovery_actions.action_kind 仅在 WP-9 L467 出现（§5.4 未列，但 §5.4 本就不枚举 v7 列，不算矛盾）。
   - fix: 在 §5.4（或至少 §5.1 v7 行）补上 v7 的现有表加列清单：`tickets.service_id/reproduction/acceptance`、`incidents.ticket_id`，与 WP-8 L441-443 一致，使 WP-9『一次建齐』有完整规格。
3. [medium] §11『修改（核心）』列出的 Skein 模块为 db/triggers/admission/store/channel/notify/router/ui_api/api/access/config/__main__，看似覆盖全部被改文件。
   - plan: docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:952-953（§11 修改清单）
   - reality: 五个被工作包明确修改的既有模块全部缺席：public_api.py（WP-2 L292-293、§7.1 L811）、forge.py（WP-3 L324、WP-10 L500、§7.1 L810）、summary.py（WP-4 L358、§7.1 L813）、scheduler.py（WP-5 L385）、metrics.py（WP-11 L512『扩展 metrics.py』、L519、§7.1 L813）。代码侧五者均已存在：services/control/src/skein/{public_api,forge,summary,scheduler,metrics}.py（目录实测存在）。清单并非有意筛掉非核心件——同为接线的 ui_api.py/api.py/config.py 都在列。
   - fix: §11 修改（核心）补列 `public_api.py、forge.py、scheduler.py、summary.py、metrics.py`。
4. [medium] §11 新增（核心）列出了 pilot.md 等 deployment-profile 文档与各新模块；console 侧修改概括为『inbox/卷宗/跟进/Agent 页』。
   - plan: docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:946-950、:955（§11 新增清单与 console 修改概括）
   - reality: 多个 WP 明确要新建的交付物在 §11 两个清单中都找不到：(1) ExternalPrView.vue——WP-6 L413 主要文件与 L407『P2 外部 PR 审阅页/卡』均要求，代码 services/console/src/views/ 现有 12 个视图无此文件（确为新建），且 L955 的『inbox/卷宗/跟进/Agent 页』漏掉外部 PR 页；(2) docs/deployment-profiles/{github-only,community-forum}.md——WP-10 L501 新增，而 §11 新增 L949 只列了同族的 pilot.md；(3) service_events.py——WP-8 L451-452 与 §7.1 L821 都列为 P2 新模块，§11 新增的模块枚举（L946-947）漏它；(4) recovery_api.py——WP-9 L478 明确『（新增）』，却同时缺席 §7.1 L821-822 的 P2 新模块独占清单与 §11 新增（incidents_api.py 在 WP-8 是『新增或并入 api.py』，可存疑不计）。
   - fix: §11 新增补 `ExternalPrView.vue`（或将 L955 概括改为『inbox/卷宗/跟进/Agent/外部 PR 页』）、`docs/deployment-profiles/{github-only,community-forum}.md`、`service_events.py`、`recovery_api.py`（若不并入 api.py）；§7.1 L821 的 P2 新模块清单同步补 `incidents_api.py/recovery_api.py` 或注明并入 api.py。
5. [low] WP-9：『恢复的 authorize/reconcile/escalate 也写 authorization_decisions』。
   - plan: docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:585（§5.3 authorization_decisions DDL 注释）
   - reality: §5.3 L584-585 的枚举注释为 kind: review|dispatch|resume|cancel|binding|recovery|pr_review（recovery 已覆盖）而 decision: approve|reject|allow|deny|release|authorize|execute|escalate——authorize 与 escalate 在列，`reconcile` 缺席，WP-9 L469 的 reconcile 决定写入时 decision 值无着落。因是 SQL 注释而非 CHECK 约束，不会硬失败，属低危枚举不一致。
   - fix: 在 §5.3 L585 的 decision 枚举注释补 `reconcile`，或在 WP-9 注明 reconcile 复用既有 decision 值（如 allow/execute）。

## a1934924d17183b12 ok=False
1. [high] WP-10 在 M1 之后即可与其他轨并行开工。
   - plan: §7.3 第 842–843 行（"WP-10 在 M1 后并行"）
   - reality: WP-10 依赖行（第 505 行）写明"依赖：v7 迁移（M5）、WP-3（replies 契约）、WP-6（Console 卡片）；其余无"：WP-3 在 M2 落地（第 831 行）、WP-6 在 M3（第 832 行）、v7 在 M5 由 WP-9 建（第 834 行，且 WP-9 自己也是 M1 后才开工、需 9–12d）。代码佐证依赖真实存在：services/control/src/skein/ 下尚无 replies.py（WP-3 才新建，WP-10 主要文件第 500 行却包含它）；forge.py:54–58 的 PullRequest 只有 number/url/state/base、还没有 WP-3 要加的 repo 字段。M7 行（第 836 行）也把 WP-10 排在 M5/M6 之后"消费 v7"。"M1 后并行"按字面不成立。
   - fix: 把 §7.3 该句改为"WP-10 在 v7（WP-9，M5）与 WP-3/WP-6 之后并行（约 M5 后）"，与第 505 行依赖和 M7 排序对齐。
2. [medium] WP-4 的并行安全性依据是"只改 router.py 及独立新文件"/"仅 router.py/routing.py"。
   - plan: WP-4 依赖行（第 365 行"只改 router.py 及独立新文件"）与 §7.3 第 842 行（"WP-4（仅 router.py/routing.py）"）
   - reality: WP-4 自己的主要文件（第 358–359 行）是 {router,routing,config,api,summary}.py；§7.1 第 812 行把 WP-4 列为 api.py 写者（api.py 是 WP-2/WP-3 同期也在改的共享文件）、第 813 行把 summary.py 归 WP-4、第 817 行把 config.py 归 WP-2/4/5。代码中 config.py/api.py/summary.py 都是已存在的共享文件（services/control/src/skein/ 下三者均在，routing.py 才是不存在的新文件），api.py 的 /internal/* 路由集中在 services/control/src/skein/api.py:404 起。三处口径互相矛盾。
   - fix: 三处统一为："WP-4 独占 router.py/routing.py；对 api.py/config.py/summary.py 的改动按 §7.1 的 PR 串行顺序合入"。
3. [medium] channel.py 的写者序列只有 WP-1 → WP-3。
   - plan: §7.1 第 803 行（channel.py 行："WP-1（单写者释放）→ WP-3（直通消费）"）
   - reality: WP-5 主要文件（第 385 行）包含 channel.py，其依赖行（第 392 行）明确"channel.py 部分在 WP-3 之后合入"；WP-0 主要文件（第 235 行）也包含 channel.py——代码佐证：WP-0 要删除的进程内 PR 重试就在 services/control/src/skein/channel.py:96（_pr_retry）、:931（_open_pr）、:986–996（重试与 pr_error 审计）。正确序列应为 WP-0 → WP-1 → WP-3 → WP-5。
   - fix: 把该行补全为"WP-0（PR 重试）→ WP-1（单写者释放）→ WP-3（直通消费）→ WP-5（续办，WP-3 之后合入）"。
4. [medium] ui_api.py 的写者序列是 WP-2 → WP-3 → WP-6。
   - plan: §7.1 第 808 行（ui_api.py 行："WP-2 → WP-3 → WP-6"）
   - reality: WP-5 主要文件（第 385 行）包含 ui_api.py（决定时间线/续办展示），WP-0 主要文件（第 235 行）也包含 ui_api.py（pr_error 可查询）；services/control/src/skein/ui_api.py 为既有文件。两处写者均未出现在该行。
   - fix: 补全为"WP-0 → WP-2 → WP-3 → WP-5 → WP-6"（或在行内注明 WP-0/WP-5 的具体触点）。
5. [medium] api.ts 由 WP-3（加类型）先改、WP-6 后改。
   - plan: §7.1 第 814 行（api.ts 行："WP-3（类型）→ WP-6（inbox/卷宗/外部 PR）"）
   - reality: 反向不一致：WP-3 的主要文件（第 324–326 行）只含 skein 后端文件与测试，不含任何 console 文件，即 WP-3 并不认领 api.ts；正向不一致：WP-0 主要文件（第 236 行）却包含 services/console/src/api.ts（该文件已存在于 services/console/src/api.ts）。
   - fix: 要么给 WP-3 的主要文件补上 api.ts（若确要其交付 bindings/links 的前端类型），要么把该行改为"WP-0 → WP-6"。
6. [low] Console views/ 目录由 WP-6 独占修改。
   - plan: §7.1 第 815 行（Console views/ 行："WP-6 独占……"）
   - reality: WP-0 主要文件（第 236 行）包含 views/TicketDetailView.vue（展示 pr_error/pr_retry）；该文件已存在于 services/console/src/views/TicketDetailView.vue。"独占"按字面与 WP-0 的清单冲突（M0 先行、时间上无并行冲突，但矩阵不自洽，与第 815 行"不与 WP-4 同时改"的保护语义混在一起）。
   - fix: 改为"WP-0（M0，pr_error 展示）→ WP-6 独占（P1/P2 期间；AgentView.vue 不与 WP-4 同时改）"。
7. [low] api.py 自 WP-2 起被 P1 各包与 WP-8/9/10 串行修改；P2 新模块共七个且接线不经过 access.py。
   - plan: §7.1 第 812 行（api.py 行）、第 802 行（access.py 行）、第 821–823 行（P2 新模块清单与接线说明）
   - reality: 四处小缺口：(1) api.py 行缺 WP-0（第 235 行）与 WP-11（第 519 行 {metrics,api}.py，/internal/metrics/pilot 挂载在 services/control/src/skein/api.py）；(2) P2 新模块清单（第 821–822 行）漏掉 WP-8 的 incidents_api.py（第 451 行）与 WP-9 的 recovery_api.py（第 478 行）；(3) access.py 行写"WP-6/P2 包（各自接线）"，但第 821–823 行明说 P2 路由的 require(...) 写在各模块内、api.py 只挂载，且 WP-8/9/10 主要文件均不含 access.py——同一节内自相矛盾；(4) __main__.py（WP-1 第 264 行、WP-2 第 292 行）、admission.py（WP-2）、scheduler.py（WP-5）均无对应行，而同为单一所有者的 public_api.py/inbox.py/install-control.sh 却有行，标准不一（WP-1→WP-2 串行，无实际并行冲突）。
   - fix: 对 §7.1 做一次对齐补全：api.py 行加 WP-0/WP-11；P2 新模块清单补 incidents_api.py、recovery_api.py；access.py 行删去"P2 包"或改为"接线在各模块内（见下）"；补 __main__.py 行（WP-1 → WP-2），admission.py/scheduler.py 可按需补行或注明"单一所有者不列行"。
8. [low] P1 并行 4–5.5 周、串行 5.5–6.5 周；P2 4.5–6.5 周（WP-9 提前并行）/严格串排 7–9 周。
   - plan: §0 第 5 条（第 27–29 行）、§1.1（第 41–43 行）、§7.3（第 844–845 行）、§9.1（第 890–895 行）
   - reality: 四处文本相互一致（该检查通过：均为 4–5.5/5.5–6.5 与 4.5–6.5/7–9，P0 4–6d 亦一致）。但按 §7.2 里程碑求和：并行关键路径 = M1 7–9 + M2 8–11 + M3 5–7 + M4 2–3 = 22–30 工程日，串行（WP-4/5/6 依次）= 31–43 工程日；按 5 工程日/周为 4.4–6.0 / 6.2–8.6 周。并行区间只在按约 5.5 工程日/周换算时才精确等于 4–5.5 周，串行 5.5–6.5 周（≈27.5–32.5d）则无法覆盖 31–43d 的上界（43d≈8.6 周），除非串行链每一环都压到下限。计划未写明工作日/周口径。
   - fix: 在 §7.3 或 §9.1 写明换算口径（如 5.5 工程日/周），或把串行区间改为"约 6–8.5 周"；并行数字在补明口径后可保留。

