# WP-P0 · 试点联调、真实交付验收与故障演练

- phase: P0 / size: M

## 目标
为单团队、单仓库、单节点、单编码 CLI 的试点固定一套标准配置与可执行验收/故障演练清单，并用最小改动补齐慢 Git、备份恢复、远端交付失败可恢复状态，使 A→B 两轮真实交付、过期候选拒绝和真实部署验收可重复完成；不新增公开 API，不纳入 GitHub 入站与 Router 契约变更。

## 现状
基线为 origin/develop@4800d96（本 worktree 2ea6f4e，代码相同，SQLite schema v4；db.py:18）。核心交付链已具备：反向节点通道与 per-node token；dispatch 先落库再发送；result 在单事务内写 dispatch/verification/worker/ticket/candidate，提交后才 ACK；节点回执与控制面独立复验分表保存，node passed 而 control 非 passed 记 mismatch=1；push 有注册期能力门与验收期交付门（channel.py:148-163、store.py:396-403）；候选变更在同一事务完成并保留旧候选；resume 只传 head_sha/branch，新 worker checkout 该 SHA；审批绑定 candidate_id+dispatch_id+head_sha，过期三元组返回 409 review_changed（store.py:330-434）；draft PR 由控制面幂等创建，启动与 60s 循环调用 recover_pending_prs（channel.py:905-929、931-1002）。但 P0 所需证据仍缺：真实节点 e2e 只有单 ticket 的 fix/false-green（test_e2e_real_node.py:332-376），A→B 续办仅 FakeWS 单测（test_candidate_continuity.py:35-174）；PR 创建失败只写 audit pr_error + 进程内 _pr_retry（channel.py:96、987-1000），重启前不可查询/不可解释；collectResult 仍用同步 git()（node-agent.mjs:145-150、406-443），慢仓会阻塞心跳与 cancel；备份只有 backup-skein.sh（1-59），恢复仅 docs/deployment.md:107-111 的手工步骤；install-control.sh:37-59 漏 SKEIN_GITHUB_API、SKEIN_GITHUB_PR_DRAFT、SKEIN_CONSOLE_DIR；没有单团队/单仓/单节点/单 CLI 的试点 profile、验收脚本或慢 Git/备份恢复演练记录。1207 文档与 proposal 尚未进入本 worktree 的基线 commit，新文档引用它们前需先合入，否则 make check-docs 会失败。

## 改动
- **试点配置与验收清单** — 新增 docs/deployment-profiles/pilot.md：固定一个团队（单一 reviewer group，占位 pilot-maintainers）、一个 repo_target（占位 pilot → example-org/pilot，base=develop）、一个节点（node-pilot）、一个编码 CLI（CLAUDE_BIN 与版本）；给出 control 与 node 的完整 env 模板，明确 SKEIN_VERIFIER=local、SKEIN_VERIFIER_REPOS 指向独立 control clone、SKEIN_VERIFIER_FETCH=1、SKEIN_REVIEW_REQUIRE_VERIFICATION=1、SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION=1、SKEIN_REVIEW_REQUIRE_DELIVERY=1、forge 配置、PUSH_BRANCH=1，以及 A→B 演练用 SKEIN_WORKER_RETAIN=0。新增 docs/pilot-acceptance.md：按 preflight、A→B、过期候选、push 失败、PR 失败、慢 Git、备份恢复七节列出命令、证据与期望结果，并记录版本/配置快照。更新 docs/deployment-profiles/README.md 示例列表与 docs/deployment.md 的备份/试点链接。
  - `docs/deployment-profiles/pilot.md（新增）`
  - `docs/deployment-profiles/README.md`
  - `docs/pilot-acceptance.md（新增）`
  - `docs/deployment.md`
- **验收驱动器** — 新增 stdlib-only 的 pilot_acceptance.py，子命令 preflight / deliver / verify / followup / expect-stale。preflight 读取 /health/live、/health/ready、/api/session、/internal/nodes、/internal/summary，断言恰好一个在线节点服务目标 repo_target，并打印试点 env 必检项。deliver 通过 POST /internal/triggers + POST /internal/tickets/{ticket_id}/dispatch 建单派工，轮询 GET /internal/tickets/{ticket_id} 到 review/revising，等待 control verification 收敛，保存 ticket/candidate/dispatch/head/push/PR 证据 JSON。verify 复核 candidate 三元组、receipt.head_sha、node/control 验证状态、pushed、pr_url；可用 --verifier-repo 执行 git ls-remote origin refs/heads/<branch> 断言远端分支 HEAD，可用 --db 只读 audit 表断言 review actor。followup 用同一 thread_key 提交后续并等待新候选。expect-stale 用 --review-cookie/--review-header（仅 headers 认证或演练）提交旧三元组并要求 409 review_changed。脚本不记录 token、不修改配置；真实试点的人工审批仍由维护者在控制台完成。
  - `deploy/scripts/pilot_acceptance.py（新增）`
  - `services/control/tests/test_pilot_acceptance.py（新增）`
- **备份恢复** — 新增 Python 恢复脚本：按 --backup-dir/--stamp 定位 skein-<stamp>.db、.blobs.tar.gz、.sha256；用 hashlib 校验 manifest；对备份库执行 PRAGMA integrity_check；目标已存在时先改名为 .pre-restore-<ts>；复制 DB、删除目标 -wal/-shm；用 tarfile 安全解包（拒绝绝对路径与 ..）并替换 blob 目录；最后校验关键表行数与抽样 transcript_turns.sha256 对应的 blob 存在。支持 --verify-only、--force；检测到 skein-control 运行时拒绝，要求先停服。backup-skein.sh 只补充 SKEIN_BACKUP_DAYS 的输出/说明，不改备份格式。更新 docs/deployment.md 的 Restore 节为脚本命令加手工兜底。
  - `deploy/scripts/restore-skein.py（新增）`
  - `services/control/tests/test_backup_restore.py（新增）`
  - `docs/deployment.md`
  - `deploy/scripts/backup-skein.sh`
- **慢 Git：结果采集异步化与真实分支推送** — 新增 collectGitEvidence({repo, base, runGitFn})，用可注入的异步 runner 顺序采集 log --oneline base..HEAD、diff --stat base..HEAD、rev-parse HEAD，失败时返回空值而不抛出。node-agent.mjs 的 collectResult 改用它并传入 gitAsync（登记 worker busy child），替换原同步 git()；runTask/processSteers 起始的 rev-parse 也改为 gitAsync，避免大仓/慢盘阻塞心跳与 cancel。pushBranch 改为 git push origin <head_sha>:refs/heads/<branch>，保证远端分支 HEAD 就是回执 head；当 commits 为空但本地分支已存在时仍推送，用于 push 失败后的无改动 follow-up 重试。result-evidence.test.mjs 用延迟 runner 证明采集期间事件循环仍 tick。
  - `services/node-agent/result-evidence.mjs（新增）`
  - `services/node-agent/node-agent.mjs`
  - `services/node-agent/test/result-evidence.test.mjs（新增）`
- **远端交付失败的可恢复状态** — dispatches 增加 pr_error、pr_attempts 两个 additive 列（schema 4→5，仅试点所需列），migrate 接受 4 并对已有库执行幂等 ALTER/回填默认值。ChannelHub._open_pr 用 pr_attempts+updated_at 计算与旧行为一致的 15s×2^n（上限 300s）退避，失败写 pr_error 并自增，成功清空并写 pr_url/pr_base；删除进程内 _pr_retry。recover_pending_prs(force=...) 启动时 force=True 立即重试，周期循环遵守持久退避；选择条件仍为 done+pushed+pr_url=''+ticket review。ui_api._DISPATCH_FIELDS/_receipt_from_evidence 暴露 pr_error/pr_attempts（receipt 仅在 pushed 且无 pr_url 时暴露），ticket_detail.review 增加 require_delivery/require_pr 并由 api.create_app 传入。控制台 TicketDetailView 在交付证据区显示 PR 重试错误/次数，并在 canApprove 与文案中加入 delivery/PR 门；api.ts 同步类型。单测覆盖失败状态、退避跳过、force 恢复、详情字段与 schema 迁移。
  - `services/control/src/skein/db.py`
  - `services/control/src/skein/channel.py`
  - `services/control/src/skein/ui_api.py`
  - `services/control/src/skein/api.py`
  - `services/console/src/api.ts`
  - `services/console/src/views/TicketDetailView.vue`
  - `services/control/tests/test_channel.py`
  - `services/control/tests/test_db.py`
  - `services/control/tests/test_ui_api.py`
- **真实节点 A→B 试点 e2e 与慢 Git 演练** — 把现有 Stack/fixture/spawn 逻辑抽到 e2e_support.py，新增裸仓 origin、可切换的本地 fake GitHub HTTP server（记录 POST /pulls 的 draft/base/head，支持注入 500）、可选独立 control clone（SKEIN_VERIFIER_FETCH=1）和 retain 参数。test_e2e_pilot_delivery.py 覆盖：1) 两轮 A→B：fix 推送 A、control 复验、draft PR；follow-up 以 resume.head_sha=A 起新 worker、polish 产出 B、旧 A 三元组 409 review_changed、批准 B；断言 origin 分支 HEAD==candidate head，整套连续跑两遍。2) push 失败：pre-receive 拒绝 → pushed=false + push_error，修复后 E2E_MODE=noop follow-up 重推同一 head，control 复验通过并建 PR。3) PR 失败：fake GitHub 返回 500 → pr_error/pr_attempts 可见、批准 409 pr_required；重启 control 后 startup force 恢复，无需新 dispatch 即补建 PR。4) 慢 Git：pre-receive sleep（CI 3s，试点 SKEIN_E2E_SLOW_GIT=60）期间 /internal/nodes.last_seen 持续推进、dispatch 不被 repair 判孤儿、cancel 在 10s 内释放。e2e-agent.mjs 增加 E2E_MODE=polish/noop 并取 prompt 中最后一个 E2E_MODE=；CI e2e job 运行两个 e2e 文件。
  - `services/control/tests/e2e_support.py（新增）`
  - `services/control/tests/test_e2e_pilot_delivery.py（新增）`
  - `services/control/tests/test_e2e_real_node.py`
  - `services/node-agent/test/e2e-agent.mjs`
  - `.github/workflows/ci.yml`
- **部署脚本与配置文档同步** — install-control.sh 的 OPTIONAL 补齐 SKEIN_GITHUB_API、SKEIN_GITHUB_PR_DRAFT、SKEIN_CONSOLE_DIR，避免试点设置被静默丢弃；CI 增加 bash -n deploy/scripts/install-control.sh、backup-skein.sh。.env.example 增加 SKEIN_CONSOLE_DIR 注释；docs/configuration.md 增加 SKEIN_VERIFIER_TIMEOUT、SKEIN_VERIFIER_FETCH 行，并补充节点 HEARTBEAT_INTERVAL_MS、POD_NAME；deploy/pod/node-agent.env.example 增加这两个键的注释。所有默认值不变。
  - `deploy/scripts/install-control.sh`
  - `.env.example`
  - `docs/configuration.md`
  - `deploy/pod/node-agent.env.example`
  - `.github/workflows/ci.yml`
- **状态与验收证据文档** — docs/status.md 增加四行：试点验收驱动器、备份恢复演练、慢 Git 异步采集与演练、draft PR 重试状态；每行指向新脚本/测试，保持「每行有代码或测试」的页面规则。P0 的放行证据表与 1207 §3/§4 的对应关系放在 docs/pilot-acceptance.md，明确不包含 GitHub 入站与 Router 契约。
  - `docs/status.md`

## Schema
- `dispatches` [新增列 pr_error TEXT NOT NULL DEFAULT ''] — 保存最近一次 draft PR 创建失败的错误文本，供 ticket detail 与验收脚本判断可恢复状态。迁移：SCHEMA_VERSION 4→5，migrate 接受 0/3/4/5；对 v3/v4 已有库执行幂等 ALTER TABLE dispatches ADD COLUMN pr_error TEXT NOT NULL DEFAULT ''；已有行回填空串；成功创建 PR 后清空。
- `dispatches` [新增列 pr_attempts INTEGER NOT NULL DEFAULT 0] — 连续失败次数，与 updated_at 一起计算与旧行为一致的 15s×2^min(n,4)、上限 300s 退避；成功后归零；已有行回填 0（表示下次启动/扫描立即重试）。启动时 recover_pending_prs(force=True) 忽略退避，周期循环遵守退避。
- `dispatches` [新增部分索引 idx_dispatches_pr_pending ON dispatches(updated_at) WHERE state='done' AND pushed=1 AND pr_url=''] — 服务 recover_pending_prs 的待建 PR 扫描；SCHEMA 中使用 CREATE INDEX IF NOT EXISTS，已有库由 executescript 幂等创建，不需回填。

## API
- `GET /health/live、/health/ready` — 内部/运维健康检查；preflight 用来确认控制面进程与 SQLite 可读，不新增路由。
- `GET /api/session` — 公开的身份探测；preflight 断言已配置外部认证 provider，避免试点无人能审批。
- `GET /internal/nodes` — 内部只读；preflight 断言恰好一个在线节点服务目标 repo_target，并记录 node id/host/max_workers。
- `POST /internal/triggers` — 内部写（TRIGGER_INGEST）；验收脚本用 source=pilot 建单/追加 follow-up，复用现有幂等与 resume 规则。
- `POST /internal/tickets/{ticket_id}/dispatch` — 内部写（TICKET_OPERATE）；验收脚本派工并轮询结果。
- `GET /internal/tickets/{ticket_id}` — 内部只读（READ）；P0 改动的响应：receipt 增加 pr_error/pr_attempts，review 增加 require_delivery/require_pr；其余字段不变。
- `POST /internal/tickets/{ticket_id}/review` — 内部写、HUMAN_ONLY（TICKET_REVIEW + human=True）；验收断言 approve/reject 的 409 review_changed、delivery_required、pr_required、control_verification_required、followup_pending 语义不变。
- `POST /internal/tickets/{ticket_id}/cancel` — 内部写（TICKET_OPERATE）；慢 Git 演练在 pre-receive 延迟窗口调用，断言 10s 内返回并释放 worker。
- `GET /internal/summary` — 内部只读（READ）；备份恢复前后比较 trigger/ticket/worker/verification 计数，不新增路由。

## 配置
- `SKEIN_VERIFIER_FETCH` = `0` — 已有键，默认不变。试点 profile 固定为 1：控制面使用独立 clone 时，先 git fetch --all 才能看到节点刚推送的候选 SHA。
- `SKEIN_VERIFIER_TIMEOUT` = `300` — 已有键，默认不变。试点 profile 固定为 300；补进 docs/configuration.md，避免运维只看到 .env.example。
- `SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION` = `SKEIN_VERIFIER=local 时为 1，否则 0` — 已有键，默认不变。试点固定为 1，且 PUSH_BRANCH=1 的节点注册会强制要求它；验收脚本据此解释 control_verification_required。
- `SKEIN_REVIEW_REQUIRE_DELIVERY` = `0` — 已有键，默认不变。试点固定为 1；配置 forge 时即使为 0 也会要求 pushed 与 pr_url，本包不改变该语义。
- `SKEIN_WORKER_RETAIN` = `1` — 已有键，默认不变。P0 的 A→B 演练固定为 0，让 result 后自动释放旧 Worker，follow-up 走 resume；P1 再覆盖留存 Worker 直投。
- `SKEIN_GITHUB_API` = `https://api.github.com` — 已有键，默认不变。本次只把它加进 install-control.sh 的 OPTIONAL，避免 GitHub Enterprise 试点设置被静默丢弃。
- `SKEIN_GITHUB_PR_DRAFT` = `1` — 已有键，默认不变。本次只把它加进 install-control.sh 的 OPTIONAL；试点要求 PR 保持 draft，合入由维护者决定。
- `SKEIN_CONSOLE_DIR` = `empty` — 已有键，默认不变。本次补进 .env.example 与 install-control.sh 的 OPTIONAL，便于非标准目录部署控制台。

## 控制台
- services/console/src/views/TicketDetailView.vue — 交付证据区显示 pr_error 与 pr_attempts；当 pushed=1 且 pr_url 为空时提示「草稿 PR 创建失败，自动重试中」并显示失败原因。review.require_delivery/require_pr 参与 canApprove 与文案，pushed=false 或缺少 pr_url 时禁用通过并给出原因；services/console/src/api.ts 同步 Dispatch/Receipt/review 类型。无新增页面或路由。

## 测试
- services/control/tests/test_db.py::test_v4_database_gains_dispatch_pr_delivery_columns — 构造不含 pr_error/pr_attempts 的 v4 库，migrate 后两列存在且默认值为 ''/0，PRAGMA user_version=5；旧版本仍被拒绝。
- services/control/tests/test_channel.py::test_a_failed_pr_records_a_durable_retry_state — FakePR 抛错后 dispatch.pr_error 非空、pr_attempts=1、pr_url=''；恢复后 pr_url 写入、pr_error 清空、pr_attempts=0。
- services/control/tests/test_channel.py::test_pr_retry_backoff_skips_before_due_and_force_recovers — 失败后立即再调 _open_pr 不产生第二次外部调用；recover_pending_prs(force=False) 在未到期时跳过，force=True 重试并收敛到同一 PR。
- services/control/tests/test_ui_api.py::test_ticket_detail_exposes_delivery_and_pr_gates — receipt 返回 pr_error/pr_attempts（仅 pushed 且无 pr_url）；review.require_delivery/require_pr 与配置一致；pushed=false 时 receipt 不暴露旧 pr_url。
- services/control/tests/test_pilot_acceptance.py::test_preflight_requires_one_online_node_and_a_human_provider — 本地 fake HTTP 服务返回零节点时脚本退出非 0；一个在线目标节点且 /api/session 有 provider 时退出 0；输出不包含 token。
- services/control/tests/test_pilot_acceptance.py::test_deliver_records_candidate_evidence_and_expect_stale_returns_review_changed — 脚本在 review 后保存 candidate_id/dispatch_id/head_sha；用旧三元组调用 review 得到 409 review_changed，成功路径记录 pushed/pr_url。
- services/control/tests/test_backup_restore.py::test_backup_and_restore_round_trip_preserves_rows_and_blobs — backup-skein.sh 生成 db/blob/manifest；restore-skein.py --verify-only 通过；恢复到全新目录后 PRAGMA integrity_check=ok、ticket/dispatch/transcript_turns 行数一致、抽样 blob 的 sha256 与文件名一致。
- services/control/tests/test_backup_restore.py::test_restore_refuses_a_tampered_backup_or_a_running_service — 篡改备份后恢复脚本非 0 退出且目标未被覆盖；模拟 skein-control 运行时拒绝恢复，--force 才允许。
- services/node-agent/test/result-evidence.test.mjs::collects_evidence_through_an_async_runner_without_blocking — 注入 300ms 延迟 runner，25ms 定时器在采集期间至少触发 5 次；返回 commits/diffstat/head；runner reject 时返回空值而不抛出。
- services/control/tests/test_e2e_pilot_delivery.py::test_two_round_delivery_resumes_and_rejects_the_superseded_candidate — A 推送后 origin 分支 HEAD==candidate A，control verification passed，draft PR payload draft=true；follow-up 的 worker.create 带 resume.head_sha=A；B 成为当前候选；旧 A 三元组 409 review_changed；批准 B 为 done；整套连续跑两遍。
- services/control/tests/test_e2e_pilot_delivery.py::test_failed_push_and_pr_are_recoverable_without_losing_the_candidate — push 被拒后 pushed=false、push_error 非空、审批被门禁阻止；修复后 E2E_MODE=noop follow-up 重推同一 head 并建 PR。PR 创建 500 时 pr_error/pr_attempts 可见、审批 409 pr_required；重启 control 后 startup force 恢复、无需新 dispatch 即补建 PR，最终批准成功。
- services/control/tests/test_e2e_pilot_delivery.py::test_slow_git_push_keeps_heartbeat_and_cancel_alive — pre-receive sleep（CI 3s，试点 SKEIN_E2E_SLOW_GIT=60）期间 /internal/nodes.last_seen 持续推进；dispatch 未被 repair.converge 判孤儿；cancel 在 10s 内返回并释放 worker；结果只落一次。
- services/control/tests/test_e2e_real_node.py::test_real_node_fixes_a_fixture_and_catches_false_green — 现有单节点 fix/false-green e2e 必须继续通过，证明新增试点 e2e 与计数字段没有回归旧路径；node-agent npm test 全部通过。

## 验收
- 试点配置固定：一个团队/reviewer group、一个 repo_target、一个节点、一个编码 CLI；记录控制面与节点版本、CLAUDE_BIN 版本和完整 env 快照。标准配置下 SKEIN_VERIFIER=local、SKEIN_VERIFIER_FETCH=1、SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION=1、forge 已配置，节点以 PUSH_BRANCH=1 成功注册（未返回 push_requires_independent_verification）。
- A→B 两轮真实交付可重复：A 推送到真实分支、控制面独立复验通过、生成 draft PR；释放/未留存旧 Worker 后，同一 Thread 的 follow-up 以 resume.head_sha=A 创建新 Worker，B 成为当前候选；同一流程连续跑两遍均通过。对应 1207 §3 P0 验收边界「A → B 的两轮真实交付可重复」。
- 真实分支、草稿 PR、候选 SHA 与人工审批：git ls-remote 或远端仓库检查显示分支 HEAD == receipt.head_sha == review.candidate.head_sha；PR 为 draft 且 base 符合仓库配置；一名真实维护者在控制台按 candidate_id+dispatch_id+head_sha 审批 B 成功，审计 action=review 记录该 actor；机器令牌调用 review 返回 403 sign_in_required。
- 过期候选无法验收：保存 A 的 candidate_id/dispatch_id/head_sha，在 B 成为当前候选后批准 A 返回 409 review_changed；只有 B 的三元组可批准。对应 1207 §3 P0「过期候选无法验收」。
- 远端交付失败仍有明确可恢复状态：push 失败时 receipt 显示 pushed=false 与 push_error，审批被门禁阻止（通常先返回 control_verification_required 或 delivery_required）；修复远端后一次无改动 follow-up 能重推同一候选并完成 control 复验。PR 创建失败时 ticket detail 显示 pr_error/pr_attempts，审批返回 409 pr_required；恢复网络/令牌或重启控制面后由 recover_pending_prs 自动补建 PR，无需新 dispatch，最终审批通过。对应 1207 §3 P0「远端交付失败仍有明确可恢复状态」。
- 慢 Git 复验：pre-receive 注入 60s 级延迟期间节点心跳保持（/internal/nodes.last_seen 推进）、控制面不把 dispatch 判为孤儿、cancel 在 10s 内生效、结果只落一次；CI 用 3s 版本常态回归，试点用 SKEIN_E2E_SLOW_GIT=60 留证。
- 备份恢复复验：backup-skein.sh 产出 db/blob/sha256；restore-skein.py 校验 manifest 后恢复到演练目录，PRAGMA integrity_check=ok，trigger/ticket/worker/dispatch/transcript_turns 行数与源库一致，抽样 transcript blob 存在且 sha256 匹配；生产恢复步骤（停服、恢复、启动、health/ready、控制台抽查）已按文档演练并签字。
- 验收证据归档：每次演练保存 ticket code、candidate/dispatch/head、PR URL、期望与实际的 409 detail、节点/控制面日志片段、时间戳；验收脚本的 preflight/deliver/verify 输出 JSON 可直接归档。P0 不把 GitHub 入站、Router 契约、远端 PR HEAD 的控制面强绑定作为放行条件。

## 依赖
- 无

## 开放问题
- schema 版本号：additive 的 pr_error/pr_attempts 是否允许把 SCHEMA_VERSION 从 4 升到 5？1207 文档写「不做完整 Schema v5 迁移」，本包只做两条列的增量迁移；若评审认为 v5 名称会引起误解，可改为保持 4 并用幂等 ALTER 兼容两种 v4 形状，但版本语义会更模糊。
- P0 是否要求控制面在验收时校验远端 PR 当前 HEAD == candidate.head_sha？本包按 1207 §3 P0 边界只要求控制面审批绑定与远端分支 HEAD 证据，PR HEAD 的控制面强校验仍留给 P1；需要评审确认试点期间是否允许人工核对。
- A→B 演练的「释放旧 Worker」是否接受 SKEIN_WORKER_RETAIN=0（result 后自动释放）？本包建议接受，不新增操作员 release API；若试点必须同时覆盖留存 Worker 直投，需把 release/直投纳入 P0 或另开 P1 前置。
- 慢 Git 的验收阈值：60s 是文档口径，但 repair.NODE_GRACE_S=60 会让临界值不稳定；是否接受演练用 75–90s（仍称 60s 级延迟）以确保跨过孤儿判定窗口。
- 备份恢复的签字口径：自动化在临时目录恢复并校验是否足够作为 P0 证据，还是必须在试点主机上停服做一次真实生产路径恢复？本包建议两者都做，临时目录进 CI，停服恢复由运维在验收记录上签字。
- 人工审批的自动化边界：e2e 只能用 headers 测试身份模拟 human principal，不能替代真实维护者签字；试点验收是否要求一名真实维护者在控制台完成至少一次审批并留存审计 actor。

## 风险
- schema 4→5 迁移会触碰试点在线库：必须先备份，migrate 对 v3/v4 只做幂等 ALTER，测试覆盖 v4→5；任何非预期版本仍应拒绝启动。
- e2e 使用本地 fake GitHub，只证明控制面 PR payload/幂等/恢复逻辑，不证明真实 GitHub token 权限与 draft 状态；真实 PR 必须由试点人工检查，避免把 fake 证据当作放行依据。
- 若 SKEIN_VERIFIER_REPOS 指向节点同一个 clone，独立复验会退化为同源检查；pilot profile 必须固定独立 control clone + SKEIN_VERIFIER_FETCH=1，preflight 要检查 control clone 能 fetch 到 origin。
- collectResult 异步化后仍有同步 git 调用（startVerification.readHead、启动恢复的 countCommits、removeWorktree/removeHome）；这些不在单次派工热路径，但大仓启动恢复仍可能短暂阻塞，需在文档中说明边界。
- pushBranch 改为推送 <head_sha>:refs/heads/<branch> 后，必须确认分支名安全、远端保护规则不拒绝、且不再依赖 -u 上游设置；e2e 要覆盖首次推送、无改动重推、远端拒绝三种情况。
- 持久 PR 退避会让恢复延迟 30s 起；启动时 force=True 必须只用于控制面启动扫描，不能被普通 replay 调用，否则会绕过退避产生外部调用风暴。
- Windows 本 worktree 不能运行真实 node/git e2e（test_e2e_real_node.py 会 skip），备份恢复脚本测试也可能缺 bash/tar；放行证据必须来自 Linux CI 与试点主机。
- 远端 PR HEAD 的控制面绑定不在本包：试点期间只能靠人工/脚本核对分支 HEAD；若 PR 分支被外部改写，审批仍可能指向控制面候选而远端已变，需在 P1 补齐。
- install-control.sh 的 OPTIONAL 修复只覆盖新安装/重跑安装；已存在的 /etc/skein/env 不会自动补键，试点需按 profile 手工核对并重写 env 文件。
- 1207 文档、proposal 与 docs/super-agent 尚未进入本 worktree 基线 commit；新文档若链接这些未合入文件，make check-docs 会失败，计划应先合入对应 docs 提交或避免绝对链接。
- 验收脚本使用 master token，必须在试点主机以 600 权限 env 注入，禁止出现在命令行历史或日志；脚本输出只保存证据，不打印 token。
- P0 不覆盖留存 Worker 的订阅直投、重复事件只生效一次与 Router 委派并行；这些是 P1 验收项，试点配置用 SKEIN_WORKER_RETAIN=0 时不要把它们当作已验收。

---

# WP-GH · GitHub 入站与持久收件

- phase: P1 / size: M

## 目标
以部署级 HMAC 签名的 GitHub webhook（而非 token 轮询）交付一条入站通道：Issue opened/comment、PR comment/review、CI completed 事件先持久化为收件记录，按 owner/repo#N 归并 Thread 并把 PR 绑定回来源 Ticket，再走既有 admission/直投/续办链路；旧 Connector 路径与既有 schema 语义不变。

## 现状
当前已有统一入站与确定性准入：triggers.ingest（services/control/src/skein/triggers.py:115-247）在 BEGIN IMMEDIATE 内完成重复键复核、ensure_thread、admission.decide、Ticket 创建/追加、trigger 落库与 trigger.accept 审计；四条产品路径都复用它（public_api.py:173-236；api.py:469-529；router.py:177-195）。去重键为 (source, external_id)（db.py:30-48；triggers.py:104-112），thread_key 缺省等于 external_id（triggers.py:56），三档准入在 admission.py:77-102，直通按 Thread 最新 active write 订阅（triggers.py:72-82；channel.py:575-581,1536-1581），失败回退为 ticket follow-up 或 resume（triggers.py:250-297）。但 triggers 只有 source/external_id/connector_id/thread_id/actor/text/mentioned/payload/state/reason/ticket_id/worker_id/batch_id（db.py:30-50），没有 event_type/audience/source_url/delivery_id/replies_to_agent；threads 只有 source+thread_key（db.py:21-28），没有 PR→Ticket 映射；forge 只做出站 draft PR（forge.py:116-227），没有 Issue/评论读取或评论写入；/api/v1 只认 connector Bearer（public_api.py:48-51,155-169），BodyLimit 覆盖 /api/v1（api.py:294-299），GitHub 配置只有 token/repos/base/api/draft，没有 webhook secret（config.py:89-95）；docs/connectors.md:172 仍把 GitHub 标为 Roadmap。schema 为 v4，migrate 只接受 0/3/4 且只有 IF NOT EXISTS 建表、没有加列机制（db.py:18,358-372）。测试基线 301 个 pytest（e2e 默认跳过），离线 fake 惯例见 tests/helpers.py:53-92 与 channel_helpers.py:13-48。本 worktree HEAD 2ea6f4e 与 origin/develop@4800d96 的代码相同，仅少一个 docs-only commit；开工前需对齐到 4800d96，否则 docs/super-agent 引用与 make check-docs 会漂移。1207 文档明确 MVP 用 Ticket/Thread/工作记录承接连续性、不引入统一 Conversation、不做完整 Schema v5（docs/zh-CN/architecture-mvp-20261207.zh-CN.md:84,91-94）。

## 改动
- **GitHub webhook 适配器与路由（新增）** — 新增模块。verify_signature(secret, body, signature) 对原始 body 做 HMAC-SHA256，校验 X-Hub-Signature-256: sha256=<hex>，用 hmac.compare_digest；GitHub 不签 timestamp，重放由 (source, external_id) 去重兜底。parse_event(event_name, payload, *, source='github', delivery_id, bot_login) 为纯函数：归一化 issues.opened/reopened/edited、issue_comment.created/edited（通过 issue.pull_request 识别 PR 评论）、pull_request_review_comment.created/edited、pull_request_review.submitted、pull_request.synchronize/closed、check_run.completed、workflow_run.completed 及未知事件；生成 event_type（GitHub 原生事件名）、external_id（由签名 body 内的稳定对象 id + updated_at/head_sha/run_attempt 或 payload 的 canonical SHA-256 生成，不用未签名的 X-GitHub-Delivery 作去重键，delivery_id 只入审计列）、thread_key、actor=github:<login>、audience（repository.private===false 且 visibility 为 public 时才 public，否则 private，缺字段按 private 失败关闭）、source_url、mentioned（仅 trusted 且正文 @bot login 时）、trusted（author_association ∈ OWNER/MEMBER/COLLABORATOR）、payload 子集。resolve_event(conn, event) 通过 thread_links 把 PR 评论/审阅/CI 解析到来源 Issue 的 Thread，未命中时用 store.adopt_legacy_pr 懒回填历史 dispatches.pr_url，并用最新 Ticket 状态计算 replies_to_agent（仅 active ticket）与 in_allowlist=trusted；actionable 事件之外一律 record_only。install(app, conn, hub, *, secret, login, allowed_repos, source='github') 仅在 secret 非空时注册 POST /api/v1/github/webhook：先验签再解析 JSON；过滤 sender.type=='Bot'、sender.login==bot_login、正文含 <!-- skein-delivery: 的回声；allowed_repos 非空时拒绝未配置 repo；随后 triggers.ingest + hub.deliver；202 表示已接受/重复/忽略，401 验签失败，400 非法 JSON/缺 X-GitHub-Event，409 TriggerConflict，413 由既有 BodyLimit 返回。选择 webhook 而不是 token 拉取：实时、不消耗 API 限额、不需要持久化 GitHub 凭据；一致性由签名 body 派生的 external_id 保证。
  - `services/control/src/skein/github_webhook.py`
- **TriggerIn 一等字段、收件列与直通单写者守卫** — 新增 ExternalRef(kind, repo, number, url, head_sha) 与 TriggerIn 字段 event_type、audience、source_url、delivery_id、replies_to_agent: bool|None、in_allowlist: bool|None、record_only: bool、external_ref: ExternalRef|None；默认值全部复现旧行为（None 时 replies_to_agent 回退 payload.get('replies_to_agent')，in_allowlist 回退 policy.allowlist）。normalize 校验 event_type slug、audience ∈ {'',public,private}、source_url http(s)≤2048、repo owner/name、number>0，并统一小写 repo。ingest 把 record_only 传入 admission.Event；INSERT 增加 event_type/audience/source_url/delivery_id/replies_to_agent；在事务内调用 store.link_external 与 store.attach_links_to_ticket，保证 trigger 与讨论绑定同事务；audit detail 增加 event_type/audience/delivery_id。IngestResult 增加 thread_id。_check_replay 改为容忍新增 payload 键：stored payload 的每个键在 incoming 中同值即视为重放（incoming 可多键），避免未来 payload 演进把旧 external_id 的重试误判为 409；text 仍精确比较。_active_subscription 改为最多取 2 条，只有恰好 1 条 active write 时直投，多条时返回 None 走 follow-up/resume，避免同 Thread 双投。
  - `services/control/src/skein/triggers.py`
- **准入硬上限 record_only** — Event 增加 record_only: bool = False。decide 在 accept 检查之后、mention/allowlist/text 长度之前，对 record_only 事件直接返回 Decision(Verdict.RECORD, 'evidence_only')。适配器只做确定性的来源归一化与事件分类；是否处理仍由 admission.decide 产出，record_only 是事件的硬上限而非准入结论。默认 False，现有三档决策矩阵与测试完全不变，也不改动 kv 策略字段。
  - `services/control/src/skein/admission.py`
- **additive schema 与幂等迁移** — SCHEMA_VERSION 从 4 提到 5（这是本仓库的增量 schema 版本，只含本包 additive 变更，不是 ADR-0003 的统一 Conversation/完整 Schema v5 包）；migrate 接受集合改为 (0, 3, 4, SCHEMA_VERSION)，使现有 v4 库原地升级、v3 库仍可升级。新增 _TRIGGER_COLUMNS = {event_type, audience, source_url, delivery_id: TEXT NOT NULL DEFAULT '', replies_to_agent: INTEGER NOT NULL DEFAULT 0} 与 _add_missing_columns(conn, 'triggers', ...)（PRAGMA table_info + ALTER TABLE ADD COLUMN，NOT NULL 全部带默认值），在 executescript(SCHEMA) 之后执行；新库由 CREATE TABLE 直接带列，v4 库由 ALTER 补齐。新增 thread_links 表（见 schema 字段）。迁移幂等：中途崩溃未写 user_version 时重启会重跑且安全；不做存量回填，旧 trigger 行读新列为空/0，历史 PR 由 store.adopt_legacy_pr 按需懒回填；首次以 v5 启动前先做 SQLite 在线备份。
  - `services/control/src/skein/db.py`
- **Thread 绑定与回复目标** — 新增 link_external(conn, *, thread_id, ticket_id, source, kind, repo, number, url='', head_sha='', audience='')：按 UNIQUE(source, repo, kind, number) upsert，thread_id 以新值为准，ticket_id/url/head_sha/audience 在新值为空时保留旧值。新增 external_thread_key(conn, source, kind, repo, number)（PR→来源 Thread 的 thread_key）、latest_thread_ticket_status(conn, source, thread_key)（返回该 Thread 最新 Ticket 状态，用于 bound/active 判定）、attach_links_to_ticket(conn, thread_id, ticket_id)（把 ticket_id IS NULL 的绑定补上）、links_for_ticket(conn, ticket_id)、adopt_legacy_pr(conn, source, repo, number)（在 dispatches.pr_url 中匹配 /<repo>/pull/<number> 并把历史 PR 绑到 Ticket 的 Thread）、reply_target(conn, ticket_id)（优先 pull_request 绑定，返回 repo/number/url/audience，audience 为空时回退该 Thread 最新非空 trigger.audience）。这些是只读/绑定原语，不引入 Conversation 实体。
  - `services/control/src/skein/store.py`
- **PR→Ticket 绑定写入** — forge.PullRequest 增加 repo: str = ''；PullRequestService.open_for 在所有返回路径（新建、find_open 命中、base 归一化）把已解析的 repo 填回 PullRequest，GitHubClient.create 本身不变以保持既有 test_forge 的 PullRequest 相等断言。channel.ChannelHub._open_pr 在 UPDATE dispatches.pr_url 之后查询 ticket 的 thread_id/source，并调用 store.link_external(kind='pull_request', repo=pr.repo, number=pr.number, url=pr.url, head_sha=result.head_sha, ticket_id=..., thread_id=..., source=...)，使之后到达的 PR 评论/审阅/CI 事件能回绑到来源 Issue 的 Thread；若进程在两步之间崩溃，store.adopt_legacy_pr 在首个 PR 事件到达时补绑。
  - `services/control/src/skein/forge.py`
  - `services/control/src/skein/channel.py`
- **API 接线、公开字段与配置** — create_app 增加 github_webhook_secret: str = ''、github_bot_login: str = ''、github_webhook_repos: Iterable[str] = ()，在 public_api.install 之后调用 github_webhook.install（secret 为空则不注册，路由 404，旧行为不变）。__main__.build 从 cfg 传入两个键，并把 cfg.github_repos 中非空 RepoTarget.slug 小写后作为入站 repo 白名单（复用既有 SKEIN_GITHUB_REPOS，不新增键；为空表示接受该 hook 送达的所有 repo）。Config 增加 github_webhook_secret（空=关闭，非空要求 ≥16 字符）、github_bot_login（去掉前导 @，≤64 且无空白）；from_env 读取并在 __main__ 注入。public_api.TriggerCreateIn 增加可选 event_type、audience、source_url、replies_to_agent，payload 构造保持原样（不把新字段塞进 payload），使旧 connector 的重试仍按原 payload 命中重放；in_allowlist/record_only 不暴露给公开 API。
  - `services/control/src/skein/api.py`
  - `services/control/src/skein/__main__.py`
  - `services/control/src/skein/config.py`
  - `services/control/src/skein/public_api.py`
- **可读投影与 Router 可见性** — ui_api._TRIGGER_FIELDS 增加 event_type/audience/source_url/delivery_id/replies_to_agent；新增 _LINK_FIELDS；ticket_detail 与 GET /internal/threads/{id} 返回 links（store.links_for_ticket / thread_links 查询）。Router._state_context 增加 pending_events：JOIN threads 取 state='recorded' 的最近 20 条 trigger（id/source/event_type/thread_key/actor/text 截断 200/created_at），使模型与 chat prompt 能看到未决收件；Router.state() 增加 recorded_triggers 计数，离线模式也能在 Agent 页/internal API 看到；_offline_reply 可补一句 pending 计数。proactive tick 仍只允许 dispatch/cancel，不自动从 recorded 事件建单，避免越过 P1 的明确操作边界。
  - `services/control/src/skein/ui_api.py`
  - `services/control/src/skein/router.py`
- **配置文档、连接器文档与安装器** — .env.example 与 docs/configuration.md 增加 SKEIN_GITHUB_WEBHOOK_SECRET、SKEIN_GITHUB_BOT_LOGIN（默认空，空=关闭，说明最小长度与 SKEIN_GITHUB_REPOS 作为入站白名单的复用）；docs/connectors.md 把 GitHub issues/PR comments 从 Roadmap 改为核心签名单 webhook，补事件类型、X-Hub-Signature-256、去重键、thread_key=owner/repo#N、audience、record-only 证据、<!-- skein-delivery:<id> --> 回声标记契约；docs/control-plane.md 增加 github_webhook.py、路由行、thread_links 与版本说明；docs/architecture.md 更新模块表、trigger loop、admission（record_only）与三处真相；docs/status.md 增加 GitHub inbound webhook 行；docs/deployment-profiles/github-only.md 删除“public API 不接受 thread_key”“GitHub connector 是 roadmap”等过期陈述，改为 core webhook + admission 策略配方；install-control.sh 的 OPTIONAL 增加两个新键。
  - `.env.example`
  - `docs/configuration.md`
  - `docs/connectors.md`
  - `docs/control-plane.md`
  - `docs/architecture.md`
  - `docs/status.md`
  - `docs/deployment-profiles/github-only.md`
  - `deploy/scripts/install-control.sh`
- **离线测试（新增与回归）** — 新增 test_github_webhook.py（TestClient + tmp_path SQLite + 本地计算的 HMAC，不访问网络）；补 test_admission 的 record_only、test_triggers 的 external_ref/单写者/重放容忍、test_db 的 v4→v5 ALTER 与 thread_links 唯一性、test_config 的默认值与长度校验、test_ui_api 的 links/trigger 新列、test_public_api 的可选元数据不影响旧重放。具体用例与断言见 tests 字段。
  - `services/control/tests/test_github_webhook.py`
  - `services/control/tests/test_admission.py`
  - `services/control/tests/test_triggers.py`
  - `services/control/tests/test_db.py`
  - `services/control/tests/test_config.py`
  - `services/control/tests/test_ui_api.py`
  - `services/control/tests/test_public_api.py`

## Schema
- `triggers` [ADD COLUMN ×5（additive）] — event_type TEXT NOT NULL DEFAULT ''（GitHub 事件名，如 issues.opened；最长 64）；audience TEXT NOT NULL DEFAULT ''（public/private/空）；source_url TEXT NOT NULL DEFAULT ''（≤2048 的 http(s) permalink）；delivery_id TEXT NOT NULL DEFAULT ''（X-GitHub-Delivery，仅审计，不是去重键）；replies_to_agent INTEGER NOT NULL DEFAULT 0。新库由 CREATE TABLE 带列；v4 库由 db._add_missing_columns 用 PRAGMA table_info + ALTER TABLE 补齐。旧行读作空/0，无需回填；_check_replay 不比较这些列，旧 (source, external_id) 重试行为不变。
- `thread_links` [CREATE TABLE + UNIQUE + 2 索引（additive）] — id TEXT PK；thread_id TEXT NOT NULL REFERENCES threads(id)；ticket_id TEXT NULL REFERENCES tickets(id)；source TEXT NOT NULL；kind TEXT NOT NULL CHECK(kind IN ('issue','pull_request'))；repo TEXT NOT NULL（小写 owner/name）；number INTEGER NOT NULL CHECK(number>0)；url TEXT NOT NULL DEFAULT ''；head_sha TEXT NOT NULL DEFAULT ''；audience TEXT NOT NULL DEFAULT ''；created_at/updated_at REAL NOT NULL；UNIQUE(source, repo, kind, number)。CREATE INDEX idx_thread_links_thread(thread_id)；CREATE INDEX idx_thread_links_ticket(ticket_id)。放于 tickets 之后创建。绑定以 INSERT ... ON CONFLICT(source,repo,kind,number) DO UPDATE 维护：thread_id 以权威写入为准（Skein 开的 PR 会覆盖为来源 Issue 的 Thread），ticket_id/url/head_sha/audience 空值不覆盖旧值。ticket_id 用 NULL 而非空串，避免 FK 失败。不回填历史：旧 PR 通过 dispatches.pr_url 的懒匹配在首个事件到达时补绑。
- `db.migrate / user_version` [4 → 5，接受集合 (0, 3, 4, 5)，幂等加列] — SCHEMA_VERSION=5；migrate 先校验 user_version ∈ (0,3,4,5)，执行整份 IF NOT EXISTS SCHEMA（创建 thread_links、新库带新列），再对 triggers 执行 PRAGMA table_info + ALTER TABLE ADD COLUMN（全部带默认值，幂等），最后写 user_version=5。这是增量 schema 版本 5，只含本包列出的 additive 变更，不是 ADR-0003 的统一 Conversation/完整 Schema v5 迁移，也不做 conversation_id 回填。迁移不在显式事务内；中途失败可安全重跑。首次升级前用 deploy/scripts/backup-skein.sh 做 SQLite 在线快照。不改 subscriptions/outbox；同 Thread 单写者的 DB 部分唯一索引留待后续（见风险）。

## API
- `POST /api/v1/github/webhook` — 公开（无 connector key；/api/v1 在 AuthMiddleware 公开前缀内，见 auth_middleware.py:21-33）。仅当 SKEIN_GITHUB_WEBHOOK_SECRET 非空时注册；用 X-Hub-Signature-256 对原始 body 做 HMAC-SHA256 常量时间校验，先验签再解析；X-GitHub-Event 必填，X-GitHub-Delivery 入审计列；202 接受/重复/忽略，401 验签失败，400 非法 JSON 或缺事件头，409 trigger_conflict，413 由既有 BodyLimit（api.py:294-299）返回。
- `POST /api/v1/triggers` — 公开（connector key）。既有路由，新增可选 event_type、audience、source_url、replies_to_agent；payload 形状不变，旧 connector 的重试仍返回 200 重放；source-scoped 读隔离不变。
- `GET /internal/triggers` — 内部（read）。既有路由的响应行增加 event_type、audience、source_url、delivery_id、replies_to_agent；可用 ?state=recorded&source=github 查看待 Router 判断的收件（trigger_rows 已支持 state/source 过滤，ui_api.py:107-127）。
- `GET /internal/tickets/{id}` — 内部（read）。既有 ticket_detail 增加 links 数组（store.links_for_ticket），含 kind/repo/number/url/audience，供卷宗/回复目标使用。
- `GET /internal/threads/{id}` — 内部（read）。既有 thread 视图增加 links 数组（thread_links），展示该 Thread 的 Issue/PR 绑定。
- `GET /internal/router/state` — 内部（read）。响应增加 recorded_triggers 计数；Router._state_context 的 pending_events 供 chat/proactive prompt 使用，离线时也能看到未决收件。

## 配置
- `SKEIN_GITHUB_WEBHOOK_SECRET` = `` — GitHub webhook 的部署级 HMAC 密钥。空=不注册 /api/v1/github/webhook（404，完全复现旧行为）；非空时要求至少 16 字符。只从环境读取，不入库、不进 diff、不写日志。
- `SKEIN_GITHUB_BOT_LOGIN` = `` — GitHub bot/App 的 login（可带 [bot] 后缀）。用于 ① 精确过滤自身评论（与 sender.type=='Bot' 一起）；② 识别 @<bot> 提及并设置 mentioned。空=不识别 @提及，只按 sender.type=='Bot' 过滤；route 关闭时无影响。
- `SKEIN_GITHUB_REPOS` = `{}` — 既有键（非新增），本包新增入站白名单用途：非空时只接受 slug 命中该映射值的 repo 的 webhook，空表示接受该 hook 送达的所有 repo。仍用于 PR 创建的 repo target→slug 映射，默认值不变。

## 控制台

## 测试
- services/control/tests/test_github_webhook.py::test_route_is_absent_without_a_secret — create_app(github_webhook_secret='') 时 POST /api/v1/github/webhook 返回 404，triggers/threads 不新增行；默认行为与旧版本一致。
- services/control/tests/test_github_webhook.py::test_bad_signature_is_rejected_before_parsing — 缺失或错误的 X-Hub-Signature-256 返回 401；body 为非法 JSON 时也不解析、不落库；verify_signature 对同 body 正确 HMAC 返回 True、改动一个字节返回 False、空 secret 返回 False。
- services/control/tests/test_github_webhook.py::test_issue_opened_records_event_and_creates_ticket — 202；trigger.source='github'、event_type='issues.opened'、thread_key='acme/app#12'、actor='github:octocat'、audience='public'、source_url=issue.html_url、replies_to_agent=0；恰好 1 张 staged ticket；thread_links 有 kind='issue', number=12, ticket_id=ticket.id。
- services/control/tests/test_github_webhook.py::test_duplicate_delivery_is_idempotent — 同一签名 body 投递两次（X-GitHub-Delivery 相同或不同）→ 202，第二次 created=false；trigger/ticket 各 1 行；已订阅 Worker 只收到 1 个 worker.steer 帧。
- services/control/tests/test_github_webhook.py::test_same_event_id_with_different_body_conflicts — comment.id 与 updated_at 相同、正文不同的 issue_comment 重投返回 409 trigger_conflict，triggers 仍 1 行；text 精确比较不被 payload 容忍逻辑绕过。
- services/control/tests/test_github_webhook.py::test_bot_sender_and_echo_marker_are_ignored — sender.type='Bot' 或 sender.login==SKEIN_GITHUB_BOT_LOGIN 或正文含 <!-- skein-delivery:<id> --> 的事件返回 202 ignored，triggers 0 行；防止自评论 echo loop。
- services/control/tests/test_github_webhook.py::test_private_repository_sets_private_audience — repository.private=true 或 visibility='internal' → trigger.audience='private'；缺 private 字段按 private 失败关闭；公开 repo 才写 'public'。
- services/control/tests/test_github_webhook.py::test_untrusted_comment_is_recorded_as_evidence_only — author_association='NONE' 的 issue_comment → 202；trigger.state='recorded'、reason='evidence_only'、ticket_id 为空、tickets 不新增；行仍持久化并带 event_type/source_url（外部评论只能作证据）。
- services/control/tests/test_github_webhook.py::test_trusted_pr_comment_directs_to_the_subscribed_worker — 先由 issue 建 ticket 并 dispatch/worker.created 建立 active write 订阅，再插入 pull_request #124→该 Thread 的 thread_links；MEMBER 的 issue_comment（issue.pull_request 存在）→ direct=true，worker.steer 帧恰好 1 个，tickets 不新增（原 PR 订阅直投）。
- services/control/tests/test_github_webhook.py::test_released_worker_follow_up_resumes_from_candidate — ticket 在 review 且有 current_candidate.head_sha='abc1234'、worker 已 release；MEMBER 的 PR 评论使 trigger.state='resume'，hub.deliver 产生新 dispatch 且 resume_head_sha='abc1234'、新 worker 启动；旧候选验收仍走既有 409 保护。
- services/control/tests/test_github_webhook.py::test_ci_completed_is_recorded_on_the_bound_thread — check_run.completed（pull_requests=[{number:124}]，conclusion='success'）解析到 PR #124 绑定 Issue 的 Thread；trigger.state='recorded'、reason='evidence_only'、event_type='check_run.completed'，不新建 ticket。
- services/control/tests/test_github_webhook.py::test_unknown_event_is_visible_in_router_and_internal_triggers — 未知事件（如 deployment_status）→ 202、state='recorded'；Router._state_context()['pending_events'] 含该 event_type/thread_key；GET /internal/triggers?state=recorded 返回 event_type/audience/source_url；Router.state()['recorded_triggers']>=1。
- services/control/tests/test_github_webhook.py::test_repo_outside_the_allowlist_is_ignored — allowed_repos=('acme/app',) 时另一 repo 的事件返回 202 ignored（repo_not_configured），triggers 0 行；白名单为空时接受。
- services/control/tests/test_github_webhook.py::test_issue_comment_on_a_pull_request_uses_the_linked_issue_thread — thread_links(pull_request #124→acme/app#12) 存在时，PR 评论的 thread_key 解析为 'acme/app#12'，replies_to_agent=true（active ticket）；无绑定时回退 'acme/app#124' 且 actionability=false。
- services/control/tests/test_admission.py::test_record_only_event_is_recorded_even_with_a_mention — Event(text='', mentioned=True, record_only=True) → RECORD/evidence_only；默认 record_only=False 时原三档矩阵（mention/allowed_followup/allowlisted_unmentioned/not_allowlisted）全部不变。
- services/control/tests/test_triggers.py::test_multiple_active_write_subscriptions_do_not_direct_deliver — 同一 Thread 插入两条 active write 订阅时 _active_subscription 返回 None，trigger 落为 routed/follow-up，不产生 delivering，不会双投。
- services/control/tests/test_triggers.py::test_external_ref_creates_and_attaches_thread_links — ingest(TriggerIn(external_ref=ExternalRef('issue','ACME/App',12,...))) 在事务内建 thread_links（repo 小写 acme/app），RECORD 行的 ticket_id 为 NULL，随后同一 Thread 建 ticket 时 attach_links_to_ticket 补上 ticket_id。
- services/control/tests/test_db.py::test_v4_database_gains_thread_links_and_trigger_columns — 构造只含旧 triggers 列、user_version=4 的库；migrate 后 user_version==5，thread_links 存在，triggers 含 event_type/audience/source_url/delivery_id/replies_to_agent，旧行读作 ''/0；v3 与 future 版本拒绝逻辑保持。
- services/control/tests/test_db.py::test_thread_links_are_unique_per_source_repo_kind_number — 同一 (source,repo,'pull_request',124) 第二次 upsert 不新增行且更新 thread_id/ticket_id；不同 kind 或 number 可共存。
- services/control/tests/test_config.py::test_github_webhook_defaults_and_validation — Config.from_env({}) 的 github_webhook_secret/github_bot_login 均为空；非空 secret <16 字符抛 ValueError；SKEIN_GITHUB_BOT_LOGIN='@skein-bot' 规范化为 'skein-bot'；含空白抛 ValueError。
- services/control/tests/test_public_api.py::test_optional_trigger_metadata_is_stored_without_changing_replay — 带 event_type/audience/source_url/replies_to_agent 的公开 trigger 成功落列；同一 body 重投仍 200 created=false；不带新字段的旧请求 payload 形状与重放语义不变。
- services/control/tests/test_ui_api.py::test_ticket_detail_and_thread_expose_links — ticket_detail['links'] 与 thread['links'] 返回 kind/repo/number/url/audience；triggers 行含 event_type/audience/source_url；既有字段不变。

## 验收
- P1 双工作并行：同一 repo 的两个 owner/repo#N Thread 各自建 Ticket；一路由 Router 规则派工，另一路在原 PR 有 active write 订阅时直投该 Worker（test_two_threads_create_two_independent_tickets、test_trusted_pr_comment_directs_to_the_subscribed_worker）。
- 重复事件只生效一次：同一签名 body 重投（相同或不同 X-GitHub-Delivery）只产生一条 trigger、一张 ticket、一次 steer；跨进程重启仍由数据库 (source, external_id) 去重（test_duplicate_delivery_is_idempotent）。
- 释放原 Worker 后，原 PR 的获权跟进把 trigger 置 resume，hub.deliver 从 current_candidate.head_sha 起新 Worker；旧候选的验收仍由既有 review_changed/409 保护（test_released_worker_follow_up_resumes_from_candidate 与既有 test_candidate_continuity.py）。
- 外部评论作为证据：untrusted/record-only 事件落库为 recorded/evidence_only，不能创建或修改 Ticket、不能扩大范围；Bot/自身评论与回复标记被过滤（test_untrusted_comment_is_recorded_as_evidence_only、test_bot_sender_and_echo_marker_are_ignored）。
- 模型不可用时：admission 全部确定性完成，recorded 事件可在 GET /internal/triggers?state=recorded 与 Router state 的 pending_events/recorded_triggers 看到；建单、派工、验收等显式操作不依赖模型（test_unknown_event_is_visible_in_router_and_internal_triggers）。
- 结果回到原讨论的入站前提：每个 GitHub Ticket 通过 thread_links 暴露 repo/number/url/audience，store.reply_target 优先返回 PR 目标，并约定 <!-- skein-delivery:<outbox id> --> 免回声标记；实际 GitHub 评论发送与稳定投递 ID 由回复/outbox 工作包实现，本包不宣称已发送。
- 旧路径回归：POST /api/v1/triggers、POST /internal/triggers、POST /internal/tickets、Router chat 与既有 (source, external_id) 重放语义不变；v4 库原地升级，旧 trigger 行读新列为空/0（test_public_api.py、test_api.py、test_router.py、test_db.py 全绿）。
- 部署无关与离线：diff 与文档示例不出现真实域名、owner、凭据或内部 hostname；GitHub 事件用本地 HMAC 常量与 TestClient，外部 HTTP 用既有 fake 注入；make test 与 make lint 离线通过。

## 依赖
- 无

## 开放问题
- 结果回到原讨论的发送端是否属于本包：本包只落库可用回复目标（repo/number/url/audience）与免回声标记约定；若计划没有单独的回复/outbox 工作包，本包需追加 GitHub 评论 Channel、稳定 delivery id 与评论预查重，规模将从 M 升为 L。
- schema 版本命名：把 SCHEMA_VERSION 从 4 提到 5（只含本包 additive 变更并显式接受 4）是否与 1207 的“不做完整 Schema v5 迁移”冲突，需要评审确认；替代方案是保持 4 并用 PRAGMA 幂等加列，但会失去明确的版本边界。
- 可信 association 集合：仅 OWNER/MEMBER/COLLABORATOR 视为可处理；CONTRIBUTOR 是否也应能触发工作，还是只作为证据（当前设计为 evidence_only）。
- 多仓/多 source：当前 source 固定 github，复用 SKEIN_GITHUB_REPOS 作为入站 repo 白名单；是否需要一个独立的 SKEIN_GITHUB_WEBHOOK_REPOS（repo→source）支持多团队/多 source。
- 入站 body 上限：沿用 SKEIN_API_BODY_LIMIT=262144，超大 issue/PR 正文会 413 并被 GitHub 记为失败；是否需要独立的 SKEIN_GITHUB_WEBHOOK_BODY_LIMIT（或改用上传上限）。
- 单写者约束：本包在 _active_subscription 遇到多条 active write 时拒绝直投以避免双投；是否要在 Schema 里加“一 Thread 一 active writer”的部分唯一索引（迁移时需按 created_at 保留最新并释放其余）。
- triggers 会长期保存 GitHub 评论文本、actor 与 source_url；1207 未规定保留期/脱敏。是否需要在此包定义保留策略，还是留给运维/后续工作包。

## 风险
- 迁移门禁：migrate 当前只接受 0/3/4（db.py:365-369）；若只把 SCHEMA_VERSION 改成 5 而不把 4 加入接受集合，所有现有 v4 库会在启动时被拒绝。必须同时改接受集合、补 v4 升级测试，并在首次启动前做 SQLite 在线备份。
- payload 重放兼容：_check_replay 只比较 text+payload（triggers.py:104-112）。本包不把新字段塞进公开 API 的 payload，并把比较改为“stored 的键在 incoming 中同值即可”；若未来仍直接扩 payload 形状，旧 external_id 的重投仍可能 409。
- 自评论回声：GitHub webhook 对 Skein 自己的评论/PR 也会投递。仅靠 sender.type=='Bot' 在 PAT（type=User）场景不足；必须配置 SKEIN_GITHUB_BOT_LOGIN，并让回复端写入 <!-- skein-delivery:<id> --> 标记，入站侧同时过滤该标记。
- PR 绑定缺口：历史 dispatches.pr_url 没有 pr_number，且 GitHub 的 pull_request.opened 可能先于 _open_pr 落绑定到达；本包用 store.adopt_legacy_pr 懒回填，但“先到评论后到绑定”的旧 trigger 会留在 owner/repo#PR Thread，不会被搬回来源 Issue；试点从新库/新 PR 开始。
- 单写者：subscriptions 的 PK(thread_id,worker_id) 没有 active 部分唯一索引（db.py:133-143）；本包只在应用层遇到多条 active write 时拒绝直投，仍建议后续迁移清理存量并加部分唯一索引。
- 入站体量与 PII：triggers 无保留期，GitHub 评论正文、actor、source_url 会长期保存；本包只存 payload 子集（不存完整原始 body）以限制敏感数据，但证据需求可能要求更多字段，需评审。
- 限流：webhook 没有 connector key，SKEIN_API_RATE_LIMIT 不适用；签名能防伪造但不能防已泄露 secret 的洪泛。BodyLimit 只限制单体 256KB，建议在反向代理或后续工作包按 repo/source 限流。
- Outbox 至少一次：现有 outbox 没有对外 delivery id，_deliver 只投 {event,ticket}（notify.py:298-300），GitHub comments API 没有幂等键；在回复工作包实现 body marker + 预查重之前，不要把自动 GitHub 评论直接接上，否则超时重试会重复评论。
- GitHub Enterprise/自托管：入站不依赖 forge._REMOTE_RE（它只识别 github.com，forge.py:26-28），repo/URL 全部来自签名 payload 的 repository.full_name/html_url；但 PR 绑定来自控制面配置的 SKEIN_GITHUB_API 与 pr.repo，GHE 需确认 forge 客户端的 URL 也能被 store.adopt_legacy_pr 的 /<repo>/pull/<number> 匹配。
- 文档漂移：zh-CN 的 deployment/console 文档已落后于代码；本包只更新英文文档与两个新键，若计划要求同步中文，需要另排工期或加降级标记。

---

# WP-BIND · 讨论绑定、订阅直通与原地回复

- phase: P1 / size: M

## 目标
在不改动既有 Connector→Ticket→Worker→验证→人工验收主链的前提下，交付 GitHub Issue/PR 评论的签名入站、thread_key↔Ticket 的持久绑定、按工作（ticket）唯一的单写订阅直通，以及带稳定投递 ID 的原讨论幂等回复，为 1207 文档 P1 的并行工作与 §4 最短放行用例提供最小持久状态。

## 现状
基线 origin/develop@4800d96，SQLite schema v4（本 worktree HEAD 2ea6f4e 代码相同）。现有入站统一走 triggers.ingest（services/control/src/skein/triggers.py:115-247）：(source, external_id) 去重，thread_key 缺省为 external_id（triggers.py:56），按 (source, thread_key) 归并 Thread（store.py:31-43）；admission 三档 ignore/record/process 在模型之前确定性执行（admission.py:77-102）。PROCESS 事件若该 Thread 有最新 active write 订阅且 worker 为 idle/busy，则置 delivering 直投（triggers.py:72-82,157-163），否则把文本以 [followup] 追加到活跃 Ticket（triggers.py:164-194）；Ticket 处于 review 且有候选时改为 resume（triggers.py:173-180）。订阅只在 worker.created 时按 ticket.thread_id 建立（channel.py:575-581），release/review/cancel 时置 released（channel.py:1757-1780）。Outbox 与状态变化同事务落库，按 connector 的签名 webhook 投递，5 秒 drain、指数退避、10 次停泊（notify.py:122-250,252-336）。GitHub 目前只有出站 draft PR（forge.py:197-227,358-398）；没有 issue/PR 评论入站、没有 thread↔work 绑定表、没有 outbox 的 GitHub 评论目标、没有稳定 delivery id；同一 Thread 单一写者仅靠应用层“取最新一条”（triggers.py:72-82），DB 的 PK(thread_id, worker_id) 不阻止多写者（db.py:133-143）。迁移只接受 user_version 0/3/4，无加列机制（db.py:358-372）。

## 改动
- **数据模型与加法迁移** — SCHEMA_VERSION 由 4 升到 5（仅试点加法迁移，不是 ADR-0003 的完整 v5）：SCHEMA 增加 thread_bindings、thread_refs 两个表与 subscriptions 的两个部分唯一索引。migrate() 接受 0/3/4/5；current 为 3/4 时先执行 _release_duplicate_writers()：按 ticket_id、再按 thread_id 各保留 rowid 最大的一条 active+write 订阅，其余置 state='released'、released_at=now，并记一条聚合 audit subscription.release_duplicates；随后 executescript(SCHEMA)；再执行 _backfill_thread_bindings()：为每张 tickets 行建 thread_bindings（work_kind='ticket'，status 属 ACTIVE_TICKET_STATES 则为 active，否则 closed；同一 thread 若有多张 active 只保留最新一张为 active，其余 closed 并 audit）；最后 PRAGMA user_version=5。迁移不新增列、不回填 conversation_id；执行前要求备份数据库文件，3→4→5 的旧库原地升级。
  - `services/control/src/skein/db.py`
- **Store：绑定、线程引用与按 ticket 的写者查询** — 新增 upsert_thread_ref(conn, thread_id, *, provider, repo, kind, number, url)（同 thread 已有一致引用则幂等更新，不一致抛 ThreadRefConflict）、bind_thread(conn, thread_id, work_kind, work_id, *, allow_release=False)（同 thread/kind 已有 active 且 work 相同则幂等；不同 work 且 allow_release 则置 closed/released_at 并写 binding.release 审计，否则抛 BindingConflict）、active_thread_binding(conn, thread_id, work_kind='ticket')（join tickets 且 status IN ACTIVE_TICKET_STATES）、threads_for_work()、release_binding()。新增 active_writer_for_ticket(conn, ticket_id)：subscriptions.state='active' AND mode='write' JOIN workers.state IN ('idle','busy')，按 created_at DESC 取一条，作为直投的唯一判据。把 review_followup_pending（store.py:308-327）从 s.thread_id=t.thread_id 改为 s.ticket_id=t.ticket_id AND s.worker_id=t.worker_id，使绑定到 PR 线程的跟进也能阻止 approve。create_ticket 签名不变，绑定由 ingest 与 _open_pr 调用，普通测试路径保持旧行为。
  - `services/control/src/skein/store.py`
- **Trigger 入站：一等字段、持久绑定、证据与 Router 升级** — TriggerIn（triggers.py:25-35）增加 event_type、audience、replies_to_agent、in_reply_to、author_association、in_allowlist: bool|None、record_evidence、reference: dict，全部默认值复现旧行为；replies_to_agent 仍兼容 payload 旧写法（triggers.py:137）。normalize 校验并截断，payload 增加 _skein 命名空间保存原始正文 SHA-256 与上述元数据。_check_replay（triggers.py:104-112）改为比较原始正文 SHA（旧行回退 row.text）、thread_key 与旧公共字段 title/severity/category/labels/links，忽略 connector、_skein 和未来新增键，避免升级后用新请求重放旧 external_id 得到 409。ingest 事务内顺序改为：重查重放→ensure_thread→upsert_thread_ref→active_thread_binding（缺失时用 active_ticket_for_thread 自愈并 bind_thread）→admission.decide（in_allowlist = policy.allowlist AND envelope.in_allowlist，显式值优先）→PROCESS 时先 routing.assess，命中则 state='routed'、reason='router_review'、payload._skein.router_reasons，不直投；否则按事件接受集与 store.active_writer_for_ticket 决定 delivering/follow-up/resume；RECORD 且有绑定时把 ticket_id 设为绑定工作，作为挂在工作记录上的证据。routing.py 提供 assess(envelope, *, work, prior_actors, thread_repo)、redact_secrets(text)（覆盖 ghp_/github_pat_/skein_ct_/snt_/whsec_/sk-/AKIA/PRIVATE KEY 等模式）及控制命令识别（stop/cancel/halt/停/停止/取消/change target/换目标，且只对短文本生效）；疑似密钥先脱敏再入库、写 summary、发 steer，原文哈希留在 _skein.body_sha256。audit trigger.accept 增加 binding_id/event_type/audience/router_reasons/redacted，升级另记 trigger.router_review。admission.Event 增加 record_evidence: bool = False；decide 在最终 IGNORE 前增加 record_evidence AND policy.record_unmentioned → RECORD('external_evidence')，默认 False 保持既有决策矩阵。
  - `services/control/src/skein/triggers.py`
  - `services/control/src/skein/admission.py`
  - `services/control/src/skein/routing.py（新增）`
- **GitHub 签名 webhook 与归一化** — 新模块 github_api.py：verify_signature(secret, body, header) 对原始 body 做 HMAC-SHA256，解析 X-Hub-Signature-256 的 sha256=<hex> 并用 hmac.compare_digest；normalize(event, payload, agent_login, trusted) 只接受 issues.opened、issue_comment.created、pull_request_review_comment.created，生成 source='github'、external_id=issue:{id}|issue_comment:{comment.id}|review_comment:{comment.id}、thread_key='{repo}#{number}'、actor=sender.login、audience='public'、replies_to_agent=True（评论）、author_association、in_allowlist=association∈trusted、event_type、reference={provider:'github',repo,kind,number,url}；mentioned 仅在关联受信且正文含 @{agent_login} 时为 True，防止外部用户靠 @ 获得 PROCESS；过滤 sender.type='Bot'、sender/comment user login 等于 agent_login、正文含 '<!-- skein-delivery:' 的评论；edited/deleted/其他事件返回 ignored。install(app, conn, hub, replier, secret, ...) 注册 POST /api/github/webhook：无 secret 返回 404 webhook_disabled（旧行为），验签失败 401，按来源 IP 限速，triggers.ingest 后对新建 Ticket 调 replier.enqueue('ticket.received')，再 hub.deliver；created 202、replay 200、conflict 409、retryable 503；审计 github.webhook。api.create_app 增加 github_webhook_secret/github_agent_login/github_trusted_associations/github_webhook_rate_limit/github_reply/github_reply_max_per_thread 参数并调用 install；为 /api/github 增加 BodyLimit（复用 api_body_limit），AuthMiddleware 对该前缀不做 principal 解析（非 /internal）。__main__.build 传入 cfg 值；仅在 SKEIN_GITHUB_TOKEN 配置时构建 GitHubCommentChannel，未配置时只入站不回复并 warning。
  - `services/control/src/skein/github_api.py（新增）`
  - `services/control/src/skein/api.py`
  - `services/control/src/skein/config.py`
  - `services/control/src/skein/__main__.py`
- **单写者订阅与按 ticket 直通** — _on_worker_created（channel.py:542-582）把订阅激活放进 BEGIN IMMEDIATE 事务：先 UPDATE subscriptions SET state='released', released_at=? WHERE state='active' AND mode='write' AND (ticket_id=? OR (thread_id=? AND worker_id<>?))，释放同一 ticket 或同一 thread 上的其他写者并记 subscription.release（reason='superseded'），再执行原来的 UPSERT；DB 的 idx_subscriptions_one_writer_ticket 与 idx_subscriptions_one_writer_thread 兜底。triggers 不再使用线程级 _active_subscription(thread_id)，改为 store.active_writer_for_ticket(binding.work_id)；若订阅的 ticket_id 与绑定工作不一致，释放该陈旧订阅并走 follow-up。channel._eligible_steer_dispatch（channel.py:1435-1468）去掉 s.thread_id=t.thread_id 与 tr.thread_id=t.thread_id 条件，改为 tr.ticket_id=d.ticket_id、s.ticket_id=d.ticket_id、s.worker_id=w.id、s.mode='write'、s.state='active'；这样绑定到 PR 线程的 trigger 可直接投给持有该 Ticket 写订阅的 Worker。_send_steer、_resume_steers、fallback_followup、resume_ticket 语义不变。
  - `services/control/src/skein/channel.py`
  - `services/control/src/skein/triggers.py`
  - `services/control/src/skein/store.py`
  - `services/control/src/skein/db.py`
- **PR→Thread 绑定与原讨论回复** — forge.PullRequest（forge.py:53-58）增加 repo 字段；PullRequestService.open_for（forge.py:358-398）返回前填入 repo（GitHubClient.create/find_open 的单测对象保持不变）；GitHubClient 增加 list_comments(repo, number, limit=100)（GET /repos/{repo}/issues/{number}/comments）与 create_comment(repo, number, body)（POST 同端点，PR 会话评论使用同一 issues 端点）。channel._open_pr（channel.py:931-1002）在真实 PR 带 number/repo 时，于记录 pr_url 的同一事务内 ensure_thread('github', '{repo}#{number}')、upsert_thread_ref(kind='pull_request')、bind_thread(ticket_id, allow_release=False)（冲突记 binding.conflict 审计且不抢占），随后 replier.enqueue('pr.opened')；无 number/repo 的测试 fake 跳过绑定，保持旧行为。channel._notify_candidate（channel.py:876-887）在 previous_head_sha 非空时 enqueue 'candidate.ready'；api.review_ticket（api.py:580-610）成功后 enqueue 'review.approved' 或 'review.rejected'；github_api 新建 Ticket 后 enqueue 'ticket.received'。新模块 replies.py：ReplyService.target_for_ticket(ticket_id, prefer='origin'|'latest') 从 tickets.thread_id 的 thread_refs 或最近的 GitHub 绑定线程解析 {kind:'github_comment', provider, repo, number, thread_id}；enqueue() 生成 dedup_key='github:{thread_id}:{event}:{suffix}'、audience 与公开文本（只含 code/title/public_status/PR URL/短 SHA/节点验证结论，不含 summary、log_tail、dispatch/worker id），按 dedup_key 前缀和 created_at 统计同一 Thread 24h 回复数，超过上限写 reply.suppressed 审计且不入队。GitHubCommentChannel.deliver(target, text, delivery_id) 先 list_comments 搜 '<!-- skein-delivery:{delivery_id} -->'，命中则返回旧 comment id（未知结果对账），否则 create_comment；创建异常后再查一次 marker，命中视为成功，未命中抛给现有退避重试。notify.py 增加 OUTBOX_KIND_REPLY='conversation.reply'；Notifier 构造函数增加 reply_channels；新增 queue_reply(target, text, dedup_key, audience)（INSERT OR IGNORE，不依赖 connector target）；_deliver（notify.py:276-336）先看 payload.target，按 kind 选 channel，未知 kind 结算 done(no_reply_channel)，旧的 connector 路径不变；所有投递 body 增加顶层 delivery_id=outbox.id；新增 retry(delivery_id) 只把 failed 行重置为 pending/attempts=0/next_attempt_at=now 并审计 outbox.retry。稳定投递标识 = outbox.id；GitHub 用 HTML marker，webhook body 用 delivery_id 字段；UNIQUE(kind,dedup_key) 保证同一事件只入队一次，marker 预查重保证重启/超时重试不重复评论。
  - `services/control/src/skein/forge.py`
  - `services/control/src/skein/channel.py`
  - `services/control/src/skein/replies.py（新增）`
  - `services/control/src/skein/notify.py`
  - `services/control/src/skein/api.py`
- **内部 API 与控制台投影** — ui_api.ticket_detail/_read_ticket_detail 与 get_thread（ui_api.py:258-290,438-462）增加 bindings（thread_bindings 按 thread/work 查询）与 external_refs（thread_refs）；新增 GET /internal/bindings?thread_id=&work_kind=&work_id=（READ）。api.py 新增 POST /internal/bindings（TICKET_OPERATE；body thread_id/work_kind/work_id/replace，冲突 409 binding_conflict，审计 binding.create）、DELETE /internal/bindings/{binding_id}（TICKET_OPERATE；审计 binding.release）、GET /internal/router/inbox（READ；返回 state='routed' AND reason='router_review' 的 trigger 及 _skein.router_reasons）、POST /internal/outbox/{delivery_id}/retry（TICKET_OPERATE）。access.py 矩阵不变：绑定管理复用 READ/TICKET_OPERATE，避免把资源级授权维度夹带进本包；后续需要 binding.manage 时再单独扩展并补 test_access。
  - `services/control/src/skein/ui_api.py`
  - `services/control/src/skein/api.py`
- **文档与配置** — .env.example 的 GitHub 段（.env.example:97-111）与 docs/configuration.md 的 Repositories 表（docs/configuration.md:84-93）增加 6 个键，并在 docs/connectors.md 的回调契约（docs/connectors.md:93-113）与 Thread/follow-up 段（docs/connectors.md:154-164）补充 delivery_id、GitHub webhook、thread_key=owner/repo#number、audience 与单写者；docs/deployment-profiles/github-only.md:3-5 去掉 roadmap 措辞并写明 webhook/回复配置；docs/status.md:24,33 增加绑定、GitHub 入站与原讨论回复行；docs/architecture.md 的触发/订阅说明补充“订阅按 ticket 路由、thread 仍是绑定键”。
  - `.env.example`
  - `docs/configuration.md`
  - `docs/connectors.md`
  - `docs/deployment-profiles/github-only.md`
  - `docs/status.md`
  - `docs/architecture.md`

## Schema
- `thread_bindings` [新增表 + 两个索引] — id TEXT PRIMARY KEY；thread_id TEXT NOT NULL REFERENCES threads(id)；work_kind TEXT NOT NULL DEFAULT 'ticket'（预留 review/incident）；work_id TEXT NOT NULL；state TEXT NOT NULL DEFAULT 'active'（active/closed）；created_at/updated_at REAL NOT NULL；released_at REAL。约束：UNIQUE(thread_id, work_kind, work_id)；部分唯一索引 CREATE UNIQUE INDEX idx_thread_bindings_one_active ON thread_bindings(thread_id, work_kind) WHERE state='active'；普通索引 (work_kind, work_id, state)。回填：migrate 从 tickets 建行，active 状态按 ACTIVE_TICKET_STATES；同一 thread 只保留最新一张 active，其余 closed 并审计；历史 ticket 全部保留可查询。
- `thread_refs` [新增表] — thread_id TEXT PRIMARY KEY REFERENCES threads(id)；provider TEXT NOT NULL（当前 'github'）；repo TEXT NOT NULL（owner/repo）；kind TEXT NOT NULL（issue/pull_request）；number INTEGER NOT NULL；url TEXT NOT NULL DEFAULT ''；created_at/updated_at REAL NOT NULL。约束：UNIQUE(provider, repo, kind, number)。不自动回填历史 PR（旧库没有可信 repo 映射，URL 解析会依赖部署域名）；旧 PR 通过 POST /internal/bindings 手工补绑，首次 GitHub webhook 或 _open_pr 懒创建。
- `subscriptions` [新增两个部分唯一索引 + 迁移去重] — CREATE UNIQUE INDEX idx_subscriptions_one_writer_thread ON subscriptions(thread_id) WHERE state='active' AND mode='write'；CREATE UNIQUE INDEX idx_subscriptions_one_writer_ticket ON subscriptions(ticket_id) WHERE state='active' AND mode='write'。迁移 4→5 前必须先释放重复行（按 ticket_id、再按 thread_id 各保留 rowid 最大的一条），否则 CREATE UNIQUE INDEX 失败；释放写 subscription.release_duplicates 审计。服务层 _on_worker_created 在插入前同样释放旧写者，索引作为兜底。列结构不变。
- `db.migrate / user_version` [SCHEMA_VERSION 4→5，接受 0/3/4/5] — migrate()（db.py:358-372）把 4 加入接受集合；4→5 为纯加法：先 _release_duplicate_writers，再 executescript(SCHEMA) 建新表/索引，再 _backfill_thread_bindings，最后 user_version=5。不新增列，不做 ADR-0003 的 conversations/conversation_messages/memory_blocks/sandboxes，不回填 conversation_id；triggers 的新元数据放在 payload._skein，outbox 的目标放在 payload.target，因此二者无 DDL。上线前备份 SQLite 文件；若部署要求保留 v4 版本号，可改为同一版本内的幂等迁移，但需保留去重前置步骤。

## API
- `POST /api/github/webhook` — 新增公开入口（非 connector key）：X-Hub-Signature-256 对原始 body 做 HMAC-SHA256 校验；接受 issues.opened、issue_comment.created、pull_request_review_comment.created，归一化为 source=github 的 Trigger 并复用 ingest/deliver。secret 为空返回 404 webhook_disabled；验签失败 401；created 202、replay 200、conflict 409、retryable 503。
- `POST /api/v1/triggers` — 扩展可选字段 event_type、audience、replies_to_agent、in_reply_to（默认空/false，响应与旧行为不变）；不接受 author_association/in_allowlist/reference，这些只允许第一方 GitHub 适配器设置。
- `GET /internal/bindings` — 查询 thread↔work 绑定，支持 thread_id、work_kind、work_id 过滤；require(READ)。
- `POST /internal/bindings` — 手工创建/替换绑定，body 含 thread_id、work_kind='ticket'、work_id、replace；require(TICKET_OPERATE)；同 thread 已有其他 active 绑定且 replace=false 返回 409 binding_conflict；审计 binding.create。
- `DELETE /internal/bindings/{binding_id}` — 解除绑定（置 closed/released_at）；require(TICKET_OPERATE)；审计 binding.release；不存在 404。
- `GET /internal/router/inbox` — 列出 state=routed 且 reason=router_review 的 Trigger（含 _skein.router_reasons），供 Router/控制台查看需要判断的新参与者、跨仓库、疑似密钥、停/换目标事件；require(READ)。
- `POST /internal/outbox/{delivery_id}/retry` — 把 failed 的 outbox 行重置为 pending、attempts=0、next_attempt_at=now 并审计 outbox.retry；require(TICKET_OPERATE)；done 或不存在返回 404/409。
- `GET /internal/threads/{thread_id}` — 已有路由，扩展返回 bindings 与 external_refs；require(READ)。
- `GET /internal/tickets/{ticket_id}` — 已有路由，扩展返回 bindings、external_refs；triggers 已按 ticket_id 返回，因此绑定到 PR 线程的证据评论会出现在 ticket 详情；require(READ)。

## 配置
- `SKEIN_GITHUB_WEBHOOK_SECRET` = `` — GitHub webhook 的 HMAC 密钥（X-Hub-Signature-256）。空值 = 端点返回 404，完全保持旧行为；非空才启用 Issue/PR 评论入站。
- `SKEIN_GITHUB_AGENT_LOGIN` = `` — Skein 自己在 GitHub 上的 bot login。用于过滤自身评论与识别 @mention；空值只按 sender.type=Bot 和 skein-delivery marker 过滤，不解析 mention。
- `SKEIN_GITHUB_TRUSTED_ASSOCIATIONS` = `OWNER,MEMBER,COLLABORATOR` — GitHub author_association 白名单，决定评论是否进入 in_allowlist；空值表示所有评论只作证据，不直接处理。仅在 webhook 启用后生效。
- `SKEIN_GITHUB_WEBHOOK_RATE_LIMIT` = `600` — 每来源 IP 每分钟允许的 webhook 请求数；超限 429。复用进程内 RateLimiter（ratelimit.py:18-42），重启清零。
- `SKEIN_GITHUB_REPLY` = `0` — 是否把 ticket.received/pr.opened/candidate.ready/review.decided 回复到原 GitHub 讨论。默认 0 精确复现旧行为（不出站评论）；试点部署设为 1。
- `SKEIN_GITHUB_REPLY_MAX_PER_THREAD_PER_DAY` = `20` — 同一 GitHub Thread 24 小时内自动回复上限；0 = 不限制。超限只写 reply.suppressed 审计、不入队，防止 echo loop 与刷屏。

## 控制台

## 测试
- services/control/tests/test_db.py::test_v4_database_gains_bindings_and_single_writer_indexes — 构造 v4 库（删新表/索引、user_version=4，插入重复 active 订阅），migrate 后 user_version==5；thread_bindings/thread_refs 存在；每个 ticket/thread 只剩一条 active write 订阅；每张 ticket 有 binding；audit 有 subscription.release_duplicates。
- services/control/tests/test_db.py::test_subscriptions_reject_a_second_active_writer — 同一 ticket 或同一 thread 插入第二条 active+write 订阅抛 sqlite3.IntegrityError；把第一条置 released 后可插入；observe 模式不受索引限制。
- services/control/tests/test_triggers.py::test_new_ticket_is_bound_and_followup_reuses_the_binding — 首次 ingest 后 thread_bindings 有 active 行指向 ticket；第二次同 thread_key ingest 的 ticket_id 相同且不新建 ticket；audit trigger.accept 含 binding_id。
- services/control/tests/test_triggers.py::test_closed_binding_starts_new_work_on_the_same_thread — 把 ticket 迁到 done 后同 thread 新 trigger 新建 ticket；旧 binding 变 closed，新 binding active；不会把 done ticket 复活。
- services/control/tests/test_triggers.py::test_direct_through_uses_the_ticket_writer_from_a_bound_pr_thread — ticket 原始 thread 为 issue，另行绑定 PR thread；worker 持有 ticket 级 active write 订阅；event_type=issue_comment.created、thread_key 为 PR 的 trigger 得到 delivering、worker_id 正确；_eligible_steer_dispatch 接受该 trigger 并发出一帧 worker.steer。
- services/control/tests/test_triggers.py::test_untrusted_comment_is_recorded_as_evidence_on_the_bound_ticket — in_allowlist=False、replies_to_agent=True、record_evidence=True 的评论 state=recorded、reason=external_evidence、ticket_id 为绑定 ticket、不产生 delivering/steer；ticket detail 的 triggers 能看到该行；公开文本未进入 worker。
- services/control/tests/test_triggers.py::test_router_review_for_new_participant_cross_repo_secret_and_stop — parameterized：未知参与者、reference.repo 与 thread_refs.repo 不一致、正文含 ghp_ 样式密钥、短文本 'stop'/'换目标' 均 state=routed、reason=router_review，payload._skein.router_reasons 含对应原因；密钥已替换为 [redacted]；没有 worker.steer 帧；audit trigger.router_review 存在。
- services/control/tests/test_triggers.py::test_replay_tolerates_the_new_metadata_namespace — 先以旧式 payload 写入 trigger（无 _skein），再用带 event_type/audience/replies_to_agent 的同 external_id 重放返回 created=False；改变 text 或 thread_key 仍抛 TriggerConflict（public API 409）。
- services/control/tests/test_admission.py::test_untrusted_public_comment_can_be_recorded_as_evidence — Event(record_evidence=True, in_allowlist=False) 在 record_unmentioned=True 时得到 RECORD('external_evidence')；默认 Event(record_evidence=False) 的陌生人仍为 IGNORE('not_allowlisted')，旧矩阵不变。
- services/control/tests/test_github_webhook.py::test_every_route_requires_a_valid_signature — 缺 X-Hub-Signature-256 或错误签名返回 401 且不写 trigger；正确签名（对原始 body HMAC）返回 2xx；SKEIN_GITHUB_WEBHOOK_SECRET 为空返回 404 webhook_disabled。
- services/control/tests/test_github_webhook.py::test_issue_comment_creates_a_ticket_bound_to_the_issue_thread — 受信 author_association 的 issue_comment.created 建 ticket：source=github、thread_key='owner/repo#123'、thread_refs(kind=issue) 存在、binding active、payload._skein.event_type 正确；非受信评论只记录 evidence、不建 ticket；bot/自身 login/skein-delivery marker/edited 事件返回 ignored 且不写 trigger。
- services/control/tests/test_github_webhook.py::test_duplicate_delivery_is_one_trigger_and_one_steer — 同一 issue_comment.created payload 投递两次：第二次 200 created=False，trigger 行数=1，FakeWS 的 worker.steer 帧=1；同一 comment id 改正文返回 409 trigger_conflict。
- services/control/tests/test_notify.py::test_reply_carries_a_stable_delivery_id_and_public_text — queue_reply 后 body.delivery_id == outbox.id；同一 dedup_key 第二次入队不新增行；公开文本仅含 code/status/PR URL/短 SHA，不含 summary、log_tail、dispatch_id、worker_id；GitHub marker 出现在正文末尾。
- services/control/tests/test_notify.py::test_github_reply_marker_prevents_a_duplicate_after_an_unknown_result — 第一次 create_comment 成功但随后抛超时；flush 重试时 list_comments 找到 marker，直接结算 done 且 create 次数仍为 1；outbox.attempts 按现有 5s*2^n 退避推进；最终 state=done。
- services/control/tests/test_notify.py::test_failed_reply_can_be_explicitly_retried — 连续 10 次失败后 state=failed；POST /internal/outbox/{id}/retry（或 Notifier.retry）把行重置为 pending/attempts=0；下一次 flush 发送并 done；done 行 retry 返回 409/404。
- services/control/tests/test_channel.py::test_opening_a_pr_binds_the_pr_thread_to_the_ticket — PullRequest(number=12, repo='o/r') 打开后：threads 有 github/o/r#12，thread_refs(kind=pull_request,number=12) 存在，thread_bindings 指向 ticket；replier.enqueue('pr.opened') 被调用一次；旧式 SimpleNamespace（无 number/repo）仍只记录 pr_url 不报错。
- services/control/tests/test_api.py::test_binding_endpoints_require_ticket_operate — GET /internal/bindings member=200；POST/DELETE member=403、admin=200；同 thread 已有 active 绑定到其他 ticket 且 replace=false 返回 409 binding_conflict；replace=true 关闭旧行并新建；审计存在。
- services/control/tests/test_api.py::test_review_followup_on_a_bound_pr_thread_blocks_approval — ticket 在 review，trigger 的 thread_id 是绑定的 PR thread、ticket_id/worker_id 匹配、订阅在原始 thread；approve 返回 409 followup_pending，reject 仍 200（review_followup_pending 改为按 ticket/worker 后的行为）。
- services/control/tests/test_ui_api.py::test_ticket_and_thread_detail_include_bindings_and_refs — ticket detail 与 thread detail 返回 bindings（含 work_kind/work_id/state）和 external_refs（provider/repo/kind/number）；原有 triggers/workers/receipt/review 字段不缺失。
- services/control/tests/test_config.py::test_github_webhook_and_reply_defaults_are_off — 零配置下 webhook secret=''、reply=False、trusted=(OWNER,MEMBER,COLLABORATOR)、rate=600、max=20；显式设置可覆盖；空/非法值回退默认且不复现旧行为之外的效果。

## 验收
- 两项工作可同时推进且不串线：一路沿用现有 Router 派工（staged→assigned→running），另一路在已绑定 Thread 上经工作级 write 订阅直投；不同 ticket 的订阅与绑定互不影响，第二个 Worker 出现时旧写者被释放并由唯一索引兜底（对应 1207 文档 §3 P1 第 1 句）。
- 原 PR 的授权评论命中持久绑定并不新建 Ticket：ingest 先落 trigger 与 binding 再联系 Worker；有订阅时 state=delivering 且只发一帧 worker.steer，无订阅时同 Thread 的 active ticket 进入 [followup]；Ticket 在 review 且有 current_candidate.head_sha 时进入 resume（reason=resume_requested）。
- 释放原 Worker 后，同一 PR/Issue 的新评论仍解析到同一 ticket_id 并从当前候选 head_sha/branch 续办，binding 保留、Ticket 身份不变；候选可取性校验沿用现有续办链（本包不改节点 checkout）。
- 重复事件只生效一次：同一 GitHub delivery/comment id 重放返回 created=False，不新增 trigger、不重复 steer；同一条回复因 outbox UNIQUE(kind,dedup_key) 只入队一次，GitHub marker 预查重保证崩溃/超时重试后最多一条评论（对应 1207 §4 最短放行用例“重放同一评论只新增一次执行和一次交付”）。
- 结果回到原讨论且按受众过滤：ticket.received、pr.opened、candidate.ready（A→B）、review.approved/rejected 各产生至多一条 GitHub 评论；公开文本只含 ticket code、状态、PR URL、短 SHA 与节点验证结论，不包含 summary、log_tail、dispatch/worker id 或内部证据；超出同一 Thread 每日上限时抑制并留审计。
- 模型不可用时（SKEIN_ROUTER=off、无 SKEIN_LLM_BASE/KEY）：webhook 入站、admission、直投、approve/reject、cancel、手工绑定/解绑仍可执行；新参与者、跨仓库、疑似密钥、停/换目标只会落 state=routed/reason=router_review 并在 /internal/router/inbox 可见，不自动更改任务范围或执行特权动作（对应 1207 §3 P1 最后一句）。
- 旧路径回归为零：现有 test_triggers.py、test_public_api.py、test_admission.py、test_notify.py、test_channel.py、test_candidate_continuity.py、test_review_workflow.py 全部保持通过；connector 回调只新增 delivery_id 字段；v4 旧库可原地迁移到 v5，旧 Ticket/Thread/订阅历史保留，旧候选批准行为不变。

## 依赖
- 无

## 开放问题
- thread_key 格式需要拍板：1207 文档与本次工作包写 owner/repo#<number>，而 docs/zh-CN/迭代计划-20261203.md:64 写 owner/repo#<issue|pr>:<number>。建议采用 owner/repo#<number>（GitHub issue/PR 共用编号空间，kind 由 thread_refs 记录），请确认。
- 受信关联集合与“新参与者”边界：默认 OWNER/MEMBER/COLLABORATOR；本计划把未见过的 actor 在 PROCESS 事件上升级 router_review，这意味着另一位维护者第一次在原 PR 追改不会直投。是否接受，还是只对非受信新参与者升级？
- 原讨论回复的范围与开关：本计划默认 SKEIN_GITHUB_REPLY=0，试点显式开启；只回复 received/pr.opened/candidate.ready/review.decided 四类，同 Thread 每日上限 20。是否还要回复 ticket.working/failed，或合并为更少的消息？
- GitHub 出站权限：现有 SKEIN_GITHUB_TOKEN 只要求 Contents:Read + Pull requests:Read/Write；Issue/PR 会话评论需要 Issues:Write（或 GitHub App installation token）。试点用扩权 PAT 还是直接引入 GitHub App？
- Schema 版本命名：本计划把 SCHEMA_VERSION 从 4 升到 5，但只加两张表与索引，明确不做 ADR-0003 的完整 v5。评审是否接受“5”这个编号，还是要求保持 4 并在启动时幂等迁移？无论哪种，上线前都需备份 SQLite 文件。
- 绑定管理的权限：本计划复用 READ/TICKET_OPERATE，不新增 access.py 权限；若要求“查看决定/管理绑定”按资源授权，需要另开工作包扩展 access.py 的主体+动作+资源维度。

## 风险
- 迁移去重会释放历史重复 active 订阅：必须按 ticket_id、thread_id 各保留最新一条并写审计；如果线上确实有双写者，释放后其后续跟进会改走 follow-up/resume，需在演练环境验证并先备份数据库。
- _check_replay 的语义收紧（新增 thread_key/正文 SHA 比较）会让过去被静默接受的“同 external_id 不同 thread_key”重试变成 409；这是有意的绑定正确性修复，但需在发布说明中标注，并用旧 payload 回放测试确认常规重试仍为 200。
- GitHub comments API 没有幂等键，marker + 预查重仍存在极小竞态（两条 drain 或多进程同时投递）；现有 _flush_lock 只保证单进程，控制面必须保持单写者。若未来多进程，需把 outbox 领取改成数据库 CAS 并提供外部对账。
- 回复入队发生在业务状态提交之后（review/dispatch 事务之外），进程在两步之间崩溃会丢一条评论；UNIQUE(dedup_key) 只保证不重复、不保证不丢。若验收要求“每条结果必有一条回复”，需把入队并入 apply_review/_commit_result 的同一事务或增加启动补偿扫描。
- _open_pr 绑定 PR 线程与“PR 打开后立刻有评论”存在竞态：评论可能先建成另一张 ticket。计划在绑定冲突时只记 binding.conflict 不抢占；需要在试点观察并决定是否引入短期合并/人工重绑流程。
- GitHub payload 变体（issue vs PR 的 issue_comment、review comment 的 in_reply_to、Enterprise 域名、私有仓可见性）容易归一化错误；必须用离线固定 fixtures 覆盖，且不得硬编码 github.com，API 基址沿用 SKEIN_GITHUB_API。
- 密钥脱敏是正则近似：可能漏掉自定义格式或误伤正常文本；建议把命中原因写入审计并保留原文哈希（不保留原文），上线前用真实样本回放，必要时增加配置化模式。
- 新增的两个 subscriptions 部分唯一索引可能在存量数据上创建失败或释放错误写者；迁移顺序（先去重再建索引）不可颠倒，且需覆盖 v3/v4 两种旧库的测试。
- 本包不校验远端 PR HEAD 与 candidate.head_sha 的绑定（属验收工作包），也不解决换节点时候选对象的可取性；本包的 acceptance 只保证绑定与续办入口不丢，最终 §4 的“PR HEAD、独立验证和审批指向 B”需与相邻工作包联调。

---

# WP-ROUTER · Router 契约、决策审计与模型降级

- phase: P1 / size: M

## 目标
在不引入 Conversation、不做完整 Schema v5 的前提下，为 Router 增加可校验、可重放、可降级的 RoutingDecision 账本与确定性 ingress/egress 契约，同时保留 Ticket→Worker→验证→人工验收旧闭环。

## 现状
代码基线为 origin/develop@4800d96，本 worktree HEAD 2ea6f4e 仅少 4800d96 的 docs-only commit，SQLite schema v4。Router 在 services/control/src/skein/router.py 一个类里混合了 chat、模型调用与动作执行：chat 先写 router_messages 再拼 system+state+最近 20 条历史（router.py:76-92），不经过 triggers.ingest，没有幂等键，也没有 channel/audience 字段；模型只认 create_ticket/dispatch/cancel/inspect 四个工具（router.py:33-41），执行前只校验 ticket 是否存在（router.py:173-224），而 hub 的 no_node/not_staged/already_dispatched 结果不带 error 键，model tick 仍把它们计入 dispatched 与 tool_calls（router.py:467-471）。决策只留在 router_turns.tool_calls 的事后 JSON，trigger_ids 恒为 []，代码从不写 running 行，因此 db.py:215-216 的 idx_router_one_running 形同虚设（router.py:526-561）。rules tick 要求 available_repo_targets() 恰好 1 个，否则整轮静默（router.py:328-330）；预算过滤发生在 SQL LIMIT 之后（router.py:336-353）。model 模式无网关时静默回落 rules（router.py:323-325），rules 模式下 chat 仍会调用模型（router.py:89-92），与 .env.example:116-120 和 docs/configuration.md:99 的「model 才让 chat 选动作」不一致。持久化仍是 router_sessions/router_messages/router_turns（db.py:182-216），SCHEMA_VERSION=4（db.py:18），migrate 只接受 0/3/4（db.py:358-372）。权限集中在 access.py:28-48、路由用 require(...)（api.py:197-210）；Console 固定 primary 会话（services/console/src/views/AgentView.vue:27），READ 成员即可读整段对话（api.py:441-448）。C:/Users/ASUS/Desktop/SSE-Agent/skein/docs/super-agent/REVIEW-BRIEF.md:710 与 889 要求冻结 RoutingDecision 契约并补 routing_decisions；同文件 533-534、538-543 给出 answer/route/compose/create/dispatch/ask_human/ignore 与确定性 egress 的目标。C:/Users/ASUS/Desktop/SSE-Agent/skein/docs/zh-CN/architecture-mvp-20261207.zh-CN.md:91 的 P1 验收要求重复事件只生效一次、模型不可用时明确操作仍可执行、依赖判断的事项可见。

## 改动
- **Schema v5-min：routing_decisions** — SCHEMA_VERSION 由 4 升到 5（db.py:18）。在 router_turns（db.py:200-216）与 outbox（db.py:218）之间新增 routing_decisions 表：id、turn_id、scope(chat|trigger|tick)、session_id、trigger_id、thread_id、ticket_id、dispatch_id、source、actor、audience、mode(rules|model|command|degraded)、action(answer|create|dispatch|cancel|ask_human|ignore)、args、reason、confidence、input_digest、input_excerpt<=500、refs、state(proposed|validated|executed|rejected|pending_human|failed)、validation_error、result、model、replay_key、created_at、validated_at、finished_at。新增 5 个索引（session/ticket/trigger/state + replay_key 部分唯一）。migrate()（db.py:358-372）接受 4：v4→v5 只执行 CREATE TABLE/INDEX IF NOT EXISTS，不改既有表、不 ALTER、不回填；旧二进制只接受 0/3/4，升级前必须备份，回滚只能恢复备份。
  - `services/control/src/skein/db.py`
- **新增 routing.py 决策契约模块** — 定义 Decision/Policy 数据类与 ACTIONS=(answer,create,dispatch,cancel,ask_human,ignore)、RESERVED=(route,compose)。函数：digest(payload)、excerpt(text,500)、record(conn,decision)->(decision,created)（replay_key 冲突返回既有行）、validate(conn,decision,principal,policy,*,targets)（动作白名单/principal.allows(...)/audience/置信度/引用解析/ticket 状态/active dispatch/repo target/same_source/watchdog/batch 限制）、complete(conn,id,state,validation_error,result,ticket_id,dispatch_id,thread_id)、by_id/list_decisions/for_trigger/find_chat_turn、pending(conn,limit)（pending_human + failed(model_unavailable|stalled)，oldest first）、replay(conn,id,principal,policy,*,targets)（只读重校验）、reconcile(conn,turn_stale_s,decision_stale_s)、record_egress(conn,decision,text,audience)（outbox kind=router.reply，dedup_key=decision:<id>，payload 带稳定 delivery_id）、parse_command(message)、render_status/render_ticket/render_pending。权限判断只调用 principal.allows(...)（委托 access.py）；模块不直接读写 tickets/dispatches，不引入 Conversation。
  - `services/control/src/skein/routing.py（新增）`
- **Router chat：确定性 ingress、决策执行与 egress** — 改造 chat（router.py:76-171）：先按 client_message_id 查 routing.find_chat_turn，命中终态直接返回已存 reply/actions（replayed=true）；否则 routing.begin_turn 写 router_turns(state='running')，利用 db.py:215-216 的部分唯一索引拒绝同 session 并发（TurnBusy→409）。_save（router.py:511-516）补 turn_id（必要时 trigger_id）；system prompt（router.py:26-41）增加 action/confidence/reason 与 ask_human/ignore；模型 actions 逐个映射为 Decision，先 record 再 validate 再执行，最后 complete；_execute（router.py:173-224）改为按 Decision 执行，dispatch 仅在 result.ok 时 executed，否则 rejected 并写 reason（no_node/not_staged/already_dispatched/repo_target_required 等）；create 的 external_id 固定为 chat:<decision.id>、thread_key 缺省 chat:<decision.id[:8]>，重试不再重复建单；inspect 映射 answer 并保留 inspect tool 名以兼容 Console；审计 actor 改为 router:<mode>，detail 带 decision_id/action/state；回答写 routing.record_egress。ModelError 记 router_turns failed + decision(state='failed',validation_error='model_unavailable')，reply 保持固定文案。_state_context（router.py:563-594）去掉 node.host，避免把内部 hostname 送网关。
  - `services/control/src/skein/router.py`
- **Router 主动 tick：决策化、失败可见、规则预算修复** — run_forever（router.py:301-310）使用 SKEIN_ROUTER_TICK_INTERVAL，并在 model 无网关时只记一次 router.degraded 告警；tick（router.py:312-325）仅在 _model_ready() 时走 _model_tick，否则 _rules_tick。_rules_tick（router.py:327-372）：先按 source 计算 _dispatched_today 并把超预算 source 排除在 SQL LIMIT 之前；targets 为 0 或 >1 且存在 staged 时，写一条去重的 ask_human pending 决策（reason=no_online_target|repo_target_ambiguous，result.targets），targets 恢复为 1 时 routing.supersede 清理；每张 ticket 一条 dispatch Decision（mode=rules，replay_key=tick:rules:<ticket>:<updated_at>:<5min bucket>），仅 hub ok=True 才计入 dispatched。_model_tick（router.py:374-499）：每次模型动作一条 Decision，confidence 低于阈值转 pending_human；拒绝 batch 外的 ticket（ticket_not_in_batch）；hub 拒绝不计数；ModelError 写一条去重的 pending_human（reason=model_unavailable，replay_key 基于 staged ids digest）。两 tick 都用 routing.begin_turn/finish_turn 记录 batch_size/tool_calls/trigger_ids/latency。
  - `services/control/src/skein/router.py`
- **模型降级与确定性命令** — state()（router.py:244-259）增加 effective_mode(off|rules|model|model_degraded)、degraded_reason(no_model_gateway)、last_model_error({message<=200,at})、pending_decisions。语义 Router 不可用（off、rules、model 无网关）时，chat 走确定性路径：/status、/pending、/ticket <ref>、/dispatch <ref> [target]、/cancel <ref>、/help；非斜杠消息仍返回状态摘要（routing.render_status）。命令按 principal.allows(TICKET_OPERATE/TICKET_FILE) 复核，不改变 access.py 的唯一权限源。rules 模式 chat 不再调用模型，修正 .env.example:116-120 与 docs/configuration.md:99 的契约漂移；有网关的 rules 部署如依赖旧行为需在评审中确认。
  - `services/control/src/skein/router.py`
- **HTTP 契约** — api.py：RouterChatIn（api.py:101-103）增加 client_message_id（pattern ^[A-Za-z0-9._:-]{0,128}$）；router_chat（api.py:433-439）传入并把 TurnBusy 映射为 409 turn_in_progress。create_app（api.py:127-149）增加 router_max_batch/router_tick_interval/router_model_tick_interval/router_min_confidence/router_decision_stale_s 并传给 Router（api.py:189-196）；启动钩子（api.py:640-644）与 start_recovery 调用 routing.reconcile。routing_api.py 新增 create_routing_router(conn, router, require)：POST /internal/router/decide（TRIGGER_INGEST，body {trigger_id}，只允许 answer/ask_human/ignore，重复 trigger 返回既有决策）、GET /internal/routing/decisions、/decisions/{id}、/decisions/{id}/replay、/pending（均 ROUTER_CHAT,human=True）。__main__.py:104-112 透传新 cfg。
  - `services/control/src/skein/api.py`
  - `services/control/src/skein/routing_api.py（新增）`
- **配置** — Config 字段（config.py:62-68）新增 router_max_batch=8、router_tick_interval=2.0、router_model_tick_interval=30.0、router_min_confidence=0.0、router_decision_stale_s=600.0；from_env（config.py:166-168 附近与 258-267）解析并校验（batch 1..32、interval>0、confidence 0..1、stale>0），非法值 ValueError 指名键。默认值逐项复现旧硬编码：max_batch=8（router.py:60）、tick=2s（router.py:310）、model tick=30s（router.py:43）、confidence=0（旧行为不校验）。五个键写入 .env.example:119-125 区域与 docs/configuration.md:99-104 Router 表；__main__.py:104-112 透传；139-142 的日志改为如实描述 model 无网关时 rules tick 回落与确定性 chat。
  - `services/control/src/skein/config.py`
  - `services/control/src/skein/__main__.py`
  - `.env.example`
  - `docs/configuration.md`
- **可观测性** — summary()（summary.py:12-37）增加 routing={total,by_state,pending}；metrics.render 的 gauge 列表（metrics.py:36-50）增加 skein_routing_decisions{state=...}。两者只出计数，不含 input_excerpt/正文。
  - `services/control/src/skein/summary.py`
  - `services/control/src/skein/metrics.py`
- **确定性 egress 与 outbox** — notify.py 常量区（notify.py:29-36）增加 OUTBOX_KIND_ROUTER_REPLY='router.reply'；flush_due（notify.py:252-271）的待投递查询限定 kind IN (ticket.status,ticket.candidate)，避免未来 router.reply pending 行被当成无 target 回调直接关单（当前 Router 回复写 state='done'，表示已随 HTTP/会话内联交付）。routing.record_egress 为每条 answer 写一行 outbox：kind=router.reply、dedup_key=decision:<decision_id>、payload={event,delivery_id,decision_id,session_id,audience,text}，不含 connector_id、不含完整 ticket 行。原渠道投递（GitHub/论坛）由入站/Outbox 工作包消费该稳定 id。
  - `services/control/src/skein/notify.py`
  - `services/control/src/skein/routing.py`
- **Console 待办与降级提示** — api.ts（api.ts:530-582）增加 RoutingDecision/PendingDecision 类型、fetchPendingDecisions/fetchRoutingDecisions/replayRoutingDecision；sendRouterMessage 增加 clientMessageId 参数；RouterState 增加 effective_mode/degraded_reason/last_model_error/pending_decisions。AgentView.vue（AgentView.vue:27 起）发送时生成 clientMessageId（crypto.randomUUID 回退），失败重试复用同一 id；新增「待我处理」面板（action/reason/input_excerpt/age/ticket 链接，最多 20 条）；effective_mode 为 rules/model_degraded/off 时显示降级横幅与确定性命令提示；TOOL_LABELS 增加 answer/ask_human/ignore。
  - `services/console/src/api.ts`
  - `services/console/src/views/AgentView.vue`
- **文档与状态对齐** — architecture.md：代码地图（docs/architecture.md:82-98）加 routing.py；Router 节（docs/architecture.md:213-229）改为确定性 ingress/命令 + 可选语义 Router + routing_decisions 校验/重放 + 降级 + outbox egress；Prototyped 节（273-278）更新。control-plane.md：数据表清单（74-79）加 routing_decisions；版本说明（78-80）改为 v3/v4 原地升级、更老拒绝；HA 节（99-100）删除 in-flight Router turn marked aborted and re-queued 的错误声明，改为启动 reconcile 将 running turn/proposed decision 标 failed/stalled 且不自动重放。deployment.md:86-89 同步 v3/v4 原地升级。status.md:58-62 增加决策账本/降级/确定性命令三行，修正 Trigger batching 仍标 Roadmap 的漂移。CHANGELOG.md Unreleased 增补 Added/Changed。
  - `docs/architecture.md`
  - `docs/control-plane.md`
  - `docs/deployment.md`
  - `docs/status.md`
  - `CHANGELOG.md`
- **测试** — 新增离线单测与 HTTP 测试（FakeModel/FakeHub/tmp SQLite，无网络）；更新 test_router.py 的 Principal 为 role=admin、chat/off 文案、tool_calls 计数断言；test_db.py 加 v4→v5；test_config.py 加默认值与边界；test_observability.py 加 routing 段；test_notify.py 加 router.reply 不被 drain。详见表 tests。
  - `services/control/tests/test_routing.py（新增）`
  - `services/control/tests/test_routing_api.py（新增）`
  - `services/control/tests/test_router.py`
  - `services/control/tests/test_db.py`
  - `services/control/tests/test_config.py`
  - `services/control/tests/test_observability.py`
  - `services/control/tests/test_notify.py`

## Schema
- `routing_decisions` [新增表] — 字段：id、turn_id、scope(chat|trigger|tick)、session_id、trigger_id、thread_id、ticket_id、dispatch_id、source、actor、audience、mode(rules|model|command|degraded)、action(answer|create|dispatch|cancel|ask_human|ignore)、args、reason、confidence、input_digest、input_excerpt(<=500)、refs、state(proposed|validated|executed|rejected|pending_human|failed)、validation_error、result、model、replay_key、created_at、validated_at、finished_at。仅新增表，不改既有列，不回填；v4→v5 由 CREATE TABLE IF NOT EXISTS 完成，routing_decisions 从空表开始，router_turns 历史保留。
- `routing_decisions (session_id, created_at)` [新增索引] — idx_routing_decisions_session：会话内决策、chat replay 与待办查询。
- `routing_decisions (ticket_id, created_at)` [新增索引] — idx_routing_decisions_ticket：按 ticket 查决策历史，Worker 替换后仍可追溯。
- `routing_decisions (trigger_id, created_at)` [新增索引] — idx_routing_decisions_trigger：外部 Trigger 的幂等 decide 查询。
- `routing_decisions (state, created_at)` [新增索引] — idx_routing_decisions_state：pending/rejected/failed/stalled 扫描。
- `routing_decisions (replay_key)` [新增部分唯一索引] — idx_routing_decisions_replay：UNIQUE(replay_key) WHERE replay_key != ''，保证同一 ingress/动作只产生一条决策；空 replay_key 不受约束。

## API
- `POST /internal/router/chat` — 内部 API，现有。body 增加可选 client_message_id；仍需 ROUTER_CHAT,human=True。返回 reply/actions/tools 兼容字段并新增 decision_ids/replayed；空消息 400，同 session 有 running turn 或同一 client_message_id 尚未完成时 409 turn_in_progress。
- `POST /internal/router/decide` — 内部 API，新增。需 TRIGGER_INGEST。body {trigger_id}。消费已 ingest 的 Trigger：delivering 直接返回 already_direct、ignored 返回 admission_ignored、off 返回 409 router_off；只允许 answer/ask_human/ignore，create/dispatch/cancel 记 rejected mutation_requires_human。同一 trigger 重复调用返回既有决策，不再调用模型。
- `GET /internal/router/state` — 内部 API，现有。需 READ。新增 effective_mode、degraded_reason、last_model_error、pending_decisions；不返回决策正文。
- `GET /internal/routing/decisions` — 内部 API，新增。需 ROUTER_CHAT,human=True。支持 state/session_id/ticket_id/limit 过滤，返回决策行与关联 ticket code/status。
- `GET /internal/routing/decisions/{decision_id}` — 内部 API，新增。需 ROUTER_CHAT,human=True。返回单条决策的 args/refs/validation_error/result 与关联 ticket 摘要。
- `GET /internal/routing/decisions/{decision_id}/replay` — 内部 API，新增。需 ROUTER_CHAT,human=True。只读重跑当前状态与引用校验，返回 current state/validation_error/args/refs/would_execute；不执行任何动作。
- `GET /internal/routing/pending` — 内部 API，新增。需 ROUTER_CHAT,human=True。返回 state=pending_human 或 failed(validation_error=model_unavailable|stalled) 的决策，oldest first；字段含 action/reason/input_excerpt/age_s/ticket_id/ticket_code/source。
- `无 /api/v1/*（公开 API）` — 本包不新增或修改公开路由；connector 的 trigger/ticket/outbox 契约保持不变。

## 配置
- `SKEIN_ROUTER_MAX_BATCH` = `8` — 每次主动 tick 考虑的 staged 工单上限（1–32）。旧代码在 Router(max_batch=8) 硬编码，默认 8 复现旧行为。
- `SKEIN_ROUTER_TICK_INTERVAL` = `2` — 主动循环间隔秒。旧代码 asyncio.sleep(2.0) 硬编码，默认 2 复现旧行为。
- `SKEIN_ROUTER_MODEL_TICK_INTERVAL` = `30` — model tick 最小间隔秒。旧代码 MODEL_TICK_INTERVAL=30.0，默认 30 复现旧行为。
- `SKEIN_ROUTER_MIN_CONFIDENCE` = `0` — 模型动作低于该置信度转为 pending_human；0 表示不启用。旧行为不校验置信度，默认 0 复现。
- `SKEIN_ROUTER_DECISION_STALE` = `600` — 重启/卡死后，running turn 或 proposed decision 超过该秒数标记 stalled 并进入待办。旧版本无此账本，默认不影响旧路径。

## 控制台
- services/console/src/views/AgentView.vue — 发送时生成 clientMessageId（crypto.randomUUID 回退），失败重试复用同一 id，避免重复建单/派工；新增「待我处理」面板读取 GET /internal/routing/pending（action/reason/input_excerpt/age/ticket 链接，最多 20 条）；effective_mode 为 rules/model_degraded/off 或 last_model_error 非空时显示降级横幅与 /status、/pending、/dispatch 等确定性命令提示；TOOL_LABELS 增加 answer/ask_human/ignore。
- services/console/src/api.ts — 新增 RoutingDecision/PendingDecision 类型与 fetchPendingDecisions/fetchRoutingDecisions/replayRoutingDecision；sendRouterMessage 增加 clientMessageId 参数；RouterState 增加 effective_mode/degraded_reason/last_model_error/pending_decisions。

## 测试
- services/control/tests/test_routing.py::test_decision_captures_digest_refs_and_args — 断言 input_digest 等于规范化输入的 sha256；refs[0] 解析出 ticket id 且 ok=true；args.repo_target 被补成唯一可用 target；state='validated'。
- services/control/tests/test_routing.py::test_reference_and_state_validation_matrix — 未知 ticket→rejected unknown_ticket；status='assigned'→rejected not_staged；已有 active dispatch→rejected already_dispatched；三种情况 FakeHub 均未被调用。
- services/control/tests/test_routing.py::test_target_and_cancel_validation — targets=['a','b'] 且未给 target→rejected repo_target_required 且 result.targets=['a','b']；target 不在列表→rejected unknown_repo_target；无 live dispatch 的 cancel→rejected no_live_dispatch。
- services/control/tests/test_routing.py::test_low_confidence_becomes_pending_human — min_confidence=0.8、action confidence=0.3→state='pending_human'、validation_error='low_confidence'；hub 未被调用；routing.pending() 包含该 id。
- services/control/tests/test_routing.py::test_policy_rejects_watchdog_cross_source_and_public_audience — model 策略下 source='watchdog'→rejected watchdog_ticket_requires_human；same_source_only 下 community ticket vs github source→rejected cross_source_reference；audience='public'→rejected audience_mismatch。
- services/control/tests/test_routing.py::test_replay_revalidates_without_executing — 已执行 dispatch 决策在 ticket 变为 assigned 后 replay 返回 current state='rejected' 且 validation_error='not_staged'；would_execute=false；hub 调用次数不变。
- services/control/tests/test_routing.py::test_reconcile_marks_stale_turns_and_decisions — 旧 running router_turn 与旧 proposed decision 经 reconcile 后分别变为 failed(error='stalled') 与 failed(validation_error='stalled')；pending 包含该决策。
- services/control/tests/test_routing.py::test_parse_command_accepts_only_slash_commands — '/dispatch SK-1 app'→dispatch/SK-1/app；'please /status'→None；'/unknown'→help/unknown 且不产生副作用。
- services/control/tests/test_routing.py::test_chat_replay_with_client_message_id_is_at_most_once — 同一 client_message_id 两次 chat：model.calls==1；tickets 计数不变；两次 decision_ids 相同；第二次 replayed=true。
- services/control/tests/test_routing.py::test_chat_turn_is_running_during_the_model_call — FakeModel 在 complete 内查询 router_turns.state=='running'；chat 结束后同一行 state=='done' 且 finished_at 非空。
- services/control/tests/test_routing.py::test_chat_is_refused_while_a_turn_is_running — 预置同 session 的 running router_turn 后 chat 抛 TurnBusy；API 层断言 409 detail='turn_in_progress'；model.calls==0。
- services/control/tests/test_routing.py::test_degraded_chat_executes_explicit_dispatch_command — mode='model' 且无 model_client 时 '/dispatch <code> app'→hub.dispatched==[(ticket_id,'app')]；decision mode='command'、action='dispatch'、state='executed'。
- services/control/tests/test_routing.py::test_rules_mode_chat_does_not_call_a_configured_model — mode='rules' + ExplodingModel 时 chat 返回状态/规则说明；model.calls==0；decision mode='rules' 或 'degraded'。
- services/control/tests/test_routing.py::test_failed_model_chat_is_visible_in_pending — BrokenModel 时 reply 含 'gateway failed'；产生一条 state='failed'、validation_error='model_unavailable' 的 decision；pending 列表包含它。
- services/control/tests/test_routing.py::test_model_tick_failure_is_deduplicated_in_pending — 同一 staged 集合连续两次 ModelError：model.calls==2，但 pending 中只有一条 reason='model_unavailable' 的决策。
- services/control/tests/test_routing.py::test_model_tick_does_not_count_a_refused_dispatch — FakeHub 返回 {'ok':False,'reason':'no_node'} → tick 返回 dispatched==[]；decision state='rejected'、validation_error='no_node'；tool_calls 中该条不计为 executed。
- services/control/tests/test_routing.py::test_model_tick_rejects_a_ticket_outside_the_batch — max_batch=1 时模型点名第二张 staged ticket→rejected ticket_not_in_batch；hub 未派工。
- services/control/tests/test_routing.py::test_rules_tick_filters_a_blocked_source_before_the_batch_limit — source A 已达日预算、source B 可用、max_batch=1→B 被派工；A 未被尝试；state.blocked.reason='source_daily_cap'。
- services/control/tests/test_routing.py::test_rules_tick_records_one_pending_target_block — 两个 target + 一张 staged→一条 ask_human pending(reason='repo_target_ambiguous')；下一 tick 不新增；target 恢复为 1 时该 pending 变 executed。
- services/control/tests/test_routing.py::test_create_ticket_uses_the_decision_id_and_reports_admission — 同一 decision 执行两次只产生一张 ticket（external_id=chat:<decision.id>）；admission IGNORE/RECORD 时 decision state='rejected'、validation_error='admission_<state>'、ticket_id 为空，reply 不声称已建单。
- services/control/tests/test_routing.py::test_worker_replacement_keeps_decision_history — dispatch decision 只引用 ticket_id；释放 worker 并 resume candidate 后旧行不变；新 dispatch decision 追加到同一 ticket，历史可查。
- services/control/tests/test_routing_api.py::test_router_chat_requires_a_human_admin — machine token→403 sign_in_required；member→403 forbidden；admin→200。
- services/control/tests/test_routing_api.py::test_router_chat_replays_a_client_message_id — monkeypatch OpenAICompatModel 为 FakeModel；同一 client_message_id 两次 POST→一次模型调用；第二次 replayed=true 且 reply 相同。
- services/control/tests/test_routing_api.py::test_router_chat_returns_409_turn_in_progress — 预置 running router_turn→POST /internal/router/chat 返回 409 detail='turn_in_progress'。
- services/control/tests/test_routing_api.py::test_routing_endpoints_require_human_admin — decisions/pending/replay 对 machine 与 member 均 403；admin 200。
- services/control/tests/test_routing_api.py::test_pending_endpoint_lists_human_actionable_only — seed executed/rejected/pending_human/failed(model_unavailable) 四种决策→GET pending 只返回后两种，oldest first；每项含 action/reason/input_excerpt/age_s。
- services/control/tests/test_routing_api.py::test_replay_endpoint_is_read_only — GET replay 返回 200 与 current state/validation_error；dispatches 计数不变，无新 audit router.tool。
- services/control/tests/test_routing_api.py::test_decide_trigger_is_idempotent_and_advisory — FakeModel 返回 answer+dispatch；同一 trigger 两次 POST→一次模型调用、同一组 decision_ids；dispatch 决策 rejected mutation_requires_human，answer executed。
- services/control/tests/test_routing_api.py::test_decide_trigger_degrades_and_refuses — mode='model' 无网关→pending_human reason='model_unavailable' 且 GET pending 可见；默认 off→POST decide 409 router_off；rules→pending_human reason='semantic_router_disabled'。
- services/control/tests/test_routing_api.py::test_explicit_ops_survive_without_a_model — mode='model' 无网关：GET /internal/tickets/{id} 200；human review approve 200；machine dispatch 200；chat 确定性 reply 200。
- services/control/tests/test_routing_api.py::test_metrics_and_summary_expose_routing_counts — seed 一条 pending 决策→/metrics 含 skein_routing_decisions{state="pending_human"} 1；/internal/summary routing.pending==1。
- services/control/tests/test_db.py::test_v4_database_gains_routing_decisions — 用 v5 SCHEMA 建库后 DROP routing_decisions、PRAGMA user_version=4；migrate 返回 5；表与 5 个索引存在；既有 tickets/triggers/router_turns 行数不变。
- services/control/tests/test_config.py::test_router_decision_defaults_reproduce_old_behavior — Config.from_env({})→router_max_batch==8、router_tick_interval==2.0、router_model_tick_interval==30.0、router_min_confidence==0.0、router_decision_stale_s==600.0。
- services/control/tests/test_config.py::test_router_decision_bounds_are_validated — max_batch 0/33、tick 0、model tick 0、confidence 1.5、stale 0 均 ValueError 且错误信息包含对应键名。
- services/control/tests/test_notify.py::test_router_reply_rows_are_not_drained_as_callbacks — 插入 outbox(kind='router.reply',state='pending') 后 flush_due(now)→该行仍为 pending；sent/retried/done/skipped 计数不变。

## 验收
- 1207 §3 P1「重复事件只生效一次」：同一 trigger_id 调 POST /internal/router/decide 两次只调用一次模型并返回同一组 decision id；同一 client_message_id 的 chat 两次只产生一次模型调用与一次建单/派工。
- 1207 §3 P1「模型不可用时，明确操作仍可执行」：SKEIN_ROUTER=model 且无 SKEIN_LLM_BASE/KEY 时，GET /internal/tickets/{id}、POST /internal/tickets/{id}/review（human）、POST /internal/tickets/{id}/dispatch（TICKET_OPERATE）、/internal/router/chat 的确定性命令均成功；rules tick 继续派工；对应 proposal.md:178 的 acceptance。
- 1207 §3 P1「依赖判断的事项可见」：模型失败、低置信度、rules/off 模式的语义请求都生成 pending_human 或 failed(model_unavailable) 决策；GET /internal/routing/pending 按 oldest first 返回 action/reason/input_excerpt/age/ticket，Console Agent 页可见；/internal/router/state.pending_decisions 与 /internal/summary.routing.pending 计数一致。
- 1207 §3 P1「结果回到原讨论」的 Router 侧：每条 answer 在 outbox 有一行 kind=router.reply、dedup_key=decision:<id>、稳定 delivery_id、audience；GitHub/论坛等原渠道的实际投递由入站/Outbox 工作包按该稳定 id 完成，本包不写公开渠道。
- 1207 §3 P1「至少两项工作同时推进；一路经 Router 委派，另一路在原 PR 通过订阅直投」：Router 决策只对 tickets 写，rules/model tick 不消费 trigger；source 线程上的 delivering trigger 不产生 routing decision、不被 tick 选中；A 的 routing_decisions 与 B 的 triggers/subscriptions 互不加锁。
- 1207 §3 P1「释放原 Worker 后，新 Worker 从可取得的候选 SHA 续办」不回归：routing_decisions 只引用 ticket_id、不引用 worker_id；现有 test_candidate_continuity.py 与 SKEIN_E2E=1 的 test_e2e_real_node.py 全绿；旧 decision 行 append-only，不被新 dispatch 覆盖。
- 引用/权限/当前状态复核：未知 ticket、非 staged、已有 active dispatch、无 live dispatch、target 歧义、cross-source、watchdog、public audience 都在执行前被拒并落 rejected 决策；模型输出不能直接写 tickets/dispatches；触发路径只允许 answer/ask_human/ignore，对应 proposal.md:177「外部评论不能修改任务、披露内部材料或授权特权执行」。
- 可审计/可重放：每条决策有 input_digest/input_excerpt/mode/action/args/reason/confidence/refs/validation_error/result；GET /internal/routing/decisions/{id}/replay 只读重跑当前状态校验且无副作用；启动 reconcile 将 stale running turn/proposed decision 标 failed/stalled 并进入待办。
- 旧闭环与数据库兼容：make test、make lint、make build-console、cd services/node-agent && npm test 全绿；v4 数据库原地升级到 v5（只加 routing_decisions 与索引，无 ALTER/回填），既有 tickets/dispatches/router_turns 数据不变；POST /internal/router/chat 仍返回 reply/actions/tools 兼容字段。
- 文档/配置一致：rules 模式 chat 不再调用模型、model 无网关的降级行为、5 个新键的默认值全部写入 .env.example 与 docs/configuration.md；docs/control-plane.md:99-100 的 aborted/requeue 错误声明被删除。
- 范围说明：本包不声称完成 1207 §4「GitHub 单仓 Super-agent MVP（累计 2–4 周）」；它是该里程碑的 Router 契约前置，双向信道、持久收件与回复由入站/GitHub 工作包验收。

## 依赖
- 无

## 开放问题
- rules 模式的 chat 是否彻底不调用模型？本包按 .env.example/docs 的既有表述改为确定性；若有部署依赖 rules+gateway 的 chat 动作，需要评审确认是否新增 SKEIN_ROUTER_CHAT_MODEL 开关。
- 外部 Trigger 的语义决策是否永远只允许 answer/ask_human/ignore？本包按 proposal.md:177 选择 advisory-only；若 P1 GitHub 试点要让模型直接 create/dispatch，需要单独定义 actor→权限映射与披露门。
- client_message_id 是否作为所有客户端（Console/CLI/未来 GitHub）的强制字段？不提供时只能保证单次 HTTP 内 at-most-once，跨重试仍可能重复建单/派工。
- pending 是否需要 dismiss/claim 语义？本包只读展示；长期运行会积累 stale 条目，需要决定是否加 POST /internal/routing/decisions/{id}/dismiss 或人工领取。
- routing_decisions 的保留期与 input_excerpt 的隐私边界：是否与 router_messages 同寿命、是否需要对 chat 来源按 session/受众脱敏。
- Console 仍固定 primary 会话；是否在本阶段把 router_sessions 绑定 principal.sub/audience，还是留到 Conversation 里程碑？
- route/compose 在多 Worker/Conversation 里程碑是新增 action，还是扩展 dispatch 的 TaskIntent 字段？本包按 unsupported_action 拒绝并记录。

## 风险
- Schema 4→5：旧二进制只接受 0/3/4，升级后无法直接回退，必须备份；缓解为只加新表/索引、不改旧表、v4→v5 单测、更新部署文档。
- Router 重构可能破坏既有 chat/tick 契约：actions/tools 响应、router_turns 断言、FakeHub 方法面；缓解为保留兼容字段与 tool 名、全量旧测试、分阶段提交。
- 模型输出仍是不可信输入：提示注入、虚构 ticket code、跨 source 引用；缓解为 routing.validate 在执行前解析引用/状态/权限，trigger 路径只允许 answer/ask_human/ignore，state prompt 去掉 node.host。
- at-most-once 依赖 replay_key：客户端不传 client_message_id 或事件源不复用 trigger_id 时仍可能重复；同一 Trigger 的模型输出变化会被 for_trigger 直接复用，可能不是最新判断。
- routing_decisions 无保留期，chat/tick 每次都会加行；input_excerpt 复制正文；缓解为后续加 retention，MVP 先监控行数。
- outbox router.reply 目前 state=done（内联交付）；若未来改为 pending，flush_due 的 kind 过滤与 _deliver 的目标解析必须一起扩展，否则会重复投递或误关单。
- rules tick 的预算过滤顺序改变会改变混合来源批次的派工对象；这是公平性修复但可观察，需要在 release note 说明。
- rules 模式 chat 不再调用模型是有意的行为变更；依赖旧行为的部署会失去 chat 语义动作。
- in-process 的 30s model tick 节流和 session 串行依赖单进程；多副本时 idx_router_one_running 只能在同一 SQLite 上生效，仍不是分布式 claim。
- pending 只读且除 target 阻塞外不自动关闭；模型故障期间的条目可能长期堆积，需要人工清理。

---

# WP-WORK · 工作记录、授权决定与换节点续办

- phase: P1 / size: M

## 目标
把 Ticket 升级为可续办的编码工作记录：持久化 origin、跟进引用与授权决定，并让被释放 Worker 的后继（含跨节点）从可取得的候选 SHA 和最新授权决定继续。

## 现状
基线 origin/develop@4800d96（本 worktree HEAD 2ea6f4e），SQLite schema v4：SCHEMA_VERSION=4（services/control/src/skein/db.py:18），migrate() 只接受 0/3/4 并以整份 IF NOT EXISTS SCHEMA 重建（db.py:358-372）。Ticket 已有 source/external_id/thread_id/requester（db.py:52-68），但没有指向创建它的 trigger 的字段；跟进只把文本追加到 tickets.summary（triggers.py:167-172），历史消息仍可按 triggers.ticket_id 关联（db.py:30-50），但没有“工作记录”级的 origin、决定和上下文引用。人工验收在 store.apply_review 内绑定 current candidate/dispatch/head 并只写 audit(action='review')（store.py:330-434,413-429），没有 decisions 表；dispatch/resume/cancel 也只写 audit（channel.py:386-397,501-514,1828-1833）。续办由 ChannelHub.resume_ticket 实现：读当前 candidate，仅把 head_sha/branch 放进 worker.create 的 resume（channel.py:423-540,466-469），_deliver_resume 在 dispatch 成功后立即把 trigger 置 routed/resume_dispatched（channel.py:1583-1615）；节点 createWorker 直接 git checkout --detach，不 fetch（services/node-agent/node-agent.mjs:446-496,471-477），因此候选未推送或换节点时对象不可得，worker.create_failed 后 trigger 已被消费（channel.py:1303-1308）。候选生成/替换已具备：create_candidate supersede 旧 ready、保留 previous_head_sha（store.py:138-207）。现有候选续办测试只覆盖单 fake 节点（services/control/tests/test_candidate_continuity.py:35-174）。

## 改动
- **schema 与迁移** — SCHEMA_VERSION 提升到 5。SCHEMA 中加入 decisions 表与三个索引；tickets 增加 origin_trigger_id、latest_authorization_id；dispatches 增加 resume_decision_id、resume_trigger_id、resume_context；triggers 增加 resume_attempts。migrate()（db.py:358-372）接受 (0, 3, 4, SCHEMA_VERSION)，新增 _ensure_column(conn, table, column, ddl) 用 PRAGMA table_info 做幂等 ALTER TABLE ADD COLUMN；SCHEMA 执行后用 BEGIN IMMEDIATE 包住 ALTER、回填和 PRAGMA user_version=5，异常整体回滚。回填 tickets.origin_trigger_id = 该 ticket 最早的 trigger id（用 COALESCE(...,'') 避免 NOT NULL 违规）；用 kv 标记执行一次 best-effort 的 audit(action='review')→decisions 回填并重算 latest_authorization_id，解析失败的 audit 行跳过。更新 migrate docstring：v3/v4 原地升级到 v5。
  - `services/control/src/skein/db.py`
- **decisions 与工作记录存取** — create_ticket（store.py:46-79）增加 keyword-only origin_trigger_id 并写入 tickets。新增 record_decision(conn, *, ticket_id, kind, decision, actor, actor_kind='human', source='', source_trigger_id=None, candidate_id=None, dispatch_id=None, head_sha='', reason='') -> str：插入 decisions、校验 source_trigger_id 属于该 ticket、在该决定是授权（dispatch/resume 的 allow 或 review 的 approve）且 head_sha 为空或等于当前 candidate head 时更新 tickets.latest_authorization_id。新增 decision_by_id、decisions_for_ticket(limit)、latest_authorization(conn, ticket_id, head_sha='')（只取 dispatch/resume allow 或 review approve，且绑定为空或等于指定 head）、resume_context(conn, ticket_id, limit)（origin trigger + 最近 N 条该 ticket 的 follow-up trigger 引用 + 最近 N 条 decisions，只返回引用和短字段，不复制长文本）。create_candidate（store.py:138-207）在写入新 ready 候选后重算 latest_authorization_id，确保绑定旧 head 的决定不会自动沿用到新候选。apply_review（store.py:330-434）增加 decision_id 与 actor_kind：在 BEGIN IMMEDIATE 内若 decision_id 已存在，只允许完全匹配（ticket/kind=review/decision/candidate/head 且 ticket 已处于对应终态）的决定幂等返回空串，否则返回 review_changed；成功路径在 transition_ticket 后调用 record_decision(kind='review', decision=approve|reject, candidate_id, dispatch_id, head_sha)，保留原有 audit('review')。函数仍返回 str，避免破坏 test_channel.py:233-328 的直接调用。
  - `services/control/src/skein/store.py`
- **Trigger 作为 origin/证据，不产生决定** — ingest()（triggers.py:115-247）调用 create_ticket 时传入 origin_trigger_id=trigger_id（trigger_id 在 triggers.py:142 已生成）；复用 active ticket 的跟进分支（triggers.py:157-194）保持 summary 追加和 trigger 行不变。明确不变量：外部评论/帖子只写 triggers 和 tickets.summary，绝不写 decisions；人工决定与外部证据分离。fallback_followup（triggers.py:250-297）同样不写 decisions。
  - `services/control/src/skein/triggers.py`
- **dispatch/resume/cancel 记录决定** — dispatch_ticket（channel.py:340-421）增加 keyword-only actor='system', actor_kind='system', source='internal'，在 ticket→assigned、worker、dispatch 的同一 BEGIN IMMEDIATE 内调用 store.record_decision(kind='dispatch', decision='allow', head_sha='', dispatch_id, actor...)，返回值增加 decision_id。resume_ticket（channel.py:423-540）增加 trigger_id，创建 dispatch 后记录 kind='resume'、decision='allow'、source='trigger:<source>'、source_trigger_id、candidate_id、dispatch_id、head_sha 的决定，并把 resume_decision_id/resume_trigger_id/resume_context 写回该 dispatch。cancel_ticket（channel.py:1809-1834）增加 actor/actor_kind，在 _fail_dispatch 成功后记录 kind='cancel' 决定（绑定当前 candidate/head），不更新 latest_authorization_id。
  - `services/control/src/skein/channel.py`
- **候选可取得性与续办载荷** — 在 resume_ticket 选择节点前读取 candidate.dispatch_id 对应 dispatch：recoverable = dispatch.pushed 且 candidate.branch 非空。可取得时沿用 scheduler.pick_node（scheduler.py:100-112）；不可取得时只允许原 dispatch.node_id，新增 scheduler.pick_node(conn, repo_target=None, now=None, node_id=None) 过滤；原节点不在线/未连接/无容量时返回 candidate_unavailable，不创建 worker/dispatch。新增 _resume_payload(dispatch) 统一构造 {head_sha, branch, decision, decisions, context}：decision 取 store.latest_authorization(ticket, head)（排除绑定旧 head 的决定），decisions/context 受 resume_context_items 限制；worker.create 与 _send_dispatch（channel.py:584-618）共用该函数，崩溃/重连重放得到同一 payload。candidate_unavailable/no_node/node_not_connected/send_failed 均视为 retryable。
  - `services/control/src/skein/channel.py`
  - `services/control/src/skein/scheduler.py`
- **续办失败恢复状态** — _on_worker_create_failed（channel.py:1303-1308）在 _fail_dispatch 后调用 _release_worker_rows（channel.py:1757-1780）释放 creating worker。若 dispatch.resume_head_sha 非空且 dispatch.resume_trigger_id 非空，用 CAS 把 trigger 从 state='routed' AND reason='resume_dispatched' 恢复为 state='resume'、reason='resume_retry'、resume_attempts=resume_attempts+1、worker_id=NULL；达到常量 _RESUME_MAX_ATTEMPTS=5 时改为 state='routed'、reason='resume_unavailable' 并写 trigger.resume_unavailable 审计。_deliver_resume（channel.py:1583-1615）只在 trigger 仍为 resume 时消费并 CAS 更新；遇到 already_dispatched（并发或崩溃后已有 active resume dispatch）按成功收敛为 routed/resume_dispatched，不重复派工。常量上限不进配置。
  - `services/control/src/skein/channel.py`
- **Node Agent 续办取提交与决定持久化** — createWorker（node-agent.mjs:446-496）的 resume 分支改为 ensureResumeHead：先 git cat-file -e <head_sha>^{commit} 判断本地对象；缺失且 resume.branch 非空时用现有 runGit/gitAsync 执行 git fetch --no-tags origin <branch>（120s 超时，保持心跳），再校验对象存在；始终 git checkout --detach 精确 SHA，不 checkout 分支，避免分支被移动后取到错 head。失败时清理刚创建的 worktree，发送 worker.create_failed {reason:'resume_sha_unavailable'|'resume_checkout_failed', detail}。把 resume.decision/decisions/context 写入 node-state.json 的 workers[workerId] 后 saveState，worker.created 附带 decision_ids；runTask 的 prompt（node-agent.mjs:534-538）在存在 resume.decision 时增加一行授权决定，否则保持旧 prompt 完全不变；dispatch 帧重放时把 ticket.resume.decision 合并进 worker state。
  - `services/node-agent/node-agent.mjs`
- **API：review 决定绑定与决定查询** — ReviewIn（api.py:80-84）增加 decision_id: str | None（≤64，字符集 [A-Za-z0-9_.:-]）。review_ticket（api.py:580-610）传入 decision_id 与 actor_kind='human'（session principal），成功响应增加 decision_id 与 replayed；decision_id 已存在但绑定不同 candidate/head/decision 时返回 409 review_changed。dispatch/cancel 路由保留 Principal 并把 label/kind/source 传给 hub，响应增加 decision_id。create_app（api.py:127-157）增加 resume_context_items: int = 5 并传给 ChannelHub。新增 GET /internal/tickets/{ticket_id}/decisions，使用 require(READ)，返回新→旧的 decisions 列表，limit 上限 500。
  - `services/control/src/skein/api.py`
- **控制台读模型** — ui_api._TICKET_FIELDS（ui_api.py:26-29）加入 origin_trigger_id、latest_authorization_id；ticket_detail（ui_api.py:258-291）增加 decisions（最多 50）与 work{origin, latest_authorization, followup_refs}，现有键保持不变。public_api._ticket_view（public_api.py:126-140）的字段白名单不变，decisions/origin/latest_authorization 不暴露给 connector。
  - `services/control/src/skein/ui_api.py`
  - `services/control/src/skein/public_api.py`
- **配置** — Config 增加 resume_context_items: int = 5；from_env 读取 SKEIN_RESUME_CONTEXT_ITEMS（0..100，默认 5，非法值抛 ValueError 并在 key 中点名）；__main__.build（__main__.py:89-117）传给 create_app。.env.example 在 Review/续办段增加注释行，docs/configuration.md:104-114 增加同名条目。默认值不改变旧路径：旧节点忽略 resume 中新增的 decision/decisions/context 字段。
  - `services/control/src/skein/config.py`
  - `services/control/src/skein/__main__.py`
  - `.env.example`
  - `docs/configuration.md`
- **文档** — docs/control-plane.md:40-60 端点表增加 GET /internal/tickets/{id}/decisions；docs/control-plane.md:71-79 的 Data 列表加入 decisions，并把 v3→v4 说明改为 v4→v5（v3/v4 可原地升级，其余版本拒绝）。docs/architecture.md:155-170 更新 worker.created/worker.create/dispatch 的 resume 形状，docs/architecture.md:239-243 说明续办要求候选可取得（已推送或原节点在线）以及决定/上下文随行。docs/status.md:34-36 增加 Work decisions 与 Cross-node resume 行，实现并测试后标 Implemented。
  - `docs/control-plane.md`
  - `docs/architecture.md`
  - `docs/status.md`
- **测试与夹具** — 扩展既有测试并新增两个控制面测试文件与一个 node 测试文件；channel_helpers.py 增加注册第二个节点的辅助（或在测试内用 hub._node_tokens.declare('n2', ...)）；所有外部服务用 FakeWS/FakeVerifier/本地 bare git，保持离线。
  - `services/control/tests/test_db.py`
  - `services/control/tests/test_triggers.py`
  - `services/control/tests/test_api.py`
  - `services/control/tests/test_ui_api.py`
  - `services/control/tests/test_config.py`
  - `services/control/tests/test_work_decisions.py`
  - `services/control/tests/test_resume_handover.py`
  - `services/control/tests/channel_helpers.py`
  - `services/node-agent/test/resume.test.mjs`

## Schema
- `decisions` [新增表（additive）] — CREATE TABLE IF NOT EXISTS decisions (id TEXT PRIMARY KEY, ticket_id TEXT NOT NULL REFERENCES tickets(id), kind TEXT NOT NULL, decision TEXT NOT NULL, actor TEXT NOT NULL DEFAULT '', actor_kind TEXT NOT NULL DEFAULT 'human', source TEXT NOT NULL DEFAULT '', source_trigger_id TEXT, candidate_id TEXT, dispatch_id TEXT, head_sha TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL)。kind/decision 取值：dispatch/allow、resume/allow、review/approve|reject、cancel/cancel；candidate_id/dispatch_id/source_trigger_id 是逻辑引用，不建 FK（与 audit、tickets.current_candidate_id 一致）。索引：idx_decisions_ticket(ticket_id, created_at)、idx_decisions_candidate(candidate_id, created_at)、idx_decisions_source(source_trigger_id)。不建唯一约束：决定是 append-only 动作记录，重复事件由 triggers UNIQUE(source, external_id)（db.py:47）和 resume 的状态 CAS 保证，不能靠 decisions 唯一键去重。
- `tickets` [ADD COLUMN origin_trigger_id TEXT NOT NULL DEFAULT ''；ADD COLUMN latest_authorization_id TEXT NOT NULL DEFAULT ''] — origin_trigger_id 指向创建该 ticket 的 trigger（消息），与已有 source/thread_id（channel/thread）组成 origin；无 FK，因为 ingest 在 trigger INSERT 前创建 ticket（triggers.py:142-218）。latest_authorization_id 是最新“允许型”决定（dispatch/resume allow 或 review approve）且绑定当前候选 head 的缓存，供续办快速读取；由 record_decision 与 create_candidate 维护。迁移回填：origin_trigger_id 取该 ticket 最早的 trigger id（COALESCE(...,'')）；latest_authorization_id 用 kv 标记做一次 best-effort 的 audit(action='review') 回填后重算。
- `dispatches` [ADD COLUMN resume_decision_id TEXT NOT NULL DEFAULT ''；ADD COLUMN resume_trigger_id TEXT NOT NULL DEFAULT ''；ADD COLUMN resume_context TEXT NOT NULL DEFAULT '{}'] — resume_decision_id 绑定授权本次续办的决定；resume_trigger_id 让 worker.create_failed 能把对应 trigger 退回 resume 重试；resume_context 是发送给节点的 JSON（head_sha/branch/decision/decisions/context），重连重放时复用。旧行默认空串/'{}'，_send_dispatch 回退到 resume_head_sha/resume_branch，保持旧库渲染与旧节点兼容。
- `triggers` [ADD COLUMN resume_attempts INTEGER NOT NULL DEFAULT 0] — 记录续办在节点侧失败（如 resume_sha_unavailable）的次数；等待类原因（no_node/node_not_connected/candidate_unavailable）不计入。达到 _RESUME_MAX_ATTEMPTS=5 后 trigger 置 routed/resume_unavailable，避免节点反复注册造成无限重试；该上限是代码常量，不增加配置键。
- `migration` [版本门禁与幂等升级] — SCHEMA_VERSION=5；migrate（db.py:358-372）接受 (0, 3, 4, SCHEMA_VERSION)，否则仍抛 'older release'。新表/索引走 SCHEMA 的 IF NOT EXISTS；新列用 PRAGMA table_info + ALTER TABLE ADD COLUMN（全部是常量默认值，满足 SQLite 对 ADD COLUMN 的限制）。ALTER 与回填在 BEGIN IMMEDIATE 内执行，PRAGMA user_version=5 同事务提交，可重复运行。v4 存量库必须被接受，否则启动即失败（现有 v4 测试只覆盖 v3→4，见 services/control/tests/test_db.py:46-60）。

## API
- `GET /internal/tickets/{ticket_id}/decisions` — 内部只读接口（require(READ)），返回该 Ticket 的决定历史，新→旧，支持 limit（默认 100，上限 500）。字段：id/ticket_id/kind/decision/actor/actor_kind/source/source_trigger_id/candidate_id/dispatch_id/head_sha/reason/created_at。
- `POST /internal/tickets/{ticket_id}/review` — 内部人工验收（require(TICKET_REVIEW, human=True)）。请求新增可选 decision_id 作为幂等键；响应新增 decision_id 与 replayed。decision_id 已存在但绑定不同 candidate/head/decision 时 409 review_changed；完全相同且已生效时 200 幂等返回。
- `POST /internal/tickets/{ticket_id}/dispatch` — 内部派工（require(TICKET_OPERATE)）。行为不变，响应新增 decision_id；写入 kind='dispatch'/decision='allow' 的授权决定。
- `POST /internal/tickets/{ticket_id}/cancel` — 内部取消（require(TICKET_OPERATE)）。行为不变，响应新增 decision_id；成功取消后写入 kind='cancel' 的决定（非授权，不更新 latest_authorization_id）。
- `GET /internal/tickets/{ticket_id}` — 内部控制台详情（require(READ)）。新增 decisions（最多 50）与 work{origin, latest_authorization, followup_refs}；现有 ticket/thread/triggers/dispatches/receipt/review 键不变。
- `GET /api/v1/tickets, /api/v1/tickets/{ref}` — 公开 API 不变：_ticket_view（public_api.py:126-140）是字段白名单，不包含 decisions/origin_trigger_id/latest_authorization_id，connector 看不到内部决定和 origin 细节。

## 配置
- `SKEIN_RESUME_CONTEXT_ITEMS` = `5` — 续办时随 worker.create/dispatch 下发的最近决定条数和最近跟进 trigger 引用条数；0 表示只带候选 head_sha/branch。旧节点忽略新增字段，默认值保持旧路径可运行。

## 控制台

## 测试
- services/control/tests/test_db.py::test_v4_database_gains_decisions_and_work_record_columns — 用 v4 形状的 tickets/triggers/dispatches 建库并 PRAGMA user_version=4；migrate() 返回 5，tickets 新列、dispatches 新列、triggers.resume_attempts、decisions 表与索引全部存在；origin_trigger_id 回填到最早 trigger；再次 migrate 幂等且数据不变。
- services/control/tests/test_work_decisions.py::test_review_records_a_candidate_bound_decision — approve 成功后 decisions 恰有一行 kind='review'、decision='approve'、candidate_id/dispatch_id/head_sha 与当前证据一致、actor_kind='human'；tickets.latest_authorization_id 指向该行；audit('review') 仍只有一条。
- services/control/tests/test_work_decisions.py::test_review_replay_with_the_same_decision_id_is_idempotent — 第一次带 decision_id=X 的 approve 返回 200 且 ticket=done；第二次同 body 返回 200 replayed=true；decisions 只有一行、ticket 只迁移一次、没有第二条 audit('review')。
- services/control/tests/test_work_decisions.py::test_a_decision_bound_to_a_superseded_candidate_is_rejected — 候选 A 的授权决定已存在后产生候选 B（A 变 superseded）；带该 decision_id 的 approve 返回 409 review_changed，ticket 仍为 review，decisions 不新增；latest_authorization_id 不再是绑定 A 的决定。
- services/control/tests/test_work_decisions.py::test_external_triggers_are_evidence_not_decisions — 同一 thread 的 follow-up trigger 落库后 decisions 计数不变；triggers.ticket_id/tickets.summary 更新；ticket_detail 的 work.followup_refs 能看到该 trigger 引用。
- services/control/tests/test_resume_handover.py::test_resume_carries_the_latest_decision_and_context_refs — 释放 worker 后 follow-up 触发 resume；worker.create.resume 含 head_sha、decision{id,kind='resume',decision='allow',head_sha}、decisions 与 context（origin/followup refs）；dispatch 帧的 ticket.resume 同 payload；dispatches.resume_decision_id/resume_trigger_id/resume_context 已写入；decisions 新增 resume 行；worker.created 带 decision_ids 并触发 worker.decision_context 审计。
- services/control/tests/test_resume_handover.py::test_replaying_a_resume_trigger_dispatches_once — 对同一 trigger 连续/并发调用 hub.deliver 两次，只产生一个新 worker.create 和一个带 resume_head_sha 的 dispatch；trigger 最终为 routed/resume_dispatched；第二次调用返回既有结果，不重复派工。
- services/control/tests/test_resume_handover.py::test_unpushed_candidate_resumes_only_on_its_origin_node — 候选 dispatch.pushed=0；只有 n2 在线时 deliver 返回 retryable、reason=candidate_unavailable，trigger 保持 resume，不创建 dispatch；n1 上线后 resume 成功且新 dispatch.node_id=n1。
- services/control/tests/test_resume_handover.py::test_pushed_candidate_resumes_on_a_different_node — 候选 dispatch.pushed=1 且 branch 非空，n1 离线、n2 在线；resume 在 n2 创建 dispatch，worker.create.resume 含 head_sha+branch，节点可按 branch fetch 后 checkout。
- services/control/tests/test_resume_handover.py::test_resume_checkout_failure_returns_the_trigger_for_retry — 节点回 worker.create_failed reason=resume_sha_unavailable；dispatch 变 failed、ticket 回 review、creating worker 变 released；trigger 回到 state='resume'、reason='resume_retry'、resume_attempts=1；下一次节点注册时 _resume_pending_triggers 会再次尝试。
- services/control/tests/test_resume_handover.py::test_resume_attempt_cap_marks_the_trigger_unavailable — 连续 5 次 resume_sha_unavailable 后 trigger 为 routed/resume_unavailable，写 trigger.resume_unavailable 审计，不再重试；第 6 次节点注册不产生 worker.create。
- services/control/tests/test_resume_handover.py::test_two_tickets_resume_independently — 两张 ticket 同时处于 review 且各自有候选；一张因 candidate_unavailable 等待不阻塞另一张 resume/派工；两者的 decisions/trigger 状态互不串扰。
- services/control/tests/test_api.py::test_review_returns_and_accepts_a_decision_id — review 响应含 decision_id；用同一 decision_id 重放返回 200 且 replayed=true；伪造绑定到旧候选的 decision_id 返回 409 review_changed；没有 decision_id 的旧请求行为不变。
- services/control/tests/test_api.py::test_decisions_endpoint_requires_read_and_returns_newest_first — member 的 GET /internal/tickets/{id}/decisions 返回 200 且按 created_at 新→旧；无凭据 401；connector key 访问 /internal 被拒；未知 ticket 返回空列表而非 500。
- services/control/tests/test_ui_api.py::test_ticket_detail_includes_origin_decisions_and_context — ticket_detail 顶层新增 decisions 和 work.origin/latest_authorization/followup_refs；origin_trigger_id 等于创建 trigger；decisions 新→旧；公开 API 的 _ticket_view 不出现这些键。
- services/control/tests/test_triggers.py::test_origin_trigger_is_bound_to_the_ticket — 首个 PROCESS trigger 创建 ticket 后 tickets.origin_trigger_id 等于该 trigger id；后续 follow-up trigger 不改变 origin_trigger_id；重复 (source,external_id) 仍只返回既有 trigger。
- services/control/tests/test_config.py::test_resume_context_items_default_and_override — Config.from_env({}) 的 resume_context_items==5；SKEIN_RESUME_CONTEXT_ITEMS=2 时为 2；负数/非整数抛 ValueError 且错误信息包含键名。
- services/node-agent/test/resume.test.mjs::worker.create with resume fetches a pushed branch into a fresh clone — 本地 bare origin + 两个 clone：node A 推 fix 分支并得到 head，node B 无该对象；向 B 发 worker.create resume{head_sha,branch} 后收到 worker.created，B 的 worktree HEAD 等于 head_sha。
- services/node-agent/test/resume.test.mjs::unreachable resume head reports resume_sha_unavailable — resume.head_sha 不存在且 branch 不可 fetch 时收到 worker.create_failed reason=resume_sha_unavailable；node-state 中没有该 worker 记录，worktree 被清理。
- services/node-agent/test/resume.test.mjs::resume decision context is persisted before worker.created — worker.create 带 resume.decision/decisions/context 时，worker.created 先出现且含 decision_ids；node-state.json 的 workers[id].resume 保留同一 decision/context；后续 dispatch 帧不丢该记录。

## 验收
- Ticket 身份稳定：释放并更换 Worker（含不同节点）后 Ticket ID 不变，控制台详情能看到 origin（channel/thread/message）、跟进引用和最新授权决定。
- 可取得候选才续办：新 Worker 从当前候选 head_sha 续办；未推送且原节点不可用时返回 candidate_unavailable、trigger 保持 resume、不消耗事件；已推送的候选可由其他节点 fetch 后按精确 SHA checkout。
- 最新授权决定随行：worker.create/dispatch 携带与当前候选绑定（或未绑定旧候选）的最新允许型决定；节点在运行前持久化并回执 decision_ids；绑定旧候选的决定不会被带到新 head。
- 过期候选不可验收：审批指向 A 而当前候选为 B 时返回 409 review_changed；用绑定 A 的 decision_id 重放同样 409，且不改变 ticket/decisions。
- 重复事件只生效一次：同一 (source, external_id) 重放只产生一次派工/续办；并发 deliver 同一 resume trigger 只发送一个 worker.create、只创建一个 resume dispatch。
- 失败可恢复：节点无法取得候选 SHA 时 dispatch failed、ticket 回 review、trigger 回 resume 并可在后续节点注册时重试；达到上限变为可见的 resume_unavailable，不无限热循环。
- 并行与模型不可用：一张 ticket 的 resume/审批只锁该 ticket（BEGIN IMMEDIATE），不阻塞另一张 ticket 的派工或订阅直投；dispatch/resume/review/decisions 查询均为确定性路径，Router 关闭或模型不可用时仍可执行。
- 边界不扩张：不新增 Conversation/统一工作实体，不做完整 Schema v5 迁移；只增加试点所需的 decisions、origin、续办上下文和失败重试状态。

## 依赖
- 无

## 开放问题
- decisions 的记录范围：本计划把 dispatch/resume/cancel 也记为决定（actor_kind=human/machine/system），只有允许型决定进入 latest_authorization；是否应只记录人工 review 决定，把 dispatch/resume 视为系统日志？
- 未推送候选的跨节点续办策略：本计划只允许原节点，原节点不可用则等待；是否允许控制面代推候选分支或从原节点导出对象后再续办？后者会扩大权限与网络路径。
- review 是否接受客户端 decision_id 作为幂等键（本计划是）：如果前端不生成稳定 id，则只能依赖 candidate/head 绑定，无法区分“重试”和“新的过期确认”。
- decisions 中的 actor 可能是姓名/邮箱（Principal.label），需要确认保留期、脱敏和可见范围；当前只放在内部库，不暴露给 connector，但 READ 权限的机器 token 仍可读。
- 发给后继节点的上下文：本计划只发引用（trigger id/actor/state/时间）和现有 ticket.summary，不复制长文本；是否需要在节点侧提供按引用拉取原文的接口？

## 风险
- 版本门禁：migrate 目前只接受 0/3/4（db.py:365-369）。把 SCHEMA_VERSION 提到 5 时必须同时接受 4，否则所有现有 v4 库启动即抛 'older release'；test_db.py 需要 v4→v5 用例。
- SQLite ALTER TABLE 限制：ADD COLUMN 不能带非常量默认值、UNIQUE 或非空 REFERENCES；本计划的列都是常量默认值。回填 origin 必须 COALESCE 避免 NOT NULL 违规，且迁移要幂等并在事务内执行。
- pushed 是节点自报：控制面用 dispatch.pushed 判断候选是否可跨节点取得；节点谎报或推送被删除时会 checkout 失败，只能靠 worker.create_failed→trigger resume→上限兜底，不能当作安全保证。
- 旧节点兼容：旧 node agent 忽略 resume.decision/context，也不会 fetch；跨节点续办只在升级后的节点可用。混合版本集群会反复失败，必须确保失败会退回 trigger 并受 resume_attempts 上限约束。
- 分支漂移：fetch 同名分支可能得到与候选不同的 head；节点必须校验对象并 checkout 精确 head_sha，不能 checkout branch，否则会把错误代码当成候选续办。
- 决定与状态一致性：apply_review 的幂等分支必须在同一 BEGIN IMMEDIATE 内校验 ticket 终态和 candidate/head 绑定，否则可能绕过状态机或把旧决定当成新授权。
- 决策表增长与隐私：每个 dispatch/resume/review/cancel 都新增一行，actor 含身份信息；MVP 没有保留期/脱敏策略，需要后续运维或合规确认。
- 上下文仍有损：tickets.summary 仍被截断到 16000 字符（triggers.py:167-172），本次只补引用，不把它改成权威存储；新 Worker 可能仍需原讨论，需要后续按引用拉取接口。
- resume 重试可能被离线节点触发：每次节点注册都会扫描 state='resume' 的 trigger（channel.py:1692-1701），若候选始终不可取得会反复尝试；本计划用等待类原因不计数 + 节点失败计数上限控制，但需要在指标/控制台可见。
- 跨节点 fetch 依赖节点的仓库远端读权限；PUSH_BRANCH 注册门只证明推送/独立验证配置，不证明新节点能读到 pushed 分支，部署仍需保证同一 origin 和凭据。

---

# WP-CONSOLE · 控制台「待我处理」与工作视图

- phase: P1 / size: M

## 目标
在既有 Ticket/Thread 与只读投影之上，把控制台默认首页改成「待我处理」决策收件箱，并把 `/tickets/:id` 补成可读的工单卷宗（来源讨论、决定历史、候选证据、跟进入口），不新增 Conversation/Decision/Assignee 实体，也不改 `/inbox`、`/today`、`/tickets/:id` 的深链。

## 现状
基线为 `origin/develop@4800d96`（本 worktree HEAD `2ea6f4e`，代码相同，仅缺 docs-only 提交），SQLite schema v4（`services/control/src/skein/db.py:18`）。控制台是 hash 路由 SPA（`services/console/src/router.ts:15-35`），`/` 与 `/today` 都重定向 `/inbox`（同文件 18-20），一级导航首项仍是「今日」（`services/console/src/App.vue:150`）。`/inbox` 是 `HomeView.vue` 的编队面板：标题「今日」在 656，hero 图/tiles 在 677-746，待验收/待派/卡住三条 lane 在 789-959；它已按 review+revising、staged、watchdog signals 聚合，但没有「待验收/待决定/模型阻塞/披露例外」四组卡片。工单详情已经返回 ticket/thread/triggers/dispatches/workers/verifications/control_verifications/receipt/review（`services/control/src/skein/ui_api.py:261-291`；`services/console/src/api.ts:163-173`），但 `_TRIGGER_FIELDS` 不含 `payload`（`ui_api.py:30-33`），thread 完全没渲染，决定只写入 audit 且 audit 无 `ticket_id` 列/无读取路径（`services/control/src/skein/store.py:413-429`；`db.py:232-239`），工单页也没有跟进输入框（`services/console/src/views/TicketDetailView.vue:614-630` 只有只读 timeline）。Router state 只有 mode/paused/budgets/active/blocked（`services/control/src/skein/router.py:244-258`），没有 `model_configured`/`last_failure`；SSE snapshot 精确为 summary/signals/tickets/topology/triggers（`ui_api.py:347-354`；`services/control/tests/test_stream.py:18-23`）。Outbox 只有 summary 里的计数（`services/control/src/skein/summary.py:34-37`），控制台没有视图使用。控制台没有测试脚本（`services/console/package.json:6-9`），CI console job 只跑 build（`.github/workflows/ci.yml:78-92`）。

## 改动
- **收件箱投影（后端只读）** — 新增 `services/control/src/skein/inbox.py`：`build(conn, *, router_info=None, limit=50, require_verification=True, require_control_verification=False)` 返回 `{groups:{review,decision,blocked,disclosure}, counts}`。`_review_cards` 用一条 join 复刻 `store.review_evidence` 的当前候选选择（candidates→dispatches→verifications/control_verifications；`current_candidate_id` 为空时回退 `store.review_evidence`），并带 `head_sha/node_verification/control_verification/pushed/pr_url/push_error/thread_key`；`_decision_cards` 由 staged 工单、`scheduler.online_repo_targets`、`router:paused`/`router:blocked`、来源 24h 派工数、active cap、`source=watchdog` 和 `watchdog.signals` 计算 decision 代码；`_blocked_cards` 用 `router_info.mode/model_configured` 与 `router_turns.state='failed'`；`_disclosure_cards` 读 outbox failed 行与 `callback_url` 为空的 connector。卡片只带稳定的 `updated_at`/证据时间戳，不带 `age_s`/`generated_at`。`services/control/src/skein/ui_api.py` 的 `snapshot`（原 347-354）改为在 `db.read_snapshot` 内计算并新增 `inbox` 段；`stream_frames`/`create_ui_router`（原 386-506）传递 router_info/limit/两个 review 策略；新增 `GET /internal/inbox`。`services/control/src/skein/api.py` 的 `create_app` 新增 `console_inbox_limit` 参数并构造 `router_info={mode,model_configured,max_active,max_per_source_per_day}` 传给 `create_ui_router`（原 383-391）。`services/control/src/skein/router.py` 的 `state()`（原 244-258）增加 `model_configured` 与 `last_failure`，供 Agent 页与阻塞卡复用。
  - `services/control/src/skein/inbox.py`
  - `services/control/src/skein/ui_api.py`
  - `services/control/src/skein/api.py`
  - `services/control/src/skein/router.py`
- **工单卷宗与跟进（后端写路径）** — `ui_api.py` 的 `_TRIGGER_FIELDS`（30-33）加入 `payload`；`_read_ticket_detail`（208-291）在同一 read_snapshot 内新增 `thread_triggers`（同 thread 全部 trigger，上限 200）、`thread_tickets`（同 thread 的其他工单，上限 50）与 `decisions`（audit 按 ticket_id 查询，上限 100，detail 解析为 JSON）；原有 ticket/thread/triggers/dispatches/workers/verifications/control_verifications/receipt/review 字段不变。`api.py` 新增 `FollowupIn` 与 `POST /internal/tickets/{ticket_id}/followup`：只允许 `store.ACTIVE_TICKET_STATES`，`external_id=f'console:{ticket_id}:{client_id}'`，source/thread_key 取自工单与 thread，actor=`principal.label`，payload 带 `via=console/ticket_id`，经 `triggers.ingest` 落库后 `hub.deliver`；retryable 返回 503 `steer_pending`，成功/重放返回 `{created,trigger_id,state,reason,ticket_id,direct}`；首次创建写 `ticket.followup` 审计。`access.py` 新增 `TICKET_FOLLOWUP`（ADMIN，不加入 HUMAN_ONLY），`DESCRIPTIONS` 同步；outbox retry 复用 `CONNECTOR_MANAGE`。`notify.py` 新增 `Notifier.retry(row_id, actor)`：校验 payload 里的 connector 目标，只重置 failed/pending 行（`attempts=0,next_attempt_at=now,last_error=''`），写 `outbox.retry` 审计；`api.py` 新增 `POST /internal/outbox/{outbox_id}/retry`。
  - `services/control/src/skein/ui_api.py`
  - `services/control/src/skein/api.py`
  - `services/control/src/skein/access.py`
  - `services/control/src/skein/notify.py`
- **Schema 增量与审计可读** — `SCHEMA_VERSION` 4→5；`audit` 表新增 `ticket_id TEXT NOT NULL DEFAULT ''`，`db.record_audit`（383-387）从 `detail['ticket_id']` 自动写入；`triggers` 增加 `(ticket_id,created_at)` 索引，`router_turns` 增加 `(state,finished_at)` 索引；`migrate`（358-372）接受 0/3/4/5，用 `PRAGMA table_info` 守卫 `ALTER TABLE`，新增列后用 Python 解析旧 `detail` 回填 `ticket_id`（不依赖 SQLite JSON1），再创建 `idx_audit_ticket`。注意：audit 索引必须在 ALTER 之后创建，不能写进 `executescript(SCHEMA)`，否则 v4 升级会在列不存在时失败。不新增 conversations/decisions/assignees 等表。
  - `services/control/src/skein/db.py`
- **配置、安装与文档键同步** — `config.py` 新增 `console_inbox_limit: int = 50`，`from_env` 解析 `SKEIN_CONSOLE_INBOX_LIMIT`（0/空=50，1–200，>200 截断，非数字 ValueError）；`__main__.py` 的 `build`（89-117）把它传给 `create_app`；`.env.example` 的 Core 段加注释行；`docs/configuration.md` 的 Core 表加一行；`deploy/scripts/install-control.sh` 的 `OPTIONAL` 数组（37-59）加入 `SKEIN_CONSOLE_INBOX_LIMIT`，避免运维设置被静默丢弃。
  - `services/control/src/skein/config.py`
  - `services/control/src/skein/__main__.py`
  - `.env.example`
  - `docs/configuration.md`
  - `deploy/scripts/install-control.sh`
- **控制台视图与类型** — 新增 `services/console/src/components/InboxCard.vue`：按 kind/decision 渲染工作、状态、需要的决定、证据摘要与深链，按 `ticket.review/ticket.operate/connector.manage` 决定按钮可见性。新增 `services/console/src/components/FollowupComposer.vue`：工单页输入框，生成 `client_id`，提交 `followupTicket`，503 时保留草稿与 client_id 并提示已记录待投递。`HomeView.vue` 的 `/inbox` 首屏改为「待我处理」：标题（原 656）、四组卡片、每卡深链；`applySnapshot`（553-563）同时应用 `snapshot.inbox`，轮询 `load`（525-551）增加 `fetchInbox`；现有编队图/节点健康/动态/验收账本降为次级（原 677-1070），三条 lane（789-959）由 inbox 分组替代。`TicketDetailView.vue` 在现有决定区/证据区（468-612）之上渲染 `thread_key/source/原讨论链接`、`thread_triggers` 讨论、`thread_tickets`、`decisions` 时间线（替换 614-630 的只读 ticket triggers），并加入 FollowupComposer；保留 409 文案映射（44-52）。`App.vue` 把「今日」改为「待我处理」（150），路由 path 与 `/today` 重定向不变（`router.ts:18-20`）。`api.ts` 增加 Inbox/InboxItem/TicketDecision 类型、`TriggerRecord.payload`、`TicketDetailResponse` 新字段、`fetchInbox/followupTicket/retryOutbox`；`live.ts` 的 `Snapshot` 增加可选 `inbox`（兼容旧控制面）；`labels.ts` 增加 inbox kind/decision/audit action 的中文映射。`AgentView.vue` 显示 `model_configured=false` 与 `last_failure` 横幅；`EventsView.vue` 在 Thread 抽屉渲染 payload 的 severity/labels/links（只接受 http(s)）。
  - `services/console/src/views/HomeView.vue`
  - `services/console/src/views/TicketDetailView.vue`
  - `services/console/src/views/AgentView.vue`
  - `services/console/src/views/EventsView.vue`
  - `services/console/src/App.vue`
  - `services/console/src/api.ts`
  - `services/console/src/live.ts`
  - `services/console/src/labels.ts`
  - `services/console/src/components/InboxCard.vue`
  - `services/console/src/components/FollowupComposer.vue`
- **测试与冒烟** — 新增 `services/control/tests/test_inbox.py` 覆盖四组卡片与 decision 代码；`test_ui_api.py` 增加 thread/payload/decisions 断言；`test_api.py` 增加 followup 的权限、幂等、终态 409 与 review→revising 续办；`test_stream.py` 更新 snapshot 精确键并增加 inbox-only 变更帧；`test_db.py` 增加 v4→v5 回填；`test_config.py` 增加 limit 默认/截断；`test_router.py` 增加 state 新字段；`test_access.py` 增加 followup 授权；`test_notify.py` 增加 outbox retry。`deploy/scripts/console-smoke.mjs` 增加 `/internal/inbox` 与详情 `thread/decisions` 键检查。
  - `services/control/tests/test_inbox.py`
  - `services/control/tests/test_ui_api.py`
  - `services/control/tests/test_api.py`
  - `services/control/tests/test_stream.py`
  - `services/control/tests/test_db.py`
  - `services/control/tests/test_config.py`
  - `services/control/tests/test_router.py`
  - `services/control/tests/test_access.py`
  - `services/control/tests/test_notify.py`
  - `deploy/scripts/console-smoke.mjs`
- **文档更新** — `docs/console.md` 重写 Pages/交互约定/实时段：`/inbox` = 待我处理，`/tickets/:id` = 卷宗，补 `/internal/inbox`、followup、decisions、payload、`SKEIN_CONSOLE_INBOX_LIMIT`；`docs/zh-CN/console.md` 顶部加「此页已过期，以英文页为准」提示；`docs/architecture.md` 的 Console 段（121-127）改为「待我处理 / 卷宗 / 运行」，说明 inbox 是只读投影、不新增实体，trigger loop 补一条「工单页跟进经同一 trigger/thread 路径」；`docs/status.md` 增加 inbox、卷宗、followup、outbox retry 行并更新 Console 行。
  - `docs/console.md`
  - `docs/zh-CN/console.md`
  - `docs/architecture.md`
  - `docs/status.md`

## Schema
- `audit` [ADD COLUMN ticket_id TEXT NOT NULL DEFAULT ''] — 让决定时间线可按工单查询。`db.record_audit` 从 `detail['ticket_id']` 自动写入，所有 ticket-scoped 审计（review/dispatch/candidate/verification/pr/resume/followup）无需改调用点即命中；没有 ticket_id 的审计保持空串。
- `audit` [CREATE INDEX idx_audit_ticket ON audit (ticket_id, created_at)] — 覆盖 `GET /internal/tickets/{id}` 的 decisions 查询。必须在 v4 升级的 ALTER TABLE 之后创建；不要放进 `executescript(SCHEMA)`，否则旧库在列不存在时建索引失败。
- `triggers` [CREATE INDEX idx_triggers_ticket ON triggers (ticket_id, created_at)] — 工单详情/时间线当前只按 thread 和 state 有索引，按 ticket_id 读取是新增查询；纯增量索引。
- `router_turns` [CREATE INDEX idx_router_turns_state ON router_turns (state, finished_at)] — 收件箱模型阻塞卡按 `state='failed'` + 24h 窗口查询；纯增量索引，避免每次快照全表扫描。
- `SCHEMA_VERSION` [4 → 5（仅增量，不是 ADR-0003 的完整 Schema v5）] — `migrate` 接受 0/3/4/5；新库由 `SCHEMA` 直接带列，v4 库由 `PRAGMA table_info` + `ALTER TABLE` 加列，再用 Python 解析旧 `detail` JSON 回填 `ticket_id`（不依赖 JSON1），最后建索引。回填失败的畸形 detail 保留空串，不删除审计。不新增 conversations/context_bundles/memory_blocks 等 ADR-0003 表。

## API
- `GET /internal/inbox` — 新增内部只读端点（`create_ui_router` 内，继承 `read`）。返回 `{groups:{review,decision,blocked,disclosure}, counts}`；每组最多 `SKEIN_CONSOLE_INBOX_LIMIT` 张卡，`counts` 是未截断的全量。卡片字段：`id/kind/href/ticket_id/ticket_code/title/source/thread_key/status/updated_at/decision/evidence`；不返回 `age_s/generated_at` 等易变值。
- `GET /internal/snapshot` — 修改：在 `db.read_snapshot` 内计算，新增 `inbox` 段。原 `summary/signals/tickets/topology/triggers` 不变；`inbox` 与 `/internal/inbox` 同构，供轮询和测试使用。
- `GET /internal/stream` — 修改：`event: snapshot` 帧携带 `inbox`。因为 inbox 只含稳定字段，`StreamState` 的 sha256 静默判定仍然有效；控制面自己的验证结果/outbox 失败/连接器配置变化都能推动新帧。
- `GET /internal/tickets/{ticket_id}` — 修改：新增 `thread_triggers`（同 thread 全部 trigger，上限 200）、`thread_tickets`（同 thread 其他工单，上限 50）、`decisions`（audit 按 `ticket_id` 的时间线，上限 100，`detail` 为解析后的对象）；`triggers[]` 新增 `payload`。原有 receipt/review/candidate/verification 字段全部保留。
- `GET /internal/triggers` — 修改：`_TRIGGER_FIELDS` 加入 `payload`，事件页可见 severity/category/labels/links；查询参数与上限不变（`ui_api.py:107-127`）。
- `GET /internal/threads/{thread_id}` — 修改：同样返回 trigger `payload`，供 EventsView 的 Thread 抽屉显示来源链接和标签；原有 thread/tickets/triggers 结构不变（`ui_api.py:438-462`）。
- `POST /internal/tickets/{ticket_id}/followup` — 新增内部写端点，权限 `ticket.followup`（ADMIN，access.py 定义，路由用 `require(...)`）。Body `{text, client_id}`；只允许 `staged/assigned/running/review/revising`；写入 trigger（source=工单 source，thread_key=同一 thread，external_id=`console:{ticket_id}:{client_id}`）后再 `hub.deliver`；review+候选会转 `resume` 并由新 Worker 从候选 head 续办；terminal 工单 409 `ticket_not_actionable`；同一 client_id 重放 `created=false`；transport 暂不可用 503 `steer_pending`（已持久化，重试同 client_id）。
- `POST /internal/outbox/{outbox_id}/retry` — 新增内部运维端点，权限 `connector.manage`（ADMIN，access.py 已有）。只重置 `failed`/`pending` 且回调目标仍存在的行（attempts=0、next_attempt_at=now、last_error 清空），写 `outbox.retry` 审计；目标缺失/已撤销返回 409，已 done 返回 409，不存在 404。
- `GET /internal/router/state` — 修改：在现有 mode/paused/budgets/active_dispatches/blocked 上增加 `model_configured`（网关+模型名是否齐全）与 `last_failure`（最近一次 failed router_turn 的 error/batch_size/时间）。Agent 页据此显示模型不可用横幅；权限仍为 `read`。
- `POST /api/v1/triggers` — 公开 connector API，本包不改。GitHub adapter 继续用它提交 source/thread_key/title/description/requester/severity/category/labels/links（`public_api.py:63-74,173-236`）；控制台从同一 tickets/threads/triggers 表读取，因此 GitHub 来源与其它来源共用一份状态。本包只用 fake connector 做离线契约测试，不新增公开字段。
- `GET /api/v1/tickets/{ref}` — 公开 connector API，本包不改。返回的 `url` 仍是 `/console/#/tickets/{id}`（`public_api.py:138`）；本包刻意保留 `/tickets/:id` path 和 `/today` 重定向（`router.ts:18-20`），所以外部深链不失效。

## 配置
- `SKEIN_CONSOLE_INBOX_LIMIT` = `50` — 收件箱每组（review/decision/blocked/disclosure）最多返回的卡片数，同时约束 `/internal/inbox` 与 SSE snapshot 的体积和查询量。0/空按 50，1–200 有效，超过 200 截断，非数字启动即 ValueError。默认只影响新收件箱；tickets 列表、review 门禁、SSE 2s/15s 间隔等旧行为不变。

## 控制台
- /inbox — 默认首屏「待我处理」。四组卡片：待验收（review/revising，含当前候选、节点/控制面验证、推送与 PR）、待决定（staged 的阻塞原因、卡住的派工）、模型不可用阻塞（mode/model_configured/最近失败/受影响待派数）、披露例外（outbox 投递失败、连接器无回调地址）。每卡含工作、状态、需要的决定、证据摘要与深链；空组说明缺什么。现有编队图、节点健康、动态、验收账本降为次级内容；导航「今日」改为「待我处理」。
- /tickets/:id — 工单卷宗。在现有验收决定区、交付证据、执行/派工/验证技术区之上，补：thread_key/source/external_id 与原讨论链接；同 thread 的全部 trigger（含 severity/labels/links，标明属于哪张工单）；同 thread 其他工单；决定时间线（actor/action/decision/head_sha/时间，来自 audit）；当前候选 SHA；节点与控制面验证；PR；跟进输入框（提交后 review→revising 或直投当前 Worker）。
- /agent — 在 Router 聊天/暂停控制旁增加模型状态横幅：`model_configured=false` 时说明 model 模式没有网关、聊天只报状态、主动派工回落到规则；有 `last_failure` 时显示最近失败时间、错误与受影响批大小。点击可回到收件箱的阻塞卡对应工单列表。
- /events — 事件流与 Thread 抽屉显示 trigger payload：severity、category、labels、links（仅渲染 http(s)）；打开同一 thread 可看到跨 ticket 的讨论上下文，作为卷宗的补充入口。
- /connectors — 披露例外卡片的配置入口。显示回调地址为空/已撤销的风险提示；admin 可在 outbox 卡片上直接重试可重试的回调，或跳到这里补 callback_url。

## 测试
- services/control/tests/test_inbox.py::test_review_card_matches_review_evidence — seed 一张 review 工单（candidate+dispatch+verification+control_verification）；卡片 `head_sha/candidate_id/node_verification/control_verification` 与 `store.review_evidence` 完全一致；`decision == 'review_candidate'`。
- services/control/tests/test_inbox.py::test_review_card_waits_for_required_control_verification — `require_control_verification=True` 且控制面状态为 missing 时，卡片 `decision == 'wait_for_control_verification'`、`approvable is False`；把控制面行改成 passed 后变为 `review_candidate`。
- services/control/tests/test_inbox.py::test_review_card_uses_current_candidate_not_newest_dispatch — 存在两个 dispatch，最新 dispatch 不是 `tickets.current_candidate_id` 指向的候选；卡片使用当前候选的 head/verification，和 `GET /internal/tickets/{id}` 的 receipt 一致。
- services/control/tests/test_inbox.py::test_staged_card_names_each_blocker — 参数化覆盖：无在线节点→`connect_node`；rules 模式两个在线 target→`choose_repo_target`；`router:paused=1`→`resume_router`；active cap→`active_cap`；来源 24h 派工达上限→`source_daily_cap`；source=watchdog→`watchdog_requires_human`；Router off→`dispatch`。证据里带 `repo_targets/blocked_reason`。
- services/control/tests/test_inbox.py::test_stuck_signal_is_a_decision_card_and_does_not_duplicate_review — `watchdog.signals` 的 dispatch_timeout 生成一张 `inspect_stuck_dispatch` 卡；同一 ticket 在 review 时只出现 review 卡，不重复出现在 decision 组；卡片 evidence 含 signal_kind/detail 且不含 age_s。
- services/control/tests/test_inbox.py::test_blocked_card_when_model_mode_has_no_gateway — `router_info={mode:'model',model_configured:False,...}` 时出现一张 `configure_model` 卡，evidence 含 `fallback='rules'` 与 staged 数；`counts.blocked >= 1`。
- services/control/tests/test_inbox.py::test_blocked_card_from_failed_router_turn — 插入 `router_turns(state='failed', error='gateway down', batch_size=3)`；出现 `retry_model` 卡，evidence 含 `failed_turns/last_error/batch_size`；24h 之外的失败不计入。
- services/control/tests/test_inbox.py::test_disclosure_cards_for_parked_outbox_and_missing_callback — `outbox(state='failed', attempts=10)` 生成 `retry_callback` 卡并解析 payload 的 ticket code/title；`connectors(callback_url='')` 且有在途工单时生成 `configure_callback` 卡；`counts.disclosure` 等于两张卡。
- services/control/tests/test_inbox.py::test_inbox_is_source_agnostic_for_a_github_thread — 以 `source='github'`、`thread_key='acme/repo#42'`、payload links 写入 trigger；卡片 `source/thread_key/href` 正确，没有 GitHub 专用分支；`GET /internal/tickets/{id}` 的 thread_triggers 能看到同一链接。
- services/control/tests/test_ui_api.py::test_ticket_detail_includes_thread_context_payload_and_decisions — 同一 thread 上两张工单和两条 trigger；详情 `thread_triggers` 含跨工单消息、`payload.links/labels/severity` 可见；`thread_tickets` 只含另一张；`decisions` 只含本工单的 review/candidate 审计，包含 actor/action/decision/head_sha，顺序按时间。
- services/control/tests/test_api.py::test_console_followup_resumes_from_the_current_candidate — 复刻 test_candidate_continuity 的真实 WebSocket 流程：review 工单有候选→`POST /internal/tickets/{id}/followup`→响应 `state='routed'`/`reason='resume_dispatched'`→节点收到 `worker.create` 且 `resume.head_sha` 等于候选 head→工单变 `revising`→旧候选 approve 返回 409 `followup_pending`。
- services/control/tests/test_api.py::test_console_followup_is_idempotent_and_permissioned — 同一 `client_id` 重放只产生一个 trigger 且第二次 `created=false`；同一 client_id 不同正文返回 409；member 提交 403；admin 提交 200；done/rejected 工单返回 409 `ticket_not_actionable`。
- services/control/tests/test_stream.py::test_snapshot_has_inbox_and_inbox_only_change_emits_a_frame — `set(snap) == {'summary','signals','tickets','topology','triggers','inbox'}`；`set(snap['inbox']) == {'groups','counts'}`；插入一个 callback_url 为空的 connector 后第二次 `StreamState.frame` 返回 `event: snapshot`；只让时间流逝不会产生帧。
- services/control/tests/test_db.py::test_v4_database_gains_audit_ticket_id_and_backfills — 构造只有旧 audit 表的 v4 库，写入 detail 带 ticket_id 的 review 审计；`db.migrate` 返回 5；列存在、`idx_audit_ticket` 存在、旧行回填为 t-1；畸形 detail 保持空串；新 `record_audit` 自动写 ticket_id。
- services/control/tests/test_config.py::test_console_inbox_limit_default_and_clamp — 默认 50；`SKEIN_CONSOLE_INBOX_LIMIT=0`→50；`=500`→200；`=abc` 抛 ValueError。
- services/control/tests/test_router.py::test_state_reports_model_configuration_and_last_failure — 无模型客户端的 Router `state()['model_configured'] is False`、`last_failure is None`；插入 failed turn 后 `last_failure` 含 error/batch_size/时间。
- services/control/tests/test_notify.py::test_retry_resets_a_parked_row_and_audits — 10 次失败的 outbox 行经 `Notifier.retry` 变回 pending、attempts=0、next_attempt_at 约等于 now、last_error 清空；写 `outbox.retry` 审计；目标缺失时返回 `no_callback_target` 且行不变。
- console build — `cd services/console && npm ci && npm run build`（vue-tsc --noEmit + vite build）通过，覆盖新增 Inbox/Followup 组件与所有类型改动；离线可跑。

## 验收
- 默认入口：打开 `/console/` 或 `/inbox` 首屏是「待我处理」；`/today` 仍重定向 `/inbox`（`router.ts:18-20`），`/tickets/:id` 深链不变（`public_api.py:138`）。四组卡片每张都给出工作、当前状态、需要的决定、证据摘要和深链；没有事项的组说明缺什么，不塞演示数据。对应 1207 §2 目标架构第 58 行「原渠道回复 · Outbox · 待我处理」。
- 待验收证据绑定当前候选：卡片与工单详情使用同一 `store.review_evidence` 选择（`store.py:226-306`），显示候选 SHA、节点验证、控制面验证、是否推送与 PR；旧候选或新 head 不会串卡；验证门未通过时卡片标为等待而不是可验收。对应 1207 §3 P1「结果回到原讨论 / 过期候选无法验收」的证据要求。
- 两项工作并行可见：同一快照至少能同时显示两张独立工单的卡片（一张待验收、一张待派或阻塞），各有独立深链；一个来源的阻塞不隐藏另一个来源的卡片。对应 1207 §3 P1「至少两项工作同时推进」。
- 订阅直投与续办：工单页提交跟进后，若该工单有活跃写订阅则按既有 direct-through 直达当前 Worker；若工单在 `review` 且有候选，则状态变 `revising`、新 Worker 从候选 head 续办；旧候选的批准返回 409，控制台显示既有中文冲突提示。对应 1207 §3 P1 与 §4「最短放行用例」中的 A→B 续办、旧候选 409。
- 重复只生效一次：同一 `client_id` 的跟进重放只产生一个 trigger（第二次 `created=false`）；同一 `client_id` 配不同正文返回 409，不会静默改写。对应 1207 §3 P1「重复事件只生效一次」。
- 模型不可用：`/internal/router/state` 暴露 `model_configured` 与 `last_failure`；收件箱显示模型阻塞卡（模式、最近失败、受影响待派数）；待验收、派工、取消、跟进等显式操作仍可用，依赖模型判断的事项保持可见。对应 1207 §3 P1「模型不可用时，明确操作仍可执行，依赖判断的事项可见」。
- 披露例外：outbox `failed` 或连接器没有回调地址时，收件箱显示「原渠道未收到更新」的卡片，含 attempts/last_error/目标；`connector.manage` 可以重试可重试的行或跳转配置回调；重试/配置后卡片在下一帧消失。对应提案 §1「每个渠道只收到符合该受众权限的内容」与 1207 §2 的 Outbox/待我处理。
- 卷宗完整：`/tickets/:id` 显示 thread_key/source/原讨论链接、同 thread 的其他 trigger 与工单、决定时间线（actor/action/decision/head/时间）、当前候选 SHA、节点与控制面验证、PR、跟进输入框；不需要新 Conversation/Decision 实体。对应 1207 §2 第 84 行「MVP 用 Ticket、Thread 和工作记录承接连续性」与提案 §1「In a task view it shows the current target」。
- 来源一致：`source=github` 的 trigger 经 `POST /api/v1/triggers`（`public_api.py:173-236`）写入后，在收件箱与卷宗中和其它来源走同一投影，没有 GitHub 专用 core 分支或字段；GitHub adapter 本体不在本包，用 fake connector 离线验证。对应 1207 §3 P1「接入 Issue、PR 评论与控制台」的可复用交付链。
- 契约与迁移：SSE snapshot 新增 `inbox` 后 `test_stream` 的精确键断言更新并通过；v4→v5 只新增 `audit.ticket_id` 与索引，回填可测，旧 tickets/review/SSE 行为不变；`SKEIN_CONSOLE_INBOX_LIMIT` 默认 50，`.env.example`、`docs/configuration.md`、安装器齐全。对应 AGENTS.md 的新配置键与默认值规则。

## 依赖
- 无

## 开放问题
- 「待我处理」是否需要按人指派？现有 schema 没有 assignee/owner，1207 §2/§3 也只要求工作记录与角色权限。本包按角色队列实现（READ 可见，动作由 `ticket.review/ticket.operate/ticket.followup` 控制）。如果评审要求「分配给我」，需要单独评审一个最小 additive 字段/表。
- 披露例外的边界：本包把 outbox 投递失败与 connector 无 callback 作为可观测例外。如果评审期望的是「内部证据不得外发」的披露策略引擎，那属于 egress/disclosure 工作包，不应塞进控制台投影。
- Schema 版本命名：1207 第 84 行说「不做完整 Schema v5 迁移」；本包只做 `audit.ticket_id` 的增量并建议 `SCHEMA_VERSION 4→5`。是否接受这个版本号，还是保持 4 并在每次启动幂等 ensure column？
- 控制台是否引入 vitest/@vue/test-utils 来覆盖关键 409 文案和 inbox 组件？本包默认只加后端 pytest + `vue-tsc` build，避免为 P1 扩大前端依赖和 CI 面；若要求控制台单测，需要确认新增依赖与 CI test 步骤。
- 全局输入框（同一消息多个请求、模糊指令先给候选任务、跨工作并行）属于 Router chat/WP-ROUTER；本包只做 `ticket detail` 的跟进输入框。确认这个边界，避免两个包重复实现输入框。
- 决定时间线目前只覆盖 `audit.detail` 带 `ticket_id` 的动作（review/dispatch/candidate/verification/pr/resume/followup）。steer 相关审计只有 trigger_id/worker_id，没有 ticket_id；是否需要在本包补齐这些 audit detail，还是接受卷宗暂不显示每次 steer？
- `revising` 工单放在「待验收」组（只能驳回、不能批准）还是只作为进行中计数？本包按现有 HomeView 行为放入 review 组并标 `wait_for_followup`，需要评审确认这是否符合「待我处理」的语义。
- 新增 UI 文案继续用中文（现状）还是为 English-first roadmap 抽 i18n？本包按现状中文，只在 `labels.ts` 集中新增映射。

## 风险
- SSE 成本与帧风暴：inbox 每 2s 对每个连接计算。若卡片带 `age_s`/`generated_at` 或把 watchdog 的 age 原样带入，`StreamState` 的 sha256 会每次变化，导致每 2s 推一帧。本包只带稳定时间戳，并用 `db.read_snapshot` 保证同帧一致；仍建议用 `SKEIN_CONSOLE_INBOX_LIMIT` 限制每组卡片数。
- 契约变更：snapshot 新增 `inbox` 会打破 `test_stream.py:18-23` 的精确键断言；trigger 新增 `payload` 会增加 events/snapshot 体积；ticket detail 新增字段是 additive 但外部若有严格 schema 校验会感知。内部 API 无版本号，必须同仓更新测试与文档。
- 审计回填不完整：v4 旧行里 steer/release 等 detail 没有 ticket_id，回填只能保留空串，卷宗看不到这些事件；新写入的 ticket-scoped 审计才会命中。若要求完整时间线，需要在 channel.py 的少量审计 detail 补 ticket_id。
- 跟进语义容易被误解：从 review 工单提交跟进不是验收，而是把工单推进到 revising 并启动新 Worker；503 表示 trigger 已落库但传输暂不可用，必须用同一 client_id 重试，不能用新 id 重发。UI 文案和错误处理要明确。
- 权限漂移：新增 `ticket.followup` 必须只改 `access.py` 并在路由用 `require(...)`；outbox retry 复用 `connector.manage`。若在路由或前端另判角色，会破坏唯一权限源（AGENTS.md:26-27）。
- Outbox 重试是 at-least-once：如果上一次 POST 已成功但响应丢失，手工重试可能重复回调。`notify.py` 已声明 callback 是 hint、ticket API 是 source of truth；文档和 UI 要把这一点说清楚。
- 控制台 HomeView 体量大：原文件 2000+ 行，直接改容易引入死代码和响应式回归。应把卡片/输入框拆成 `InboxCard.vue` 与 `FollowupComposer.vue`，保留 `/inbox`、`/today`、`/tickets/:id` path，并用 `npm run build` 做类型门禁。
- 模型不可用的判断是配置事实，不是健康探针：`model_configured=false` 能确定「没有网关」；网关在线但报错只能靠 `router_turns.state='failed'` 体现。卡片文案应说「最近失败」，不要声称「当前一定不可用」。
- 本 worktree 缺 `4800d96` 的 docs-only 提交：`docs/super-agent/*` 与 `docs/README` 的提案区不在检出中，直接改文档后 `make check-docs` 可能失败。实施前先 rebase/merge 到 `origin/develop@4800d96`。
- GitHub 来源的端到端验收依赖外部 adapter：本包只用 `source=github` 的 fake trigger 验证同一投影；真实 Issue/PR 评论、thread_key 绑定和回原 PR 需要在 GitHub connector 工作包/部署 profile 联调。
- 所有测试与文档必须离线且不含真实域名/凭据/内部 hostname；新增示例只用 `example.com` 与占位仓库（AGENTS.md:24-25）。

---

# WP-CROSS · WP-CROSS · Schema 迁移、权限、配置、文档与测试策略

- phase: cross / size: L

## 目标
为 P1/P2 的横切能力定稿一套可复用的 additive schema v4→v5（MVP 子集）迁移、权限矩阵扩展、配置键与文档/测试约定，同时保证旧 Ticket→Worker→验证→人工验收闭环不坏。

## 现状
基线为 origin/develop@4800d96，本 worktree HEAD 2ea6f4e，代码逐行相同，仅缺 docs-only 提交 4800d96，因此 docs/super-agent/* 与 docs/zh-CN/architecture-mvp-20261207.zh-CN.md 只在主检出。控制面 schema v4：db.py:18 SCHEMA_VERSION=4；db.py:358-372 的 migrate 只接受 0/3/4，整份 SCHEMA 用 IF NOT EXISTS 重建，没有列级 ALTER、迁移步骤表、显式事务或备份；核心表定义见 db.py:21-310。权限只由 access.py:23-66 定义 9 项控制台权限和 3 项连接器权限，HUMAN_ONLY 仅 ticket.review/router.chat（access.py:52），allows 只有 kind/role/permission 三维（access.py:81-89）。配置集中在 config.py:52-141，from_env:143-346 一处解析，尚无 incidents/recovery/external PR review/decisions/bindings 的键。文档仍写旧库拒绝启动（CONTRIBUTING.md:80-82、docs/control-plane.md:77-79、docs/deployment.md:86-89）；.env.example:113-145 与 docs/configuration.md:106-135 是键清单权威但已有缺行（SKEIN_VERIFIER_TIMEOUT/FETCH 只在 .env.example，SKEIN_CONSOLE_DIR 只在 configuration.md），安装器漏 SKEIN_GITHUB_API/SKEIN_GITHUB_PR_DRAFT/SKEIN_CONSOLE_DIR（deploy/scripts/install-control.sh:37-59）。测试离线：tests/helpers.py:53-77 用 tmp_path SQLite + TestClient + HeaderAuthenticator；301 个 pytest、48 个 node --test、CI 见 .github/workflows/ci.yml:16-99。

## 改动
- **迁移框架：版本门禁、事务、备份** — 把 SCHEMA_VERSION 从 4 提到 5（MVP 子集 v5，明确不是 ADR-0003 的完整 v5）。重写 db.migrate(conn, *, backup=True)：接受 0/3/4/5；user_version>5 抛 'newer release'，其他未知值抛 'older release'；文件库升级前用 sqlite3.Connection.backup 写 <db>.pre-v5-<ts>.bak（SKEIN_MIGRATION_BACKUP 控制，默认 1，chmod 600），失败则不迁移。DDL、ALTER、去重、回填、唯一索引、PRAGMA user_version=5 全部在 BEGIN IMMEDIATE 内，异常 ROLLBACK。SCHEMA 按语句拆分逐条执行，避免 executescript 的隐式提交；PRAGMA table_info 用位置索引读取，兼容 tests/test_db.py:47 那种普通 sqlite3 连接。新增 schema_migrations(name, applied_at, detail) 记录 v3→v4、v4→v5 步骤。新增 tests/fixtures/schema_v4.sql，冻结 4800d96 的 v4 DDL，作为升级测试基线，避免用当前 SCHEMA 冒充旧库。
  - `services/control/src/skein/db.py`
  - `services/control/tests/fixtures/schema_v4.sql`
- **MVP 子集表、现有表加列与索引** — 新增 schema_migrations、thread_bindings、work_messages、routing_decisions、decisions、services、incidents、incident_events、runbooks、runbook_versions、recovery_actions、external_prs、pr_reviews、artifacts 共 14 张表。现有表只加列：triggers 加 event_type/channel/audience/channel_message_id/verified_by/work_kind/work_id；tickets 加 kind/assignee；workers 加 role；audit 加 ticket_id/work_kind/work_id。所有新列 NOT NULL 带常量默认值，不在 ALTER TABLE ADD COLUMN 上使用 UNIQUE 或 REFERENCES（SQLite 限制）。唯一/部分索引一律在回填之后创建，避免存量重复行让 CREATE UNIQUE INDEX 失败；详细列定义见 schema 字段。
  - `services/control/src/skein/db.py`
- **回填顺序与运行时双写** — 迁移回填顺序固定：1) 从 subscriptions JOIN threads 取 active write，按 thread 选 created_at 最新一行写 thread_bindings；2) 没有 binding 的 thread 从 status NOT IN ('done','rejected') 的 tickets 按 created_at 最新补一条；3) 从 triggers.ticket_id 非空行写 work_messages（id=wm-<trigger_id>，INSERT OR IGNORE）；4) 从 audit action='review' 的 detail JSON 写 decisions（id=dec-<audit_id>，version 按 ticket 递增）；5) 分块把 audit.detail 的 ticket_id/work_kind/work_id 回填到新列；6) 创建唯一索引。运行时：triggers.ingest 在同一 BEGIN IMMEDIATE 内插入 work_messages 并调用 bindings.bind_thread；store.apply_review 在同一事务内写 decisions 与 audit；channel._on_worker_created 在同一写事务内先 bind_thread（释放同 thread 其他 active write subscription）再发 dispatch；store.apply_review 在 done/rejected 时释放 work binding。
  - `services/control/src/skein/db.py`
  - `services/control/src/skein/triggers.py`
  - `services/control/src/skein/store.py`
  - `services/control/src/skein/channel.py`
- **决策、绑定领域模块与路由** — 新增 decisions.py：record_decision(conn, ...)、latest_decision(conn, work_kind, work_id)、decisions_for_work(conn, ...)、WORK_KINDS=('ticket','incident','external_pr')、DECISION_KINDS=('review','binding','recovery','pr_review','access')；只记录决定，不做鉴权，也不管理事务，调用方必须在已有写事务内调用。新增 bindings.py：bind_thread/release_thread/release_work/active_binding/bindings_for_thread；bind_thread 释放同 thread 其他 active write binding 和 subscription，然后用 ON CONFLICT 激活当前 binding；同样不管理事务。store.apply_review 在既有 BEGIN IMMEDIATE 内调用 record_decision（kind='review'，记录 candidate_id/dispatch_id/head_sha/evidence/policy_version），并在 audit detail 加 decision_id。新增 work_api.py，create_work_router(conn, require) 注册 /internal/decisions 与 /internal/threads/{thread_id}/bindings 的读写路由；api.py:383-402 的 include_router 处挂载。
  - `services/control/src/skein/decisions.py`
  - `services/control/src/skein/bindings.py`
  - `services/control/src/skein/work_api.py`
  - `services/control/src/skein/store.py`
  - `services/control/src/skein/channel.py`
  - `services/control/src/skein/triggers.py`
- **权限矩阵扩展** — access.py 新增 5 个控制台权限：DECISION_VIEW='decision.view'（MEMBER，加入 HUMAN_ONLY，机器/连接器不可见内部决定）、BINDING_MANAGE='binding.manage'（ADMIN，机器可用）、INCIDENT_MANAGE='incident.manage'（ADMIN，机器可用，供自动化/信号建 incident）、RECOVERY_OPERATE='recovery.operate'（ADMIN，HUMAN_ONLY）、PR_REVIEW='pr.review'（ADMIN，HUMAN_ONLY）。更新 ROLE_GRANTS、HUMAN_ONLY、DESCRIPTIONS；CONNECTOR_GRANTS 不变。api.py 的 require(*permissions, human=False) 保持唯一鉴权入口，新增 decision_view=require(DECISION_VIEW,human=True)、binding_manage=require(BINDING_MANAGE)、incident_manage=require(INCIDENT_MANAGE)、recovery_operate=require(RECOVERY_OPERATE,human=True)、pr_review=require(PR_REVIEW,human=True)；任何新路由不得在函数体内判角色。
  - `services/control/src/skein/access.py`
  - `services/control/src/skein/api.py`
- **配置键与接线** — Config 增加字段并在 from_env 解析校验：SKEIN_MIGRATION_BACKUP（默认 1）、SKEIN_ROUTER_MAX_BATCH（默认 8，1..32）、SKEIN_DECISION_RETENTION_DAYS（默认 0）、SKEIN_ARTIFACT_RETENTION_DAYS（默认 0）、SKEIN_INCIDENTS（默认 off，off|on）、SKEIN_RECOVERY（默认 off，off|command|module:<module>:<factory>）、SKEIN_RECOVERY_COMMAND（默认空）、SKEIN_RECOVERY_TARGETS（默认 {}）、SKEIN_RECOVERY_TIMEOUT（默认 300）、SKEIN_PR_REVIEW（默认 off，off|on）、SKEIN_PR_REVIEW_COMMENT（默认 0，严格布尔，不允许空/未知值 fail open）。SKEIN_RECOVERY=command 时强制要求 COMMAND 与 TARGETS；SKEIN_PR_REVIEW=on 但未配置 forge 时 __main__.build 拒绝启动。__main__.build 把新值传入 create_app/Router（router_max_batch、incidents_enabled、recovery_executor、pr_review_enabled、pr_review_comment）；db.migrate 接收 cfg.migration_backup。.env.example 与 docs/configuration.md 同步加行；install-control.sh 的 OPTIONAL 增加全部新键，JSON_VARS 加 SKEIN_RECOVERY_TARGETS，QUOTED_VARS 加 SKEIN_RECOVERY_COMMAND，并顺手补上漏掉的 SKEIN_GITHUB_API、SKEIN_GITHUB_PR_DRAFT、SKEIN_CONSOLE_DIR。
  - `services/control/src/skein/config.py`
  - `services/control/src/skein/__main__.py`
  - `.env.example`
  - `docs/configuration.md`
  - `deploy/scripts/install-control.sh`
- **文档更新** — 新增 docs/schema-migrations.md，作为迁移与命名的权威约定：版本策略、additive-only、加列规则、唯一索引先回填后创建、回填顺序、幂等、备份/回滚、v4 fixture 测试契约、ADR-0003 边界与 work_kind 枚举。docs/README.md 的 Internals 增加该文链接。docs/status.md 增加 Schema migration、Thread bindings、Authorization decisions、Work messages、Routing decision log 行，并为 incidents/recovery/external PR review 标注 opt-in/Roadmap（以代码和测试为准）。docs/connectors.md 增加 audience/disclosure 一节，补充 event_type/channel_message_id/audience 可选字段，说明 /api/v1 永不返回 decisions/bindings/内部证据，回复仍走 ticket.status/ticket.candidate 回调。docs/architecture.md 增加 Work records 小节，更新三源真相、Router 决策记录、Console 工作面和“明确不做统一 Conversation/完整 v5”。docs/control-plane.md 更新模块表、路由表、数据表和迁移段落。docs/authentication.md 增加新权限矩阵表。docs/deployment.md 的 Upgrade and rollback 改写为原地迁移 + pre-v5 备份 + 恢复步骤。CONTRIBUTING.md:80-82 改为 additive 迁移规则，并要求 v(N-1) fixture 升级、二次 migrate 幂等、新版本拒绝、权限/配置文档测试。
  - `docs/schema-migrations.md`
  - `docs/README.md`
  - `docs/status.md`
  - `docs/connectors.md`
  - `docs/architecture.md`
  - `docs/control-plane.md`
  - `docs/authentication.md`
  - `docs/deployment.md`
  - `CONTRIBUTING.md`
- **测试与 CI** — test_db.py 改用 frozen v4 fixture，更新 user_version=13 的旧断言（13 现在是 newer-release，older 用 2），保留 schema 表集合断言并加 ADR-0003 表缺席断言。新增 test_migrations.py（升级保行、幂等、失败回滚、备份、重复 active write 回填、v5 自愈）。test_access.py 更新 member 精确集合、HUMAN_ONLY 精确集合、matrix_table 行数与新权限字符串。test_config.py 增加零配置默认与新枚举/严格布尔校验。新增 test_config_docs.py：用正则从 config.py 提取 SKEIN_* 键，断言 .env.example 与 docs/configuration.md 都包含，且 .env.example 没有 config.py 未解析的键；这会把 SKEIN_VERIFIER_TIMEOUT/FETCH、SKEIN_CONSOLE_DIR 等既有缺口变成红灯。新增 decisions/bindings/work_messages/routing_decisions/new_routes_permissions/artifacts/incidents/recovery/external_pr_review 测试。CI 在 control job 自动收集这些 pytest；新增 scripts job 跑 bash -n deploy/scripts/*.sh；Makefile 增加 test-migrations 快捷目标，不改变 make test 语义。
  - `services/control/tests/test_db.py`
  - `services/control/tests/test_migrations.py`
  - `services/control/tests/test_access.py`
  - `services/control/tests/test_config.py`
  - `services/control/tests/test_config_docs.py`
  - `services/control/tests/test_decisions.py`
  - `services/control/tests/test_bindings.py`
  - `services/control/tests/test_work_messages.py`
  - `services/control/tests/test_routing_decisions.py`
  - `services/control/tests/test_new_routes_permissions.py`
  - `services/control/tests/test_artifacts.py`
  - `services/control/tests/test_incidents.py`
  - `services/control/tests/test_recovery.py`
  - `services/control/tests/test_external_pr_review.py`
  - `.github/workflows/ci.yml`
  - `Makefile`
- **P2 路由与工作包接口** — incidents/recovery/external PR review 的具体 router 与执行器由 P2 工作包实现；本包在 create_app 签名预留 incidents_enabled、recovery_executor、pr_review_enabled、pr_review_comment，并在 config.py 定义权限与配置门。P2 只需在 api.py 的 include_router 区注册 router，并复用 require(INCIDENT_MANAGE)/require(RECOVERY_OPERATE,human=True)/require(PR_REVIEW,human=True)，不得新增第二套权限判断。SKEIN_RECOVERY=off 时 recovery 路由不注册（404）；SKEIN_PR_REVIEW=off 时 PR review 路由不注册（404）；SKEIN_INCIDENTS=off 时 incident/service 路由不注册（404），默认完全复现旧环境。
  - `services/control/src/skein/api.py`
  - `services/control/src/skein/config.py`
- **Schema 边界与命名约定** — 明确不做 ADR-0003 的 conversations、conversation_messages、conversation_participants、conversation_threads、conversation_edges、context_bundles、context_bundle_items、memory_blocks、memory_versions、sandboxes，也不给现有表加 conversation_id；所有跨工作引用用 work_kind/work_id（ticket|incident|external_pr）或 ticket_id/worker_id。不重命名/删除现有表，不把 workers 改成逻辑 Worker。新表命名用 thread_bindings/work_messages/decisions/routing_decisions 这类工作记录/绑定/决定词，避免把完整 v5 偷偷带回来；docs/schema-migrations.md 冻结枚举与不变量，供其他工作包引用。
  - `docs/schema-migrations.md`
  - `services/control/src/skein/db.py`

## Schema
- `db.migrate()` [迁移框架与版本门禁] — SCHEMA_VERSION=5；migrate(conn, *, backup=True) 接受 0/3/4/5；>5 报 newer-release；其他报 older-release。升级在 BEGIN IMMEDIATE 内逐条执行 SCHEMA、ALTER、回填、唯一索引，最后 PRAGMA user_version=5 并 COMMIT；异常 ROLLBACK。v5 启动只执行 IF NOT EXISTS 建表/索引，不重复回填。文件库升级前用 SQLite backup 写 <db>.pre-v5-<ts>.bak（SKEIN_MIGRATION_BACKUP=1 默认，chmod 600），备份失败则不迁移。SCHEMA 按分号拆分为独立语句执行，避免 executescript 隐式提交；PRAGMA table_info 用位置索引读取以兼容普通 sqlite3 连接。
- `schema_migrations` [新增表] — name TEXT PRIMARY KEY, applied_at REAL NOT NULL, detail TEXT NOT NULL DEFAULT '{}'。记录 v3_to_v4_control_verifications、v4_to_v5_columns、v4_to_v5_bindings、v4_to_v5_messages、v4_to_v5_decisions、v4_to_v5_audit_refs、v4_to_v5_indexes 等步骤；每步在同一事务内先查后写，失败随事务回滚。不通过 API 暴露。
- `thread_bindings` [新增表] — thread_id TEXT NOT NULL REFERENCES threads(id), work_kind TEXT NOT NULL DEFAULT 'ticket', work_id TEXT NOT NULL, mode TEXT NOT NULL DEFAULT 'write'（observe|write）, state TEXT NOT NULL DEFAULT 'active'（active|released）, created_at REAL NOT NULL, released_at REAL, PRIMARY KEY(thread_id, work_kind, work_id)。work_kind 取值 ticket|incident；external_pr 不绑 thread。索引 idx_thread_bindings_work(work_kind, work_id, state)、idx_thread_bindings_thread(thread_id, state)。
- `thread_bindings` [新增唯一部分索引] — CREATE UNIQUE INDEX IF NOT EXISTS idx_thread_bindings_one_active_write ON thread_bindings(thread_id) WHERE state='active' AND mode='write'。保证每个 Thread 至多一个 active write binding；observe binding 不受限。索引必须在回填之后创建，回填时按 thread 只选一条（subscription 优先，其次 newest active ticket）。
- `work_messages` [新增表] — id TEXT PRIMARY KEY, work_kind TEXT NOT NULL DEFAULT 'ticket', work_id TEXT NOT NULL, thread_id TEXT NOT NULL DEFAULT '', trigger_id TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT 'user'（user|worker|router|system）, actor TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', external_id TEXT NOT NULL DEFAULT '', audience TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL。索引 idx_work_messages_work(work_kind, work_id, created_at)。不存整段转录，只存跟进消息与引用；tickets.summary 继续作为派生读模型。
- `work_messages` [新增唯一部分索引] — CREATE UNIQUE INDEX IF NOT EXISTS idx_work_messages_trigger ON work_messages(trigger_id) WHERE trigger_id <> ''。一个 trigger 只对应一条 work message；回填从 triggers.ticket_id 非空行生成 id=wm-<trigger_id>，INSERT OR IGNORE。
- `routing_decisions` [新增表] — id TEXT PRIMARY KEY, trigger_id TEXT NOT NULL DEFAULT '', thread_id TEXT NOT NULL DEFAULT '', work_kind TEXT NOT NULL DEFAULT '', work_id TEXT NOT NULL DEFAULT '', decision TEXT NOT NULL（answer|route|create|dispatch|ask_human|ignore）, confidence REAL NOT NULL DEFAULT 0, model TEXT NOT NULL DEFAULT '', policy_version TEXT NOT NULL DEFAULT '', input_refs TEXT NOT NULL DEFAULT '[]', refs TEXT NOT NULL DEFAULT '[]', reason TEXT NOT NULL DEFAULT '', actor TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL。索引 idx_routing_decisions_thread(thread_id, created_at)、idx_routing_decisions_decision(decision, created_at)。不回填历史；只记录新 Router turn。
- `decisions` [新增表] — id TEXT PRIMARY KEY, work_kind TEXT NOT NULL DEFAULT 'ticket', work_id TEXT NOT NULL, kind TEXT NOT NULL（review|binding|recovery|pr_review|access）, actor TEXT NOT NULL DEFAULT '', decision TEXT NOT NULL（approve|reject|allow|deny|bind|release|authorize|execute|escalate|pass|request_changes|comment）, scope TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '', candidate_id TEXT NOT NULL DEFAULT '', dispatch_id TEXT NOT NULL DEFAULT '', head_sha TEXT NOT NULL DEFAULT '', evidence TEXT NOT NULL DEFAULT '{}', policy_version TEXT NOT NULL DEFAULT '', version INTEGER NOT NULL, created_at REAL NOT NULL。append-only；不是鉴权入口，不得被 access.py 调用。
- `decisions` [新增唯一约束与索引] — UNIQUE(work_kind, work_id, version)，version 由 record_decision 在同一事务内 SELECT COALESCE(MAX(version),0)+1 计算；索引 idx_decisions_work(work_kind, work_id, created_at)、idx_decisions_actor(actor, created_at)、idx_decisions_candidate(candidate_id) WHERE candidate_id <> ''。回填 audit action='review' 时按 ticket 分组递增 version。
- `triggers` [新增列] — event_type TEXT NOT NULL DEFAULT ''、channel TEXT NOT NULL DEFAULT ''、audience TEXT NOT NULL DEFAULT ''、channel_message_id TEXT NOT NULL DEFAULT ''、verified_by TEXT NOT NULL DEFAULT ''、work_kind TEXT NOT NULL DEFAULT ''、work_id TEXT NOT NULL DEFAULT ''。旧行 work_kind/work_id 留空；回填时 ticket_id 非空则 work_kind='ticket'、work_id=ticket_id。additive 列不带 UNIQUE/REFERENCES。
- `triggers` [新增索引] — idx_triggers_work(work_kind, work_id, created_at)，支持按工作查看入站事件；现有 UNIQUE(source, external_id) 仍是唯一幂等键，event_type/audience 等元数据不参与 _check_replay 的冲突判断，避免旧 connector 重试误报 409。
- `tickets` [新增列] — kind TEXT NOT NULL DEFAULT 'delivery'（delivery|feedback|ops），assignee TEXT NOT NULL DEFAULT ''。旧行默认 delivery/unassigned，行为不变；assignee 供控制台“待我处理”投影，不新建 assignee 表。
- `tickets` [新增索引] — idx_tickets_assignee(assignee, status)，供按人筛选 active ticket；现有 idx_tickets_status、idx_tickets_thread 不变。
- `workers` [新增列] — role TEXT NOT NULL DEFAULT 'worker'（worker|diagnose|review|verify）。旧行默认 worker；P2 只读诊断 Worker 用 diagnose，外部 PR 审阅 Worker 用 review；不改变 workers 作为节点执行记录的含义。
- `workers` [新增索引] — idx_workers_role(role, state)，供按角色筛选在线/忙 Worker。
- `audit` [新增列] — ticket_id TEXT NOT NULL DEFAULT ''、work_kind TEXT NOT NULL DEFAULT ''、work_id TEXT NOT NULL DEFAULT ''。record_audit(conn, actor, action, detail, *, ticket_id=None, work_kind=None, work_id=None) 默认从 detail 的 ticket_id/work_kind/work_id 提取；ticket_id 存在而 work_kind 为空时补 work_kind='ticket'、work_id=ticket_id。detail JSON 原样保留，旧调用点无需改。
- `audit` [新增索引与回填] — idx_audit_ticket(ticket_id, created_at)、idx_audit_work(work_kind, work_id, created_at)。迁移时分块（每 500 行）读取 detail JSON，把历史行的 ticket_id/work_kind/work_id 回填到列；JSON 解析失败的行留空并跳过，不阻断迁移。回填只在 user_version<5 时执行。
- `services` [新增表] — id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, owner TEXT NOT NULL DEFAULT '', environments TEXT NOT NULL DEFAULT '[]', repo_targets TEXT NOT NULL DEFAULT '[]', deployment_ref TEXT NOT NULL DEFAULT '', health_check TEXT NOT NULL DEFAULT '{}', dependencies TEXT NOT NULL DEFAULT '[]', state TEXT NOT NULL DEFAULT 'active', created_at REAL NOT NULL, updated_at REAL NOT NULL。P2 服务目录；不绑定任何真实域名/集群名。
- `incidents` [新增表] — id TEXT PRIMARY KEY, service_id TEXT NOT NULL REFERENCES services(id), environment TEXT NOT NULL DEFAULT '', severity TEXT NOT NULL DEFAULT 'normal', state TEXT NOT NULL DEFAULT 'open'（open|observing|recovered|escalated|closed）, title TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '', impact TEXT NOT NULL DEFAULT '', evidence TEXT NOT NULL DEFAULT '{}', observation_window_s INTEGER NOT NULL DEFAULT 0, opened_at REAL NOT NULL, recovered_at REAL, closed_at REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL。索引 idx_incidents_state(state, updated_at)、idx_incidents_service(service_id, opened_at)。
- `incident_events` [新增表与唯一部分索引] — id TEXT PRIMARY KEY, incident_id TEXT NOT NULL REFERENCES incidents(id), kind TEXT NOT NULL（signal|probe|deploy|forum|note）, source TEXT NOT NULL DEFAULT '', external_id TEXT NOT NULL DEFAULT '', payload TEXT NOT NULL DEFAULT '{}', observed_at REAL, created_at REAL NOT NULL。索引 idx_incident_events_incident(incident_id, created_at)；CREATE UNIQUE INDEX idx_incident_events_external ON incident_events(incident_id, kind, source, external_id) WHERE external_id <> ''，重复信号只落一条。
- `runbooks` [新增表] — id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, service_id TEXT NOT NULL REFERENCES services(id), state TEXT NOT NULL DEFAULT 'draft'（draft|enabled|disabled）, current_version INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL。只引用服务目录；不含部署凭据。
- `runbook_versions` [新增表] — runbook_id TEXT NOT NULL REFERENCES runbooks(id), version INTEGER NOT NULL, preconditions TEXT NOT NULL DEFAULT '[]', target TEXT NOT NULL DEFAULT '{}', actions TEXT NOT NULL DEFAULT '[]', rollback TEXT NOT NULL DEFAULT '[]', approval TEXT NOT NULL DEFAULT '{}', observation_window_s INTEGER NOT NULL DEFAULT 0, attempt_limit INTEGER NOT NULL DEFAULT 1, created_by TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, PRIMARY KEY(runbook_id, version)。append-only；状态与回退/升级条件随版本冻结，不原地改已启用版本。
- `recovery_actions` [新增表、唯一约束与目标锁] — id TEXT PRIMARY KEY, incident_id TEXT NOT NULL REFERENCES incidents(id), runbook_id TEXT NOT NULL REFERENCES runbooks(id), runbook_version INTEGER NOT NULL, target TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE, state TEXT NOT NULL DEFAULT 'proposed'（proposed|authorized|executing|unknown|succeeded|failed|escalated）, attempts INTEGER NOT NULL DEFAULT 0, attempt_limit INTEGER NOT NULL DEFAULT 1, observation_window_s INTEGER NOT NULL DEFAULT 0, decision_id TEXT NOT NULL DEFAULT '', evidence TEXT NOT NULL DEFAULT '{}', reason TEXT NOT NULL DEFAULT '', started_at REAL, finished_at REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL。索引 idx_recovery_actions_incident(incident_id, created_at)；CREATE UNIQUE INDEX idx_recovery_one_active_target ON recovery_actions(target) WHERE state IN ('authorized','executing','unknown')，同一目标同时只允许一个未结算动作；unknown 必须先 reconcile 才能重试。
- `external_prs` [新增表与唯一约束] — id TEXT PRIMARY KEY, repo_target TEXT NOT NULL DEFAULT '', repo_slug TEXT NOT NULL DEFAULT '', number INTEGER NOT NULL, url TEXT NOT NULL DEFAULT '', base_ref TEXT NOT NULL DEFAULT '', current_head_sha TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'open', work_kind TEXT NOT NULL DEFAULT '', work_id TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL, UNIQUE(repo_target, number)。索引 idx_external_prs_work(work_kind, work_id)。work_kind 用 external_pr；不保存真实 host/凭据。
- `pr_reviews` [新增表与唯一约束] — id TEXT PRIMARY KEY, external_pr_id TEXT NOT NULL REFERENCES external_prs(id), head_sha TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending'（pending|completed|stale|error）, verdict TEXT NOT NULL DEFAULT ''（approve|request_changes|comment）, summary TEXT NOT NULL DEFAULT '', findings TEXT NOT NULL DEFAULT '[]', ci TEXT NOT NULL DEFAULT '{}', reviewer TEXT NOT NULL DEFAULT '', audience TEXT NOT NULL DEFAULT '', decision_id TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL, UNIQUE(external_pr_id, head_sha)。索引 idx_pr_reviews_pr(external_pr_id, created_at)。新 HEAD 只新增/标记旧行为 stale，不覆盖旧结论；公开评论受 SKEIN_PR_REVIEW_COMMENT 与 pr.review 双重门控。
- `artifacts` [新增表与唯一部分索引] — id TEXT PRIMARY KEY, work_kind TEXT NOT NULL DEFAULT '', work_id TEXT NOT NULL DEFAULT '', ticket_id TEXT NOT NULL DEFAULT '', worker_id TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'file'（transcript|diff|pr|report|log|file）, uri TEXT NOT NULL DEFAULT '', sha256 TEXT NOT NULL DEFAULT '', bytes INTEGER NOT NULL DEFAULT 0, metadata TEXT NOT NULL DEFAULT '{}', retention_until REAL, redacted INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL。索引 idx_artifacts_work(work_kind, work_id, created_at)、idx_artifacts_ticket(ticket_id, created_at)；CREATE UNIQUE INDEX idx_artifacts_ref ON artifacts(kind, sha256, work_kind, work_id) WHERE sha256 <> ''，同一工作重复登记同一产物幂等。
- `subscriptions / outbox` [不改表结构，明确兼容边界] — 不在 subscriptions 上加唯一索引，以免旧路径在升级后写入失败；单写者由 thread_bindings 的部分唯一索引 + bind_thread 在同一事务内释放同 thread 其他 active write subscription 保证，旧订阅语义保留。outbox 的 kind 仍只有 ticket.status/ticket.candidate；P1 的原讨论回复由 adapter 消费回调后回写，不新增 outbox kind，也不复用 outbox 做控制台待办。
- `迁移与回填` [回填顺序与幂等] — 先建表/普通索引，再用 PRAGMA table_info 逐列 ALTER；然后按 thread 回填 thread_bindings（subscription 优先，否则 newest active ticket），从 triggers 回填 work_messages（wm-<trigger_id>），从 audit review 回填 decisions（dec-<audit_id>，version 递增），分块回填 audit 三类引用；最后创建唯一/部分索引并写 user_version=5。所有回填使用确定性 id 或 INSERT OR IGNORE；回填查询 JOIN 宿主表过滤孤儿外键，避免 INSERT OR IGNORE 无法忽略 FK 错误。
- `迁移与回填` [明确不回填的内容] — routing_decisions 不回填（现有 router_turns.trigger_ids 全是 []、tool_calls 只是已执行动作，无法重建决策）；services/incidents/incident_events/runbooks/runbook_versions/recovery_actions/external_prs/pr_reviews/artifacts 不回填（试点新实体，空表启动）；tickets.kind/assignee、workers.role、triggers 的 event_type/channel/audience/channel_message_id/verified_by 保留默认空值；controls 页面必须能渲染空状态。
- `ADR-0003 边界` [明确不做] — 不创建 conversations、conversation_messages、conversation_participants、conversation_threads、conversation_edges、context_bundles、context_bundle_items、memory_blocks、memory_versions、sandboxes；不给现有表加 conversation_id/sandbox_id/context_bundle_id；不把 router_sessions 迁成 Conversation。MVP 连续性由 Ticket + Thread + thread_bindings/work_messages/decisions 承接；完整 v5 仍是提案（docs/super-agent/ADR-0003-schema.md:306-341），未来若采纳需重新编号或在本子集上增量。

## API
- `GET /internal/decisions` — 内部 API。require(DECISION_VIEW, human=True)；查询参数 work_kind/work_id/candidate_id/actor/limit，返回 decisions（含 evidence、candidate_id、dispatch_id、head_sha、version）。成员可读，机器令牌返回 403 sign_in_required，connector 不可达。控制台工单页用它展示决定时间线，不把 decisions 塞进每 2s 的 snapshot。
- `GET /internal/threads/{thread_id}/bindings` — 内部 API。require(READ)；返回该 Thread 的 thread_bindings（含 active/released、work_kind/work_id/mode/created_at/released_at），供工单页展示讨论绑定。
- `POST /internal/threads/{thread_id}/bindings` — 内部 API。require(BINDING_MANAGE)；body {work_kind, work_id, mode}；在写事务内调用 bindings.bind_thread，释放同 Thread 其他 active write binding/subscription；同一 work 重复绑定幂等；返回 binding。
- `DELETE /internal/threads/{thread_id}/bindings` — 内部 API。require(BINDING_MANAGE)；query work_kind/work_id；调用 bindings.release_thread，写 released_at 并写 audit/decision(kind='binding', decision='release')。
- `GET /internal/services` — 内部 API。require(READ)；P2 服务目录只读列表；SKEIN_INCIDENTS=off 时路由不注册（404）。
- `POST /internal/services` — 内部 API。require(INCIDENT_MANAGE)；创建/更新服务目录项；body 只接受 name/owner/environments/repo_targets/deployment_ref/health_check/dependencies，禁止真实域名/凭据进入 core 默认。SKEIN_INCIDENTS=off 时 404。
- `PATCH /internal/services/{service_id}` — 内部 API。require(INCIDENT_MANAGE)；局部更新服务目录；SKEIN_INCIDENTS=off 时 404。
- `GET /internal/incidents` — 内部 API。require(READ)；按 service_id/state/limit 查询 incident；SKEIN_INCIDENTS=off 时 404。
- `GET /internal/incidents/{incident_id}` — 内部 API。require(READ)；返回 incident + incident_events + 关联 recovery_actions；SKEIN_INCIDENTS=off 时 404。
- `POST /internal/incidents` — 内部 API。require(INCIDENT_MANAGE)；创建 incident；body 含 service_id/environment/severity/title/summary/impact/evidence/observation_window_s；SKEIN_INCIDENTS=off 时 404。
- `PATCH /internal/incidents/{incident_id}` — 内部 API。require(INCIDENT_MANAGE)；推进 incident 状态（open|observing|recovered|escalated|closed）；状态迁移用 CAS 守卫，终态不可复活；SKEIN_INCIDENTS=off 时 404。
- `POST /internal/incidents/{incident_id}/events` — 内部 API。require(INCIDENT_MANAGE)；追加 signal/probe/deploy/forum/note 证据；按 (incident_id, kind, source, external_id) 幂等；SKEIN_INCIDENTS=off 时 404。
- `POST /internal/incidents/{incident_id}/recovery` — 内部 API。require(RECOVERY_OPERATE, human=True)；选择 enabled 的 runbook_version，校验前置条件/目标/审批，创建 recovery_action（idempotency_key 唯一）并写 decision(kind='recovery')；SKEIN_RECOVERY=off 时 409 recovery_disabled；机器令牌 403 sign_in_required。
- `POST /internal/recovery/{action_id}/reconcile` — 内部 API。require(RECOVERY_OPERATE, human=True)；对 state='unknown' 的动作先向部署系统对账，更新 state/evidence，未对账前禁止同一 target 的新动作；SKEIN_RECOVERY=off 时 404。
- `POST /internal/recovery/{action_id}/escalate` — 内部 API。require(RECOVERY_OPERATE, human=True)；达到 attempt_limit、operator hold 或前置条件不确定时升级，写 decision 与 audit；SKEIN_RECOVERY=off 时 404。
- `GET /internal/external-prs` — 内部 API。require(READ)；按 repo_target/work_kind/work_id/state 查询外部 PR 及其 current_head_sha；SKEIN_PR_REVIEW=off 时 404。
- `GET /internal/external-prs/{pr_id}` — 内部 API。require(READ)；返回 external_pr + pr_reviews（按 head_sha 列出，旧 head 标 stale）；SKEIN_PR_REVIEW=off 时 404。
- `POST /internal/external-prs/{pr_id}/reviews` — 内部 API。require(PR_REVIEW, human=True)；按 (repo, PR number, head_sha) 绑定审阅，读取 diff 与已有 CI（fake/离线），写 pr_reviews + decision(kind='pr_review')；新 HEAD 使旧结论 stale；公开评论还要求 SKEIN_PR_REVIEW_COMMENT=1；SKEIN_PR_REVIEW=off 时 404；机器令牌 403。
- `GET /internal/tickets/{ticket_id}` — 内部 API（既有路由）。require(READ)；在现有 ticket/thread/triggers/dispatches/verifications/receipt/review 基础上新增 thread_key、payload、bindings、work_messages；decisions 不在此返回，改由 /internal/decisions 在 decision.view 下返回，避免机器通过 read 看到内部决定。
- `POST /internal/tickets/{ticket_id}/review` — 内部 API（既有路由）。require(TICKET_REVIEW, human=True)；409 条件（ticket_not_in_review/followup_pending/review_changed/verification_required/control_verification_required/delivery_required/pr_required）不变；成功时在同一 BEGIN IMMEDIATE 内额外写 decisions(kind='review')，audit detail 增加 decision_id。
- `POST /api/v1/triggers` — 公开 API（connector key）。路径与幂等键 (source, external_id) 不变；请求体新增可选 event_type、channel_message_id、audience（''|internal|public），默认空，旧请求行为不变。仍不允许 connector 访问 /internal/*、decisions、bindings、incidents 或 recovery。
- `GET /api/v1/tickets, /api/v1/tickets/{ref}, /api/v1/me` — 公开 API（connector key）。响应字段与 source 隔离不变；不返回 decisions、bindings、work_messages、内部证据或 audience 策略。回复仍由 adapter 接收 ticket.status/ticket.candidate 回调后回写原讨论。

## 配置
- `SKEIN_MIGRATION_BACKUP` = `1` — v3/v4→v5 升级前用 SQLite online backup 写 <db>.pre-v5-<ts>.bak；0 跳过。只在升级时生效，fresh/v5 启动不改行为；备份失败则不迁移。
- `SKEIN_ROUTER_MAX_BATCH` = `8` — Router 每个 tick 最多处理的 staged ticket 数，范围 1..32；默认 8 复现 Router.max_batch 现有行为（router.py:60,69）。
- `SKEIN_DECISION_RETENTION_DAYS` = `0` — decisions/routing_decisions 的保留天数；0=永久保留，复现当前 audit/append-only 行为；仅在新表有数据后由维护任务使用。
- `SKEIN_ARTIFACT_RETENTION_DAYS` = `0` — artifacts 与对应 blob 的保留天数；0=永久保留，复现当前转录不清理的行为。
- `SKEIN_INCIDENTS` = `off` — off|on；开启服务目录、incident、incident_events 与相关内部路由；off 时路由不注册（404），完全复现旧环境。
- `SKEIN_RECOVERY` = `off` — off|command|module:<module>:<factory>；受限恢复执行器后端；off 时无执行器、recovery 路由不可用，复现旧行为。command 模式要求 SKEIN_RECOVERY_COMMAND 与 SKEIN_RECOVERY_TARGETS。
- `SKEIN_RECOVERY_COMMAND` = `` — SKEIN_RECOVERY=command 时执行的动作命令模板；只在 recovery 开启时使用；安装器需放入 QUOTED_VARS 以保留空格/引号。
- `SKEIN_RECOVERY_TARGETS` = `{}` — JSON map：恢复 target → 部署系统目标引用；SKEIN_RECOVERY=command 时必填；只在 recovery 开启时使用；不含真实 host/凭据，由部署适配器解释。
- `SKEIN_RECOVERY_TIMEOUT` = `300` — 单次恢复命令/适配器调用的超时秒数；必须 >0；只在 recovery 开启时使用。
- `SKEIN_PR_REVIEW` = `off` — off|on；开启 external_prs/pr_reviews 与外部 PR 审阅路由；off 时路由不注册（404），复现旧行为。on 需要已配置 forge（SKEIN_FORGE + SKEIN_GITHUB_REPOS/TOKEN 或等价插件），否则启动失败。
- `SKEIN_PR_REVIEW_COMMENT` = `0` — 严格布尔；1 允许把审阅结论作为公开评论发回仓库，0 只在控制台内部可见。默认 0 保持旧行为（核心从不代发公开评论）；空值/未知值不得 fail open。

## 控制台

## 测试
- services/control/tests/test_migrations.py::test_v4_fixture_upgrades_to_v5_preserving_rows — 用 tests/fixtures/schema_v4.sql 建 v4 库，插入 thread/trigger/ticket/candidate/worker/dispatch/verification/control_verification/subscription/outbox/review audit 各一行；db.migrate(backup=False) 后 user_version==5，新表存在，旧行逐字段不变，thread_bindings/work_messages/decisions/audit.ticket_id 已回填。离线、tmp_path。
- services/control/tests/test_migrations.py::test_migration_is_idempotent — 同一 v4 fixture 连续 migrate 两次；user_version 恒为 5；各表行数、decisions version、work_messages、thread_bindings 不重复；schema_migrations 步骤不重复插入；第二次不新建备份。
- services/control/tests/test_migrations.py::test_newer_database_is_rejected_and_older_unknown_is_rejected — user_version=13 抛 RuntimeError 且消息含 newer release；user_version=2 抛 older release；两者都不会执行 DDL。
- services/control/tests/test_migrations.py::test_duplicate_active_write_subscriptions_backfill_one_binding — v4 库同一 thread 有两条 active write subscription（不同 ticket/worker）；migrate 不报 IntegrityError；thread_bindings 该 thread 恰好一条 active write，选择 created_at 最新者；两条旧 subscriptions 行保留（旧路径不被迁移破坏）。
- services/control/tests/test_migrations.py::test_failed_migration_rolls_back — monkeypatch 回填步骤抛异常；migrate 抛出后 user_version 仍为 4，schema_migrations 无记录，新表/新列不残留（事务回滚），原数据完整。
- services/control/tests/test_migrations.py::test_backup_is_written_before_upgrade — 文件库 v4 + migrate(backup=True)；生成 <db>.pre-v5-*.bak；用 sqlite3 打开备份，user_version==4 且代表行存在；备份权限在 POSIX 为 600。
- services/control/tests/test_migrations.py::test_adr0003_tables_absent — migrate 后 sqlite_master 不含 conversations/conversation_messages/conversation_participants/conversation_threads/conversation_edges/context_bundles/context_bundle_items/memory_blocks/memory_versions/sandboxes；现有表没有 conversation_id 列。
- services/control/tests/test_access.py::test_member_and_admin_matrix_for_new_permissions — member 的权限精确集合包含 READ/TICKET_FILE/DECISION_VIEW；admin 拥有 BINDING_MANAGE/INCIDENT_MANAGE/RECOVERY_OPERATE/PR_REVIEW；owner 全量；matrix_table 行数等于 ROLE_GRANTS 且含新权限行。
- services/control/tests/test_access.py::test_new_human_only_permissions_block_machine — HUMAN_ONLY == {TICKET_REVIEW, ROUTER_CHAT, DECISION_VIEW, RECOVERY_OPERATE, PR_REVIEW}；machine 对这三项新权限均 False，session admin 均 True；connector 对全部控制台权限 False。
- services/control/tests/test_config.py::test_new_defaults_preserve_old_behavior — Config.from_env({}) 时 migration_backup=True、router_max_batch=8、decision_retention_days=0、artifact_retention_days=0、incidents='off'、recovery='off'、recovery_targets={}、recovery_timeout_s=300、pr_review='off'、pr_review_comment=False。
- services/control/tests/test_config.py::test_new_feature_modes_validate — SKEIN_INCIDENTS/SKEIN_RECOVERY/SKEIN_PR_REVIEW 非法值抛 ValueError；SKEIN_RECOVERY=command 缺 COMMAND 或 TARGETS 抛 ValueError；SKEIN_ROUTER_MAX_BATCH 越界被夹到 1..32；SKEIN_PR_REVIEW_COMMENT 空/未知值不 fail open（空取默认 0，未知抛错）。
- services/control/tests/test_config_docs.py::test_every_skein_key_is_in_dotenv_and_configuration_md — 从 services/control/src/skein/config.py 提取所有 SKEIN_* 字面量；每个都出现在 .env.example 与 docs/configuration.md；.env.example 不包含 config.py 未解析的 SKEIN_* 键。该测试会暴露当前 SKEIN_VERIFIER_TIMEOUT/FETCH、SKEIN_CONSOLE_DIR 的文档缺口。
- services/control/tests/test_decisions.py::test_review_and_decision_commit_together — apply_review 成功时同一事务写一条 decisions(kind='review') 与 audit；decision 的 ticket/candidate/dispatch/head/actor/decision 与请求一致，version 从 1 递增；monkeypatch record_decision 抛异常时 ticket 仍为 review、无 audit、无 decisions 行。
- services/control/tests/test_decisions.py::test_latest_decision_survives_restart — 写入两条 review decision 后关闭并重开同一 SQLite 文件；latest_decision(conn,'ticket',id) 返回 version 最大者；resume_ticket 的 worker.create.resume 负载携带该决定（FakeWS 捕获）。
- services/control/tests/test_bindings.py::test_single_active_writer_and_subscription_release — 同一 thread 先后 bind ticket A/worker w1、ticket B/worker w2；A 的 binding 变 released、B 为 active；w1 的 subscription 被置 released、w2 为 active；直接向 thread_bindings 插入第二条 active write 抛 IntegrityError。
- services/control/tests/test_work_messages.py::test_trigger_and_followup_are_persisted_once — ingest 新 trigger 产生一条 work_messages；同 thread 的 follow-up 产生第二条并仍追加 tickets.summary；重放同 (source, external_id) 不新增 message/ticket；direct-through 与 fallback_followup 也写 message。
- services/control/tests/test_routing_decisions.py::test_router_records_actual_inputs — rules tick 产生 routing_decisions(decision='dispatch')，input_refs 含实际 trigger id；model tick 的 router_turns.trigger_ids 不再是 []；chat 的 answer/action 产生对应 decision/refs；失败 turn 写 decision='ignore' 或 error 且不含模型原始 prompt。
- services/control/tests/test_new_routes_permissions.py::test_new_routes_enforce_permissions_and_gates — 无 principal 401；member 对 binding.manage/recovery.operate/pr.review 403；machine 对 decision.view/recovery.operate/pr.review 403 sign_in_required、对 binding.manage/incident.manage 200；connector 401；SKEIN_INCIDENTS/RECOVERY/PR_REVIEW=off 时对应路由 404；每个新路由都声明 require(...)（无函数体内角色判断）。
- services/control/tests/test_artifacts.py::test_artifact_registration_idempotent — 同一 (kind, sha256, work_kind, work_id) 重复登记只一行；不同 work 可引用同一 sha；retention_until 为空表示永久保留；redacted=1 只保留元数据。
- services/control/tests/test_incidents.py::test_incident_evidence_idempotent — 同一 (incident, kind, source, external_id) 重复上报只一行 incident_events；incident 状态迁移有 CAS 守卫，closed 不能复活；service_id 外键拒绝未知服务。
- services/control/tests/test_recovery.py::test_recovery_action_idempotency_target_lock_and_reconcile — 同一 idempotency_key 重复提交返回同一 action；同一 target 已有 authorized/executing/unknown 时第二条抛 IntegrityError/409；state=unknown 时 reconcile 前不能重试；attempt_limit 用尽后只能 escalate；observation_window 未过不能标记 recovered；全部用 fake executor，不联网。
- services/control/tests/test_external_pr_review.py::test_review_bound_to_head_and_stale_on_new_head — 按 (repo_target, number, head_sha) 建 external_pr/pr_review；新 head 推进 current_head_sha 并把旧 review 标 stale；对旧 head 的 approve 返回 409 review_stale；SKEIN_PR_REVIEW_COMMENT=0 时不调用公开评论；FakeForge/httpx.MockTransport 离线。
- services/control/tests/test_api.py::test_review_audits_the_actual_candidate_and_policy_once — 更新现有精确 detail 断言：在原有 ticket_id/decision/candidate_id/dispatch_id/head_sha/verification_state/require_*/status 基础上接受并断言 decision_id；确保 apply_review 新增 decisions 双写不改变 409 语义。
- services/control/tests/test_result_atomicity.py — 现有崩溃/重放用例保持通过：verifications 插入失败时 dispatch/ticket/worker/subscription/ack/PR 全回滚；重放只产生一份 receipt；新增 decisions 写入也在同一事务内，失败时 ticket 保持 review。
- .github/workflows/ci.yml / Makefile — control job 的 pytest 自动收集新测试（3.10/3.13）；新增 scripts job 跑 bash -n deploy/scripts/*.sh；Makefile 增加 test-migrations 目标（cd services/control && python -m pytest -q tests/test_migrations.py）；e2e/console/node job 不变。

## 验收
- 1207 §3 P1（两项工作/直投）：升级后同一 Thread 的 thread_bindings 部分唯一索引保证至多一个 active write；一路 Router 委派、一路订阅直投可并行；直接插入第二条 active write 必须失败。
- 1207 §3 P1（续办/最新授权决定）：释放原 Worker 后，新 Worker 从当前候选 SHA 续办；decisions 保存最新授权决定（candidate/dispatch/head/actor），resume 读取同一 work 的最新决定；旧候选审批仍返回 409 review_changed。
- 1207 §3 P1（重复事件只生效一次）：迁移和重放都不重复创建 trigger/work_messages/decisions/ticket；同一 (source, external_id) 重放返回原记录，内容不同仍 409。
- 1207 §3 P1（模型不可用）：明确操作（人工验收、绑定、恢复授权、外部 PR 审阅提交）走确定性路由，不依赖模型；SKEIN_ROUTER=off 或模型网关不可用时这些操作仍可用，依赖判断的事项在控制台可见。
- 1207 §4 最短放行用例（PR HEAD/409）：external_prs 以 (repo, PR number, current_head_sha) 绑定，pr_reviews 以 (external_pr_id, head_sha) 唯一；新 HEAD 使旧结论 stale，远端 PR HEAD、独立验证和审批必须指向 B，批准 A 返回 409。
- 1207 §3 P2（观察窗口/未知先对账）：recovery_actions 的 idempotency_key 唯一，target 在 authorized/executing/unknown 时只允许一个未结算动作；结果未知必须先 reconcile，观察窗口未通过不能标记 recovered。
- 1207 §3 P2（生产先观察/单一预案/权限回退升级）：SKEIN_INCIDENTS=off、SKEIN_RECOVERY=off、SKEIN_PR_REVIEW=off 是默认；启用恢复需要 enabled 的 runbook_version、recovery.operate（signed-in）和 rollback/approval 字段，生产先观察，未完成权限/回退/升级验收不得执行动作。
- 旧 Ticket 闭环不坏：v4 数据逐字段保留；make test 中 test_channel/test_result_atomicity/test_candidate_continuity/test_api/test_ui_api 的既有语义通过；P0 的建单→派工→验证→候选→人工验收路径不依赖新表即可工作。
- 权限唯一入口：所有新路由只用 access.py 的权限常量与 api.py 的 require(...)；机器对 decision.view/recovery.operate/pr.review 返回 403 sign_in_required，connector 只能到 /api/v1，member 只读，未授权 403；没有任何路由在函数体内判角色。
- 配置与文档一致：每个新键在 .env.example 与 docs/configuration.md 都有行，默认关闭/0/空以复现旧行为；test_config_docs 离线检查通过；install-control.sh 不再静默丢弃新键（并补上 SKEIN_GITHUB_API/SKEIN_GITHUB_PR_DRAFT/SKEIN_CONSOLE_DIR）。
- 迁移可回滚、可重复、可离线验证：v4 fixture 升级保行、二次 migrate 幂等、失败整体回滚、升级前备份可打开且 user_version=4；所有新测试只用 tmp_path SQLite、TestClient、FakeForge/FakeVerifier/httpx.MockTransport，不联网。

## 依赖
- 无

## 开放问题
- Schema 版本号：本计划用 SCHEMA_VERSION=5 表示 MVP 子集，但 ADR-0003 的提案也叫 v5。是接受“MVP 子集占用 v5、ADR-0003 未来顺延为 v6/增量”，还是保留 5 给 ADR-0003、本子集用 6？需要评审拍板后再写死迁移门禁。
- 单写者约束的落点：本计划只在 thread_bindings 上加 partial unique index，并由 bind_thread 在同一事务释放旧 subscription，避免给旧 subscriptions 加唯一索引导致升级后旧路径写入失败。是否接受这个折中，还是要求 subscriptions 也有 DB 级唯一约束（更强但需要改旧路径所有写入点）？
- decision.view 的可见性：本计划设为 MEMBER + HUMAN_ONLY（成员可见、机器/连接器不可见内部决定）。是否应改为 ADMIN，或允许机器令牌通过 CLI 读取？这决定 /internal/decisions 的矩阵和测试。
- SKEIN_MIGRATION_BACKUP 默认 1：升级会额外留一份数据库快照（含 connector callback_secret 等），占用磁盘但保证可回滚。是否接受默认 1，还是默认 0、只在部署文档要求运维显式开启？
- 入站事件表：本计划保留 triggers 作为唯一入站事件/幂等记录，只加 event_type/channel/audience 等列，不新建 ingress_events。是否需要独立的 ingress_events 以支持更长保留期/原始 payload 重放/与 triggers 路由结果分离？
- 外部 PR 审阅的写入权限：本计划把 pr.review 设为 ADMIN + HUMAN_ONLY（自动首版只读，发布/确认由人做）。是否允许机器令牌提交自动审阅结论，或允许 contributor 触发只读审阅？这会影响 P2 的权限与受众门。

## 风险
- 版本门禁：db.py:365-369 当前只接受 0/3/4；若 SCHEMA_VERSION 提到 5 而忘记把 4 加入接受集合，所有现有 v4 库启动即抛 older release。必须有 v4 fixture 升级测试和 v4 启动测试。
- 回滚：2ea6f4e 的旧二进制不认识 user_version=5，会拒绝启动；升级后回滚代码必须同时恢复 pre-v5 备份。因此 SKEIN_MIGRATION_BACKUP 默认 1、备份失败不迁移，并在 docs/deployment.md 写清恢复步骤。
- DDL 事务：Python sqlite3 的 executescript 会先提交 pending transaction；若直接 BEGIN 后 executescript，事务边界不可靠。计划改为逐条 execute，但实现时必须避免 SCHEMA 字符串里出现分号字面量/注释，并有失败回滚测试。
- 唯一索引与存量重复：thread_bindings 的 partial unique index 在回填后创建；若回填选择逻辑有 bug，CREATE UNIQUE INDEX 会失败。必须在同一事务内先按 thread 选最新一条，并用重复 active write subscription 的 v4 fixture 测试。
- 回填口径：同一 thread 可能有多条 active ticket/subscription（应用层无 DB 约束）。subscription 优先、否则 newest active ticket 的选择会让旧行“未绑定”，但旧路径仍按原逻辑工作；需在 docs/schema-migrations.md 说明这是投影而不是数据修复，并在测试中固定口径。
- 回填 volume：audit/triggers 可能很大；decisions 回填要解析 JSON，audit 引用回填要分块。必须在 tmp_path 大 fixture 上测耗时/内存，并容忍 malformed JSON；迁移期间持有 BEGIN IMMEDIATE 写锁，控制面启动会阻塞到完成。
- SQLite ALTER TABLE ADD COLUMN：带常量默认值的加列在旧 SQLite 上可能触发表重写；triggers/audit 是较大的表。团队规模 DB 可接受，但应在真实 v4 副本上演练，并保持单事务以便失败回滚。
- 权限矩阵的精确断言：test_access.py:24-29 的 member 集合、:44-48 的 HUMAN_ONLY 集合、:76-81 的 matrix_table 行数都会因为新增 5 项权限而失败；必须同步更新，否则 CI 红。
- 配置文档漂移：现状 SKEIN_VERIFIER_TIMEOUT/FETCH 只在 .env.example、SKEIN_CONSOLE_DIR 只在 docs/configuration.md，安装器漏三个键。test_config_docs 会先红后绿；实现时必须补齐文档与 OPTIONAL/JSON_VARS/QUOTED_VARS，避免“设了却没生效”。
- 旧路径行为：bind_thread 会释放同 thread 其他 active write subscription；如果某部署依赖“一个 thread 多个留存 worker 同时收 steer”，行为会变。必须用 test_channel/test_review_workflow 的留存直通用例验证，并在 docs/architecture.md 说明单写者语义。
- decisions 不是鉴权：decisions.py 只记录已发生的决定，不能被 access.py 或路由拿去判断 allow/deny；否则会把权限源从 access.py 分裂出去，违反 AGENTS.md。代码评审要专门检查这一点。
- 多态引用：work_kind/work_id、decisions.work_id、artifacts.work_id 没有外键，非法 ID 不会被 DB 拒绝。必须在 decisions.py/bindings.py/work_api.py 里做存在性校验，并加测试；不要为了“通用”把 FK 去掉后又忘了校验。
- ADR-0003 名称污染：新表一旦出现 conversation_id/memory_blocks/context_bundles 就会把完整 v5 偷偷带回来，违背 1207 文档第 84 行。schema 测试要显式断言这些表和列不存在，文档也要写“工作表/绑定/决定”而不是 Conversation。
- worktree 缺 docs-only 提交：本 worktree 没有 4800d96 的 docs/super-agent/*、docs/zh-CN/architecture-mvp-20261207.zh-CN.md，若直接提交链接到这些文件的文档，make check-docs 会失败。实现前应先 rebase/merge 到 origin/develop@4800d96。
- 平台限制：Windows worktree 只能跑 pytest 收集/console 构建的一部分，e2e、备份恢复演练和 bash 脚本检查依赖 Linux/systemd；放行证据必须以 CI Ubuntu job 或 Linux 主机为准。

---

# WP-FORUM · 论坛 Connector、服务目录与故障记录

- phase: P2 / size: M

## 目标
为 P2 试点交付可离线验证的论坛反馈入口、按证据归并与追问、显式服务目录，以及健康/告警/发布事件驱动的故障记录与状态机；继续复用现有 Ticket→Worker→验证→人工验收闭环，不引入统一 Conversation，也不做 ADR-0003 的完整 Schema v5。

## 现状
基线为 origin/develop@4800d96，SQLite schema v4。`services/control/src/skein/db.py:18` 定义 `SCHEMA_VERSION=4`，`migrate()`（db.py:358-372）只接受 user_version 0/3/4，执行整份 `CREATE TABLE IF NOT EXISTS` 后写回版本，没有加列、加唯一索引或存量清理机制。入站唯一路径是 `triggers.TriggerIn`（triggers.py:26-35）→`triggers.ingest`（triggers.py:115-247）：(source, external_id) 去重（triggers.py:104-112、db.py:47），thread_key 缺省等于 external_id（triggers.py:56），admission 三档准入（admission.py:77-102），PROCESS 时优先找该 Thread 最新 active write subscription 直投（triggers.py:158-162），否则复用 active ticket 追加 `[followup]`（triggers.py:164-182）或新建 ticket（triggers.py:184-193）。公开 API `POST /api/v1/triggers`（public_api.py:173-236）的 `TriggerCreateIn`（public_api.py:63-110）没有 event_type/audience/replies_to_agent/in_reply_to/evidence 等字段；`replies_to_agent` 只能从 payload 手工读取（triggers.py:137）；准入的 in_allowlist 直接等于 source 级 `policy.allowlist`（triggers.py:136），没有按 actor 的 allowlist，也没有“非受信来源只记录”的档位。数据模型没有 services/incidents/service_events 表（db.py:20-311）；tickets 只有 thread_id/source/external_id 等（db.py:52-70），没有证据分组键，因此不同 Thread 的重复反馈无法按证据归并到同一活跃工单。Outbox 只有 ticket.status/ticket.candidate 两种 kind（notify.py:30-31），drain 时按 payload.connector_id 反查 connector.callback_url（notify.py:276-288、connectors.py:200-207），并把 body 重建为 `{event,ticket}`（notify.py:298-300），candidate 与 connector_id 被丢弃，也没有稳定 delivery id；接收方在超时重试时无法幂等去重。Watchdog 信号（watchdog.py:14-71）只覆盖 dispatch/node，watchdog 进程用 `/internal/triggers` 建 coding ticket（watchdog_agent.py:45-61），没有故障实体。文档侧：`docs/connectors.md:166-176` 仍把论坛/监控标为 example/roadmap；`docs/deployment-profiles/community-forum.md:58-73` 仍声称 thread_key 是 roadmap 并使用不存在的 `/internal/intake`；`services/control/src/skein/config.py:52-141` 集中读取环境变量，新增键须同时写入 `.env.example` 与 `docs/configuration.md`。

## 改动
- **Schema v5 additive migration** — 把 `SCHEMA_VERSION` 从 4 提到 5，并让 `migrate()` 接受 0/3/4/5。`SCHEMA` 中给 `tickets` 与 `triggers` 增加 `evidence_key TEXT NOT NULL DEFAULT ''`，新增 `service_events`、`incidents`、`incident_evidence` 三张表。新增 `_add_column_if_missing(conn, table, column, decl)`：用 `PRAGMA table_info(table)` 判断列是否存在，再执行 `ALTER TABLE ... ADD COLUMN ...`；因为 SQLite 不支持 `ADD COLUMN IF NOT EXISTS`，v4 库必须先 ALTER 再建新索引。把 `idx_tickets_evidence`、`idx_tickets_one_active_evidence`、`idx_triggers_evidence` 放进 `MIGRATION_INDEXES`，在 ALTER 之后执行；新库的 CREATE TABLE 已含该列，ALTER 自动跳过。迁移保持幂等：中途崩溃后重跑不会重复加列或建表。存量 `tickets/triggers` 的 evidence_key 保持空串，不猜测回填；v3→v4 的 `control_verifications` 路径保持不变。不得加入 conversations/conversation_messages/memory_blocks/context_bundles/sandboxes 等 ADR-0003 表。
  - `services/control/src/skein/db.py`
  - `services/control/tests/test_db.py`
- **Trigger 信封、准入与证据归并** — 扩展 `triggers.TriggerIn`：新增 `event_type: str=''`、`replies_to_agent: bool=False`、`in_reply_to: str=''`、`audience: Literal['public','internal']='public'`、`service: str=''`、`environment: str=''`、`fingerprint: str=''`、`evidence: dict[str,str]={}`、`evidence_key: str=''`，全部带默认值，旧的构造方式不变。`normalize()` 校验 slug/长度/证据键，并在 service 与 fingerprint 都存在时计算 `evidence_key=f'{service}|{environment}|{fingerprint}'`。`_check_replay()` 比较 text 与“规范化 payload”：从两侧剔除新元数据键（event_type/replies_to_agent/in_reply_to/audience/service/environment/fingerprint/evidence），避免旧库事件在 connector 升级后重试被误判 409。`ingest()` 用 `admission.actor_allowed(policy, actor)` 计算 in_allowlist；在 BEGIN IMMEDIATE 内除现有 `active_ticket_for_thread` 外，再查 `store.active_ticket_for_evidence(conn, evidence_key)`：命中则把新事件作为重复证据挂到同一活跃 ticket（追加 `[duplicate]` 短注，状态 routed，reason=duplicate_evidence），不新建 ticket；只有 `replies_to_agent=True` 的直接回复才走原有 follow-up/resume 判断。新建 ticket 时把此前同 evidence_key、ticket_id 为空的 recorded trigger 回填 ticket_id，便于卷宗聚合。`store.create_ticket()` 增加 evidence_key 形参并写入；新增 `store.active_ticket_for_evidence()`（复用 ACTIVE_TICKET_STATES）。`admission.SourcePolicy` 增加 `allowlist_actors: tuple[str,...]=()`、`record_strangers: bool=False`、`reply_enabled: bool=False`、`required_evidence: tuple[str,...]=()`、`promote_after_reports: int=0`；新增 `actor_allowed()`（有 actor 名单时只信名单，否则回退 policy.allowlist）；`decide()` 在最后 IGNORE 前增加 `record_strangers` 分支（未授权来源可只记录为证据）；`policy_to_dict/policy_from_dict/_parse_policy` 严格解析新字段并保持旧 kv 策略的默认行为；`triggers.ingest` 在事务内用 `promote_after_reports` 统计同 evidence_key 的不同 thread 数，达到阈值时把 RECORD/IGNORE 提升为 PROCESS（reason=repeated_evidence）。`public_api.TriggerCreateIn` 增加同名字段与校验器（service/environment slug、fingerprint 正则、evidence 最多 20 键/每值 2000 字符），payload 原样携带；ingest 后调用 `feedback.after_ingest()`。`ui_api._TRIGGER_FIELDS` 增加 `payload, evidence_key`，让工单/Thread 读接口能看到来源链接、标签与证据；`ticket_detail()` 增加 `incidents` 列表（通过 incident_evidence.trigger_id 关联该 ticket 的 triggers）。
  - `services/control/src/skein/triggers.py`
  - `services/control/src/skein/admission.py`
  - `services/control/src/skein/store.py`
  - `services/control/src/skein/public_api.py`
  - `services/control/src/skein/ui_api.py`
  - `services/control/tests/test_triggers.py`
  - `services/control/tests/test_admission.py`
  - `services/control/tests/test_public_api.py`
- **Outbox 回复意图与稳定投递 ID** — `notify.py` 增加 `OUTBOX_KIND_REPLY='thread.reply'` 与 `Notifier.reply_request(trigger_id, text, in_reply_to='', audience='public')`：查 trigger/thread/ticket，要求 connector 有 callback target；以 `dedup_key=f'reply:{thread_id}'` 做 `INSERT OR IGNORE`，保证同一 Thread 只追问一次；payload 写 event/connector_id/trigger_id/thread_id/thread{source,thread_key}/ticket/reply{text,in_reply_to,audience,missing}。`ticket_status()` 与 `ticket_candidate()` 的 payload 增加 thread{source,thread_key}。`_deliver()` 改为按 kind 投影 body：固定带 `delivery_id`（即 outbox 行 id），并按存在情况带 `ticket`（含 url）、`candidate`、`reply`、`thread`；修复 candidate 被丢弃的问题。`WebhookChannel.send()` 增加 `X-Skein-Delivery` 头（值取 payload['delivery_id']），重试时保持不变。`feedback.py`（新增）实现 `after_ingest(conn, notifier, catalog, trigger_id)`：若 payload 的 service/fingerprint 命中开放故障，调用 `incidents.attach_trigger()` 挂证据并回填 incident.ticket_id；若 trigger 状态为 recorded、policy.reply_enabled、audience=public、connector 有回调且 `required_evidence` 有缺失项，则选第一个缺失字段生成一个聚焦问题并经 `reply_request()` 入队；审计 feedback.question / feedback.question_skipped。旧 ticket.status/ticket.candidate 接收方只多收到字段，不受影响。
  - `services/control/src/skein/notify.py`
  - `services/control/src/skein/feedback.py`
  - `services/control/tests/test_notify.py`
- **服务目录与配置** — 新增 `catalog.py`：`HealthCheck(name, kind, target, window_s)`、`Service(id, owner, environments, deployment_refs, repo_targets, health_checks, depends_on)`、`ServiceCatalog`、`parse_services(items)`。校验服务 id 唯一、environments 非空、repo_targets/deployment_refs 为字符串列表、depends_on 引用已声明服务、数量上限；核心只保存与展示这些元数据，绝不执行 health check。`Config` 增加 `services: tuple[Service,...]=()`、`incidents: bool=False`、`incident_sources: tuple[str,...]=()`；`Config.from_env` 用严格的 JSON 列表解析 `SKEIN_SERVICES`（非法 JSON/非列表直接 ValueError，而不是静默清空），用 `_flag` 解析 `SKEIN_INCIDENTS`，用 `_csv` 解析并校验 `SKEIN_INCIDENTS_SOURCES`（source slug 或 `*`）。`__main__.build()` 构造 `ServiceCatalog(cfg.services)` 并传给 `create_app`。默认空目录/关闭开关时，现有启动路径与行为完全不变。
  - `services/control/src/skein/catalog.py`
  - `services/control/src/skein/config.py`
  - `services/control/src/skein/__main__.py`
  - `services/control/tests/test_config.py`
  - `services/control/tests/test_incidents_api.py`
- **故障记录、状态机与 Ops 事件 API** — 新增 `incidents.py`：`OpsEventIn`（source/external_id/event_type=health|alert|deployment/state/service/environment/severity/title/text/fingerprint/observed_at/payload），`ingest_event(conn, catalog, event)` 在 write_connection + BEGIN IMMEDIATE 中先按 (source, external_id) 去重并写 `service_events`，再按 (service, environment, fingerprint) 匹配 status IN (open,recovering,escalated) 的故障：failing/firing 无匹配则新建 incident（status=open，owner 取自 catalog，若已有同 evidence_key 的活跃 ticket 则回填 ticket_id），有匹配则挂 `incident_evidence` 并取更高 severity；passing/resolved 只挂证据、不改状态；deployment 事件只在 fingerprint 命中或该 service/environment 恰有一个活跃故障时挂证据，绝不新建故障。`attach_trigger()` 把论坛 trigger 作为 kind=report 的证据挂到已存在的活跃故障；`transition()` 实现 open→recovering|escalated、recovering→recovered|escalated、escalated→recovering|recovered，recovered 要求引用一条同 service/environment、state=passing、observed_at 不早于 recovering_at 的 health service_event，设置 recovering_at/recovered_at/escalated_at，写 incident.status 审计；本包不自动把故障标为 recovered，观察窗口由 WP-RECOVERY 在调用前校验。`list/detail` 返回 incident + evidence + linked ticket。`access.py` 增加 `INCIDENT_MANAGE='incident.manage'`（admin，machine 可用）与 `API_OPS_WRITE='api.ops.write'`、`API_INCIDENT_READ='api.incident.read'`（connector）；`DESCRIPTIONS` 增加 incident.manage。`incidents_api.py`（新增）提供 `GET /internal/services`、`GET /internal/incidents`、`GET /internal/incidents/{id}`（READ）、`POST /internal/incidents`、`POST /internal/incidents/{id}/status`（INCIDENT_MANAGE）、`POST /internal/ops/events`（OPS_INGEST）。`api.create_app()` 增加 `incident_catalog/incidents_enabled/incident_sources` 参数并 include 该 router。`public_api.install()` 增加 `POST /api/v1/ops/events`（connector bearer；incidents 关闭返回 404；connector.source 必须在 SKEIN_INCIDENTS_SOURCES 中，body.source 必须与 connector.source 一致）与 `GET /api/v1/incidents/{id}`（仅返回 id/service/environment/status/severity/updated_at，且 connector 必须在该 incident 的 evidence.source 中出现，`*` 例外）；`/api/v1/me` 在启用时列出新 scope。
  - `services/control/src/skein/incidents.py`
  - `services/control/src/skein/incidents_api.py`
  - `services/control/src/skein/api.py`
  - `services/control/src/skein/public_api.py`
  - `services/control/src/skein/access.py`
  - `services/control/tests/test_incidents.py`
  - `services/control/tests/test_incidents_api.py`
- **论坛与监控连接器示例、离线 fake** — 新增论坛示例 adapter（仅标准库，不 import skein）：按板块轮询 post/comment，游标落本地 JSON；post 的 external_id/thread_key 为 `post:<id>`，comment 的 external_id 为 `comment:<id>`、thread_key 仍为 `post:<post_id>`；actor 为 `forum:<user_id>`，links 为原帖 URL，event_type=post|comment；从 `@handle` 与父评论作者判断 mentioned/replies_to_agent，从正文的 `skein-evidence` 代码块读取 evidence/service/environment/fingerprint；提交 `POST /api/v1/triggers`，200/201 才推进游标，429/5xx/503 按 Retry-After 退避后重试同一 external_id。回调侧校验 HMAC、读取 `X-Skein-Delivery`、本地 seen 集合 + 正文 marker 双重去重，收到 thread.reply 时调用论坛回复 API；绝不把内部 summary/验证日志发到公开讨论。`fake_forum.py` 提供内存版帖子/评论/回复 API，供测试与演示，不使用 socket。监控示例把 alert webhook 归一化为 `POST /api/v1/ops/events`（event_type=alert/health，state=firing|resolved|passing|failing，fingerprint 来自 alert 指纹），`fake_monitoring.py` 提供内存事件源。两个 README 用 example.invalid/acme 占位符，不写真实域名或凭据。
  - `examples/connectors/forum/README.md`
  - `examples/connectors/forum/forum_connector.py`
  - `examples/connectors/forum/fake_forum.py`
  - `examples/connectors/forum/env.example`
  - `examples/connectors/monitoring/README.md`
  - `examples/connectors/monitoring/monitoring_connector.py`
  - `examples/connectors/monitoring/fake_monitoring.py`
  - `services/control/tests/test_forum_connector_example.py`
  - `services/control/tests/test_monitoring_connector_example.py`
- **文档与配置同步** — 在 `docs/configuration.md` 与 `.env.example` 增加 SKEIN_SERVICES/SKEIN_INCIDENTS/SKEIN_INCIDENTS_SOURCES 三行，默认分别为 []/0/空，并说明服务目录只是显式元数据、核心不执行健康检查。`docs/connectors.md` 增补 Trigger 新字段、`POST /api/v1/ops/events`、`GET /api/v1/incidents/{id}`、`thread.reply` 回调、`X-Skein-Delivery` 与稳定投递 ID、candidate 字段、论坛/监控示例状态。`docs/deployment-profiles/community-forum.md` 删除 thread_key roadmap 与 `/internal/intake` 的过期陈述，改为当前 follow-up/direct-through/outbox 行为，并加入服务目录与监控事件片段。`docs/architecture.md` 增加“服务恢复闭环”小节：service_events→incidents→恢复执行器（WP-RECOVERY）→观察窗口→outbox，明确故障与编码 Ticket 分开。`docs/status.md` 增加论坛示例、服务目录、故障记录、ops 入站、证据追问、稳定投递 ID 行，每行指向代码与测试。`CONTRIBUTING.md` 更新 schema 变更说明：v4→v5 是增量迁移，旧版本仍拒绝。
  - `docs/configuration.md`
  - `.env.example`
  - `docs/connectors.md`
  - `docs/deployment-profiles/community-forum.md`
  - `docs/architecture.md`
  - `docs/status.md`
  - `CONTRIBUTING.md`

## Schema
- `tickets` [ADD COLUMN evidence_key TEXT NOT NULL DEFAULT ''] — 证据分组键，格式 service|environment|fingerprint（各段不含 |）。用于跨 Thread 把同证据的重复反馈归并到同一活跃工单；旧行默认空串，不参与归并。SQLite 无 ADD COLUMN IF NOT EXISTS，migrate 需先 PRAGMA table_info 检查再 ALTER。
- `triggers` [ADD COLUMN evidence_key TEXT NOT NULL DEFAULT ''] — 保存归一化后的证据键，便于按证据查询历史报告和回填 ticket_id；旧行默认空串。INSERT 语句需显式带该列，`_TRIGGER_FIELDS` 读取时包含它。
- `tickets` [ADD UNIQUE INDEX idx_tickets_one_active_evidence ON tickets(evidence_key) WHERE evidence_key <> '' AND status IN ('staged','assigned','running','review','revising')] — 部分唯一索引保证同一证据键最多一个活跃工单；终态（done/rejected）不占用，允许后续复发时新建工单。建索引前存量行 evidence_key 均为空串，自动排除；若未来有非空重复需先清理。另建非唯一索引 idx_tickets_evidence(evidence_key,status) 供查询。
- `triggers` [ADD INDEX idx_triggers_evidence ON triggers(evidence_key, created_at) WHERE evidence_key <> ''] — 支撑 promote_after_reports 的 COUNT(DISTINCT thread_id) 与按证据回看历史报告；旧行不占索引。
- `service_events` [NEW TABLE] — 字段：id PK、source、external_id、event_type(health|alert|deployment)、service_id、environment、severity、state、title、text、payload(JSON)、actor、observed_at、received_at；UNIQUE(source,external_id) 做外部事件幂等；索引 (service_id,environment,received_at) 与 (event_type,received_at)。这是健康/告警/发布事件的持久收件箱，不创建 coding ticket。
- `incidents` [NEW TABLE] — 字段：id PK、service_id、environment、fingerprint、status(open|recovering|recovered|escalated)、severity、title、summary、owner、ticket_id、opened_at、recovering_at、recovered_at、escalated_at、created_at、updated_at。部分唯一索引 idx_incidents_active_fingerprint(service_id,environment,fingerprint) WHERE fingerprint <> '' AND status IN ('open','recovering','escalated') 保证同一服务/环境/症状只有一个未恢复故障；另建 (status,updated_at) 与 (service_id,environment,created_at) 索引。ticket_id 作为根因改动链接，可为空。
- `incident_evidence` [NEW TABLE] — 字段：id PK、incident_id REFERENCES incidents(id)、kind(report|health|alert|deployment|note|recovery)、source、external_id、thread_id、trigger_id、service_event_id、actor、text、payload(JSON)、observed_at、created_at；UNIQUE(incident_id,source,external_id) 保证同一来源事件挂同一故障只生效一次；索引 (incident_id,created_at)、(trigger_id)、(service_event_id)、(thread_id)。论坛报告、监控事件和恢复证据都通过它关联，不复制原始会话。
- `migration` [SCHEMA_VERSION 4 → 5，接受 user_version 0/3/4/5] — migrate() 执行 SCHEMA → 对 tickets/triggers 做 _add_column_if_missing → 执行 MIGRATION_INDEXES（含新的部分唯一索引和证据索引）→ PRAGMA user_version=5。整个过程幂等，不删除旧表；v3 库仍可升级，低于 3 的版本继续拒绝。没有 conversation/memory/context_bundle/sandbox 表，也没有 conversation_id 回填。存量数据不回填 evidence_key，避免猜测。

## API
- `POST /api/v1/triggers` — 公开 API（connector bearer，现有路由扩展）。新增 event_type/replies_to_agent/in_reply_to/audience/service/environment/fingerprint/evidence 字段，全部默认保持旧行为；payload 保存原值；按 (source, external_id) 去重并返回 201/200，内容冲突 409，source 不匹配 403，限流 429，steer 待投递 503。旧字段组合完全兼容。
- `POST /api/v1/ops/events` — 公开 API（connector bearer，新路由）。接收 health/alert/deployment 事件并写入 service_events；按 (source, external_id) 幂等，201/200；incidents 关闭 404；connector.source 不在 SKEIN_INCIDENTS_SOURCES 或 body.source 与 connector.source 不匹配 403；未知 service/environment 或非法 state 422；内容冲突 409；限流 429。
- `GET /api/v1/incidents/{incident_id}` — 公开 API（connector bearer，新路由）。只返回 id/service/environment/status/severity/updated_at，不含 title/summary/evidence/ticket；仅当 incident_evidence 中存在该 connector.source 的证据（或 connector.source='*'）时可见，否则 404。用于 connector 在回调之外核对故障状态真相。
- `GET /internal/services` — 内部 API（session READ）。返回 SKEIN_SERVICES 解析后的显式服务目录（id/owner/environments/deployment_refs/repo_targets/health_checks/depends_on）；目录为空返回 []。核心不执行 health check。
- `GET /internal/incidents` — 内部 API（session READ）。按 service/environment/status 过滤并分页返回故障摘要；incidents 关闭时返回空列表。用于控制台/卷宗后续投影，不需要新实体。
- `GET /internal/incidents/{incident_id}` — 内部 API（session READ）。返回 incident、evidence 时间线（含 trigger_id/thread_id/service_event_id/payload）与 linked ticket；不存在或关闭时 404。
- `POST /internal/incidents` — 内部 API（INCIDENT_MANAGE，admin 或 machine）。人工开启故障：service/environment/fingerprint/title/severity/summary；已知 service/environment 校验；同 fingerprint 已有活跃故障返回 409 并带现有 id。
- `POST /internal/incidents/{incident_id}/status` — 内部 API（INCIDENT_MANAGE，admin 或 machine）。状态迁移 open→recovering|escalated、recovering→recovered|escalated、escalated→recovering|recovered；body 含 status、reason 与可选 service_event_id；recovered 要求同 service/environment 且 observed_at 不早于 recovering_at 的 passing health 事件，否则 409；成功写审计。
- `POST /internal/ops/events` — 内部 API（OPS_INGEST，admin 或 machine）。与公开 ops 路由共用 OpsEventIn 和 incidents.ingest_event；供 Watchdog/监控进程用 master token 投递；incidents 关闭 404；未知 service/environment 422。
- `GET /internal/tickets/{ticket_id}` — 内部 API（session READ，现有路由扩展）。响应增加 incidents 列表（通过 incident_evidence.trigger_id 关联），triggers 条目增加 payload 与 evidence_key，使工单卷宗能看到来源链接、标签、作者与关联故障，不引入 Conversation。

## 配置
- `SKEIN_SERVICES` = `[]` — 试点显式服务目录 JSON 列表：id、owner、environments、deployment_refs、repo_targets、health_checks（name/kind/target/window_s）、depends_on。空列表表示不配置服务目录，故障 ops 事件因未知 service 被拒；核心只读取与展示，不执行健康检查，不引入任何具体平台/域名。
- `SKEIN_INCIDENTS` = `0` — 启用故障记录与 ops 事件入站/状态路由。0（默认）不注册 ops 写路由、不把论坛 trigger 挂到故障，完全复现旧行为；1 时启用内部 ops/incident 路由，并在 trigger 带 service/fingerprint 时尝试挂证据。
- `SKEIN_INCIDENTS_SOURCES` = `empty` — 逗号分隔的 connector source 允许列表，只有其中的 source 才能调用 POST /api/v1/ops/events；空值（默认）关闭公开 ops 入站，监控适配器仍可用内部 master token。避免任意 connector 凭静态 CONNECTOR_GRANTS 写故障事件。

## 控制台

## 测试
- services/control/tests/test_db.py::test_v4_database_upgrades_additively — 构造 v4 形态（删除新表与 evidence_key 列后设 user_version=4），调用 migrate 返回 5；tickets/triggers 出现 evidence_key 默认空串；service_events/incidents/incident_evidence 与部分唯一索引存在；已有 ticket/trigger 行数量和内容不变；再次 migrate 幂等。
- services/control/tests/test_db.py::test_ticket_evidence_key_is_unique_only_while_active — 同一非空 evidence_key 插入第二个 active ticket 抛 IntegrityError；把第一个置为 done 后可插入新 active ticket；空 evidence_key 可重复。
- services/control/tests/test_admission.py::test_actor_allowlist_and_stranger_recording — allowlist_actors 非空时只有名单内 actor 的 in_allowlist 为真；名单外且 record_strangers=True 的未提及报告得到 RECORD(untrusted_report_recorded)；record_strangers 默认 False 时仍 IGNORE；旧默认策略行为不变。
- services/control/tests/test_admission.py::test_new_policy_fields_round_trip_and_reject_bad_types — allowlist_actors/record_strangers/reply_enabled/required_evidence/promote_after_reports 可 round-trip；错类型、超长列表、未知 evidence 字符被 422；旧 kv 策略加载后新字段取默认值。
- services/control/tests/test_triggers.py::test_same_evidence_key_merges_across_threads — 两个不同 thread_key、相同 service/environment/fingerprint 的 PROCESS mention 只产生一个 ticket；第二个 trigger.ticket_id 指向第一个 ticket，state=routed，reason=duplicate_evidence；ticket.summary 含 [duplicate]；审计记录 evidence_key 与 merged_ticket_id。
- services/control/tests/test_triggers.py::test_repeated_evidence_promotes_a_recorded_report — policy.promote_after_reports=2 时，第一份 RECORD 不建 ticket；第二份来自不同 thread 的同 evidence_key 报告被提升为 PROCESS(repeated_evidence) 并建 ticket；第一份 recorded trigger 的 ticket_id 被回填；promote_after_reports=0 时保持旧行为。
- services/control/tests/test_triggers.py::test_direct_reply_on_duplicate_evidence_resumes — 活跃 ticket 在 review 且有候选时，另一 Thread 的同 evidence_key 直接回复（replies_to_agent=True）得到 state=resume、reason=resume_requested；非直接回复只得到 routed 且不触发 resume。
- services/control/tests/test_triggers.py::test_replay_ignores_new_metadata_fields — 先以旧字段提交并入库；同一 (source,external_id) 再提交带 event_type/audience/replies_to_agent/evidence 的等价 body 返回 200 created=false，不抛 409；改动 title/description 仍抛 TriggerConflict。
- services/control/tests/test_public_api.py::test_forum_envelope_fields_are_stored — 带 event_type=comment、thread_key=post:42、actor=forum:278、in_reply_to、audience=public、service/environment/fingerprint、evidence、links 的 trigger 返回 201；triggers.payload 与 evidence_key 正确；ticket.evidence_key 正确。
- services/control/tests/test_public_api.py::test_ops_event_opens_one_incident_and_replays_idempotently — 启用 incidents+allowed source 后，failing health 事件 201 并创建一个 incident；同 (source,external_id) 重放 200 created=false 且 incident 数不变；不同内容 409；incidents=0 时 404。
- services/control/tests/test_public_api.py::test_ops_event_requires_allowed_source_and_known_service — connector.source 不在 SKEIN_INCIDENTS_SOURCES 返回 403 source_not_allowed；body.source 与 connector.source 不匹配 403；未知 service/environment 或 health=failing 缺 fingerprint 返回 422。
- services/control/tests/test_public_api.py::test_forum_report_attaches_to_open_incident — 先由 monitoring 事件开启 incident；再用同 service/environment/fingerprint 提交论坛 trigger；incident detail 出现 kind=report、trigger_id 指向该 trigger 的 evidence；incident.ticket_id 指向 trigger 创建的 ticket。
- services/control/tests/test_public_api.py::test_connector_reads_only_incidents_it_contributed_to — 贡献过 evidence 的 connector GET /api/v1/incidents/{id} 返回 200 且只含公开字段；未贡献的 connector 返回 404；connector.source='*' 可读。
- services/control/tests/test_incidents.py::test_status_transitions_and_recovery_evidence — open→recovering→recovered 成功并写 recovering_at/recovered_at；open→recovered 被拒；recovered 缺少 passing health service_event 或事件 observed_at 早于 recovering_at 返回 409；escalated 可回 recovering；每次迁移写 incident.status 审计。
- services/control/tests/test_incidents.py::test_deployment_event_attaches_to_single_active_incident — 同一 service/environment 恰有一个活跃故障时 deployment 事件挂为 evidence 且不新建故障；有两个活跃故障且无 fingerprint 时不挂；带 fingerprint 时只挂匹配故障；passing/resolved 事件只挂证据不改状态。
- services/control/tests/test_incidents_api.py::test_permissions_and_status_conflict — member 可 GET services/incidents，POST 返回 403；admin 与 machine 可 POST status/ops events；connector 不能访问 /internal；对已 recovered 的 incident 再次迁移返回 409；未知 incident 404。
- services/control/tests/test_notify.py::test_thread_reply_is_queued_once_and_carries_delivery_id — 同一 thread 连续两次 reply_request 只产生一行 outbox；flush 后 body.event=thread.reply、body.delivery_id 等于 outbox id、reply.text/in_reply_to/audience 正确、thread.thread_key 正确；第二次调用不新增行。
- services/control/tests/test_notify.py::test_candidate_thread_and_delivery_header_reach_the_receiver — ticket.candidate 投递 body 现在含 candidate{id,head_sha,previous_head_sha} 与 thread{source,thread_key}；ticket.status body 含 delivery_id 与 thread；WebhookChannel 发送时 X-Skein-Delivery 等于 delivery_id，签名头仍为 v1=HMAC(timestamp.body)。
- services/control/tests/test_config.py::test_services_catalog_and_incident_keys — 默认 SKEIN_SERVICES=[]、SKEIN_INCIDENTS=0、SKEIN_INCIDENTS_SOURCES=空；合法 JSON 解析为 Service 元组；重复 id、depends_on 指向不存在服务、非法 JSON/非列表、非法 source 均 ValueError 且带键名。
- services/control/tests/test_forum_connector_example.py::test_poll_normalizes_and_retries_without_advancing_cursor — 内存 FakeForum 中的 post/comment 被归一化为稳定 external_id/thread_key/actor/links/event_type；@handle 与父评论作者分别置 mentioned/replies_to_agent；skein-evidence 代码块解析为 evidence；提交 201 才推进游标，503/429 不推进且用同一 external_id 重试。
- services/control/tests/test_forum_connector_example.py::test_reply_callback_is_idempotent_by_delivery_id — 同一 thread.reply（同 X-Skein-Delivery）回调两次只产生一条论坛评论；正文带 delivery marker；签名错误被拒；无权限/未启用回复时不发公开评论。
- services/control/tests/test_monitoring_connector_example.py::test_alert_normalizes_to_ops_event — firing/resolved alert 映射为 event_type=alert、state=firing|resolved、service/environment/fingerprint 来自标签；缺少 service 或 fingerprint 的告警不投递并记录错误；FakeMonitoring 事件源不访问网络。
- services/control/tests/test_ui_api.py::test_ticket_detail_lists_incident_evidence — 通过 trigger 关联的 incident 出现在 GET /internal/tickets/{id} 的 incidents 列表；triggers 条目含 payload 与 evidence_key；无关 ticket 不返回该 incident。

## 验收
- P2 论坛入口可运行：示例 connector 只接一个配置的板块，每条 post/comment 带稳定 (source, external_id)、thread_key、作者身份与来源链接；同一事件重放不新增 trigger/ticket；429/5xx/503 重试不丢事件；重复反馈按 (service, environment, fingerprint) 归并到一个活跃 ticket/incident，终态工单不阻止复发新建。
- P2 证据不足路径可运行：recorded 的论坛报告在 reply_enabled 且缺第一个 required_evidence 时，经 outbox 只入队一次 thread.reply；论坛 adapter 在回调重试或进程重启后仍只发一条评论（X-Skein-Delivery + 正文 marker），公开文本不含内部 summary/日志。
- P2 故障记录可运行：health/alert/deployment 事件先持久化到 service_events，再驱动 incidents；第二来源的同 fingerprint 事件挂到同一 incident；状态严格为 open/recovering/recovered/escalated，迁移受 INCIDENT_MANAGE 保护并写审计；recovered 要求 recovering 之后的 passing health 证据，观察窗口与恢复动作由 WP-RECOVERY 执行，本包不自动恢复。
- P2 服务目录可运行：SKEIN_SERVICES 显式声明服务 ID、负责人、环境、部署引用、仓库目标、健康检查与依赖；核心只读取元数据、不执行健康检查；ops 事件对未知 service/environment 返回 422；diff 中不出现真实域名、地址、凭据或内部 hostname。
- 旧闭环不回归：现有 Ticket→Worker→验证→人工验收路径与全部旧测试保持通过；Trigger 旧字段组合、admission 默认值、outbox 旧回调语义不变；v4 数据库可原地升级到 v5，存量行 evidence_key 为空且不参与归并；不存在 conversations/conversation_messages/memory_blocks/context_bundles/sandboxes 等 ADR-0003 表，也没有 conversation_id 回填。
- 权限边界正确：services/incidents 读走 READ；incident 创建/状态迁移走 access.py 的 INCIDENT_MANAGE（admin 或 machine）；ops 事件入站走 OPS_INGEST（内部）或 SKEIN_INCIDENTS_SOURCES 允许的 connector source（公开）；所有新路由用 require(...)，member/connector 的 403 与未授权 404 有测试。
- 1207 P2 的边界得到遵守：论坛反馈进展可经 ticket.status 的 thread 引用回到原讨论；故障与编码 Ticket 分开但可链接根因改动；生产默认只观察（SKEIN_INCIDENTS=0，恢复执行器未启用），选择预案、权限、回退和升级验收留给 WP-RECOVERY；外部 PR 读取 diff 与已有 CI 结果不在本包范围，由 P2 的 review 工作包交付。
- 文档与配置同步：三个新键在 .env.example 与 docs/configuration.md 有行且默认复现旧行为；docs/connectors.md、community-forum profile、architecture.md、status.md 与实现一致；make check-docs 通过。

## 依赖
- WP-GITHUB
- WP-RECOVERY

## 开放问题
- WP-GITHUB 与本包在 TriggerIn 新字段（event_type/audience/replies_to_agent/in_reply_to）和 outbox 稳定 delivery id 上重叠：是否先由 P1 落地，本包只消费？若并行修改 public_api.py/notify.py，需要约定合并顺序，避免两套字段命名。
- 证据键 fingerprint 由谁负责稳定性：核心按不透明字符串处理，connector 负责生成；是否需要在核心做小写/去空白归一化？错误归一化可能把不同症状合并，过严又会让重复反馈无法归并。
- 自动公开追问的放行方式：本方案用 source policy 的 reply_enabled 控制，一旦开启即自动发一条问题；是否还要求维护者逐条确认，或只在特定板块/特定 evidence 缺失时自动发？proposal 只写了 when replies are enabled。
- 跨 Thread 归并后的归属：本方案把重复报告挂到第一个 ticket，tickets.thread_id 仍是原 Thread；第二个 Thread 只能通过 incident/ticket 详情看到关联。是否需要为每个 Thread 建独立 ticket 并统一 incident，或为 ticket 增加多 Thread 绑定？
- incident 的 recovered 门禁：本方案要求一个 recovering 之后的 passing health service_event，但不校验观察窗口时长；是否应由本包强制窗口，还是完全交给 WP-RECOVERY 在调用前校验并在 incident 上记录窗口结果？
- 公开 ops 入站是否应在 P2 暴露给 connector：本方案用 SKEIN_INCIDENTS_SOURCES 白名单，但仍依赖静态 CONNECTOR_GRANTS；如果评审要求 per-connector scope，需要 P1 的细粒度 scope 先落地。
- incident 状态变化是否要主动回写原论坛讨论：proposal 2.2 提到升级时带影响与证据，但本包只承诺 ticket 状态/追问回原讨论；故障状态回写是并入本包还是留给后续通知工作包？

## 风险
- 版本门禁：migrate() 当前只接受 0/3/4（db.py:365-369）。把 SCHEMA_VERSION 提到 5 时必须同时接受 4，否则所有现有 v4 库启动即抛 older release；必须补 v4→v5 升级测试和幂等重跑测试。
- SQLite 没有 ADD COLUMN IF NOT EXISTS：必须用 PRAGMA table_info 检查后 ALTER；新索引必须在 ALTER 之后创建，否则 v4 库执行 CREATE INDEX 会因 evidence_key 不存在而失败。迁移中途崩溃会留下 user_version=4 的半升级库，需保证重跑幂等。
- 给 tickets 加 evidence_key 的部分唯一索引前，存量行必须是空串（默认值保证）；若未来从 payload 回填或人工写入重复 evidence_key，CREATE UNIQUE INDEX 会失败，迁移会拒绝启动。不要在本包做猜测性回填。
- 跨 Thread 归并改变 follow-up 语义：tickets.thread_id 仍是第一个 Thread，第二个 Thread 的后续评论可能不再命中 active_ticket_for_thread，只能靠 evidence_key 归并；若 connector 的 fingerprint 不稳定，会出现漏并或误并。需要明确 fingerprint 契约并记录 duplicate 审计。
- 准入策略扩展会改变论坛噪声：allowlist_actors 一旦配置错误，受信作者可能被当成陌生人；record_strangers=True 会把所有非受信报告记为证据，可能放大量；默认值全部保持旧行为，但生产配置需在测试板块先验证。
- echo loop：论坛机器人自己的回复会被轮询回来；connector 必须过滤自身账号、只把父评论作者是 agent 的评论标为 replies_to_agent，并且每个 Thread 只追问一次。任何漏过滤都可能形成自动回复循环。
- Outbox 仍是 at-least-once：delivery_id 与 adapter 的 marker/预查重能防重复评论，但论坛 API 若不支持按正文搜索，崩溃窗口内仍可能重复；P2 应先观察少量板块，不能把自动回复当成 exactly-once。
- 公开 ops 路由的授权是 source 级而不是 per-connector：CONNECTOR_GRANTS 是静态集合，任何拥有同一 source 的 connector 都能写该 source 的 ops 事件；P2 需要把 source 标签视为部署边界并限制 key 的发放，细粒度 scope 是已知缺口。
- 故障记录引用配置中的 service id，但没有 services 表：从 SKEIN_SERVICES 删除服务后，历史 incident 仍可读，但新 ops 事件会被 422；需要运维文档说明保留/归档顺序，避免误删配置导致故障无法记录。
- 部署无关性：论坛/监控 adapter 只能放 examples，核心不得出现具体产品名、真实域名或内部 hostname；SKEIN_SERVICES 的健康检查 target 由部署方提供，示例必须用 example.invalid/acme。若把 adapter 合并进 core，会违反 AGENTS.md 的部署无关约束。
- 本 worktree 只有代码基线 2ea6f4e，1207 文档与 proposal 在主 checkout 仍是未跟踪文件，且本 worktree 缺 docs-only 提交 4800d96；开工前必须 rebase/merge 到 origin/develop@4800d96 并确认文档版本，否则文档链接和引用会漂移，make check-docs 可能失败。
- Auto-question 的 required_evidence 是 source policy 的自由列表；如果运维配置了核心不认识的字段名，追问文本会暴露生僻键名。需要在 docs 中固定一组通用字段（environment/version/reproduction/expected/actual/logs/screenshot）并让 adapter 负责本地化渲染。

---

# WP-RECOVERY · 受限恢复执行器、观测窗口与对账

- phase: P2 / size: L

## 目标
为 P2 交付一个与现有工单链路并行、默认关闭的受限恢复执行器：版本化预案与前置条件、持久化处置意图、同一目标单写、未知结果先对账、尝试上限/人工暂停/升级，以及业务探测观察窗口和控制台可视，同时不改动 Ticket→Worker→验证→人工验收闭环。

## 现状
基线为 origin/develop@4800d96（本 worktree HEAD 2ea6f4e，代码相同），SQLite schema v4。当前代码没有任何 runbook、service、incident 或 recovery 表：db.py 的 SCHEMA 只有 threads/triggers/tickets/workers/dispatches/candidates/subscriptions/verifications/control_verifications/router/outbox/audit/kv/nodes/node_tokens/llm_calls/transcript_turns/connectors（services/control/src/skein/db.py:20-311），SCHEMA_VERSION=4，migrate() 只接受 user_version 0/3/4，没有加列机制（db.py:18,358-372）。最接近恢复的能力是 repair.converge：每 15s 把离线节点或超过 2h 的孤儿 dispatch 标 failed，并按是否有当前候选把 ticket 送回 review/staged、释放 worker（services/control/src/skein/repair.py:36-95；调用点 api.py:301-312）；watchdog.signals 只是实时计算 dispatch_timeout/dispatch_failed/node_offline_with_work，不落库（services/control/src/skein/watchdog.py:14-71），Router 主动 tick 明确排除 source='watchdog'（services/control/src/skein/router.py:336-339）。现有 Ticket→Worker→验证→验收链路完整（store.py:107-126,330-434；channel.py:340-421,695-733；notify.py:122-187,252-271），但没有“处置意图、恢复写、观察窗口、对账、人工暂停”的持久状态。access.py 的权限矩阵只有 read/ticket.*/router.chat 等 9 项，没有恢复权限（services/control/src/skein/access.py:23-66,81-89）；控制台没有 /recovery 路由（services/console/src/router.ts:15-35）。1207 文档 §3 P2 要求“恢复在观察窗口复查，结果未知时先对账。生产先观察，选择单一预案并完成权限、回退和升级验收后再启用动作”（docs/zh-CN/architecture-mvp-20261207.zh-CN.md:92），并明确 MVP 不引入统一 Conversation/完整 Schema v5（同文:84）。proposal §2.2 进一步要求恢复执行器只持有配置动作的权限、记录处置意图、阻断同一目标并发写、重启或未知结果先向部署系统对账、尝试上限/人工暂停/不确定即升级（docs/super-agent/proposal.md:73-77），并用同一业务探测在观察窗口复查（同文:78-81）；§5 的验收行要求 enabled action 对每个 eligible operation 只执行一次（含事件重放/控制面重启），且在第一个写未解决前避免第二次写（同文:174-175）。本包只增加试点所需状态，不引入 ADR-0003 的 conversations/context_bundles/memory_blocks/sandboxes（proposal:150）。

## 改动
- **数据库 schema 与迁移** — 把 SCHEMA_VERSION 从 4 提到 5，并把 migrate() 的接受集合改为 (0, 3, 4, SCHEMA_VERSION)（db.py:18,358-372）。在 SCHEMA 中加入 6 张 additive 表 runbooks、runbook_versions、recovery_actions、recovery_attempts、recovery_checks、recovery_pauses，以及普通索引和 3 个部分唯一索引。4→5 只有 CREATE TABLE/INDEX IF NOT EXISTS，没有 ALTER、没有回填；现有 v4 的 ticket/worker/dispatch/candidate/verification 行原样保留。明确不建 ADR-0003 的 conversations/context_bundles/memory_blocks/sandboxes（1207 文档:84；proposal:150）。migrate 仍拒绝 13 等未知版本。测试补 v4→v5 原地升级、v3→v5、旧行保留、ADR-0003 表不存在。
  - `services/control/src/skein/db.py`
  - `services/control/tests/test_db.py`
- **部署系统适配器** — 新增 DeploymentStatus/DeploymentResult dataclass 与 DeploymentSystem Protocol：status(service, environment, target)、execute(action, idempotency_key)、lookup(idempotency_key)。CommandDeploymentSystem 把 SKEIN_RECOVERY_COMMAND 当作运维提供的“现有部署系统包装器”：请求 JSON 走 stdin（op=status/execute/lookup），响应 JSON 从 stdout 读；绝不把 service/environment/target/idempotency_key 拼进 shell 命令。子进程环境只保留 PATH/locale/temp 加 SKEIN_RECOVERY_ENV 白名单变量，HOME 用临时目录，SKEIN_TOKEN/SKEIN_GITHUB_TOKEN 不可见。超时、非零退出、JSON 解析失败统一映射为 state=unknown，交给对账；lookup 必须能返回 succeeded/failed/unknown/not_found，否则无法区分“没执行”和“执行了但不知道”。
  - `services/control/src/skein/deployment.py（新增）`
- **业务探测适配器** — 新增 ProbeResult、Probe Protocol、HttpProbe。spec 字段：kind=http、url、expect_status（默认 [200]）、timeout_s（上限 30）、headers_env（header 名→环境变量名）、body_contains。禁止字面 headers，避免凭据落库；响应体截断后存 detail。网络错误/超时映射为 state=error 而不是 fail，因为“无法观测”不能被当成“服务故障”，否则会在探测不可用时误触发恢复写。
  - `services/control/src/skein/probe.py（新增）`
- **恢复领域模型与执行器** — 新增恢复领域与 RecoveryExecutor。runbook 版本：create_runbook、create_runbook_version（version=max+1，创建后内容不可变）、enable_runbook_version（同一事务先 disable 旧 enabled 再 enable 新版本；要求 rollback 非空、escalation.owner 非空、observation/probe 合法）、disable_runbook_version、enabled_runbook。动作：RecoveryExecutor.plan 持久化处置意图（idempotency_key UNIQUE，同 key 不同内容抛 RecoveryConflict；requested_mode 与 effective mode 分开；plan JSON 是版本快照）、recover（启动把 executing→unknown、attempt intent→unknown，写审计）、step（reconcile→start_planned→observe，返回计数）、reconcile_action（按需对账）、_claim（BEGIN IMMEDIATE；检查 planned、hold、目标无 executing/unknown/execute-observing；attempts+1；插 recovery_attempts intent）、_execute_claimed（事务外调 adapter.execute，随后 settle）、_settle_attempt、_observe、_escalate。前置条件是封闭词表：deployment_state、revision_equals（from_revision）、previous_revision_available、target_equals、probe_failing；未知 kind、部署状态 unknown、revision 已变化、探测 error 一律升级，不猜测执行。观察窗口：任一失败重置窗口，要求 min_consecutive；窗口结束仍无持续通过→escalated；通过后设置 recheck_at 再做一次复查，通过才 succeeded；总观察时长有上限。pause_target/resume_target/pauses 写 recovery_pauses 并同步 recovery_actions.hold；cancel_action 只允许非终态。所有外部调用在事务外，写事务一律 db.write_connection + BEGIN IMMEDIATE。审计 action：recovery.runbook.create/version/enable/disable、recovery.plan、recovery.attempt、recovery.reconcile、recovery.escalate、recovery.pause、recovery.resume、recovery.cancel。detail 持久化前做 key 级脱敏（token/secret/password/authorization/cookie）和长度截断。
  - `services/control/src/skein/recovery.py（新增）`
- **配置与进程装配** — Config 新增 recovery_mode/recovery_adapter/recovery_command/recovery_env/recovery_timeout_s/recovery_probe/recovery_observe_interval_s/recovery_default_window_s/recovery_max_attempts/recovery_execute_envs/recovery_stale_after_s，并在 from_env 解析校验：枚举非法值抛 ValueError；mode!=off 时强制 adapter=command、command 非空、probe!=off；mode=execute 还要求 SKEIN_RECOVERY_EXECUTE_ENVS 非空（失败关闭）。__main__.build 增加 build_deployment/build_probe/build_recovery，构造 RecoveryExecutor 并传给 create_app。create_app 新增 recovery_executor: RecoveryExecutor|None=None、recovery_autostart: bool=True：安装 create_recovery_router；startup 先 await asyncio.to_thread(recovery_executor.recover)，再启动 recovery_executor_loop（15s，asyncio.to_thread(executor.step)，异常只记日志不终止进程）；任务加入 app.state.recovery_tasks，shutdown 复用现有取消逻辑（api.py:358-380）。off 时不启动循环。
  - `services/control/src/skein/config.py`
  - `services/control/src/skein/__main__.py`
  - `services/control/src/skein/api.py`
- **恢复 API 与权限** — 新增 create_recovery_router(executor, require)。读路由用 require(READ)；所有变更路由用 require(RECOVERY_OPERATE, human=True)。access.py 新增 RECOVERY_OPERATE='recovery.operate'，ROLE_GRANTS 设为 ADMIN，加入 HUMAN_ONLY，并在 DESCRIPTIONS 补一行；machine token 和 connector 均不可执行恢复。recovery_api.py 提供 overview、runbook 版本创建/启用/禁用、action 列表/详情/创建/取消/对账、pause 列表/创建/释放。请求模型限制名称/JSON 大小；RecoveryConflict→409，非法 observation/rollback/escalation→422，资源不存在→404，executor 为 None（SKEIN_RECOVERY=off）→503 recovery_disabled。公开 API /api/v1/* 不新增任何路由，恢复不进入 connector API。
  - `services/control/src/skein/recovery_api.py（新增）`
  - `services/control/src/skein/access.py`
  - `services/control/src/skein/api.py`
- **控制台恢复面板** — 新增 /recovery 路由与 RecoveryView.vue：顶部显示恢复模式/执行环境/有效暂停；runbook 列表显示 service/environment/enabled version/action kind/observation；action 列表显示 state、attempts/max、last probe、age、escalation reason；详情抽屉显示版本快照（action/preconditions/rollback/escalation/observation）、recovery_attempts（idempotency key/external ref/error）、recovery_checks（pre/window/recheck）。暂停/恢复目标、取消动作、启用版本按钮只对 store.can('recovery.operate') 显示，服务端仍用 require 再判。10s 轮询（与 SignalsView 一致），不扩展 SSE snapshot，保持 tests/test_stream.py:18-31 的契约不变。文案沿用现有中文风格。
  - `services/console/src/views/RecoveryView.vue（新增）`
  - `services/console/src/router.ts`
  - `services/console/src/App.vue`
  - `services/console/src/api.ts`
- **文档、示例与安装器** — .env.example 在 Watchdog 段（.env.example:147-152）之后新增 Recovery 段，列出 11 个键与默认值，示例只用 example.com 占位；docs/configuration.md 在 Watchdog（:137-146）之后、Node agent（:148）之前新增 ## Recovery，含键表、observe/execute 语义、stdin/stdout adapter 契约、观察窗口、对账和“生产先观察”；docs/status.md 在 Verification and delivery（:77-88）之后新增 ## Recovery 行并链接 recovery.py/recovery_api.py/测试；docs/architecture.md 在 trigger loop（:128-145）之后新增 ## Recovery loop，并在 Console 段（:121-127）和 Three sources of truth（:192）补恢复面板/表；CHANGELOG Unreleased/Added 加一条。install-control.sh 的 OPTIONAL（deploy/scripts/install-control.sh:37-59）增加 recovery 键，JSON_VARS 加 SKEIN_RECOVERY_ENV，QUOTED_VARS 加 SKEIN_RECOVERY_COMMAND。
  - `.env.example`
  - `docs/configuration.md`
  - `docs/status.md`
  - `docs/architecture.md`
  - `CHANGELOG.md`
  - `deploy/scripts/install-control.sh`
- **执行边界（无代码改动）** — 本包不修改节点通道、dispatch/resume、候选/验证/验收和 node-agent。恢复执行器不调用 ChannelHub、scheduler.pick_node 或任何 node token；诊断/编码仍走现有 Ticket/Worker 链路，恢复只走部署适配器。这样保持 1207 硬约束“新路径可并行但不能弄坏旧路径”，以及 proposal:127 的 diagnosis/coding/runbook 权限分离。
  - `services/control/src/skein/channel.py`
  - `services/control/src/skein/scheduler.py`
  - `services/control/src/skein/store.py`
  - `services/node-agent/node-agent.mjs`

## Schema
- `runbooks` [新增表] — id TEXT PK, name TEXT NOT NULL, service TEXT NOT NULL, environment TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL；UNIQUE(name)、UNIQUE(service, environment)；idx_runbooks_service(service, environment)。一个 target 只有一个 runbook，内容由版本承载。
- `runbook_versions` [新增表 + 部分唯一索引] — id TEXT PK, runbook_id TEXT NOT NULL REFERENCES runbooks(id), version INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'draft'（draft/enabled/disabled）, action_kind TEXT NOT NULL, action TEXT NOT NULL DEFAULT '{}', preconditions TEXT NOT NULL DEFAULT '[]', rollback TEXT NOT NULL DEFAULT '{}', escalation TEXT NOT NULL DEFAULT '{}', observation TEXT NOT NULL DEFAULT '{}', max_attempts INTEGER NOT NULL DEFAULT 1, created_by TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, enabled_at REAL；UNIQUE(runbook_id, version)；部分唯一索引 idx_runbook_one_enabled ON (runbook_id) WHERE state='enabled'，保证每个 runbook 至多一个 enabled 版本。版本不提供更新路由，启用后不可改；action 在创建 action 时另存快照。
- `recovery_actions` [新增表 + 部分唯一索引] — id TEXT PK, idempotency_key TEXT NOT NULL UNIQUE, incident_id TEXT NOT NULL DEFAULT ''（不设 FK，等服务目录/故障记录工作包）, runbook_id TEXT NOT NULL REFERENCES runbooks(id), runbook_version INTEGER NOT NULL, service TEXT NOT NULL, environment TEXT NOT NULL, target TEXT NOT NULL DEFAULT '', from_revision TEXT NOT NULL DEFAULT '', to_revision TEXT NOT NULL DEFAULT '', requested_mode TEXT NOT NULL DEFAULT 'observe', mode TEXT NOT NULL DEFAULT 'observe', state TEXT NOT NULL DEFAULT 'planned'（planned/executing/unknown/observing/succeeded/escalated/cancelled）, hold INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 1, impact TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '', plan TEXT NOT NULL DEFAULT '{}', detail TEXT NOT NULL DEFAULT '{}', requested_by TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL, started_at REAL, finished_at REAL, observation_started_at REAL, observation_passes INTEGER NOT NULL DEFAULT 0, observation_fails INTEGER NOT NULL DEFAULT 0, recheck_at REAL, last_probe_state TEXT NOT NULL DEFAULT '', last_probe_at REAL；普通索引 idx_recovery_actions_state(state, updated_at)、idx_recovery_actions_target(service, environment, created_at)、idx_recovery_actions_incident(incident_id, created_at)；部分唯一索引 idx_recovery_one_write_per_target ON (service, environment) WHERE state IN ('executing','unknown') OR (state='observing' AND mode='execute')，保证同一目标同一时刻只有一个未解决的恢复写；observe 模式的 observing 不占写锁，便于生产观察后再决定执行。
- `recovery_attempts` [新增表] — id TEXT PK, action_id TEXT NOT NULL REFERENCES recovery_actions(id), attempt INTEGER NOT NULL, idempotency_key TEXT NOT NULL UNIQUE, state TEXT NOT NULL DEFAULT 'intent'（intent/succeeded/failed/unknown）, external_ref TEXT NOT NULL DEFAULT '', request TEXT NOT NULL DEFAULT '{}', response TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL；UNIQUE(action_id, attempt)。每次外部写一行；attempt key 为 '<action.idempotency_key>:<attempt>'，重启后用它向部署系统 lookup。
- `recovery_checks` [新增表] — id TEXT PK, action_id TEXT NOT NULL REFERENCES recovery_actions(id), kind TEXT NOT NULL（pre/window/recheck）, state TEXT NOT NULL（pass/fail/error）, detail TEXT NOT NULL DEFAULT '{}', checked_at REAL NOT NULL；idx_recovery_checks_action(action_id, checked_at)。每次业务探测一行，是观察窗口和恢复后复查的原始证据；detail 截断并脱敏。
- `recovery_pauses` [新增表 + 部分唯一索引] — id TEXT PK, service TEXT NOT NULL, environment TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', actor TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, released_at REAL, released_by TEXT NOT NULL DEFAULT ''；部分唯一索引 idx_recovery_one_pause_per_target ON (service, environment) WHERE released_at IS NULL。target 级人工暂停，阻止新的恢复写；释放只写 released_at，不删除历史。
- `migrate / user_version` [迁移] — SCHEMA_VERSION 4→5；migrate() 接受 (0, 3, 4, 5)，继续拒绝 13 等未知版本；新表/索引全部 IF NOT EXISTS，无 ALTER、无 backfill；v4 库启动时只新建 6 张表和索引，旧行不动。注意这里的 5 只是代码内部 user_version 计数器，不是 ADR-0003 的统一 Conversation/Schema v5 迁移（1207 文档:84；proposal:150）。

## API
- `GET /internal/recovery` — 内部只读 overview：{status: {mode, execute_environments, enabled}, runbooks, actions, pauses}。要求 read；SKEIN_RECOVERY=off 时仍返回历史行和 enabled=false。
- `GET /internal/recovery/runbooks/{runbook_id}` — 内部只读：runbook 身份、全部版本（含 action/preconditions/rollback/escalation/observation）、最近 action。要求 read；找不到 404 runbook_not_found。
- `POST /internal/recovery/runbooks` — 内部：创建 runbook 身份（name/service/environment/description）。要求 recovery.operate + human。重复 name 或 (service,environment) 返回 409 runbook_exists；executor off 返回 503 recovery_disabled。
- `POST /internal/recovery/runbooks/{runbook_id}/versions` — 内部：创建 draft 版本（action_kind、action、preconditions、rollback、escalation、observation、max_attempts），version=max+1。要求 recovery.operate + human。rollback 为空、escalation.owner 为空、observation 非法、probe 含字面 headers 返回 422。
- `POST /internal/recovery/runbooks/{runbook_id}/versions/{version}/enable` — 内部：在一个 BEGIN IMMEDIATE 事务里 disable 旧 enabled、enable 目标版本，并写 recovery.runbook.enable 审计。要求 recovery.operate + human。版本不存在 404；已是 enabled 幂等返回 200。
- `POST /internal/recovery/runbooks/{runbook_id}/versions/{version}/disable` — 内部：禁用版本；若它是当前 enabled 版本，之后没有 enabled 版本，新 action 不能规划。要求 recovery.operate + human。
- `GET /internal/recovery/actions` — 内部只读：按 service/environment/state 过滤，limit≤500，返回 queued 列表视图（state、attempts/max、mode、last_probe、impact、updated_at）。要求 read。
- `GET /internal/recovery/actions/{action_id}` — 内部只读：action 行、runbook 版本快照（plan JSON）、recovery_attempts、recovery_checks（最近 100 条）、当前 target 的 active pause。要求 read；找不到 404 action_not_found。
- `POST /internal/recovery/actions` — 内部：持久化处置意图。body：idempotency_key、incident_id、runbook_id、runbook_version（可空=当前 enabled）、service、environment、target、from_revision、to_revision、requested_mode、impact、reason。要求 recovery.operate + human。同 key 同内容返回 created=false；同 key 不同内容 409 plan_conflict；版本未 enabled 409 runbook_not_enabled；service/environment 与 runbook 不符 422 runbook_target_mismatch；off 503 recovery_disabled。
- `POST /internal/recovery/actions/{action_id}/cancel` — 内部：取消非终态 action（planned/executing/unknown/observing→cancelled），写 recovery.cancel 审计。要求 recovery.operate + human。终态返回 409 action_terminal；执行中的外部调用无法撤销，其 attempt 结果仍会记账但 action 保持 cancelled。
- `POST /internal/recovery/actions/{action_id}/reconcile` — 内部：立即对该 action 的最新 attempt 调 deployment.lookup，按 succeeded/failed/unknown/not_found 结算；成功→observing，确认未执行且未达上限→planned，超时/不确定→escalated。要求 recovery.operate + human。
- `GET /internal/recovery/pauses` — 内部只读：当前 active pause 列表。要求 read。
- `POST /internal/recovery/pauses` — 内部：暂停 service/environment（body：service、environment、reason）。要求 recovery.operate + human。幂等：已有 active pause 返回现有 id；同一事务把该 target 非终态 action 的 hold 置 1，写 recovery.pause 审计。
- `DELETE /internal/recovery/pauses/{pause_id}` — 内部：释放 pause（写 released_at/released_by，把该 target 非终态 action 的 hold 置 0），写 recovery.resume 审计。要求 recovery.operate + human；不存在 404。

## 配置
- `SKEIN_RECOVERY` = `off` — 恢复执行器总开关：off（默认，不启动后台循环、变更路由 503）/ observe（记录意图、评估前置条件、运行观察窗口，但绝不调用 deployment.execute）/ execute（仅对 SKEIN_RECOVERY_EXECUTE_ENVS 中的环境允许一次外部写）。off 复现旧行为。
- `SKEIN_RECOVERY_ADAPTER` = `off` — 部署系统适配器：off / command。command 时通过 SKEIN_RECOVERY_COMMAND 调运维提供的现有部署系统包装器（stdin JSON 请求、stdout JSON 响应）。mode!=off 时必须是 command。
- `SKEIN_RECOVERY_COMMAND` = `空` — command 适配器的可执行命令（路径或带参数的命令行）。不把 service/target/idempotency_key 拼进命令；请求只走 stdin。mode!=off 时必填。凭据应由包装器自己读取，或通过 SKEIN_RECOVERY_ENV 白名单传入。
- `SKEIN_RECOVERY_ENV` = `[]` — JSON 数组，列出传给 command 适配器的环境变量名（例如 ["DEPLOY_API_TOKEN"]）。其余控制面凭据（SKEIN_TOKEN、SKEIN_GITHUB_TOKEN、SKEIN_LLM_KEY 等）一律不继承；HOME 用临时目录。
- `SKEIN_RECOVERY_TIMEOUT` = `120` — 单次部署系统调用（status/execute/lookup）的超时秒数。超时映射为 unknown，交给对账，不直接重试。
- `SKEIN_RECOVERY_PROBE` = `off` — 业务探测执行方式：off / http。http 使用 runbook 版本 observation.probe 中的 URL 与 expect_status；headers 只能通过 headers_env 引用环境变量，避免凭据落库。mode!=off 时必须开启。
- `SKEIN_RECOVERY_OBSERVE_INTERVAL` = `30` — 观察窗口内两次业务探测的间隔秒数；runbook 版本未显式给 interval_s 时使用。
- `SKEIN_RECOVERY_DEFAULT_WINDOW` = `300` — 默认观察窗口秒数：业务探测必须从最近一次失败起持续通过整个窗口；runbook 版本未显式给 window_s 时使用。
- `SKEIN_RECOVERY_MAX_ATTEMPTS` = `1` — 默认单次恢复动作的外部写尝试上限；runbook 版本未显式给 max_attempts 时使用。达到上限直接升级，不再重试。
- `SKEIN_RECOVERY_EXECUTE_ENVS` = `空` — 逗号分隔的允许执行环境白名单（例如 test）。为空时任何 action 都只能 observe；生产环境默认不在名单内，保证“生产先观察”。SKEIN_RECOVERY=execute 时该键必须非空。
- `SKEIN_RECOVERY_STALE_AFTER` = `600` — executing/unknown 动作在对账仍无法确认时的升级期限秒数；超过后进入 escalated（reason=unknown_result），不无限等待。

## 控制台
- /recovery（新增 services/console/src/views/RecoveryView.vue） — 只读为主、变更为辅的恢复面板：顶部显示 SKEIN_RECOVERY 模式、允许执行的环境、当前 active pause；runbook 卡片显示 service/environment、enabled version、action kind、observation 窗口/间隔/min_consecutive/recheck；action 表显示 state（planned/executing/unknown/observing/succeeded/escalated/cancelled）、attempts/max、mode（requested vs effective）、last probe、age、escalation reason；详情抽屉显示版本快照、逐次 attempt（idempotency key/external ref/error）、逐次 probe（pre/window/recheck）。暂停/恢复目标、取消动作、启用版本按钮仅对 store.can('recovery.operate') 显示；每 10s 轮询 /internal/recovery，不复用 SSE snapshot，避免改动 test_stream.py 的精确键断言。

## 测试
- tests/test_db.py::test_schema_version_is_five_and_recovery_tables_exist — PRAGMA user_version == 5；runbooks/runbook_versions/recovery_actions/recovery_attempts/recovery_checks/recovery_pauses 均存在；conversations/context_bundles/memory_blocks/sandboxes 不存在；SCHEMA_VERSION 仍与 user_version 一致。
- tests/test_db.py::test_v4_database_is_upgraded_in_place — 用当前 SCHEMA 建库后 drop 6 张新表并设 user_version=4，插入一张 ticket；migrate() 返回 5；6 张表重建；ticket 行仍在；不抛 RuntimeError。
- tests/test_db.py::test_v3_database_still_upgrades_and_unknown_versions_are_rejected — v3（删 control_verifications）migrate 到 5 且表出现；user_version=13 仍抛 'older release'（保留现有 test_db.py:46-68 的覆盖）。
- tests/test_db.py::test_one_enabled_version_one_write_one_pause_constraints — 同一 runbook 插两个 state='enabled' 的版本抛 IntegrityError；同一 (service,environment) 插两条 executing/unknown 抛 IntegrityError；observing+observe 允许而 observing+execute 被拒；同一 target 两条 active pause 抛 IntegrityError。
- tests/test_config.py::test_recovery_defaults_are_off — Config.from_env({}) 的 recovery_mode=='off'、recovery_adapter=='off'、recovery_probe=='off'、recovery_env==()、recovery_execute_envs==()、recovery_timeout_s==120、recovery_default_window_s==300、recovery_max_attempts==1、recovery_stale_after_s==600。
- tests/test_config.py::test_recovery_requires_adapter_and_probe_when_enabled — SKEIN_RECOVERY=observe 缺 adapter/command/probe 抛 ValueError；合法 observe 能解析；SKEIN_RECOVERY=execute 但 SKEIN_RECOVERY_EXECUTE_ENVS 为空抛 ValueError；非法模式值抛 ValueError。
- tests/test_recovery.py::test_observe_mode_records_intent_and_never_writes — executor mode=observe、runbook enabled、probe fail；step 后 action.state=='observing'，fake_deployment.execute_calls==[]，recovery_checks 有一条 kind='pre' state='fail'，audit 有 recovery.plan。
- tests/test_recovery.py::test_execute_mode_runs_the_configured_action_once — mode=execute 且 environment 在白名单、from_revision 匹配、previous_revision 可用、probe fail→pass；step 后 fake_deployment.execute_calls 长度为 1，attempt key 为 '<action_key>:1'，attempt.state=='succeeded'，action.state=='observing'。
- tests/test_recovery.py::test_replayed_event_is_idempotent_and_content_conflict_is_rejected — 同 idempotency_key 同内容 plan 两次只有一行且第二次 created=False；同 key 改 service/target/runbook_version 抛 RecoveryConflict；DB 不产生第二行。
- tests/test_recovery.py::test_one_write_per_target_is_enforced — 同一 service/environment 两个 planned action；step 一次只产生 1 次 execute；第二个保持 planned 且 detail 记录 waiting；直接插第二条 executing 抛 IntegrityError。
- tests/test_recovery.py::test_restart_reconciles_before_retry — 构造 action=executing、attempt=intent（模拟 execute 已发出但未 settle）；新 executor.recover()+step() 调 lookup 返回 succeeded；execute_calls 仍为 1；attempt.state='succeeded'；action.state=='observing'。
- tests/test_recovery.py::test_unknown_result_escalates_after_the_stale_deadline — lookup 返回 None/unknown，now 超过 stale_after；step 后 action.state=='escalated'、reason=='unknown_result'、finished_at 非空；execute_calls 不增加。
- tests/test_recovery.py::test_attempt_limit_escalates_without_a_second_write — max_attempts=1，execute 返回 failed；step 后 action.state=='escalated'、reason=='attempts_exhausted'，execute_calls 长度为 1；再 step 不增加。
- tests/test_recovery.py::test_observation_requires_a_clean_window_and_a_recheck — window_s=300、interval_s=30、min_consecutive=3；窗口中途一次 fail 会重置窗口；完整干净窗口后再等 recheck 成功才 state=='succeeded'；checks 包含 kind='pre'/'window'/'recheck'；每次探测都落 recovery_checks。
- tests/test_recovery.py::test_observation_failure_escalates_with_evidence — 探测持续 fail/error 到窗口结束仍无持续通过；state=='escalated'、reason=='observation_window_failed'；detail.escalation 含 impact、attempted、evidence（deployment/probe/observation counters）、decision_needed、owner。
- tests/test_recovery.py::test_operator_pause_blocks_new_writes_and_resume_releases — pause_target 后 planned action 的 hold=1，step 不调用 execute；resume 后 hold=0，step 调用一次 execute；pause 幂等；audit 有 recovery.pause/recovery.resume。
- tests/test_recovery.py::test_uncertain_preconditions_escalate — status.revision 与 from_revision 不符、status.state=='unknown'、previous_revision 为空、precondition kind 未知、probe 返回 error 时均 state=='escalated' 且 execute_calls==[]；reason 分别为 revision_moved/deployment_state_unknown/previous_revision_missing/precondition_unsupported/probe_unavailable。
- tests/test_recovery.py::test_disabling_runbook_stops_planned_but_not_observing — planned action 的版本被 disable 后 step 升级为 runbook_disabled 且不写；已经 observing 的 action 在版本 disable 后继续探测并可 succeeded（写已发生，不能中途丢弃观察）。
- tests/test_recovery.py::test_adapter_detail_is_redacted_and_truncated — adapter detail 中 token/secret/password/authorization/cookie 键的值变成 [redacted]；序列化后的 detail 不超过 8000 字符；API 读模型同样不返回原值。
- tests/test_recovery_deployment.py::test_command_adapter_contract_and_env_allowlist — 注入 fake runner：status/execute/lookup 的请求 JSON 含正确 op 与 idempotency_key；fake runner 收到的 env 只含 PATH/locale/temp + SKEIN_RECOVERY_ENV 白名单，SKEIN_TOKEN 不在其中；非零退出/超时/坏 JSON 映射为 unknown；lookup not_found 映射为 None。
- tests/test_recovery_deployment.py::test_http_probe_maps_status_and_error — 注入 fake opener：expect_status 命中→pass；非期望状态→fail；URLError/超时→error；headers_env 从环境变量解析；spec 含字面 headers 抛 ValueError；body 截断。
- tests/test_recovery_api.py::test_recovery_reads_are_member_visible_and_mutations_are_human_admin_only — GET /internal/recovery 对 member 200；POST /internal/recovery/actions 对 machine 403 sign_in_required、对 member 403 forbidden、对 admin 200；GET detail 对 member 200。
- tests/test_recovery_api.py::test_recovery_routes_are_disabled_when_off — create_app 不传 recovery_executor 时 GET 返回空 runbooks/actions 且 mode='off'；所有 POST/DELETE 返回 503 recovery_disabled。
- tests/test_recovery_api.py::test_runbook_version_lifecycle — 创建 runbook（重复 name/target 409）；创建 v1；rollback 为空或 escalation.owner 为空 422；enable v1；创建 v2 并 enable 后 v1 state='disabled'、v2 state='enabled'；runbook detail 只有 v2 enabled。
- tests/test_recovery_api.py::test_plan_conflict_and_idempotency_over_http — 同 body POST /internal/recovery/actions 两次第二次 created=false 且 action_id 相同；改 target 再 POST 返回 409 plan_conflict；未 enabled 版本返回 409 runbook_not_enabled；SKEIN_RECOVERY=off 返回 503。
- tests/test_recovery_api.py::test_pause_resume_cancel_and_audit — POST /pauses 幂等并返回同一 id；GET /pauses 显示 active；DELETE 后 active 为空；cancel 非终态 200、终态 409；audit 有 recovery.pause/recovery.resume/recovery.cancel。
- tests/test_access.py::test_machine_cannot_review_chat_or_operate_recovery — HUMAN_ONLY 包含 ticket.review/router.chat/recovery.operate；machine 对 recovery.operate 为 False；member 为 False、admin/owner 为 True；DESCRIPTIONS 有 recovery.operate；matrix_table 有 '| `recovery.operate` | no | yes | yes | signed-in only |'。
- make build-console — vue-tsc --noEmit + vite build 通过；新增 /recovery 路由、RecoveryView.vue 和 api.ts 类型无类型错误；SSE snapshot 契约未变。
- 现有回归 — make test（约 301 个收集用例）全部通过；tests/test_stream.py:18-31 的快照键断言不变；tests/test_db.py:15-68、tests/test_access.py:24-81、tests/test_config.py:11-232 按上述增量更新后通过；tests/test_result_atomicity.py:115-241 与 tests/test_candidate_continuity.py:35 不受影响。

## 验收
- P2 观察窗口复查（1207 §3 P2）：恢复动作只有在业务探测于完整观察窗口内持续通过（任一失败重置窗口）并经过一次恢复后复查后才进入 succeeded；窗口结束仍失败或探测持续 error 时进入 escalated，并保留逐次 recovery_checks 证据。
- P2 未知先对账（1207 §3 P2）：executing 的 action 在控制面重启后先转为 unknown，用 attempt 的 idempotency_key 向部署系统 lookup；确认成功才进入观察，确认未执行且尝试未达上限才回到 planned，否则 escalated；在 unknown 未解决前不再发起第二次写。
- P2 生产先观察（1207 §3 P2）：默认 SKEIN_RECOVERY=off；启用为 observe 时只记录意图、评估前置条件并运行观察窗口，DeploymentSystem.execute 调用数为 0；只有 SKEIN_RECOVERY=execute、environment 在 SKEIN_RECOVERY_EXECUTE_ENVS、版本 enabled、前置条件通过时才允许一次外部写。
- P2 单一预案与启用验收（1207 §3 P2）：每个 runbook 同时只有一个 enabled 版本；启用新版本要求 rollback 非空、escalation.owner 非空、observation/probe 合法；未启用版本、未知环境、revision 不匹配、部署状态 unknown 或前置条件不受支持时直接 escalated，不猜测执行。
- 同一目标单写（proposal §2.2(3)/§5）：DB 部分唯一索引加 BEGIN IMMEDIATE claim 保证同一 service/environment 至多一个 executing/unknown（以及 execute 模式的 observing）动作；并发第二个动作保持 planned 并记录等待原因，不产生第二次外部写。
- 事件重放只生效一次（proposal §5）：recovery_actions.idempotency_key 唯一；同一事件重放返回已有动作（created=false），内容不同返回 409；控制面重启后先对账，已成功的 attempt 不会再次 execute。
- 尝试上限、暂停与升级（proposal §2.2(3)(4)）：达到 max_attempts、目标存在 active recovery_pauses、或前置条件不确定时直接升级/保持暂停；升级记录包含 impact、逐次 attempt、最新 probe/部署证据，以及版本 escalation 中写明的 owner 和 decision_needed。
- 权限分离（1207 §3 P2；proposal §3 Execution）：读用 read；所有恢复变更路由用 recovery.operate 且为 HUMAN_ONLY；machine token 与 connector 均不能创建/启用/暂停/取消；恢复执行器不经过 ChannelHub/scheduler/node channel，命令适配器只拿到 SKEIN_RECOVERY_ENV 白名单变量，看不到 SKEIN_TOKEN/SKEIN_GITHUB_TOKEN。
- 指标可计算（1207 §4 最后一行）：每个 action 保存 created_at、首次 started_at、finished_at，每次探测保存 checked_at；因此可以计算「从发现用户影响到探测持续通过」的时长，不需要新增指标端点。
- 旧闭环不回归（AGENTS.md；1207 §3 硬边界）：v4 库原地升级到 user_version=5 后现有控制面测试全部通过；Ticket/Worker/候选/验证/人工验收数据与状态机不变；SKEIN_RECOVERY=off 时没有后台循环、没有外部调用、变更路由明确 503。

## 依赖
- 无

## 开放问题
- 服务目录/故障记录由哪个工作包提供？本包用 recovery_actions.incident_id 这个无 FK 的字符串解耦，自动路径需要该包调用 RecoveryExecutor.plan（或 POST /internal/recovery/actions）；如果它先于本包落地，应把其工作包 id 加入依赖。
- 生产执行是否需要逐次人工审批，还是「启用 execute 环境 + 启用 runbook 版本」即构成一次授权？本包按后者设计，不引入逐次 approval 表；若评审要求逐次审批，需要与 decisions/approvals 工作包对齐。
- 业务探测只支持 HTTP 是否覆盖上传路径？如果需要命令探测或自定义 adapter（非 HTTP 的业务事务验证），需要在 probe.py 增加第二种 Probe 实现并新增一个配置枚举值。
- 只读诊断 Worker 是否属于本包？本包只保证恢复执行器没有编码/节点权限；诊断证据由故障记录或独立 Worker 工作包提供。
- 升级是否需要外部通知？本包只在 SQLite/审计/控制台呈现 escalation，不新增 outbox kind；如果要回原讨论或通知 on-call，需要复用 outbox 并新增 target 解析。
- 部署系统是否已经有一个可按 status/execute/lookup 三个操作返回 JSON 的 CLI 或 API？如果没有，需要先写一个仓库外的 wrapper（放 examples/ 或部署侧），核心只保留 stdin/stdout 契约。
- recovery.operate 是否要拆成 owner 配置（启用版本）与 on-call 执行（计划/暂停/取消）两级？当前只引入一个 admin/HUMAN_ONLY 权限，避免权限矩阵膨胀。

## 风险
- 版本门禁：migrate() 当前只接受 0/3/4（db.py:365-369）。若把 SCHEMA_VERSION 提到 5 而不同时接受 4，所有现有 v4 库启动即抛 'database schema is from an older release'；必须同 PR 修改接受集合并补 v4→v5 测试。
- 没有加列机制：本包只加新表/索引，全部 IF NOT EXISTS，所以 4→5 安全；未来若给 tickets/triggers/dispatches 加列，需要另加 PRAGMA table_info 的 ALTER 助手，不能假设 ADD COLUMN IF NOT EXISTS。
- 对账依赖 adapter.lookup 的语义：如果部署系统不能按 idempotency_key 查询，或把 failed/unknown 混为一谈，执行器可能把“已执行成功”当成“未执行”而重试。CommandDeploymentSystem 的契约必须用测试固定 succeeded/failed/unknown/not_found 四态；不能确认时只能 escalated。
- 命令适配器不是沙箱：它按控制进程用户执行运维提供的命令，只是通过环境变量白名单移除了控制面凭据；恢复动作的真实权限边界必须由部署系统给该包装器的凭据决定。不要把生产凭据写进 runbook JSON 或 SKEIN_RECOVERY_ENV 之外的变量。
- SQLite 部分唯一索引包含 OR 表达式（state IN (...) OR (state='observing' AND mode='execute')）。已在本地 SQLite 3.45.3 验证；CI 的 Python 3.10 自带 SQLite 也支持部分索引。若目标部署的 SQLite 异常老旧，退化方案是锁住所有 observing 状态，代价是 observe 模式的动作需要先取消才能执行。
- recovery.operate 设为 HUMAN_ONLY 意味着 machine token/connector 不能通过 HTTP 提议或执行恢复。若故障事件由外部进程投递，需要它调用进程内 plan 或新增一个只能“提议、不能执行”的 machine 权限；否则自动路径会被 403。
- 后台执行是串行的：step 在一个 asyncio.to_thread 中按 action 顺序处理，单个 adapter 调用最长 SKEIN_RECOVERY_TIMEOUT（默认 120s）；大量 action 时后一个会等待。MVP 每个 target 同时只有一个写，可接受；如果试点并发高，需要按 target 分片或独立队列。
- recovery_checks 和 audit 会持续增长；本包不做保留期/压缩。长观察窗口或长时间运行后需要补 retention，否则 SQLite 体积和查询会变慢。
- 控制台恢复面板没有自动化单测（仓库目前没有 console test 脚本），只能靠 vue-tsc+vite build 和手工 smoke；README/status 不能声称它有测试覆盖。SSE snapshot 故意不扩展，避免破坏 test_stream.py:18-31 的精确键断言。
- 既有 repair.converge 的多条 UPDATE 是逐条自动提交（repair.py:36-95），不能作为新代码的事务模板；恢复执行器必须用 db.write_connection + BEGIN IMMEDIATE，否则崩溃会留下半完成的 action/attempt/check。
- SKEIN_RECOVERY=off 时未完成的 executing/unknown action 不会被对账（没有 executor）；重新启用后 startup recover() 才会处理。文档必须写明这一点，避免运维以为关闭即收敛。
- runbook 版本的 action/probe JSON 会通过 READ 权限对 member 可见；必须限制 probe 只能用 headers_env，adapter detail 必须脱敏/截断，否则凭据或内部响应可能进入 SQLite 和 API 响应。

---

# WP-REVIEW · 外部 PR 审阅与两套部署配置

- phase: P2 / size: M

## 目标
交付只读的贡献者 PR 审阅闭环：绑定 repo/PR/head SHA，读取 diff 与已有 CI，控制台记录绑定当前 head 的人类结论，公开评论受仓库策略控制，外部评论仅作证据，并同步两套部署配置与离线测试。

## 现状
基线为 origin/develop@4800d96；本 worktree HEAD 2ea6f4e 与 4800d96 的代码相同，仅缺一个 docs-only 提交，因此 docs/super-agent 与 1207 文档需先从 4800d96 取回。现有 forge 只服务 Skein 自己推送的分支：`PullRequest` 只有 number/url/state/base（services/control/src/skein/forge.py:53-58），`ForgeClient` 只有 repo_from_remote/repo_info/has_branch/create（forge.py:96-113），`GitHubClient` 没有按 PR 号读取、读取 diff 文件、读取 check-runs 或发评论的方法。SQLite schema v4（services/control/src/skein/db.py:18），migrate 只接受 0/3/4（db.py:358-372），没有 pr_reviews/pr_review_evidence 表。权限矩阵只有 9 个控制台权限与 3 个 connector 权限（services/control/src/skein/access.py:23-54），没有 PR 审阅动作。内部 API 的验收路由只处理 ticket review（services/control/src/skein/api.py:580-610），公共 API 只有 triggers/tickets/traces（services/control/src/skein/public_api.py:142-301）。控制台 16 条路由中没有审阅页（services/console/src/router.ts:15-35），一级导航为「今日/Agent/工单/运行」（services/console/src/App.vue:148-167）。两套 deployment profile 仍把 GitHub connector 标为 roadmap，并写有已不存在的 `/internal/intake` 与「公共 API 不接受 thread_key」（docs/deployment-profiles/github-only.md:53-64；docs/deployment-profiles/community-forum.md:58-73）。`LocalVerifier` 明确不是沙箱（services/control/src/skein/verifier.py:7-10），不能用于外部 PR；贡献者 PR 审阅必须只读 forge 的 diff/check-runs。

## 改动
- **数据模型与迁移** — `SCHEMA_VERSION` 4→5；`SCHEMA` 增加 `pr_reviews`、`pr_review_evidence` 两表及索引/唯一约束（见 schema）；`migrate()` 接受 0/3/4/5，靠 `CREATE TABLE IF NOT EXISTS` 为 v4 库增量建空表，不改已有表列、不回填；更新 docstring 说明这是试点所需的最小增量 v5，不是 ADR-0003 的完整 conversations/context_bundles 迁移。
  - `services/control/src/skein/db.py`
- **只读 forge 客户端** — `PullRequest` 增加 `head_sha/base_sha/head_ref/author/title`（全部默认空，保持旧构造与既有测试相等）；`GitHubClient._pull` 解析 `head.sha/base.sha/head.ref/user.login/title`；新增 `pull(repo, number)`（404→None）、`files(repo, number)`（`/repos/{repo}/pulls/{number}/files`，最多 300 个文件、patch 截断）、`checks(repo, head_sha)`（`/repos/{repo}/commits/{sha}/check-runs`，无 check-runs 时回退 `/status`）、`comment(repo, number, body)`（`POST /repos/{repo}/issues/{number}/comments`）。`ForgeClient` 四方法协议保持不变，旧插件仍可只做 draft PR；审阅服务用新的 `ReviewForge` Protocol 检测这些可选方法。
  - `services/control/src/skein/forge.py`
- **审阅服务与存储** — 新增文件 services/control/src/skein/pr_review.py：`ReviewForge` Protocol 与 `ContributorReviewService`，方法 `bind/refresh/decide/comment/add_evidence/list/detail`，以及 `summarize_checks/render_comment_body`。`bind` 校验 repo 是 `SKEIN_GITHUB_REPOS` 的 slug 白名单成员，读取 PR metadata/files/checks，按 `repo_info.private is False` 设 `audience=public`，否则 `private`；同一 head 幂等更新，新 head 在同一 `BEGIN IMMEDIATE` 事务把旧行置 `state='superseded'` 并写 `superseded_by`，再插入当前行。`decide`/`comment` 都先 `refresh` 重新拉取当前 head，head 不同返回 `review_changed`；`decide` 受 `SKEIN_PR_REVIEW_REQUIRE_CI` 门控；`comment` 只调用核心的 `render_comment_body`，并按 `SKEIN_PR_REVIEW_COMMENT_REPOS` 放行；评论成功后记录 `commented_at/comment_sha256/comment_decision` 保证重试不重复外发。模块只读 forge API，不 import git/subprocess、不构造也不调用 `Verifier`。
  - `services/control/src/skein/pr_review.py`
- **内部 API** — 新增文件 services/control/src/skein/pr_review_api.py：`create_pr_review_router(service, require)` 提供内部路由；`POST /internal/pr-reviews`、`POST /internal/pr-reviews/{review_id}/refresh` 用 `require(PR_REVIEW)`；`GET /internal/pr-reviews`、`GET /internal/pr-reviews/{review_id}` 用 `require(READ)`；`POST /internal/pr-reviews/{review_id}/decision`、`POST /internal/pr-reviews/{review_id}/comment` 用 `require(PR_REVIEW_DECIDE, human=True)`。`create_app` 增加 `pr_review_service` 参数并 include 该 router；service 为 None 时所有路由返回 404 `pr_review_disabled`；`ReviewError` 映射为 403/404/409/502 的具体 detail。
  - `services/control/src/skein/pr_review_api.py`
  - `services/control/src/skein/api.py`
- **公开 API（connector）** — `install(..., review_service=None)` 增加两个公开路由：`POST /api/v1/pr-reviews`（`api.pr_review.bind`，body `{repo, number}`，source 取 connector.source）与 `POST /api/v1/pr-reviews/{review_id}/evidence`（`api.pr_review.evidence`，body `{external_id, author, text, url?, head_sha?}`）。evidence 路由只写 `pr_review_evidence`：要求 review.source 等于 connector.source 或 connector 为 `*`；head_sha 必须匹配当前 review；重复 external_id 幂等，内容不同 409；不创建 trigger/ticket、不改 dispatch 或 review decision。`/api/v1/me` 在启用时返回两个新 scope。
  - `services/control/src/skein/public_api.py`
- **权限矩阵** — 新增 `PR_REVIEW='pr.review'`（admin；允许 machine 绑定/刷新）、`PR_REVIEW_DECIDE='pr.review.decide'`（admin，加入 `HUMAN_ONLY`）、`API_PR_REVIEW_BIND='api.pr_review.bind'`、`API_PR_REVIEW_EVIDENCE='api.pr_review.evidence'`（加入 `CONNECTOR_GRANTS`）；同步 `ROLE_GRANTS`、`DESCRIPTIONS` 与 `matrix_table()`。所有新路由只通过 `require(...)` 使用这些权限，不在路由内直接判断角色。
  - `services/control/src/skein/access.py`
- **配置与装配** — `Config` 增加 `pr_review_mode/pr_review_require_ci/pr_review_comment_repos`；`from_env` 校验 `off|read` 枚举、严格布尔、JSON 映射的 repo slug 与 `conclusion|none` 值，并在 `read` 模式要求 `SKEIN_GITHUB_TOKEN` 和至少一个 `SKEIN_GITHUB_REPOS`，comment 映射键必须是已配置 slug。`build()` 仅在 `SKEIN_PR_REVIEW=read` 且有 forge 时构造 `ContributorReviewService` 并注入 `create_app`；无 forge 时启动失败而不是静默关闭；启动日志记录只读审阅与允许评论的仓库数。
  - `services/control/src/skein/config.py`
  - `services/control/src/skein/__main__.py`
- **安装器** — 把 `SKEIN_PR_REVIEW`、`SKEIN_PR_REVIEW_REQUIRE_CI` 加入 `OPTIONAL`，把 `SKEIN_PR_REVIEW_COMMENT_REPOS` 加入 `OPTIONAL` 与 `JSON_VARS`（整体单引号），并在文件头配置清单加一行，避免运维在调用环境设置这些键后被静默丢弃。
  - `deploy/scripts/install-control.sh`
- **控制台** — 新增文件 services/console/src/views/PrReviewsView.vue：`/reviews` 与 `/reviews/:id` 路由、一级导航「审阅」（仅 `pr.review` 可见）、绑定对话框（repo slug + PR number）、当前/历史列表、head/CI/audience/decision 徽标、diff 文件与 patch、证据列表、结论与评论按钮；`pr.review.decide` 才显示 approve/request_changes/comment 和评论按钮；10s 轮询。`api.ts` 增加 `PrReviewSummary/PrReviewDetail/PrReviewFile/PrReviewCheck/PrReviewEvidence` 类型与 `fetchPrReviews/fetchPrReview/bindPrReview/refreshPrReview/decidePrReview/commentPrReview`。前端只隐藏按钮，服务端仍用 `require(...)` 判权；把 `review_changed/ci_required/comment_not_allowed/pr_review_disabled/forge_error` 映射成中文提示。
  - `services/console/src/views/PrReviewsView.vue`
  - `services/console/src/router.ts`
  - `services/console/src/App.vue`
  - `services/console/src/api.ts`
- **文档** — `.env.example` 与 `docs/configuration.md` 增加三个键、默认值、GitHub token scope（Pull requests: Read、Checks: Read）与启动校验；`docs/deployment-profiles/github-only.md` 增加可运行的贡献者 PR 审阅步骤（public bind → external evidence → console decision → 可选 policy comment）并删除「GitHub connector 全部 roadmap」「公共 API 不接受 thread_key」「/internal/intake」等旧说法；`docs/deployment-profiles/community-forum.md` 增加可选审阅节，并修正 thread_key/follow-up 已实现的描述；`README.md` 与 `docs/deployment-profiles/README.md` 更新 profile 状态；`docs/connectors.md` 增加两个公开路由、scope 与「证据-only」规则；`docs/console.md` 增加 `/reviews` 页面与权限行；`docs/status.md` 增加能力行并声明不执行贡献者代码；`docs/architecture.md` 增加 `pr_review.py`/`pr_review_api.py` 模块与只读审阅路径；`docs/extending.md` 说明 `pull/files/checks/comment` 是 review 可选扩展，不实现仍可做 draft PR。
  - `.env.example`
  - `docs/configuration.md`
  - `docs/deployment-profiles/github-only.md`
  - `docs/deployment-profiles/community-forum.md`
  - `docs/deployment-profiles/README.md`
  - `docs/connectors.md`
  - `docs/console.md`
  - `docs/status.md`
  - `docs/architecture.md`
  - `docs/extending.md`
  - `README.md`
- **测试** — 新增文件 services/control/tests/test_pr_review.py（fake forge + tmp_path SQLite + TestClient），并扩展 test_forge.py 的 PR/files/checks/comment 解析、test_config.py 的新键与校验、test_db.py 的 v4→v5 迁移、test_access.py 的新权限矩阵。全部离线，无网络、无真实 GitHub 凭据；e2e 不新增外部依赖。
  - `services/control/tests/test_pr_review.py`
  - `services/control/tests/test_forge.py`
  - `services/control/tests/test_config.py`
  - `services/control/tests/test_db.py`
  - `services/control/tests/test_access.py`

## Schema
- `pr_reviews` [新增表] — 列：id、repo、number、source、head_sha、base_sha、base_ref、head_ref、title、author、url、audience、state、decision、decision_actor、decision_note、decision_at、checks_state、checks_json、diff_sha256、diff_bytes、files_json、error、superseded_by、commented_at、comment_sha256、comment_decision、created_at、updated_at。取值：state ∈ pending/ready/failed/superseded；decision ∈ ''/approve/request_changes/comment；audience ∈ public/private；checks_state ∈ passed/failed/pending/missing。结论、评论摘要和证据指针都落在同一行，head_sha 是绑定锚点。
- `pr_reviews` [新增唯一约束] — UNIQUE (repo, number, head_sha)：同一 PR 的同一 head 只有一条审阅记录，重复绑定是幂等更新。CREATE UNIQUE INDEX idx_pr_reviews_live ON pr_reviews (repo, number) WHERE state != 'superseded'：每个 PR 最多一条当前记录；新 head 先 supersede 旧行再插入新行，顺序在同一个 BEGIN IMMEDIATE 事务内。
- `pr_reviews` [新增索引] — idx_pr_reviews_repo (repo, number, created_at) 供列表/历史查询；idx_pr_reviews_state (state, updated_at) 供控制台默认只列当前记录。
- `pr_review_evidence` [新增表] — 列：id、review_id REFERENCES pr_reviews(id)、external_id、source、author、text、url、created_at。UNIQUE (review_id, external_id) 保证外部评论重放只生效一次；表内没有 decision/visibility/audience 字段，因此证据写入路径无法改变结论或授权状态。
- `pr_review_evidence` [新增索引] — idx_pr_review_evidence_review (review_id, created_at) 供审阅详情按时间展示证据。
- `schema version` [迁移] — SCHEMA_VERSION 4→5；migrate() 接受 0/3/4/5。v3/v4 旧库通过 CREATE TABLE IF NOT EXISTS 得到两张空表，不 backfill 任何现有 ticket/candidate/dispatch 数据。旧二进制不认识 v5，回滚必须恢复数据库备份；本变更不包含 ADR-0003 的 conversations/context_bundles/memory_blocks 等完整 v5 表。

## API
- `POST /internal/pr-reviews` — 内部绑定/刷新：body `{repo|repo_target, number, source?}`；require(PR_REVIEW)；返回 `{created, review}`；repo 不在 SKEIN_GITHUB_REPOS 白名单返回 403 repo_not_allowed；forge 找不到 PR 返回 404 pr_not_found；service 未启用返回 404 pr_review_disabled。
- `GET /internal/pr-reviews` — 内部列表：require(READ)；查询参数 repo、state、decision、include=current|all、limit；默认只返回 state != superseded 的当前记录，附带 evidence_count，不返回 diff/check 明细。
- `GET /internal/pr-reviews/{review_id}` — 内部详情：require(READ)；返回 review 元数据、files、checks、evidence、decision/decision_note/commented_at；未知 id 返回 404 review_not_found。
- `POST /internal/pr-reviews/{review_id}/refresh` — 内部刷新：require(PR_REVIEW)；重新调用 forge pull/files/checks；同一 head 幂等更新证据并保留结论，新 head 将旧行置 superseded 并插入新行；返回 `{created, changed, review}`。
- `POST /internal/pr-reviews/{review_id}/decision` — 内部人类结论：require(PR_REVIEW_DECIDE, human=True)；body `{decision: approve|request_changes|comment, head_sha, note?}`；先 refresh 当前 head，head 不一致 409 review_changed；state != ready 409 review_not_ready；approve 且 require_ci 时 checks_state != passed 返回 409 ci_required；request_changes 不受 CI 门限制。
- `POST /internal/pr-reviews/{review_id}/comment` — 内部外发评论：require(PR_REVIEW_DECIDE, human=True)；body `{head_sha}`；先 refresh 当前 head；要求已记录 decision；repo 不在 SKEIN_PR_REVIEW_COMMENT_REPOS 或值不是 conclusion 返回 403 comment_not_allowed；正文由 render_comment_body 固定生成；同 head/decision/正文摘要重复调用复用已发记录，不重复 POST。
- `POST /api/v1/pr-reviews` — 公开绑定（connector key，scope api.pr_review.bind）：body `{repo, number}`；source 取 connector.source 并写入 review；repo 必须在 SKEIN_GITHUB_REPOS 白名单；复用公开 API 的认证与限流；返回 `{created, review}`；feature 关闭返回 404 pr_review_disabled。
- `POST /api/v1/pr-reviews/{review_id}/evidence` — 公开证据（connector key，scope api.pr_review.evidence）：body `{external_id, author, text, url?, head_sha?}`；只插入 pr_review_evidence；review.source 必须是 connector.source 或 connector 为 `*`，否则 403 source_mismatch；head_sha 必须匹配当前 review，否则 409 review_changed；重复 external_id 幂等，内容不同 409 evidence_conflict；不创建 trigger/ticket、不改 dispatch/review decision。

## 配置
- `SKEIN_PR_REVIEW` = `off` — off|read。read 启用贡献者 PR 绑定、diff 文件读取与 check-run 汇总；只读 forge API，不 clone/checkout、不执行 PR 代码。off 时不注册可用 service、所有新路由返回 404 pr_review_disabled，完全复现旧行为。read 要求 SKEIN_GITHUB_TOKEN 与至少一个 SKEIN_GITHUB_REPOS。
- `SKEIN_PR_REVIEW_REQUIRE_CI` = `1` — 严格布尔；为 1 时 approve 结论要求 checks_state=passed，request_changes/comment 不受影响；failed/pending/missing 都不能 approve。仅在 SKEIN_PR_REVIEW=read 时生效，默认值沿用现有 review gate 的保守风格。
- `SKEIN_PR_REVIEW_COMMENT_REPOS` = `{}` — JSON 映射：repo slug → conclusion|none。只有值为 conclusion 的仓库允许把核心生成的安全正文发到 PR；空映射表示任何仓库都不外发评论。键必须是 SKEIN_GITHUB_REPOS 中已配置的 slug，启动时校验。

## 控制台
- 审阅列表 /reviews — 显示当前 review 的 repo#number、head 短 SHA、base、audience、checks_state、decision、更新时间与证据数；顶部「绑定 PR」按钮（需 pr.review）打开 repo slug + PR number 对话框；10s 轮询；空态说明 SKEIN_PR_REVIEW=off 或尚未绑定。
- 审阅详情 /reviews/:id — 显示 PR 标题/作者/链接、head/base、audience、checks 列表与状态、diff 文件列表与截断 patch、证据列表、decision 与 note；只有 pr.review.decide 才显示 approve/request_changes/comment 按钮与「发布评论」按钮；旧 head/CI 未过/仓库策略拒绝时显示中文 409/403 提示并提示刷新。
- 导航与路由 — 在 services/console/src/router.ts 增加 /reviews 与 /reviews/:id；在 App.vue 的一级 navItems 增加「审阅」，show 条件为 store.can('pr.review')；不放在「运行」二级导航，保持 /inbox 与 /tickets/:id 现有深链不变。

## 测试
- test_bind_reads_diff_and_checks_without_running_code — bind 返回 repo/number/head_sha/base_sha、files 与 checks；fake forge 只收到 pull/files/checks/repo_info 调用；注入的 verifier 从未被调用；tickets/dispatches 仍为 0。
- test_contributor_review_is_off_by_default — Config.from_env({}) 的 pr_review_mode=='off'、comment_repos=={}、require_ci 为 True；未注入 service 时 POST /internal/pr-reviews 与 POST /api/v1/pr-reviews 都返回 404 pr_review_disabled。
- test_new_head_supersedes_the_old_review — 同一 repo/PR 从 head A 刷新到 B：旧行 state=superseded、superseded_by 指向新行；默认列表只返回 B；旧 id 的 decision/comment 返回 409 review_changed。
- test_decision_rechecks_the_live_pr_head — 未显式刷新，fake forge 的 head 已从 A 变为 B；对 A 的 decision 返回 409 review_changed，并落一条 B 的 live review，A 的决定不再 current。
- test_ci_failure_is_recorded_and_blocks_only_approval — check conclusion=failure → checks_state=failed；approve 返回 409 ci_required；request_changes 返回 200 且 decision 落库；comment 仍按仓库策略可用。
- test_ci_pending_and_missing_are_distinguished — in_progress→pending，无 check-runs 且无 commit statuses→missing；两者 approve 都返回 409 ci_required；request_changes 仍可记录。
- test_public_comment_requires_repository_policy — repo 不在 SKEIN_PR_REVIEW_COMMENT_REPOS → 403 comment_not_allowed 且 fake.comment 未被调用；加入 conclusion 后只 POST 一次；同 head/decision 重试复用 comment_sha256，不再 POST。
- test_public_comment_never_includes_internal_material — 公开 repo 的 comment 正文含 repo#number、head、CI、decision，不含 decision_note、ticket.summary、verification.log_tail、内部 actor。
- test_private_repo_comment_includes_the_note_but_public_does_not — private repo 的 audience=private 且正文包含 note；public repo 的 audience=public 且正文不包含 note；两者都不含内部 marker。
- test_external_evidence_is_evidence_only — 公开 evidence POST 成功后 pr_review_evidence 有且仅有一行；tickets/triggers/dispatches 数量与 review.decision 不变；重复 external_id 幂等，内容不同 409；source 不匹配 403。
- test_bind_and_decision_permissions — member bind 返回 403；admin bind 返回 200；machine bind 返回 200（PR_REVIEW 非 human-only）；machine decision 返回 403 sign_in_required；member decision 返回 403 forbidden；未配置 repo 返回 403 repo_not_allowed。
- test_github_client_reads_pr_files_checks_and_posts_comment — pull 解析 head.sha/base.sha/head.ref/user.login；404→None；files 分页与 patch 截断；check-runs 归一化；无 check-runs 时回退 commit statuses；comment POST /repos/{repo}/issues/{number}/comments 且 body 截断。
- test_config_pr_review_keys_and_validation — 默认 off/{} /True；read 缺 token 或 repos 抛 ValueError；非法 mode/comment policy/slug 抛 ValueError；严格布尔拒绝未知值。
- test_v4_database_gains_pr_review_tables — 模拟 v4 库（drop 两张新表、user_version=4）后 migrate 返回 5，两表与索引存在，既有 ticket/dispatch 数据仍在。
- test_access_matrix_includes_pr_review_permissions — PR_REVIEW/PR_REVIEW_DECIDE 最低角色为 admin；HUMAN_ONLY 含 PR_REVIEW_DECIDE；CONNECTOR_GRANTS 含两个 api.pr_review.*；每个新权限有 DESCRIPTIONS；matrix_table 行数同步。

## 验收
- 1207 §3 P2「外部 PR 首版读取 diff 与已有 CI 结果」：SKEIN_PR_REVIEW=read 时绑定贡献者 PR 返回 head/base SHA、diff 文件清单与已有 check-run 汇总；控制面只走 forge 读取接口，不 clone/checkout、不调用 LocalVerifier、不执行 PR 代码；off 时无新路由行为。
- 1207 §4 最短放行用例：审阅结论与评论绑定精确 head SHA；PR 新 head 使旧行 superseded，旧 id 或旧 head 的 decision/comment 返回 409 review_changed；默认列表只显示当前 head，历史可按 include=all 查。
- proposal 验收行：外部评论只写入 pr_review_evidence，不创建/修改 ticket、trigger、dispatch 或 review decision；重复 external_id 只生效一次；不能借此授权派工/取消/验收或读取内部材料。
- 仓库策略：仅当 repo slug 在 SKEIN_PR_REVIEW_COMMENT_REPOS 中且值为 conclusion 时外发评论；正文由 render_comment_body 固定生成，公开受众不含 decision note，任何受众不含 ticket summary、verification log 或内部 actor；Skein 没有 merge 路径。
- CI：checks_state 区分 passed/failed/pending/missing；默认 SKEIN_PR_REVIEW_REQUIRE_CI=1 时 approve 仅在 passed 时允许，request_changes/comment 不受阻；失败、pending、missing 都有可见记录。
- 两套 deployment profile 给出可运行步骤且只用占位符；make test、make lint、make build-console、make check-docs 离线通过；fake forge 覆盖上述场景，不需要网络或 GitHub 凭据。

## 依赖
- 无

## 开放问题
- SKEIN_PR_REVIEW_REQUIRE_CI 默认 1 是否过严？CI 缺失（missing）时会像现有 verification gate 一样拒绝 approve；若产品希望首版只展示 CI 不阻断，需要改为 0。
- 是否接受为两个新表把 SCHEMA_VERSION 升到 5（增量 v5），还是坚持在 v4 内用 IF NOT EXISTS 建表以避免版本号变化？建议前者，避免同名 v4 出现两种 schema。
- 公开 bind 是否应由 connector key 触发？若只允许控制台或机器令牌绑定，可减少 connector 的写面，但 GitHub App 的 pull_request opened/synchronize 自动同步需要额外适配。
- 贡献者 review 是否要在本包就关联 ticket_id/thread_id，还是保持独立、等 P1 的 Issue/PR/Thread 绑定工作包？建议独立，避免外部评论被误当成任务变更。
- CI 首版只读 GitHub check-runs（并以 commit statuses 兜底）是否满足试点？GitLab/Gitea 等需要各自的 ForgeClient 实现。

## 风险
- GitHub token 需要 Pull requests: Read 与 Checks: Read；配置只能校验 token 非空，无法验证 scope，bind 会以 forge_error 失败，部署文档必须写清。
- diff patch 是不可信文本，可能含 PR 里的秘密或恶意内容；服务只截断存储，控制台按文本转义显示，绝不执行或渲染 HTML。
- 公开评论若未来新增调用方自定义正文的路径，可能绕过 render_comment_body 的受众过滤；本计划把正文生成固定在核心，并用公开/私有受众测试锁住。
- schema 从 v4 升到 v5 后旧二进制会拒绝打开新库；回滚必须恢复数据库备份，且本变更没有回填。
- decide/comment 每次都先刷新 forge，forge 不可用时 fail closed（502），维护者在代码托管故障期间无法下结论。
- ConnectorStore 没有按 key 的 scope，任何 connector key 都能 bind 已配置仓库并向匹配 source 的 review 追加证据；证据不能改决定，但仍可能污染展示。
- 既有 Skein 自建 PR 的验收仍只检查 dispatch.pr_url，不校验远端 HEAD；本 WP 不覆盖该 P1 缺口，不能把贡献者 PR 的 head 绑定当成已修复交付门。
- 本 worktree 缺 origin/develop@4800d96 的 docs-only 提交；实施前必须 rebase/merge，否则 1207/提案与 docs/super-agent 链接缺失，make check-docs 也可能失败。
- 控制台没有自动化测试框架；新页面只由 vue-tsc/vite build 覆盖，交互与 409 文案存在回归风险。