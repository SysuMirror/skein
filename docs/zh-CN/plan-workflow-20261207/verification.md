{
  "schema": {
    "issues": [
      {
        "severity": "critical",
        "description": "同名表冲突：WP-CROSS 的 pr_reviews 以 external_pr_id 指向 external_prs，UNIQUE(external_pr_id, head_sha)；WP-REVIEW 的 pr_reviews 把 repo/number/head_sha 存一行，UNIQUE(repo, number, head_sha)，没有 external_prs。两者不是同一实体。",
        "evidence": "WP-CROSS/WP-REVIEW schema 提案；基线无 pr_reviews/external_prs（services/control/src/skein/db.py:20-311）；SQLite 的 CREATE TABLE IF NOT EXISTS 对已存在表静默跳过，先执行的列集会被保留（已实测）。",
        "fix": "只保留一份：external_prs(repo_slug, number, current_head_sha, work_kind, work_id, UNIQUE(repo_slug,number)) + pr_reviews(external_pr_id REFERENCES external_prs(id), head_sha, state, verdict, ... UNIQUE(external_pr_id,head_sha)) + pr_review_evidence；WP-REVIEW 的 repo/number 列并入 external_prs，禁止单独建同名表。"
      },
      {
        "severity": "critical",
        "description": "同名表冲突：WP-WORK 的 decisions 以 ticket_id NOT NULL REFERENCES tickets 为唯一锚点，kind 取 dispatch/resume/review/cancel；WP-CROSS 的 decisions 用 work_kind/work_id，UNIQUE(work_kind,work_id,version)，可记录 incident/PR/recovery 决定。前者无法覆盖 P2 的非 ticket 决定，两者词表也不同。",
        "evidence": "WP-WORK/WP-CROSS schema 提案；基线 audit 只有自由文本 action，无 decisions 表（db.py:232-239）；1207 docs/zh-CN/architecture-mvp-20261207.zh-CN.md:91 要求授权决定，92 要求恢复/审阅决定。",
        "fix": "合并为 authorization_decisions：work_kind/work_id + kind/decision/actor/actor_kind/source/source_trigger_id/candidate_id/dispatch_id/head_sha/scope/reason/evidence/policy_version/version/created_at；UNIQUE(work_kind,work_id,version)。ticket 用 work_kind='ticket'。统一 kind 与 decision 词表，删除 ticket_id NOT NULL 限制。"
      },
      {
        "severity": "critical",
        "description": "同名表冲突且单写者语义不同：WP-BIND 的 thread_bindings 用 id PK、partial UNIQUE(thread_id, work_kind) WHERE active，允许同一 thread 同时有一个 active ticket 和一个 active incident 绑定；WP-CROSS 用 PK(thread_id,work_kind,work_id)、mode、partial UNIQUE(thread_id) WHERE active AND mode='write'，才是“同一 Thread 一个 active write”的正确约束。回填规则也不一致。",
        "evidence": "WP-BIND/WP-CROSS schema 提案；现有 subscriptions 允许同 thread 多 active，直通只取最新（services/control/src/skein/db.py:133-143；triggers.py:72-82）；1207:79-80 要求持久化讨论绑定与订阅。",
        "fix": "采用 WP-CROSS 形状并补 WP-BIND 的 work 唯一：PK(thread_id,work_kind,work_id)，mode observe|write，state active|released，released_at；partial UNIQUE(thread_id) WHERE state='active' AND mode='write'；普通索引 (work_kind,work_id,state)。回填用与 _active_subscription 相同的 worker idle/busy 谓词，遇到第二个 active ticket 时报告而不是伪造 closed 绑定。"
      },
      {
        "severity": "critical",
        "description": "9 个工作包各自声明 SCHEMA_VERSION 4→5 并各自改 migrate。只能有一个 v5 定义；第二个包上线时 user_version 已是 5，若回填挂在 user_version<5 上（WP-CROSS 明确如此）就永远不会执行；多个 PR 各自维护接受集合也会互相覆盖。",
        "evidence": "services/control/src/skein/db.py:18、358-372 当前只接受 0/3/SCHEMA_VERSION 并 executescript；tests/test_db.py:43、46-60 断言 SCHEMA_VERSION 且用完整 SCHEMA 造 v3；WP-CROSS 提案“回填只在 user_version<5 时执行”；其余 8 包各自提出 4→5。",
        "fix": "指定单一迁移所有者，把全部 DDL 合成一个 v5；引入 schema_migrations(name PK, applied_at, detail)，每个回填/修复步骤按 step name 幂等，不以 user_version<5 为门。migrate 接受 0/3/4/5；>5 报 newer release，1/2 报 older release。若分多次发布，后续必须递增版本或证明旧二进制可安全打开；禁止复制同一段 4→5。"
      },
      {
        "severity": "critical",
        "description": "WP-BIND 要在 subscriptions 上加 partial UNIQUE(thread_id) WHERE state='active' AND mode='write'，但现有代码可能留下重复 active 行：result 后保留 worker 时订阅保持 active（channel.py:811-840），resume/fallback 路径创建新 worker 并插入新订阅（channel.py:575-581、1583-1607；triggers.py:250-297），只有显式 release 才释放（channel.py:1757-1780）。直接建索引会因存量重复失败，新 worker 注册也可能抛 IntegrityError。WP-CROSS 因此选择不加索引，但 triggers.ingest 仍读 subscriptions（triggers.py:72-82）。",
        "evidence": "services/control/src/skein/channel.py:575-581、811-840、1583-1607；triggers.py:250-297；config.py:70-71、268（SKEIN_WORKER_RETAIN 默认 True）；db.py:133-143。",
        "fix": "迁移先清洗：按 thread_id 只保留最新一条 active write（最好同时要求 worker.state IN ('idle','busy')），其余置 released 并写审计。服务层在 _on_worker_created 的同一 BEGIN IMMEDIATE 内先释放同 thread 其他 active write 再激活新行；resume_ticket 在创建新 worker 前释放旧订阅。完成后再建 partial unique，thread_bindings 在同一事务投影。不能长期只靠 thread_bindings 而不改直通查询。"
      },
      {
        "severity": "high",
        "description": "WP-ROUTER 与 WP-CROSS 都建 routing_decisions，但列、状态机和幂等键不同：WP-ROUTER 有 turn_id/scope/mode/action/args/state/replay_key；WP-CROSS 有 work_kind/work_id/decision/policy_version/input_refs，但缺 replay_key 和 turn 关联。缺少 UNIQUE(replay_key) 会破坏“同一 ingress/动作只产生一条决策”。",
        "evidence": "WP-ROUTER/WP-CROSS schema 提案；services/control/src/skein/router.py:526-561 的 trigger_ids 全传 []、tool_calls 只是已执行动作；db.py:200-216 router_turns。",
        "fix": "合并一张 routing_decisions，保留两包字段并集；统一 action 词表（answer|route|create|dispatch|ask_human|ignore|cancel）；加 UNIQUE(replay_key) WHERE replay_key<>'' 和 session/ticket/trigger/state 索引；router_turns 历史保留，不回填。"
      },
      {
        "severity": "high",
        "description": "WP-CROSS 与 WP-FORUM 都建 incidents，但 WP-CROSS 用 state(open|observing|recovered|escalated|closed)、evidence JSON、无 fingerprint；WP-FORUM 用 status(open|recovering|recovered|escalated)、fingerprint、ticket_id，并有 partial UNIQUE(service_id,environment,fingerprint) 活跃故障去重。前者会让重复报告产生多条故障，无法满足 1207:92 的按证据归并。",
        "evidence": "WP-CROSS/WP-FORUM schema 提案；1207 docs/zh-CN/architecture-mvp-20261207.zh-CN.md:92；基线无 incidents 表（db.py:20-311）。",
        "fix": "合并一张 incidents：service_id REFERENCES services(id)、environment、fingerprint DEFAULT ''、单一 state 词表、severity/title/summary/impact/owner/ticket_id NULL、observation_window_s、opened/recovering/recovered/escalated/closed 时间；partial UNIQUE(service_id,environment,fingerprint) WHERE fingerprint<>'' AND state IN ('open','recovering','escalated')；证据放 incident_events，不存 evidence JSON。"
      },
      {
        "severity": "high",
        "description": "WP-CROSS 与 WP-RECOVERY 都建 runbooks/runbook_versions：前者用 service_id 外键、runbooks.state/current_version、复合 PK(runbook_id,version)；后者用 service+environment 文本、UNIQUE(service,environment)、version 表 id PK + UNIQUE(runbook_id,version)，并把 state/action_kind/escalation/max_attempts 放在 version。runbook 级与 version 级 state 双写，service 文本与 services FK 也不一致。",
        "evidence": "WP-CROSS/WP-RECOVERY schema 提案；1207:80、92、94 要求单一预案、测试环境演练、生产观察；基线无 runbooks 表（db.py:20-311）。",
        "fix": "合并：runbooks(id PK,name UNIQUE,service_id REFERENCES services(id),environment text,description,timestamps,UNIQUE(service_id,environment))；runbook_versions(runbook_id,version,state draft|enabled|disabled,action_kind,action/preconditions/rollback/escalation/observation/approval JSON,max_attempts,created_by,created_at,enabled_at,PRIMARY KEY(runbook_id,version)) + partial UNIQUE(runbook_id) WHERE state='enabled'。删除 runbooks.state/current_version 或标为只读缓存。"
      },
      {
        "severity": "high",
        "description": "WP-BIND 的 thread_refs 与 WP-GH 的 thread_links 是同一张表（thread ↔ 外部 issue/PR 身份映射），只是 provider/source 命名不同；thread_refs 以 thread_id 为主键，限制一个 thread 只能有一个外部对象，且与 1207:82 的 Issue+PR 同 thread 直投冲突。WP-CROSS 的 external_prs 又重复存 repo/number/url/current_head_sha，使 PR head 出现第四份。",
        "evidence": "WP-BIND/WP-GH/WP-CROSS schema 提案；db.py:21-28 threads 只有 source/thread_key；db.py:90-114 dispatches 已有 pr_url；1207:82。",
        "fix": "只保留 thread_links：id PK、thread_id REFERENCES threads(id)、source、repo、kind CHECK(issue|pull_request)、number、url、audience、timestamps、UNIQUE(source,repo,kind,number)，索引 thread_id；删除 thread_refs/provider，删除 thread_links.head_sha/ticket_id。external_prs 是 PR 身份与 current_head_sha 的唯一来源；thread_links 的 PR 行 join external_prs。"
      },
      {
        "severity": "high",
        "description": "WP-CROSS 的 incident_events 与 WP-FORUM 的 incident_evidence 都是“事件挂到故障”的表，且都存 text/payload 和外部幂等键；WP-FORUM 的 service_events 又是 service 级原始事件收件箱。三者叠加会让同一事件出现三份记录、三套 unique 语义。",
        "evidence": "WP-CROSS/WP-FORUM schema 提案；基线 triggers 已有 UNIQUE(source,external_id) 承担外部事件去重（db.py:30-50）。",
        "fix": "分两层：service_events 只做原始收件箱（source/external_id/event_type/service_id/environment/payload/observed_at/received_at，UNIQUE(source,external_id)）；incident_events 只做关联/证据（incident_id、kind、source、external_id、service_event_id NULL、trigger_id NULL、thread_id NULL、actor、text、payload 仅非 service_event 时填、UNIQUE(incident_id,source,external_id) WHERE external_id<>''）。不复制 service_event 的 payload；没有独立 ingress 需求时可合并。"
      },
      {
        "severity": "high",
        "description": "services 只在 WP-CROSS 定义，但 WP-FORUM 的 incidents/service_events、WP-RECOVERY 的 runbooks 都引用 service_id；这两个包没有声明依赖。若 P2 包先合入，incidents.service_id 的 FK 在 INSERT 时会报 no such table: services，或它们各自再建一份 services 造成同名冲突。",
        "evidence": "WP-CROSS services 定义；WP-FORUM incidents/service_events.service_id（无 services 表）；WP-RECOVERY runbooks.service/environment（无 services 定义）；SQLite 允许 CREATE TABLE 引用不存在父表但 INSERT 报 no such table（已实测）；db.py:317 foreign_keys=ON。",
        "fix": "把 services 作为 P2 共享核心，指定唯一所有者，创建顺序在 incidents/service_events/runbooks 之前；WP-FORUM/WP-RECOVERY 显式依赖该步骤，不再用 service 文本列；所有 service_id 用 REFERENCES services(id)，runbook 用 UNIQUE(service_id,environment)。"
      },
      {
        "severity": "high",
        "description": "迁移实现有三个会直接失败的坑：(a) Python sqlite3 的 executescript 会在执行前隐式 COMMIT 未决事务（已实测），若先 BEGIN IMMEDIATE 再 executescript，ALTER/回填无法整体回滚；(b) 引用新增列的旧表索引必须先 ALTER 再 CREATE INDEX，不能放进 executescript(SCHEMA)，否则旧库报 no such column；(c) migrate 在测试中用 plain sqlite3.connect 调用（test_db.py:47-51），PRAGMA table_info 必须按位置取 name，不能 row['name']。",
        "evidence": "services/control/src/skein/db.py:358-372（executescript）；tests/test_db.py:47-51（plain connection）；WP-WORK 要求 BEGIN IMMEDIATE 内 ALTER/回填；WP-CROSS 已指出 executescript 风险；SQLite 缺失列建索引报错。",
        "fix": "把 SCHEMA 拆成 BASE_TABLES / ADDED_COLUMNS / POST_ALTER_INDEXES 三段；不要在已打开事务上 executescript，改成逐条 execute 或把 BEGIN/COMMIT 嵌进同一脚本并捕获异常 ROLLBACK；PRAGMA table_info 用位置索引；加注入 DDL 失败的测试断言表/列/user_version 全部回滚。"
      },
      {
        "severity": "high",
        "description": "WP-CROSS 自称跨包，却预建了 services/incidents/incident_events/runbooks/runbook_versions/recovery_actions/external_prs/pr_reviews/artifacts 等 P2 实体，与 WP-FORUM/WP-RECOVERY/WP-REVIEW 同名冲突。按 1207 的 P0→P1→P2 顺序，这会把 P0/P1 的迁移评审拖入 P2 设计，先合入还会冻结错误定义。",
        "evidence": "WP-CROSS schema 列表；1207 docs/zh-CN/architecture-mvp-20261207.zh-CN.md:88-94；WP-FORUM/WP-RECOVERY/WP-REVIEW 各自定义同名表。",
        "fix": "拆成 P0 迁移核心（migrate/schema_migrations/backup + dispatches 列）、P1 共享表（thread_bindings/thread_links/routing_decisions/authorization_decisions/audit/tickets/triggers/workers 列 + 索引）、P2 实体表（由 FORUM/RECOVERY/REVIEW 各自拥有）；每个阶段一个版本，WP-CROSS 只保留框架和词表。"
      },
      {
        "severity": "high",
        "description": "所有提案都漏了两个交付核心不变量的 DB 约束：每 ticket 至多一个 ready candidate、每 thread 至多一个 active ticket。它们只靠 BEGIN IMMEDIATE 内的应用逻辑（store.py:138-207；triggers.py:164-194）。新增 incident/review 写路径若绕过同一事务，仍会产生双 ready/双 active，验收绑定和直通会错乱。",
        "evidence": "services/control/src/skein/db.py:116-131 candidates 无 UNIQUE(state)；store.py:15、82-90、138-207；triggers.py:164-194；db.py:215-216 已有 partial unique 先例 idx_router_one_running。",
        "fix": "加 CREATE UNIQUE INDEX idx_candidates_one_ready ON candidates(ticket_id) WHERE state='ready'；CREATE UNIQUE INDEX idx_tickets_one_active ON tickets(thread_id) WHERE status IN ('staged','assigned','running','review','revising')。建索引前查重复：candidate 保留最新 ready 并 supersede 其余；ticket 不自动合并，报告人工处理。所有写路径继续 BEGIN IMMEDIATE。"
      },
      {
        "severity": "high",
        "description": "WP-WORK 在 tickets 上缓存 latest_authorization_id，但 decisions 是按 candidate/dispatch/head 绑定的。新候选产生后旧 approve/allow 仍可能被当作“最新授权”，让新 Worker 从旧 head 续办；WP-WORK 只说由 record_decision 与 create_candidate 维护，没有唯一约束或 head 校验。",
        "evidence": "WP-WORK tickets.latest_authorization_id、decisions.head_sha；services/control/src/skein/store.py:138-207 create_candidate 只更新 current_candidate_id；store.py:330-434 apply_review 用 candidate/dispatch/head 三项校验。",
        "fix": "若保留缓存，同时存 latest_authorization_head_sha 和 latest_authorization_candidate_id，并在 create_candidate 同一事务清空/更新；resume 时用 authorization_decisions join 校验 head_sha 等于当前候选 head，否则视为无授权。更简单是不缓存，直接按 work 查最新版本决定并比较 head。"
      },
      {
        "severity": "high",
        "description": "WP-CROSS 的公开 PR 评论受 SKEIN_PR_REVIEW_COMMENT 与 pr.review 双重门控，WP-RECOVERY 要求独立的受限恢复执行器；但 access.py 当前没有 pr.review/recovery.execute 权限，AGENTS.md 要求授权只在 access.py 并由 require(...) 逐路由执行。配置开关不是用户授权，decisions 表也不是鉴权入口。",
        "evidence": "AGENTS.md “Authorization lives in one place, skein/access.py”；services/control/src/skein/access.py:23-54 权限表无 pr.review/recovery.execute，92-94 check()；WP-CROSS “pr.review 双重门控”；WP-RECOVERY “受限恢复执行器”。",
        "fix": "在 access.py 增加 PR_REVIEW、RECOVERY_EXECUTE（必要时加入 HUMAN_ONLY），路由用 require(...)；SKEIN_PR_REVIEW_COMMENT 仅作额外开关；authorization_decisions 只记录决定，不参与鉴权。"
      },
      {
        "severity": "medium",
        "description": "四个包同时扩 triggers：WP-GH 加 event_type/audience/source_url/delivery_id/replies_to_agent；WP-CROSS 加 event_type/channel/audience/channel_message_id/verified_by/work_kind/work_id；WP-WORK 加 resume_attempts；WP-FORUM 加 evidence_key。event_type/audience 重复；delivery_id 与 channel_message_id 语义重叠；replies_to_agent 已在 payload 中。_check_replay 只比较 text+payload，新列不参与幂等，同一 external_id 的不同事件可能被静默当成重放。",
        "evidence": "services/control/src/skein/triggers.py:104-112；triggers.py:137；public_api.py:186-193；db.py:30-50。",
        "fix": "固定一套列：channel/event_type/audience/channel_message_id/verified_by/source_url/work_kind/work_id/resume_attempts/evidence_key；delivery_id 若仅审计放 payload 或明确与 channel_message_id 的分工。明确 payload 与列的权威关系；在 _check_replay 增加 event_type/audience/channel_message_id 比较或使用 canonical digest。replies_to_agent 若加列必须同步写并让 admission 读列。"
      },
      {
        "severity": "medium",
        "description": "WP-CONSOLE 与 WP-CROSS 都对 audit 加 ticket_id，WP-CROSS 还加 work_kind/work_id 并回填，两者都建 idx_audit_ticket；解析方式也不同（Python 逐行 vs 每 500 行）。重复定义在 CREATE INDEX IF NOT EXISTS 下会静默取第一份；对 audit 的 UPDATE 回填违背 append-only 约定（迁移可接受但需说明）。",
        "evidence": "WP-CONSOLE/WP-CROSS schema 提案；services/control/src/skein/db.py:232-239 audit 只有 created_at 索引、无更新路径；store.py:413-429 detail 含 ticket_id。",
        "fix": "采用 WP-CROSS 超集 ticket_id/work_kind/work_id；record_audit 从 detail 自动提取并允许关键字覆盖；索引在 ALTER 之后创建；回填统一为一次分块 Python 解析，坏 JSON 留空不阻断；文档注明这是唯一一次 append-only 数据修复。"
      },
      {
        "severity": "medium",
        "description": "WP-CROSS 的 work_messages 与现有 triggers 高度重叠：triggers 已存 text/actor/thread_id/ticket_id/created_at/external_id/state，WP-CROSS 又按 wm-<trigger_id> 从 triggers 回填 role/text。两处文本会漂移；tickets.summary 也是派生读模型。若该表存 role=user|worker|router 的全文，就会变成 ADR-0003 conversation_messages 的变体，越过 1207 的边界。",
        "evidence": "services/control/src/skein/db.py:30-50；triggers.py:167-172、284-290；WP-CROSS work_messages 回填；1207 docs/zh-CN/architecture-mvp-20261207.zh-CN.md:84。",
        "fix": "P1 先不落表：用 triggers.work_kind/work_id + 查询/视图提供跟进上下文；worker/router 消息留在 transcript_turns/router_messages。若确需统一表，只存非 trigger 消息，trigger 消息通过 trigger_id 引用，不复制 text；表名不要长成 conversation_messages。"
      },
      {
        "severity": "medium",
        "description": "WP-REVIEW 的 pr_review_evidence UNIQUE(review_id, external_id) 未说明 external_id 非空：SQLite 中空字符串会互相冲突，导致同一 review 第二条无外部 ID 的证据插入失败。同时 pr_reviews 内联 diff_sha256/diff_bytes/files_json/checks_json/comment_sha256，与 WP-CROSS artifacts(kind,uri,sha256,bytes) 重复存证据。",
        "evidence": "WP-REVIEW/WP-CROSS schema 提案；1207:92 只要求读取 diff 与已有 CI 结果；基线 SQLite 唯一约束对 '' 相等、对 NULL 不相等。",
        "fix": "external_id TEXT NOT NULL DEFAULT ''，改 partial UNIQUE(review_id,external_id) WHERE external_id<>''；pr_reviews 只存证据引用（diff_artifact_id/checks_artifact_id/comment_artifact_id/summary/findings），原始 diff/CI/评论放 artifacts 或内容寻址 blob，保留期/脱敏只做一处。"
      },
      {
        "severity": "medium",
        "description": "WP-P0 与 WP-WORK 分别给 dispatches 加列：pr_error/pr_attempts 与 resume_decision_id/resume_trigger_id/resume_context。resume_context 与已有 resume_head_sha/resume_branch、dispatch.result 三处重复，重放时权威不明；pr_attempts 与已有 attempt（默认 1、代码未使用）同表并存，容易混淆，退避又依赖 updated_at，而 updated_at 会被其他写入刷新。",
        "evidence": "services/control/src/skein/db.py:90-114（attempt、resume_head_sha、resume_branch、result）；channel.py:466-499、595-600、695-722；WP-P0/WP-WORK schema 提案。",
        "fix": "保留 resume_head_sha/resume_branch 为权威，resume_context 仅在发送时构建并持久化用于重放，且明确与 resume_head_sha 不一致时以 resume_head_sha 为准；或直接把上下文放 authorization_decisions 按 dispatch_id 查询。pr_attempts 改名 pr_retry_count 并加 pr_next_attempt_at，避免用 updated_at 推断退避；明确 attempt 是历史遗留。"
      },
      {
        "severity": "medium",
        "description": "新增运行时开关（WP-CROSS SKEIN_MIGRATION_BACKUP、SKEIN_PR_REVIEW_COMMENT，观察窗口/恢复执行器，PR 重试上限等）没有出现在 .env.example 和 docs/configuration.md；AGENTS.md 要求每个新配置键都要有两处文档且默认值复现旧行为。",
        "evidence": "AGENTS.md “Every new configuration key needs a line in .env.example and docs/configuration.md”；.env.example:13-39 当前只有基础键；docs/configuration.md 无 SKEIN_MIGRATION_BACKUP/SKEIN_PR_REVIEW_COMMENT。",
        "fix": "实现 PR 同步补 SKEIN_MIGRATION_BACKUP=1、SKEIN_PR_REVIEW_COMMENT=0 及观察窗口/执行器开关的默认值与说明；测试覆盖默认值；外部 GitHub/部署系统在测试中用 fake，保持离线。"
      },
      {
        "severity": "medium",
        "description": "WP-RECOVERY 建 6 张表，其中 recovery_pauses 在 1207 没有对应需求，recovery_checks 可用 incident_events(kind='probe') 或 artifacts 承载；1207 P2 只要求单一预案、测试环境演练一种动作、观察窗口和对账。另有命名歧义：decisions vs routing_decisions、incidents.state vs status、pr_reviews.state/decision/verdict、runbooks 级 state 与 version 级 state、thread source vs provider。",
        "evidence": "WP-RECOVERY/WP-CROSS/WP-REVIEW schema 提案；1207 docs/zh-CN/architecture-mvp-20261207.zh-CN.md:92、94；docs/super-agent/ADR-0003-schema.md:233 workers.role 词表；db.py:20-311 现有表普遍无 CHECK。",
        "fix": "P2 MVP 先落 runbooks/runbook_versions/recovery_actions/recovery_attempts；recovery_checks 先用 incident_events 或 artifacts，recovery_pauses 延后。固定命名：authorization_decisions、routing_decisions；incidents 统一 state；pr_reviews 用 state+verdict+decision_id；runbook 状态只在 version；外部映射统一 source/repo/kind/number。新表关键状态列加 CHECK 或至少写入校验。"
      }
    ],
    "migration_plan": {
      "version": "5",
      "steps": [
        "冻结唯一迁移所有者与版本策略：只允许一个 PR 改 db.migrate/SCHEMA_VERSION，把本计划所有包合成一次 v5；若分多次发布，后续必须递增版本或用 schema_migrations 步骤名，禁止多个 PR 各自定义 4→5。migrate 接受 user_version 0/3/4/5；>5 报 newer release，1/2/13 等报 older/unsupported 并在测试中区分。",
        "冻结共享表最终定义并消除同名冲突：thread_bindings（WP-CROSS 形状 + work 维度）、thread_links（吸收 thread_refs）、routing_decisions（两包并集 + replay_key）、authorization_decisions（吸收 WP-WORK decisions）、services/incidents/incident_events（吸收 WP-FORUM incident_evidence）、runbooks/runbook_versions（吸收两包）、external_prs/pr_reviews/pr_review_evidence（吸收 WP-REVIEW）、artifacts；work_messages 暂缓或改为视图。任何同名表只允许一份 CREATE TABLE 定义。",
        "备份：migrate 检测到 current∈(3,4) 且 SCHEMA_VERSION=5 时，在 BEGIN 之前用 Python sqlite3 backup 写 <db>.pre-v5-<ts>.bak（:memory: 跳过）；SKEIN_MIGRATION_BACKUP 默认 1，补 .env.example/docs/configuration.md；备份失败则中止迁移。",
        "在 BEGIN IMMEDIATE 内建新表，按 FK 依赖排序：services → service_events/incidents → incident_events → runbooks → runbook_versions → recovery_actions → recovery_attempts → recovery_checks → external_prs → pr_reviews → pr_review_evidence → artifacts；thread_bindings/thread_links/routing_decisions/authorization_decisions/schema_migrations 依赖 threads/tickets，可在其后创建。此阶段不要创建引用新增列的旧表索引。",
        "对旧表用 PRAGMA table_info（按位置读 name，兼容 plain sqlite3 连接）逐列 ALTER TABLE ADD COLUMN，全部常量默认值：triggers 并集（channel/event_type/audience/channel_message_id/verified_by/source_url/work_kind/work_id/evidence_key/resume_attempts）、tickets（kind/assignee/origin_trigger_id/latest_authorization_id/evidence_key）、dispatches（pr_error/pr_attempts/resume_decision_id/resume_trigger_id/resume_context）、workers.role、audit（ticket_id/work_kind/work_id）。新库由 CREATE TABLE 基线直接带列。",
        "数据修复：释放 subscriptions 中重复的 active write 行（按 thread_id 保留最新且 worker.state IN ('idle','busy') 的一条，其余 released 并写审计）；检查 candidates 重复 ready 和 tickets 每 thread 多个 active，前者修复、后者报告人工处理；否则后续唯一索引创建失败。",
        "回填（确定性 ID + INSERT OR IGNORE，同一事务）：thread_bindings（active ticket 优先，其次 active subscription；每 thread 只保留一个 active write；冲突写审计）、audit 三类引用（分块解析 detail JSON）、triggers.work_kind/work_id（ticket_id 非空）、tickets.origin_trigger_id（最早 trigger）、authorization_decisions 从 audit review（dec-<audit_id>，按 work 递增 version）、tickets.latest_authorization_id（仅在该 decision 的 head_sha 等于当前候选 head 时写入，否则留空）。",
        "在 ALTER/回填之后创建唯一/部分索引：candidates(ticket_id) WHERE state='ready'；tickets(thread_id) WHERE status IN ('staged','assigned','running','review','revising')；subscriptions(thread_id) WHERE state='active' AND mode='write'；thread_bindings(thread_id) WHERE state='active' AND mode='write'；thread_links UNIQUE(source,repo,kind,number)；routing_decisions UNIQUE(replay_key) WHERE replay_key<>'' + 查询索引；authorization_decisions UNIQUE(work_kind,work_id,version)；incidents UNIQUE(service_id,environment,fingerprint) WHERE fingerprint<>'' AND state IN ('open','recovering','escalated')；incident_events UNIQUE(incident_id,source,external_id) WHERE external_id<>''；runbook_versions UNIQUE(runbook_id,version) + one-enabled partial；recovery_actions UNIQUE(idempotency_key) + one-active-target partial；recovery_attempts UNIQUE(action_id,attempt) + UNIQUE(idempotency_key)；external_prs UNIQUE(repo_slug,number)；pr_reviews UNIQUE(external_pr_id,head_sha) + live partial；pr_review_evidence partial unique；artifacts UNIQUE(kind,sha256,work_kind,work_id) WHERE sha256<>''；audit/triggers 的查询索引；dispatches pr pending partial；router_turns(state,finished_at)。",
        "同一事务写 schema_migrations 步骤行 + PRAGMA user_version=5 后 COMMIT；不要用 conn.executescript 开事务（会隐式提交）；失败时 ROLLBACK 并保留原 user_version。",
        "测试与验收：真正的 v3/v4 fixture（不要用完整 v5 SCHEMA 再 DROP 造 v3）、v4→v5、v3→v5、重复 migrate 幂等、注入 DDL 失败回滚、plain sqlite3 连接、partial index 对重复数据报 IntegrityError、空库启动。",
        "分阶段合入：P0 只有 WP-P0 + 迁移核心；P1 合入 WP-GH/WP-BIND/WP-ROUTER/WP-WORK/WP-CONSOLE 的 P1 子集；P2 合入 WP-FORUM/WP-RECOVERY/WP-REVIEW 的实体表，WP-CROSS 仅保留迁移框架和共享表。每个阶段完成后跑一次 v4→最新版升级演练。",
        "配置与权限：SKEIN_MIGRATION_BACKUP、SKEIN_PR_REVIEW_COMMENT、观察窗口、恢复执行器开关补 .env.example/docs/configuration.md；pr.review/recovery.execute 权限进 access.py 并逐路由 require(...)；外部 GitHub/部署系统在测试中用 fake，保持离线。"
      ],
      "tables": [
        "schema_migrations",
        "thread_bindings",
        "thread_links",
        "routing_decisions",
        "authorization_decisions",
        "services",
        "service_events",
        "incidents",
        "incident_events",
        "runbooks",
        "runbook_versions",
        "recovery_actions",
        "recovery_attempts",
        "recovery_checks",
        "external_prs",
        "pr_reviews",
        "pr_review_evidence",
        "artifacts",
        "triggers",
        "tickets",
        "dispatches",
        "workers",
        "audit",
        "subscriptions",
        "candidates",
        "router_turns"
      ]
    },
    "summary": "基线核对：worktree HEAD 2ea6f4e 确为 schema v4（db.py:18，20 张表），migrate 只接受 0/3/4 并整份 IF NOT EXISTS 重建（db.py:358-372）；目标文档来自主检出 docs/zh-CN/architecture-mvp-20261207.zh-CN.md（worktree 缺 docs-only 4800d96），第 84 行明确不做统一 Conversation/完整 Schema v5。结论：所有提案都是 additive 表/列，方向正确；SQLite 支持 partial unique index（db.py:215-216 已有先例），单写者订阅、候选唯一 ready、每 thread 唯一 active ticket、恢复目标单写者都能落成 DB 约束。但提案并行独立编写，存在 6 个同名表冲突（pr_reviews、decisions、thread_bindings、routing_decisions、incidents、runbooks/runbook_versions）和 2 组重复概念表（thread_refs/thread_links、incident_events/incident_evidence），triggers/audit/tickets/dispatches 的列并集也必须单点合并；必须先指定一个迁移所有者并把全部包合成一个 v5，否则 CREATE TABLE IF NOT EXISTS 会静默保留先执行的错误定义。迁移可 additive：新库基线带列，旧库先 PRAGMA table_info 加列，再回填，最后建唯一/部分索引；索引必须在 ALTER 之后创建，executescript 不能在事务内使用。依赖顺序：迁移核心→P0 WP-P0→P1 WP-GH/WP-BIND/WP-ROUTER/WP-WORK/WP-CONSOLE→P2 WP-FORUM/WP-RECOVERY/WP-REVIEW；services 先于 incidents/service_events/runbooks，external_prs 先于 pr_reviews，runbooks/runbook_versions 先于 recovery_actions。1207 边界：无提案引入 conversations/memory/context_bundles/sandboxes，合规；过度设计主要是 WP-RECOVERY 的 recovery_pauses、WP-REVIEW 内联 diff/CI、WP-CROSS 把 P2 实体放进 P1 跨包 schema、work_messages 复制 triggers 文本。另需注意 PR 公开评论和恢复执行是新外部写权限，必须在 access.py 增加权限并逐路由 require(...)，配置开关不能替代授权。"
  },
  "coverage": {
    "covered": [
      {
        "requirement": "1207 §3 P0：固定一个团队/reviewer group、一个 repo_target、一个节点、一个编码 CLI，并记录控制面/节点/CLAUDE_BIN 版本与 env 快照",
        "wp": "WP-P0"
      },
      {
        "requirement": "1207 §3 P0：标准配置验收真实分支、draft PR、候选 SHA 与真实维护者审批；机器令牌 review 返回 403",
        "wp": "WP-P0"
      },
      {
        "requirement": "1207 §3 P0：慢 Git 复验（节点心跳、不判孤儿、cancel 10s 内生效、结果只落一次）",
        "wp": "WP-P0"
      },
      {
        "requirement": "1207 §3 P0：备份恢复复验（db/blob/sha256、manifest、integrity_check、行数、transcript blob）",
        "wp": "WP-P0"
      },
      {
        "requirement": "1207 §3 P0：A→B 两轮真实交付可重复",
        "wp": "WP-P0"
      },
      {
        "requirement": "1207 §3 P0：远端交付失败可恢复（pushed=false/push_error、pr_error/pr_attempts、recover_pending_prs）",
        "wp": "WP-P0"
      },
      {
        "requirement": "1207 §3 P0：过期候选无法验收（409 review_changed）",
        "wp": "WP-P0 / WP-WORK / WP-CROSS"
      },
      {
        "requirement": "1207 §3 P0：演练证据归档与 preflight/deliver/verify JSON 输出",
        "wp": "WP-P0"
      },
      {
        "requirement": "1207 §3 P1：接入 Issue opened/comment",
        "wp": "WP-GH"
      },
      {
        "requirement": "1207 §3 P1：接入 PR comment/review",
        "wp": "WP-GH"
      },
      {
        "requirement": "1207 §3 P1：控制台接入",
        "wp": "WP-CONSOLE"
      },
      {
        "requirement": "1207 §3 P1：讨论绑定 thread_key ↔ Ticket，PR 绑回来源 Ticket",
        "wp": "WP-BIND / WP-GH"
      },
      {
        "requirement": "1207 §3 P1：持久收件，事件先落库，重启后仍可去重/查询",
        "wp": "WP-GH"
      },
      {
        "requirement": "1207 §3 P1：原地回复与稳定投递 ID",
        "wp": "WP-BIND"
      },
      {
        "requirement": "1207 §3 P1：复用候选续办",
        "wp": "WP-WORK / WP-BIND"
      },
      {
        "requirement": "1207 §3 P1：补齐授权决定",
        "wp": "WP-WORK"
      },
      {
        "requirement": "1207 §3 P1：补齐跟进上下文",
        "wp": "WP-WORK"
      },
      {
        "requirement": "1207 §3 P1：换节点测试",
        "wp": "WP-WORK"
      },
      {
        "requirement": "1207 §3 P1：至少两项工作同时推进",
        "wp": "WP-WORK / WP-ROUTER / WP-BIND / WP-CONSOLE"
      },
      {
        "requirement": "1207 §3 P1：一路经 Router 委派",
        "wp": "WP-ROUTER / WP-GH"
      },
      {
        "requirement": "1207 §3 P1：另一路在原 PR 通过 active write 订阅直投",
        "wp": "WP-BIND / WP-GH"
      },
      {
        "requirement": "1207 §3 P1：释放原 Worker 后新 Worker 从可取得候选 SHA 续办",
        "wp": "WP-WORK / WP-BIND / WP-GH"
      },
      {
        "requirement": "1207 §3 P1：重复事件只生效一次",
        "wp": "WP-GH / WP-BIND / WP-WORK / WP-CROSS"
      },
      {
        "requirement": "1207 §3 P1：结果回到原讨论",
        "wp": "WP-BIND"
      },
      {
        "requirement": "1207 §3 P1：模型不可用时明确操作仍可执行",
        "wp": "WP-ROUTER / WP-BIND / WP-WORK / WP-CROSS"
      },
      {
        "requirement": "1207 §3 P1：依赖判断的事项可见",
        "wp": "WP-ROUTER / WP-CONSOLE"
      },
      {
        "requirement": "1207 §3 P1：外部评论仅作证据，不能改任务/披露内部材料/授权特权",
        "wp": "WP-GH / WP-REVIEW"
      },
      {
        "requirement": "1207 §3 P1：旧路径与既有 schema 语义回归",
        "wp": "WP-GH / WP-BIND / WP-CROSS"
      },
      {
        "requirement": "1207 §3 P2：一个论坛板块与一条上传路径",
        "wp": "WP-FORUM"
      },
      {
        "requirement": "1207 §3 P2：按证据归并反馈",
        "wp": "WP-FORUM"
      },
      {
        "requirement": "1207 §3 P2：证据不足时在原讨论追问",
        "wp": "WP-FORUM"
      },
      {
        "requirement": "1207 §3 P2：健康/告警/发布事件接入",
        "wp": "WP-FORUM"
      },
      {
        "requirement": "1207 §3 P2：业务探测与观察窗口复查",
        "wp": "WP-RECOVERY"
      },
      {
        "requirement": "1207 §3 P2：结果未知先对账",
        "wp": "WP-RECOVERY"
      },
      {
        "requirement": "1207 §3 P2：测试环境演练一种恢复动作（execute 门禁）",
        "wp": "WP-RECOVERY"
      },
      {
        "requirement": "1207 §3 P2：生产先观察",
        "wp": "WP-RECOVERY / WP-CROSS"
      },
      {
        "requirement": "1207 §3 P2：单一预案与权限/回退/升级验收后启用",
        "wp": "WP-RECOVERY / WP-CROSS"
      },
      {
        "requirement": "1207 §3 P2：外部 PR 首版读取 diff 与已有 CI，不执行 PR 代码",
        "wp": "WP-REVIEW"
      },
      {
        "requirement": "1207 §3 P2：外部 PR 绑定 head SHA，新 HEAD 使旧结论失效",
        "wp": "WP-REVIEW / WP-CROSS"
      },
      {
        "requirement": "1207 §3 P2：服务目录显式声明服务/环境/部署/仓库/健康检查/依赖",
        "wp": "WP-FORUM"
      },
      {
        "requirement": "1207 §4：最短放行用例（授权 Issue→A→PR 追改→释放→B→重放同一评论只增一次执行/交付→HEAD/验证/审批指向 B→批准 A 返回 409）",
        "wp": "WP-P0 / WP-BIND / WP-WORK / WP-REVIEW"
      },
      {
        "requirement": "1207 §4：服务恢复时长指标（发现用户影响到探测持续通过）",
        "wp": "WP-RECOVERY"
      },
      {
        "requirement": "1207 §4：单团队单仓真实试点里程碑（发布前联调、真实部署与故障演练）",
        "wp": "WP-P0"
      },
      {
        "requirement": "1207 §4：GitHub 单仓 MVP 里程碑（双向信道、持久收件、回复、受权限约束的续办）",
        "wp": "WP-GH / WP-BIND / WP-WORK / WP-CONSOLE / WP-ROUTER"
      },
      {
        "requirement": "1207 §4：论坛与服务恢复试点里程碑（论坛 Connector、业务探测、故障记录、受限恢复适配器）",
        "wp": "WP-FORUM / WP-RECOVERY / WP-REVIEW"
      },
      {
        "requirement": "proposal §5.1：绑定 Issue、Skein 生成的 PR、贡献者 PR",
        "wp": "WP-GH / WP-REVIEW"
      },
      {
        "requirement": "proposal §5.1：控制台待办视图与 GitHub 回执从同一状态生成",
        "wp": "WP-CONSOLE / WP-BIND"
      },
      {
        "requirement": "proposal §5.1：维护者直接委托复用当前编码与验收链路",
        "wp": "WP-BIND / WP-CONSOLE"
      },
      {
        "requirement": "proposal §5.2：收集反馈、归并重复报告、原讨论更新进度",
        "wp": "WP-FORUM"
      },
      {
        "requirement": "proposal §5.3：同一服务接健康与发布事件",
        "wp": "WP-FORUM / WP-RECOVERY"
      },
      {
        "requirement": "proposal §5.3：生产观察模式与启用前逐项核实探测/版本/权限/升级责任人",
        "wp": "WP-RECOVERY / WP-CROSS"
      },
      {
        "requirement": "proposal §5.4：GitHub-only deployment profile",
        "wp": "WP-REVIEW"
      },
      {
        "requirement": "proposal §5.4：community-forum deployment profile",
        "wp": "WP-REVIEW / WP-FORUM"
      },
      {
        "requirement": "proposal §5.4：部署映射配置声明与离线替身集成测试",
        "wp": "WP-FORUM / WP-REVIEW / WP-CROSS"
      },
      {
        "requirement": "proposal §5 验收场景 1：第二来源同症状归入同一故障；重放/重启只执行一次；观察窗口持续通过才恢复",
        "wp": "WP-FORUM / WP-RECOVERY"
      },
      {
        "requirement": "proposal §5 验收场景 2：部署结果未知或复查失败→对账或带证据升级；未收敛不二次写",
        "wp": "WP-RECOVERY"
      },
      {
        "requirement": "proposal §5 验收场景 3：Worker 退出后 GitHub 改要求、另一任务并行；ID 保持、从最新决定与候选续办、旧候选不可验收",
        "wp": "WP-WORK / WP-BIND"
      },
      {
        "requirement": "proposal §5 验收场景 4：外部 PR 新提交使旧审阅失效；普通评论只作证据",
        "wp": "WP-REVIEW / WP-GH"
      },
      {
        "requirement": "proposal §5 验收场景 5：Router 模型不可用时显式查询/验收可用，恢复按策略执行，未决可见",
        "wp": "WP-ROUTER / WP-RECOVERY"
      }
    ],
    "missing": [
      {
        "requirement": "1207 §4 试点周度指标：样本量、原讨论闭环率、每票人工介入次数、重复业务动作",
        "why": "WP-P0 验收 8 只归档单次演练证据，WP-RECOVERY 验收 9 只计算恢复时长；没有任何工作包要求按周统计这四个指标，§4 的试点放行依据无法验证。"
      },
      {
        "requirement": "proposal §5.2：论坛反馈→复现缺陷→交付有验证证据的草稿 PR 的端到端闭环",
        "why": "WP-FORUM 验收 1/2/3 只覆盖接入、归并、追问和故障记录；objective 虽写复用 Ticket→Worker→验证→人工验收，但没有验收要求从一条论坛反馈复现缺陷并产出草稿 PR，也未区分已有修复提案/已合入/已有部署健康证据的回执。P2 主业务闭环没有被证明。"
      },
      {
        "requirement": "proposal §5.4：GitHub-only 配置可以独立于论坛和 Kubernetes 启动",
        "why": "WP-REVIEW 验收 6 只要求两套 profile 给出可运行步骤，没有验收验证 GitHub-only 在不启动论坛/Kubernetes 的情况下可独立运行。"
      },
      {
        "requirement": "proposal §5 末句：两套配置都能用证据走通约定工作流后首版才算完成",
        "why": "各工作包分别定义组件验收，没有一个 owner 负责两套 deployment profile 的端到端证据走查与放行判定。"
      },
      {
        "requirement": "proposal §5.3 / 1207 §3 P2：在测试环境实际执行一种启用预案并复查的演练证据",
        "why": "WP-RECOVERY 验收 3 只定义 execute 模式的门禁，没有验收要求实际执行一次外部写、记录 attempt 和观察窗口复查证据；『演练一种恢复动作』缺可判定的验收产物。"
      },
      {
        "requirement": "proposal §5.4：来源、代码托管、监控、身份和恢复走可替换适配器",
        "why": "WP-FORUM 验收 4 只声明服务/健康检查元数据，WP-REVIEW 验收 6 只要求 profile 可运行；没有验收定义监控、身份、恢复适配器的可替换接口与离线替身，属于部分覆盖。"
      },
      {
        "requirement": "AGENTS.md：每个新配置键在 .env.example 与 docs/configuration.md 有行且默认复现旧行为",
        "why": "WP-ROUTER 验收 10 提到 5 个新键、WP-FORUM 验收 8 提到三个新键但均未具名；WP-P0 的 SKEIN_E2E_SLOW_GIT 也未纳入配置文档验收。按 AGENTS.md 无法核对配置文档完整性。"
      }
    ],
    "over_scope": [
      {
        "item": "WP-GH 在 P1 持久化 CI completed 事件",
        "why": "1207 §3 P1 只要求接 Issue、PR 评论与控制台；已有 CI 结果的读取属于 P2 外部 PR 审阅（WP-REVIEW 验收 1）。在 P1 就把 CI completed 纳入 webhook/trigger 会新增 GitHub 专用事件分支，并与 WP-REVIEW 的 forge 读取形成两条 CI 证据来源。建议删除或明确留到 P2。"
      },
      {
        "item": "WP-BIND 的同一 Thread 每日评论上限与抑制审计",
        "why": "文档只要求结果回到原讨论，没有每日上限或抑制策略。该行为会静默丢弃回执，并引入新配置、审计格式和测试，属于未授权的产品策略。"
      },
      {
        "item": "WP-CROSS 的 work_messages 与「同一 work」语义",
        "why": "work_messages 与统一 work 暗示统一工作/消息实体，接近 1207 §2 明确留待后续的统一 Conversation 实体与完整 Schema v5；该表在文档和其他工作包中均未定义，属于范围泄漏。"
      },
      {
        "item": "WP-ROUTER 的完整 RoutingDecision 账本、/replay 端点与启动 reconcile",
        "why": "1207 §3 P1 只要求 Router 可派工、模型不可用时显式操作可用、依赖判断可见。input_digest/input_excerpt/confidence/validation_error 全量账本、只读 replay 端点和启动 reconcile 是额外内部契约，未在文档要求中出现；若保留需在范围内单列验收，否则应裁剪到支撑上述验收的最小决策记录。"
      },
      {
        "item": "WP-REVIEW 的 SKEIN_PR_REVIEW_REQUIRE_CI=1 默认 approve 门禁",
        "why": "1207 §3 P2 与 proposal §5 只要求读取已有 CI 结果，没有要求 approve 必须以 CI passed 为默认条件。该默认值改变了审阅放行策略，属于新增产品规则，应默认关闭或单独确认。"
      }
    ],
    "contradictions": [
      {
        "item": "v4→v5 迁移内容在六个工作包中互相冲突",
        "why": "WP-CONSOLE 验收 11 称「v4→v5 只新增 audit.ticket_id 与索引」；WP-ROUTER 验收 9 称「只加 routing_decisions 与索引，无 ALTER/回填」；WP-GH 验收 8 要求 triggers 新增列；WP-BIND 验收 7、WP-FORUM 验收 5、WP-RECOVERY 验收 11 都称升到 v5；WP-CROSS 目标又把 thread_bindings/decisions/external_prs/pr_reviews/recovery_actions/service_events/incidents 放入同一 v5。同一 user_version=5 无法同时满足，必须由 WP-CROSS 单点定义迁移清单，其他包只引用。"
      },
      {
        "item": "WP-GH 与 WP-BIND 对 GitHub 签名入站、thread 绑定与直投重复交付",
        "why": "WP-GH 验收 1/2 与 WP-BIND 验收 1/4 几乎是同一组验收（两 Thread 建两 Ticket、一路 Router 一路直投、重复投递幂等）；两者都新增 webhook/trigger 存储与 thread_key 绑定。WP-GH 验收 6 又把实际发送和稳定投递 ID 推给「回复/outbox 工作包」，而 WP-BIND 验收 5 自己实现发送。需拆成适配器/收件与通用绑定/订阅/回复两层并指定唯一主责。"
      },
      {
        "item": "候选续办验收被四个工作包同时认领",
        "why": "WP-GH 验收 3、WP-BIND 验收 3、WP-WORK 验收 2、WP-CONSOLE 验收 4 都要求释放原 Worker 后从 current_candidate.head_sha 续办；WP-WORK 还负责授权决定与跨节点。主责不清会让 trigger.resume、dispatch、worker.create 状态机出现多套实现与重复测试。"
      },
      {
        "item": "WP-FORUM 的依赖引用不存在的 WP-GITHUB",
        "why": "工作包清单只有 WP-GH，dependencies 写 WP-GITHUB 无法被调度解析；且 WP-FORUM 验收 8 与 WP-REVIEW 验收 6 都修改 community-forum profile，profile 的 owner 未定。"
      },
      {
        "item": "WP-CROSS 的 work_messages 与「同一 work」和不新增统一工作实体的边界冲突",
        "why": "WP-CROSS 验收 3 把 work_messages 与 trigger/decisions/ticket 并列要求不重复创建，验收 2 说 resume 读取「同一 work 的最新决定」；但 WP-WORK 验收 8 和 WP-CONSOLE 验收 1 明确不新增统一工作/Conversation 实体，1207 §2 也把统一 Conversation 与完整 Schema v5 留待后续。"
      },
      {
        "item": "Outbox 与回复投递责任分散在四个工作包",
        "why": "WP-GH 验收 6 把实际发送推给「回复/outbox 工作包」，WP-ROUTER 验收 4 推给「入站/Outbox 工作包」，WP-BIND 验收 5 自己生成 GitHub 评论，WP-CONSOLE 验收 7 又负责 failed/重试展示。缺统一的 kind/dedup_key/audience/delivery_id 契约与唯一 owner。"
      },
      {
        "item": "WP-GH 的 Router chat 语义不变与 WP-ROUTER 的 chat 行为变更冲突",
        "why": "WP-GH 验收 7 要求 Router chat 与既有重放语义不变；WP-ROUTER 验收 1 新增 client_message_id 幂等（只一次模型调用、一次建单/派工），验收 10 要求 rules 模式 chat 不再调用模型。若旧行为没有这些约束，WP-GH 的回归验收会与 WP-ROUTER 的变更互相矛盾，需要在回归清单里显式版本化。"
      },
      {
        "item": "模型不可用的可见性契约有三个版本",
        "why": "WP-BIND 验收 6 用 /internal/router/inbox；WP-ROUTER 验收 3 用 /internal/routing/pending、state.pending_decisions 和 Console Agent 页；WP-CONSOLE 验收 6 用 /internal/router/state 的 model_configured/last_failure。端点与字段不统一，无法同时满足计数一致和既有契约。"
      },
      {
        "item": "恢复动作的单写状态集合与默认值写法不一致",
        "why": "WP-CROSS 验收 6 说 target 在 authorized/executing/unknown 时只允许一个未结算动作，并写 SKEIN_INCIDENTS=off；WP-RECOVERY 验收 5 只列 executing/unknown（execute 模式加 observing），WP-FORUM 验收 8 写 SKEIN_INCIDENTS=0。唯一索引、门禁与配置解析需要统一。"
      },
      {
        "item": "WP-CONSOLE 的 connector.manage 未进入 WP-CROSS 权限矩阵",
        "why": "WP-CONSOLE 验收 7 要求用 connector.manage 重试 outbox 或跳转配置回调；WP-CROSS 验收 7 只列 decision.view/recovery.operate/pr.review，并要求所有新路由只用 access.py 常量。缺该常量的角色/机器矩阵会违反 AGENTS.md 的单一授权入口规则。"
      },
      {
        "item": "store.reply_target 优先 PR 目标与结果回到原讨论存在歧义",
        "why": "WP-GH 验收 6 规定 reply_target 优先返回 PR 目标；WP-BIND 验收 5 与 WP-FORUM 验收 2/8 要求回复原讨论。Issue 起单后再开 PR 时，优先 PR 会把回执从原 Issue 挪走；需明确 Issue/PR 两种 thread 的 target 规则。"
      },
      {
        "item": "WP-CROSS 是横切前置包，却没有被任何实现包列为依赖",
        "why": "WP-CROSS 目标是为 P1/P2 定稿 schema、权限、配置和测试策略，但 WP-GH/WP-BIND/WP-WORK/WP-CONSOLE/WP-FORUM/WP-RECOVERY/WP-REVIEW 的 dependencies 全为「无」（仅 WP-FORUM 依赖 WP-GITHUB/WP-RECOVERY）。加上每包各自声明 v5 变更，横切定义与实现顺序都没有约束。"
      },
      {
        "item": "旧路径回归验收在 WP-GH、WP-BIND、WP-CROSS 重复且无唯一清单",
        "why": "三者都声称 test_public_api/test_api/test_router/test_db/test_triggers/test_admission/test_notify/test_channel 等全绿，但各自列的子集不同；缺统一回归矩阵会漏掉跨包组合。"
      }
    ],
    "summary": "评审依据：C:/Users/ASUS/Desktop/SSE-Agent/skein/docs/zh-CN/architecture-mvp-20261207.zh-CN.md §3/§4 与 C:/Users/ASUS/Desktop/SSE-Agent/skein/docs/zh-CN/super-agent-proposal.md §5。总体判断：P0 的六项交付与三条验收边界全部由 WP-P0 覆盖且边界干净；P1 的能力点齐全，但 GitHub 入站、thread 绑定、订阅直投、候选续办和 outbox 回复在 WP-GH/WP-BIND/WP-WORK/WP-CONSOLE/WP-ROUTER 之间交叉认领，主责不清；P2 的论坛接入、故障记录、恢复执行器与外部 PR 审阅基本覆盖，主要缺口是论坛反馈到有验证证据草稿 PR 的端到端验收、测试环境恢复演练证据、GitHub-only 独立启动，以及两套 profile 的证据放行条件。最大开工前阻塞是 v4→v5 在六个工作包中出现了互斥定义（只加 audit.ticket_id、只加 routing_decisions、多表 MVP 子集、triggers 加列等），必须由 WP-CROSS 单点定稿迁移清单，其他包只引用；其次需要统一 outbox 契约与模型不可用的可见性端点。明确留待后续的六项能力（统一 Conversation、完整 Schema v5、多租户、自动合入、运行不可信外部 PR、通用集群处置）基本未被带入，例外是 WP-CROSS 的 work_messages 与 WP-GH 的 CI completed 入站存在越界风险。"
  },
  "references": {
    "checked": 96,
    "summary": "基线核对：工作树 HEAD（2ea6f4e）与 origin/develop@4800d96 在 services/、deploy/ 等代码目录无差异；差异仅涉及 docs/super-agent/*、docs/README.md（移除链接）与两个 HTML 的删除。所有行号按 4800d96 核对。抽样检查约 96 个引用，覆盖全部 10 个工作包：被标“新增”的文件当前均不存在（标注正确）；被引用的现有文件均存在；主要函数、路由、表、列与行号锚点基本准确，例如 triggers.py:25-35/104-112/137、channel.py:340-421/423-540/542-582/931-1002/1435-1468/1583-1615/1757-1780/1809-1834、router.py:76-171/173-224/244-259/301-310/312-325/327-372/374-499/511-516/563-594、ui_api.py:26-29/30-33/107-127/208-291/347-354/386-506/438-462、auth_middleware.py:21-33、install-control.sh:37-59、.env.example 的 GitHub 97-111 / Router 116-125 / Verifier 132-145 / Watchdog 147-152、SignalsView POLL_MS=10s、test_stream.py:18-31 的精确键断言等；也确认 SKEIN_CONSOLE_DIR 只在 docs/configuration.md:24、不在 .env.example，SKEIN_VERIFIER_TIMEOUT/FETCH 在 .env.example 但不在 docs/configuration.md 表格。wrong[] 列出 6 处与基线事实不符的陈述。跨工作包还有一批契约冲突，虽然各自对基线的事实引用多为真，但按现有文本无法同时实施，建议合并前统一：(1) SCHEMA_VERSION：多个工作包各自把 4 升到 5，且 v5 内容互不相同（thread_links vs thread_bindings/thread_refs；decisions、pr_reviews、routing_decisions、incidents/service_events、recovery_*、audit.ticket_id 等同名对象列定义冲突）；(2) GET /internal/tickets/{id} 的 decisions：WP-WORK 用 decisions 表 ≤50，WP-CONSOLE 用 audit ≤100，WP-CROSS 明确不返回；(3) GitHub 入站：WP-GH 用 POST /api/v1/github/webhook + thread_links，WP-BIND 用 POST /api/github/webhook + thread_refs/thread_bindings；(4) TriggerIn/公开 TriggerCreateIn 扩展字段：WP-GH/WP-CROSS/WP-FORUM 的字段集合与 audience 枚举互斥（private vs internal 等）；(5) pr.review：WP-CROSS 设为 HUMAN_ONLY，WP-REVIEW 设为机器可用并另设 pr.review.decide；(6) POST /internal/outbox/{id}/retry：WP-BIND 用 TICKET_OPERATE+delivery_id，WP-CONSOLE 用 CONNECTOR_MANAGE+outbox_id。另：WP-P0/WP-RECOVERY 引用的 1207/proposal 文档不在仓库（见 wrong 第 6 条）。工作树根：C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a",
    "wrong": [
      {
        "claim": "review_followup_pending 目前只用 s.thread_id=t.thread_id 关联订阅，应改为 s.ticket_id=t.ticket_id AND s.worker_id=t.worker_id",
        "where": "WP-BIND「Store：绑定、线程引用与按 ticket 的写者查询」 · C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/store.py:317-326",
        "correction": "现有 SQL 已同时包含 s.thread_id=t.thread_id、s.worker_id=t.worker_id、s.ticket_id=t.ticket_id 三个谓词；实际改动只需去掉 thread_id 这一条，另外两条已经存在。"
      },
      {
        "claim": "_state_context（router.py:563-594）需要去掉 node.host，避免把内部 hostname 送模型网关",
        "where": "WP-ROUTER「Router chat：确定性 ingress、决策执行与 egress」 · C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/router.py:576-581",
        "correction": "_state_context 的 nodes 查询只 SELECT id, name, status, repo_targets, capabilities，本来就不含 host；host 只出现在 /internal/nodes 等读接口，这里没有可删除的字段。"
      },
      {
        "claim": "_open_pr 的旧退避是 15s×2^n、上限 300s，可用 pr_attempts 复刻同样节奏",
        "where": "WP-P0「远端交付失败的可恢复状态」 · C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/channel.py:987-990",
        "correction": "旧公式为 min(300.0, 15.0 * 2 ** min(attempts, 4))：指数封顶 4，首次失败后 30s，最大 240s，永远到不了 300s；按“上限 300s”实现会改变既有退避。"
      },
      {
        "claim": "ticket_detail（ui_api.py:258-291）增加 decisions（最多 50）与 work{origin, latest_authorization, followup_refs}",
        "where": "WP-WORK「控制台读模型」 · C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/ui_api.py:192-205,208-291",
        "correction": "ticket_detail 定义在 ui_api.py:192-205；258-291 是 _read_ticket_detail（208-291）中组装 receipt/review 的尾部。新增字段应加在 _read_ticket_detail 的返回字典，行号应指向 208-291，而不是 ticket_detail。"
      },
      {
        "claim": "docs/status.md:58-62 需要修正 Trigger batching 仍标 Roadmap 的漂移",
        "where": "WP-ROUTER「文档与状态对齐」 · C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/docs/status.md:62 与 C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/docs/architecture.md:275-278",
        "correction": "基线没有 trigger 批处理：status.md:62 写明 “The loop dispatches one ticket at a time today”，architecture.md:275-278 把 Router batching 列为未实现；router.py 的 max_batch 只是每个 tick 取多少张 staged ticket。本工作包也不实现 batching，因此该行不是漂移。"
      },
      {
        "claim": "以 1207 §3/§4、1207 文档:84、proposal:150/127 作为验收清单与恢复边界的依据",
        "where": "WP-P0「状态与验收证据文档」、WP-RECOVERY「数据库 schema 与迁移」「执行边界」 · C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/docs/",
        "correction": "origin/develop@4800d96 与工作树中都不存在 architecture-mvp-20261207.zh-CN.md 或 proposal 文档；仓库里只有 docs/zh-CN/architecture-mvp-20261203.zh-CN.md 和 docs/super-agent/ADR-0003-schema.md。相应章节/行号无法核对，需把该文档纳入仓库或改成仓库内可定位的引用。"
      }
    ]
  },
  "sequencing": {
    "milestones": [
      {
        "name": "P0 试点联调与真实交付放行",
        "phase": "P0",
        "wp_ids": [
          "WP-P0"
        ],
        "goal": "以 origin/develop（文档基线 4800d96）为起点，固定单团队/单仓/单节点/单编码 CLI 的标准配置，补齐慢 Git、备份恢复脚本缺口与远端交付失败可恢复状态，完成 A→B 两轮真实交付、旧候选拒绝、真实 draft PR 与维护者审批并归档证据。所有分支从 develop 切出、按序合回 develop。估算 4–6 工程日（文档 2–5；restore-skein.py 是新增代码，不是纯演练）。",
        "exit_criteria": "WP-P0 全部验收项通过：配置/版本/env 快照齐全；A→B 连续两遍，释放 Worker 后同一 Thread 以 resume.head_sha=A 创建新 Worker 且 B 成为当前候选；远端分支 HEAD=receipt.head_sha=review.candidate.head_sha，PR 为 draft 且 base 正确；真实维护者按 candidate_id+dispatch_id+head_sha 批准 B 成功且审计 action=review 记录 actor，机器令牌调用 review 返回 403 sign_in_required；A 的三元组在 B 之后返回 409 review_changed；push 失败显示 pushed=false/push_error，PR 失败显示 pr_error/pr_attempts，审批被 control_verification_required/delivery_required/pr_required 阻止，恢复后一次无改动 follow-up 重推或 recover_pending_prs 补建 PR；60s 慢 Git 下心跳推进、不误判孤儿、cancel≤10s、结果只落一次；backup 产出 db/blob/sha256，restore 校验 manifest、integrity_check=ok、行数/blob sha256 与源库一致并完成生产步骤签字；证据归档；从 develop 切 v4 试点 tag，且该 tag 不含 P1 的 v5 变更。"
      },
      {
        "name": "P1 地基：单一 v5 迁移、权限、配置与接口契约",
        "phase": "cross",
        "wp_ids": [
          "WP-CROSS"
        ],
        "goal": "由 WP-CROSS 独占 v4→v5 additive 迁移与横切契约：一次 DDL 覆盖 P1 必需对象（thread 绑定元数据、授权决定账本、routing_decisions、outbox delivery_id/audience、audit.ticket_id、唯一 active write 约束）以及 P2 空表骨架（external_prs/pr_reviews/recovery_actions/service_events 等）；统一 access.py 权限常量、config、.env.example、docs/configuration.md、install-control.sh 与离线测试夹具；冻结 trigger 状态机、binding API、decision 读写、reply/outbox、inbox SSE 字段等轨道接口。估算 7–10 工程日。",
        "exit_criteria": "v4 fixture 升级后逐字段保留、二次 migrate 幂等、失败整体回滚、升级前备份可打开且 user_version=4；只有本包可以改 user_version/DDL，其他包不得自行 bump；access 矩阵测试通过（machine 对 HUMAN_ONLY 返回 403 sign_in_required、member 只读、connector 只到 /api/v1、未授权 404/403 有覆盖），所有新路由只用 require(...)；键→包→默认值→docs→installer 清单完整，install-control.sh 透传 SKEIN_GITHUB_API/SKEIN_GITHUB_PR_DRAFT/SKEIN_CONSOLE_DIR 及新键；test_db/test_api/test_access/test_config_docs 离线通过；各包接口契约签字，WP-CONSOLE 拿到 inbox SSE 字段定义。"
      },
      {
        "name": "P1 第一条垂直切片：Console/GitHub → 收件 → 绑定/直通 → Worker → 原讨论回复",
        "phase": "P1",
        "wp_ids": [
          "WP-BIND",
          "WP-GH",
          "WP-CONSOLE"
        ],
        "goal": "在 M1 契约上打通最短双向链路：签名 GitHub Issue/PR 评论或控制台跟进 → trigger 持久收件与 (source, external_id) 去重 → thread_key/repo#N 绑定 Ticket 与 PR → 有活跃写订阅时 worker.steer 直投，否则 admission 建单/派工 → Worker 交付候选 → outbox 以稳定 delivery_id 与 marker 回原讨论 → Console「待我处理」首屏和 /tickets/:id 卷宗可见。先由 WP-BIND 交付核心绑定/直通/幂等回复（fake GitHub 驱动），再由 WP-GH 接 HMAC、事件归一化、thread_links 与 reply_target；WP-CONSOLE 按冻结契约并行。WP-ROUTER、WP-WORK 自 M1 后独立并行，不阻塞本切片。估算：BIND 5–7 + GH 4–6 串行 + Console 4–6 并行 = 9–13 工程日；合并 GH/BIND 可降至 7–9。",
        "exit_criteria": "Slice E2E（fake connector 离线 + staging 一条真实签名 webhook）：Issue opened/comment、PR comment/review、CI completed 落 trigger/receipt；同一 body 重投（同/不同 X-GitHub-Delivery）只产生一条 trigger/ticket/steer；未授权评论 recorded/evidence_only 且不改任务；bot/自身 marker 过滤；控制台跟进与 GitHub 评论走同一 deliver 路径且结果一致；释放 Worker 后同一 PR 评论命中同一 ticket 并 resume；outbox 每种事件至多一条回复，含稳定 delivery_id/marker/audience；thread_links 暴露 repo/number/url/audience；Console 首屏「待我处理」四组卡片有独立深链与 review_evidence 候选 SHA/验证/PR，至少两张独立工单可同时显示；模型关闭时 ingress/admission/approve/reject/cancel 可用；WP-CONSOLE 的模型阻塞卡与完整续办/409 文案留待 M5 前关闭；旧 test_triggers/test_public_api/test_admission/test_notify/test_channel/test_review_workflow 全绿。"
      },
      {
        "name": "P1 并行轨 A：Router 决策账本、确定性契约与模型降级",
        "phase": "P1",
        "wp_ids": [
          "WP-ROUTER"
        ],
        "goal": "与垂直切片并行，交付可校验/可重放/可降级的 RoutingDecision 账本：trigger/chat 幂等、rules/off 不调模型、模型失败落 pending_human/failed、/internal/routing/* 与 outbox router.reply，保持旧 Ticket→Worker→验证→人工验收闭环不变。估算 5–7 工程日。",
        "exit_criteria": "WP-ROUTER 全部验收：同一 trigger_id decide 两次只一次模型调用、同一 client_message_id chat 只一次调用；无 SKEIN_LLM_BASE/KEY 时明确操作成功、rules tick 继续派工；模型失败/低置信/rules/off 语义请求进入 pending_human/failed 且 oldest-first 可见，state.pending_decisions 与 summary.routing.pending 一致；answer 在 outbox 有 kind=router.reply、dedup_key=decision:<id>、稳定 delivery_id/audience；routing_decisions append-only 且不引用 worker_id；replay 无副作用；启动 reconcile 收敛 stale turn/proposed decision；新路由只用 access.py 常量；v5 兼容、旧 chat 字段兼容；5 个新键写入 .env.example 与 docs/configuration.md；make test/lint/build-console、node-agent npm test 全绿。"
      },
      {
        "name": "P1 并行轨 B：工作记录、授权决定与换节点续办",
        "phase": "P1",
        "wp_ids": [
          "WP-WORK"
        ],
        "goal": "与垂直切片并行，把 Ticket 升级为可续办工作记录：origin/跟进引用/最新授权决定持久化；释放或换节点后从可取得候选 SHA 续办；候选不可得时 failed/resume 可重试；并发 deliver 幂等；旧候选 409。resume/delivery 核心归本包，WP-BIND 与 Console 只消费。估算 5–7 工程日。",
        "exit_criteria": "WP-WORK 全部验收：释放/换 Worker（含跨节点）后 Ticket ID 不变，Console 可见 origin/follow-up/最新决定；新 Worker 从当前候选 head_sha 续办，未推送且原节点不可用返回 candidate_unavailable、trigger 保持 resume 不消耗；已推送候选由其他节点 fetch 后精确 SHA checkout；worker.create/dispatch 携带最新允许型 decision 且节点回执 decision_ids，旧候选决定不带新 head；A 已过期批准 409 且不改变 ticket/decisions；同一 (source, external_id) 重放只一次派工，并发 resume 只一个 worker.create/dispatch；失败可重试、上限后 resume_unavailable；BEGIN IMMEDIATE 只锁单 ticket；Router 关闭时 dispatch/resume/review/decisions 确定性可用；旧候选/新 head 测试全绿。"
      },
      {
        "name": "P1 集成放行：两项工作并行与原讨论闭环（无新增 WP）",
        "phase": "P1",
        "wp_ids": [],
        "goal": "无新增工作包，只做 1207 §3 P1 与 §4 最短放行用例的联合验收、跨轨缺陷收口与发布。",
        "exit_criteria": "1207 §4 最短放行用例连续两遍通过：授权 Issue → 真实 Worker 交付 A → 原 PR 评论 → 释放 Worker → B 从候选 SHA 续办 → 同一评论重放只新增一次执行和一次交付 → 远端 PR HEAD、独立验证与审批均指向 B → 批准 A 返回 409；至少两张工单同时推进（一张 Router 委派、一张原 PR 订阅直投），互不加锁；模型不可用时显式操作可用、依赖判断项在 pending inbox 可见；v4 旧库升级 v5 后旧用例与手工验收路径通过；WP-CONSOLE 剩余两项（模型阻塞卡、续办/409 文案）关闭；make test/lint/build-console/check-docs 与 node-agent npm test 全绿；发布说明写明不自动合并、不执行不可信外部 PR。"
      },
      {
        "name": "P2 受限恢复执行器：观察窗口、未知对账与单写",
        "phase": "P2",
        "wp_ids": [
          "WP-RECOVERY"
        ],
        "goal": "交付默认关闭的独立恢复执行器（与 Ticket 链路并行）：版本化 runbook、action/attempt 持久化、同一目标单写、unknown 先对账、观察窗口、暂停/上限/升级、HUMAN_ONLY 权限。可在 M1 后提前启动以压缩 P2。估算 9–12 工程日，外部部署系统适配存在上探到 15 天的风险。",
        "exit_criteria": "WP-RECOVERY 全部验收：SKEIN_RECOVERY=off 时无后台循环/外部调用、变更路由明确 503；observe 模式 execute=0；execute 仅在 SKEIN_RECOVERY=execute、环境在 SKEIN_RECOVERY_EXECUTE_ENVS、版本 enabled、前置条件通过时允许一次外部写；重启后 executing 转 unknown 并按 idempotency_key lookup，未解决前不二次写；同一 service/environment 并发至多一个 executing/unknown（execute 模式含 observing）；幂等键重放 created=false、内容不同 409；观察窗口任一失败重置，窗口结束仍失败 escalated；max_attempts/active pause/前置条件不确定时升级且含 impact/attempt/probe 证据；machine/connector 不能创建/启用/暂停/取消；命令适配器只见白名单 env，看不到 SKEIN_TOKEN/SKEIN_GITHUB_TOKEN；created_at/started_at/finished_at/checked_at 足以计算 impact→通过时长；v4→v5 后旧控制面测试全绿。"
      },
      {
        "name": "P2 反馈与审阅入口：论坛闭环、服务目录/故障记录与外部 PR 审阅",
        "phase": "P2",
        "wp_ids": [
          "WP-FORUM",
          "WP-REVIEW"
        ],
        "goal": "并行交付两条 P2 外部入口：WP-FORUM 单板块论坛 connector + SKEIN_SERVICES 目录 + service_events→incidents 状态机；WP-REVIEW 只读外部 PR 审阅（diff/CI/head 绑定/受控评论）。两者复用既有 Ticket/验证/人工验收与 outbox，不引入 Conversation 或 ADR-0003 全量 v5。估算：FORUM 5–7（在 WP-GH 与 WP-RECOVERY 后）+ REVIEW 4–6（与 RECOVERY/FORUM 并行），本里程碑 6–9 工程日。",
        "exit_criteria": "WP-FORUM：单板块事件稳定 (source, external_id)/thread_key/作者/链接，重放不新增 trigger/ticket，429/5xx/503 重试不丢；按 (service, environment, fingerprint) 归并活跃 ticket/incident，终态不阻止复发；证据不足只入队一次 thread.reply（X-Skein-Delivery + marker），公开文本不含内部 summary/日志；service_events→incidents 状态 open/recovering/recovered/escalated，迁移受 INCIDENT_MANAGE 审计，recovered 需 recovering 后 passing health 证据；SKEIN_SERVICES 元数据、未知 service/environment 422，核心不执行健康检查；无真实域名/凭据；旧闭环回归。WP-REVIEW：SKEIN_PR_REVIEW=read 返回 head/base/diff/check 汇总，不 clone/checkout/执行 PR；结论与评论绑定精确 head，新 head 使旧行 superseded，旧 id/head 409 review_changed；外部评论只写 pr_review_evidence、不建改 ticket/trigger/dispatch/review、不授权派工；仅 SKEIN_PR_REVIEW_COMMENT_REPOS 中 conclusion 仓库外发固定正文且不含内部材料；checks 区分 passed/failed/pending/missing，默认 REQUIRE_CI=1 仅 passed 可 approve；off 无新行为；fake forge/connector 离线覆盖。"
      },
      {
        "name": "P2 集成放行：测试环境恢复演练与两套部署配置（无新增 WP）",
        "phase": "P2",
        "wp_ids": [],
        "goal": "无新增工作包，按 proposal §5 验收 P2 的三条闭环与两套 deployment profile；生产默认只观察。",
        "exit_criteria": "论坛反馈→修复→原讨论闭环与上传路径演练留证；同一服务健康/发布事件驱动一个 incident，测试环境 observe 与 execute 各演练一次并完成 unknown 对账/观察窗口/升级证据；外部 PR 读取 diff/CI 与 head 绑定 409 演练；github-only 与 community-forum 两套 profile 从空环境按文档安装并 smoke；生产默认 SKEIN_INCIDENTS=0/SKEIN_RECOVERY=off/SKEIN_PR_REVIEW=off；周指标（样本量、原讨论闭环率、人工介入次数、重复业务动作、impact→probe 通过时长）可查询；make test/lint/build-console/check-docs 与 node-agent npm test 离线全绿。"
      }
    ],
    "ordering": [
      {
        "wp": "WP-P0",
        "after": []
      },
      {
        "wp": "WP-CROSS",
        "after": []
      },
      {
        "wp": "WP-BIND",
        "after": [
          "WP-CROSS"
        ]
      },
      {
        "wp": "WP-GH",
        "after": [
          "WP-BIND"
        ]
      },
      {
        "wp": "WP-CONSOLE",
        "after": [
          "WP-BIND"
        ]
      },
      {
        "wp": "WP-ROUTER",
        "after": [
          "WP-CROSS"
        ]
      },
      {
        "wp": "WP-WORK",
        "after": [
          "WP-CROSS"
        ]
      },
      {
        "wp": "WP-RECOVERY",
        "after": [
          "WP-CROSS"
        ]
      },
      {
        "wp": "WP-REVIEW",
        "after": [
          "WP-CROSS"
        ]
      },
      {
        "wp": "WP-FORUM",
        "after": [
          "WP-GH",
          "WP-RECOVERY"
        ]
      }
    ],
    "critical_path": "关键路径（假设 P0 与 WP-CROSS 并行开发、WP-RECOVERY 在 M1 后启动）：WP-CROSS（7–10d）→ WP-BIND（5–7d）→ WP-GH（4–6d）→ P1 集成验收（2–3d）；另一分支 WP-CROSS → WP-RECOVERY（9–12d）在 WP-FORUM 前汇合，然后 WP-FORUM（5–7d）→ P2 集成放行（2–3d）。WP-ROUTER、WP-WORK、WP-CONSOLE 为并行轨，不改变关键路径；WP-REVIEW 自 M1 后并行，可与 RECOVERY/FORUM 同周完成。按此估算总长约 23–32 个工程日（4.5–6.5 周）：P1 约 18–26 天（3.5–5 周）、P2 累计约 23–32 天。若 P0 不能与 WP-CROSS 并行，或 WP-RECOVERY 串行到 P1 之后，总长增至 7–9 周。两个最大可压缩点是 WP-BIND+WP-GH 合并（省 3–5 天）和 WP-CROSS 先交付 P1 子集（省 2–4 天）。",
    "conflicts": [
      "悬空依赖 ID：WP-FORUM.dependencies 引用 WP-GITHUB（不存在），实际应为 WP-GH；WP-RECOVERY 存在。修正后 WP-FORUM 仍缺 WP-BIND（复用 thread 绑定/订阅直通/outbox 回复）与 WP-CROSS（v5 表）两条边；WP-REVIEW 也缺 WP-CROSS（external_prs/pr_reviews）。",
      "重复范围：WP-GH 与 WP-BIND 都覆盖 GitHub 签名入站、thread 绑定、订阅直通、幂等回复、模型不可用与 v4→v5 升级，验收用例和文件（triggers.py/channel.py/store.py/notify.py/db.py）高度重合。二者不能作为两个真正并行的编码任务；应合并为一个垂直切片负责人（GH=适配器/HMAC/收件，BIND=核心绑定/直通/回复）并串行合入，否则必然互相冲突。",
      "迁移所有权冲突：WP-CROSS 是唯一定位的迁移包，但 WP-GH、WP-BIND、WP-ROUTER、WP-WORK、WP-CONSOLE、WP-FORUM 各自声称原地升级 v5 或新增表/索引。SQLite user_version 是单值，多个 PR 分别 bump v5 会产生分叉 schema。规则必须是：WP-CROSS 一次提交完整 v5 DDL（P1 表 + P2 空表骨架），其他包只消费已建表，不得改 user_version 或自带 DDL。",
      "表与语义重复：thread_bindings 与现有 threads(tickets.thread_id)+subscriptions 职责重叠；若新增，应只存路由元数据（repo/number/url/audience），写租约仍归 subscriptions，且唯一约束应按 (ticket_id, mode=write, state=active)，不能按 thread，否则同一 Thread 的两张并行工单会互斥。decisions（授权决定）与 routing_decisions（路由决策）需在 WP-CROSS 中拆成两张表并明确唯一键与写入者，避免同名不同义。",
      "续办归属冲突：WP-BIND 与 WP-WORK 都要求 review 状态且存在 current_candidate 时从候选 head_sha resume；真正实现（decision_ids、跨节点 fetch、resume_unavailable、并发幂等）在 WP-WORK。应裁定 WP-WORK 独占 channel.py 的 resume/delivery 路径，WP-BIND 与切片只消费和验证，禁止两包并行修改同一段续办代码。",
      "依赖被普遍声明为『无』不可信：WP-GH、WP-BIND、WP-ROUTER、WP-WORK、WP-CONSOLE、WP-REVIEW、WP-RECOVERY 均受 WP-CROSS 的 schema/access/config/docs 门控；WP-CONSOLE 还依赖 WP-ROUTER 的 /internal/router/state.model_configured/last_failure、WP-BIND 的 outbox 状态投影、WP-WORK 的续办语义。按声明并行会在同一批文件和同一批键上重复实现并反复红测试。",
      "API 口径重复：WP-BIND 提到的 /internal/router/inbox 与 WP-ROUTER 的 /internal/routing/pending、WP-CONSOLE 的 Agent 页可能指向同一待决队列；M1 需统一为一个 pending inbox 契约和一套计数，否则 Console 会出现两个状态源。",
      "P0 与 P1 发布基线冲突：P0 要在 v4 标准配置上留下真实交付/恢复证据，而 P1 各包都在 develop 上改 v5 与 ingress。应在 WP-CROSS 合并前从 develop 切 P0 试点 tag（含 WP-P0 修正），否则 P0 证据落在移动基线；若改为 P1 合并后重跑 P0，则文档 2–5 天的估算不再成立。另：WP-P0 验收引用的 deploy/scripts/restore-skein.py 在基线中不存在（只有 backup-skein.sh），该项是新增代码 + 演练，不是纯验证。",
      "配置键归属分散：实际新键包括 GitHub webhook secret、SKEIN_CONSOLE_INBOX_LIMIT、SKEIN_INCIDENTS/SOURCES、SKEIN_RECOVERY/EXECUTE_ENVS、SKEIN_PR_REVIEW/COMMENT_REPOS/REQUIRE_CI、SKEIN_SERVICES 等，WP-CROSS 只泛称 5 个键，WP-GH 未声明 webhook secret；install-control.sh 当前确实未透传 SKEIN_GITHUB_API/SKEIN_GITHUB_PR_DRAFT/SKEIN_CONSOLE_DIR，SKEIN_CONSOLE_DIR 还缺 .env.example 行。需要一张键→包→默认值→docs→installer 表，否则 AGENTS.md 的配置规则与 test_config_docs 无法闭环。",
      "隐藏实现依赖：WP-BIND 的『原讨论回复』需要 GitHub issue/PR comment 写接口与鉴权，而 forge.py 目前只有 create/repo_info/has_branch/find_open，没有 comment/diff/checks；WP-GH 又声明实际发送不在本包。需把 comment 发送明确归 WP-BIND（或 WP-GH），WP-REVIEW 再把 diff/checks 读取补进 forge，否则切片末端无人实现回复。",
      "估算风险：8×M + 2×L 的工作包名义总量约 50–74 人日；1 名维护者统筹 + 2–3 个编码 CLI 时，受单点评审、db.py/store.py/channel.py 共享文件和唯一 v5 迁移限制，实际并行度约 1.5–2x 而非包数级。结果 P1 约 18–26 工程日（3.5–5 周），超出文档 2–4 周上限约 20–50%；P2 累计约 23–32 工程日（4.5–6.5 周），在 WP-RECOVERY 提前并行时贴近 4–6 周上限，若串行到 P1 之后则 7–9 周、超出 50–80%。最大不确定项是 WP-RECOVERY 的外部部署系统与观察窗口、真实论坛环境、公网可达的 GitHub webhook，以及 WP-CROSS 的 L 级横切量。",
      "P2 依赖与验收环境：WP-FORUM 依赖真实论坛板块与上传路径，WP-RECOVERY 依赖可执行/可对账的部署系统和时间窗口，WP-REVIEW 依赖 GitHub diff/checks 读取与仓库策略配置；这些都无法在 CI 内完成，只能 fake 覆盖。若测试环境、身份或论坛接口在排期内不可用，P2 的 2 周增量会被推高到 4 周以上。"
    ],
    "summary": "计划按 9 个里程碑推进：P0 1 个、P1 地基 1 个、P1 垂直切片 1 个、P1 并行轨 2 个、P1 集成 1 个、P2 交付 2 个、P2 集成 1 个。第一条垂直切片 = WP-BIND（先做核心绑定/直通/幂等回复，fake GitHub 驱动）+ WP-GH（再叠加 HMAC、事件归一化、thread_links/reply_target）+ WP-CONSOLE（待我处理首屏与卷宗投影），三者共享 M1 冻结的 trigger/binding/outbox/SSE 契约；与切片并行的轨道是 WP-ROUTER（决策账本、确定性契约、模型降级）和 WP-WORK（授权决定、换节点续办），二者自 M1 后即可开工，但 resume/delivery 实现归 WP-WORK，WP-BIND 只消费。P2 的 WP-RECOVERY 建议在 M1 后作为独立第三轨提前启动，否则 P2 累计会明显超过 4–6 周。估算：8 个 M 按 4–6 人日、2 个 L 按 9–12 人日，名义总量约 50–74 人日；考虑 GH/BIND 重复与 WP-CROSS 横切后可压到约 45–65 人日。1 名维护者统筹 + 2–3 个编码 CLI 并行时，实际并行度约 1.5–2x，P1 约 18–26 工程日（3.5–5 周）、P2 累计约 23–32 工程日（4.5–6.5 周）。相对文档估算：P1 的 2–4 周上限有 20–50% 超出风险；P2 的 4–6 周只在 WP-RECOVERY 提前并行时接近上限，若 P2 严格排在 P1 之后则约 7–9 周、超出 50–80%。建议三个动作回到文档区间：1）合并 WP-GH 与 WP-BIND 为一个垂直切片负责人（保留两个 PR），省 3–5 天；2）WP-CROSS 先交付 P1 必需的 schema/access/config 子集（5–6 天），P2 表骨架并入同一次 v5 DDL、行为验收后置；3）WP-P0 与 WP-CROSS 并行开发，但在 v5 合并前从 develop 切试点 tag 完成 P0 验收，或明确接受在 P1 合并后整体重跑 P0。依赖缺陷：WP-FORUM 依赖的 WP-GITHUB 不存在，应为 WP-GH；修正后仍应补 WP-BIND 与 WP-CROSS，WP-REVIEW 应补 WP-CROSS。所有 P1 包声明『无依赖』不可信，实际都受 WP-CROSS 的 v5/权限/配置门控；WP-CONSOLE 还软依赖 WP-ROUTER 的 state 字段和 WP-BIND/WP-WORK 的续办与 outbox 投影。以上计划均以 origin/develop 为基线、分支按里程碑顺序合回 develop，main 不直接改动。"
  }
}