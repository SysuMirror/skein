=== review:scripts  agent=afe91c62368482a0d ===
{
 "findings": [
  {
   "severity": "high",
   "file": "deploy/scripts/restore-skein.py",
   "line": 187,
   "title": "运行中服务检测默认关闭，且 BEGIN IMMEDIATE 锁探测对 WAL 空闲连接无效，restore 可在服务运行时执行",
   "scenario": "运维按 docs/pilot-acceptance.md §7 的命令（只传 --backup-dir/--db，shell 未导出 SKEIN_CONTROL_URL）在控制面仍在运行时执行 restore：args.control_url 与 SKEIN_CONTROL_URL 都为空 → control_url=\"\" → 完全跳过 /health/ready 探测；随后 146-157 行的 BEGIN IMMEDIATE 锁探测在 WAL 模式下能拿到写锁（服务空闲、当前没有写事务时），判定为未运行，于是 190 行把正在使用的 skein.db 改名、191-195 行删除服务仍在使用的 -wal/-shm、196 行复制备份。Linux（试点目标平台）对打开的文件 rename/unlink 都成功：运行中的控制面继续往已改名的 inode 和已删除的 WAL 提交，恢复后的库与原进程分叉，备份点之后写入的工单/审计全部丢失；重启服务只会看到旧备份。文档明确要求 \"Repeat with the control plane running: the restore must refuse\"。",
   "evidence": "restore-skein.py:187 默认 control_url 为空、137 行只有非空才做 HTTP 探测；实测（/tmp 建 WAL 库并保持另一连接打开、无写事务）探测进程执行 BEGIN IMMEDIATE 成功返回 \"PROBE: acquired write lock\"，即判为未运行；144 行把探测超时（服务过载时 /health/ready 超过 2s）与 URLError 一并当作 \"no service answered\"，同样漏判。Windows 上仅因文件被占用导致 190 行 rename 抛 PermissionError 而中止（exit 3），Linux 无此阻挡。",
   "suggested_fix": "把运行探测变成强制项：--control-url/SKEIN_CONTROL_URL 同时缺失时拒绝执行（除非显式 --force）；把\"超时/连接失败\"与\"明确拒绝连接\"区分开，超时视为可能在运行；或检测目标库旁存在 -wal/-shm 时直接拒绝。并同步修改 docs/pilot-acceptance.md §7 的 drill 命令（带上 --control-url 或注明必须导出 SKEIN_CONTROL_URL）。"
  },
  {
   "severity": "medium",
   "file": "deploy/scripts/restore-skein.py",
   "line": 205,
   "title": "tarfile.extractall(filter=\"data\") 在项目声明支持的 Python 3.10/3.11 早期版本不存在，失败发生在 blob 目录被改名之后",
   "scenario": "在 Python 3.10.0–3.10.11 或 3.11.0–3.11.3（项目声明 requires-python>=3.10、docs/deployment.md 写 \"Python 3.10+\"，脚本自称 stdlib-only、python -I 可运行）上恢复带 blob 的备份：200 行已把目标 blob 目录 move_aside 成 .bak，205 行 extractall(..., filter=\"data\") 抛 TypeError: extractall() got an unexpected keyword argument 'filter'，main 的兜底捕获转成 exit 3 \"verification failure\"。结果：数据库已替换、blob 目录被挪走、新 blob 未解压，部署处于半恢复状态，且兼容性错误被报成\"校验失败\"。",
   "evidence": "CPython 3.12 才新增 filter 参数（3.10.12/3.11.4 起随 CVE-2007-4559 修复回移），本仓库 services/control/pyproject.toml requires-python=\" >=3.10\"、docs/deployment.md:17 \"Python 3.10+\"；restore-skein.py:199-205 的执行顺序证明 move_aside(blob_root) 先于 extractall；测试只在当前 3.11.11（已有 filter）上跑，覆盖不到该路径。",
   "suggested_fix": "用 hasattr(tarfile, \"data_filter\") 判断后再传 filter，旧版本下手动校验每个成员（拒绝绝对路径、.. 与越界链接）再提取；或在文档/脚本预检中把最低版本提高到 3.10.12/3.11.4，且把成员名校验（202-204 行）移到 move_aside 之前，保证失败不留半恢复状态。"
  },
  {
   "severity": "medium",
   "file": "deploy/scripts/restore-skein.py",
   "line": 76,
   "title": "manifest 校验可为空操作：空/截断的 manifest 或未覆盖所选备份的 manifest 也打印 \"matches\" 并照常恢复",
   "scenario": "backup-skein.sh 最后一步用重定向写 manifest；若该写入因磁盘满/中断留下空文件或半行，verify_manifest 对 len(parts)!=2 的行直接 continue（77-78 行），循环体执行零次后仍打印 \"verify: manifest ... matches\"（86 行），随后恢复一个完全未校验的数据库。同样，若 manifest 被误拷成同目录另一套备份的 manifest（其列出的文件恰好都存在），也无从发现，因为代码从不要求被选中的 skein-<stamp>.db（以及存在的 blobs.tar.gz）出现在 manifest 条目中——这与\"a backup without checksums is not restorable\"的设计意图相悖。",
   "evidence": "实测：把 manifest 置空后运行 restore，输出 \"verify: manifest skein-20261207-030000.sha256 matches\" 且 exit 0、恢复成功；把 manifest 改为只列 unrelated.txt（同目录确实存在）同样打印 matches 并恢复成功。restore-skein.py:74-86。",
   "suggested_fix": "解析时收集条目；循环结束后强制要求所选 <stamp>.db 与（存在时的）blobs tarball 都有条目，否则 fail(3)；无法解析的行应 fail 而不是 continue。"
  },
  {
   "severity": "medium",
   "file": "deploy/scripts/pilot_acceptance.py",
   "line": 122,
   "title": "preflight 在控制面不可达时抛 traceback，不输出 JSON 证据，退出码也不符合声明的契约",
   "scenario": "控制面没启动或端口不通时运行文档建议的 preflight（preflight 的职责恰恰是报告就绪状态）：116-120 只对 /health/ready 捕获了 URLError，122 行的 GET /internal/nodes 直接抛 urllib.error.URLError；main 只捕获 RuntimeError（397 行），于是 stderr 打印整段 Python traceback、stdout 没有任何 JSON、退出码 1——而 docstring 声明 \"Evidence is JSON on stdout\" 且 2 = usage/environment error。任何命令在运行中遇到连接断开（如 deliver 等待期间服务重启）也会同样崩溃而不是输出失败证据。",
   "evidence": "实测：python -I deploy/scripts/pilot_acceptance.py --base http://127.0.0.1:1 expect-stale --ticket t 输出为 ConnectionRefusedError→URLError 的完整 traceback，exit=1，stdout 为空。代码位置：pilot_

=== review:migration  agent=a430cf2eed1fb3abd ===
{
 "findings": [
  {
   "severity": "medium",
   "file": "services/control/src/skein/db.py",
   "line": 424,
   "title": "migrate(backup=True) 在普通 sqlite3 连接上崩溃：新备份路径依赖 row_factory",
   "scenario": "调用方按模块自身承诺用普通 sqlite3.connect 连接迁移数据库（test_migrations.py:201 的 test_plain_sqlite_connection_migrates 明确要求 migrate() 不依赖 db.connect 的 row factory；db.py:459-460 的注释也宣称这一点），在 SKEIN_MIGRATION_BACKUP=1 或直接 migrate(conn, backup=True) 时，_backup_before_upgrade 调用的 database_path() 用 row[\"name\"] 读 PRAGMA database_list；普通连接返回 tuple，迁移在备份阶段就抛 TypeError 中止，数据库完全不会升级。同一连接不带 backup 则一切正常——即新加的 backup 参数破坏了迁移框架自己声明的连接无关性，而试点 profile 恰恰要打开 backup=1。",
   "evidence": "db.py:329 `if str(row[\"name\"]) == \"main\":`（database_path 内部）；db.py:424 新代码 `path = database_path(conn)`。实测：`sqlite3.connect(path); db.migrate(conn, backup=True)` → `TypeError: tuple indices must be integers or slices, not str`，堆栈为 db.py:424 → db.py:329；随后 `db.migrate(conn)` 成功。test_migrations.py:201-210 只覆盖了 backup=False 的普通连接，没有覆盖该组合。",
   "suggested_fix": "把 database_path 改为按位置读取（row[0]/row[1]，与 _apply_v5_dispatch_pr_retry 里 table_info 的修法一致），或在该函数内临时把 conn.row_factory 设为 sqlite3.Row；并补一个 plain connection + backup=True 的迁移测试。"
  },
  {
   "severity": "medium",
   "file": "deploy/scripts/install-control.sh",
   "line": 37,
   "title": "SKEIN_MIGRATION_BACKUP 未加入安装器透传列表，试点的升级前备份会被静默关闭",
   "scenario": "试点按计划在调用环境导出 SKEIN_MIGRATION_BACKUP=1 后运行 install-control.sh（或先按 docs/deployment-profiles/pilot.md:46 手写 /etc/skein/env，再重跑安装器）。安装器第 105-114 行用固定 OPTIONAL 列表整体重写 env 文件，该键不在列表里，生成的 /etc/skein/env 不含它；config.py:261 回落到默认 False，SQLite 升级前备份永远不会发生——WP-0 要求试点显式开启的安全网被静默关掉，且手写值会在重跑安装器时被覆盖。",
   "evidence": "deploy/scripts/install-control.sh:37-61 的 OPTIONAL 数组没有 SKEIN_MIGRATION_BACKUP；install-control.sh:113 `for name in \"${OPTIONAL[@]}\"; do emit_optional \"$name\"; done` 决定最终写入哪些键；计划 docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:243 明确写“安装器只透传调用环境中的值，不默认写 1”；docs/deployment-profiles/pilot.md:46 要求试点设 1。",
   "suggested_fix": "把 \"SKEIN_MIGRATION_BACKUP\" 加入 OPTIONAL 数组（仍只在调用环境存在该变量时写入，默认行为保持 0），并在安装器自检或文档里确认 /etc/skein/env 含该键。"
  },
  {
   "severity": "low",
   "file": "services/control/src/skein/db.py",
   "line": 433,
   "title": "升级备份失败会留下带正式文件名的残缺 .bak，且不会被清理或校验",
   "scenario": "升级前备份时磁盘写满、源库页读取失败等使 conn.backup(dest) 抛错：except 路径没有删除目标文件，`<db>.pre-v5-<ts>.bak` 以文档告知操作者“回滚时恢复”的正式名字留在原地，可能是 0 字节或被截断的库；下一次迁移因时间戳/后缀不同会再生成一个文件，坏文件永久保留。操作者回滚时若选中被截断的那个，打开/恢复才会失败或丢数据。另外 user_version=0 的全新库也会先产生一个空的 .pre-v5 备份（实测）。",
   "evidence": "db.py:433 `dest = sqlite3.connect(target)` 会立即创建目标文件，435 `conn.backup(dest)` 失败时只走 finally close，无 unlink/rename/校验。实测用损坏源库调用 _backup_before_upgrade → `DatabaseError: file is not a database`，目录中留下 `bad.db.pre-v5-20261207T091906Z.bak`（0 字节）；全新空库 migrate(backup=True) 也生成了 `fresh.db.pre-v5-….bak`。项目自己的 backup-skein.sh 是先写 `.tmp` 再 mv，这里缺乏同等保护。",
   "suggested_fix": "备份先写 `<target>.tmp`，成功（可加 PRAGMA integrity_check）后再 os.replace 成正式名字；任何异常时删除临时文件。对 user_version=0 的全新库可跳过备份。"
  },
  {
   "severity": "low",
   "file": "services/control/src/skein/db.py",
   "line": 457,
   "title": "schema_migrations 记录一命中就跳过对象检查：缺列/缺索引时仍把 user_version 盖成 5",
   "scenario": "数据库中 schema_migrations 已有 'v5.dispatch_pr_retry' 行，但 dispatches 缺 pr_error/pr_retry_count/pr_next_attempt_at（部分应用状态，例如步骤表被从别的库复制/手工导入）。migrate() 在第 457-458 行直接返回，跳过 PRAGMA table_info 的补列和部分索引创建，随后第 504 行把 user_version 写成 5。此后 ui_api._DISPATCH_FIELDS 的 `SELECT ... pr_error ...`（ui_api.py:36-37）和 channel.recover_pending_prs 的查询都会报 `no such column: pr_error`，控制面每个回执请求/PR 重试循环都失败，而框架已认为库是 v5。变体：步骤行存在、列也在、只是 idx_dispatches_pr_pending 缺失时，迁移同样不会补建索引（PRAGMA index_list 为空，实测）。",
   "evidence": "db.py:457-458 `if _step_applied(conn, \"v5.dispatch_pr_retry\"): return`；db.py:370-372 的注释宣称步骤“checks schema_migrations first, then the objects themselves”，实际名字命中后就不再检查对象。实测构造“步骤行存在、列缺失”的 v4 库后 migrate()：user_version=5，dispatches 仍无 pr_* 列，`SELECT pr_error, pr_retry_count, pr_next_attempt_at FROM dispatches` 报 `Operati

=== review:node  agent=a96e386f7c6f34893 ===
{
 "findings": [
  {
   "severity": "medium",
   "file": "services/control/tests/test_e2e_pilot_delivery.py",
   "line": 11,
   "title": "新增的试点交付 e2e 未接入 CI，WP-0「CI 用 3s 版本」的验收门槛实际不存在",
   "scenario": "任意 PR 触发 CI 时：control job 的 `python -m pytest -q` 会收集本文件但因未设置 SKEIN_E2E 而全部 skip；e2e job 只运行 tests/test_e2e_real_node.py，而该栈显式设置 PUSH_BRANCH=\"0\"（test_e2e_real_node.py:192）。于是仓库中唯一以 PUSH_BRANCH=1、真实 origin 和慢 pre-receive 覆盖精确头推送、慢 Git、forge 500 持久重试的自动化用例永远不会执行：把 node-agent.mjs 的推送回退为 `git push -u origin <branch>`、或破坏 channel.py 的 pr_error 落库，CI 仍全绿，只能等人工试点发现。",
   "evidence": "本文件第 9-11 行声称 \"the pilot runs 60, CI runs 3\"；.github/workflows/ci.yml:58 的 e2e job 命令仅为 `SKEIN_E2E=1 python -m pytest -q -m e2e tests/test_e2e_real_node.py`，未包含本文件；services/control/tests/test_e2e_real_node.py:192 设置 `\"PUSH_BRANCH\": \"0\"`。本地实测：`python -m pytest -q` 为 326 passed、5 skipped（5 个 e2e 全部跳过），单独 `SKEIN_E2E=1 pytest tests/test_e2e_pilot_delivery.py` 才 4 passed。docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md §4 WP-0 交付明确要求「CI 用 3s 版本」。",
   "suggested_fix": "在 .github/workflows/ci.yml:58 的 e2e job 命令中加入 `tests/test_e2e_pilot_delivery.py`（SKEIN_E2E_SLOW_GIT 默认即为 3，无需额外设置），并在 Makefile 增加对应目标，使 WP-0 的「CI 用 3s 版本」真正成立。"
  },
  {
   "severity": "medium",
   "file": "services/control/tests/test_e2e_pilot_delivery.py",
   "line": 3,
   "title": "WP-0 交付项「真实节点 e2e：A→B 两轮」缺失，同票候选 A→B 与旧候选 409 只有假节点覆盖",
   "scenario": "运行 make test 与 SKEIN_E2E=1 的全部 e2e 后，没有任何用例在同一张 ticket 上完成「首轮交付候选 A → follow-up/释放后 resume 产出候选 B → 用 A 的三元组 review 返回 409 review_changed → 批准 B」。本文件 4 个用例均为单轮投递（:45、:63、:86、:124）。真实节点的 resume 链路（worker.create 携带 resume.head_sha、新 worktree checkout 精确 SHA、再次推送精确 head）若在后续回归，自动化测试不会失败，与 WP-0 验收「A→B 连续两遍；旧候选 409」不符。",
   "evidence": "docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md §4 WP-0 交付「真实节点 e2e：A→B 两轮…」与验收「A→B 连续两遍…旧候选 409」；test_e2e_pilot_delivery.py:45/63/86/124 四个测试都没有 follow-up/resume；test_candidate_continuity.py:35 与 test_pilot_acceptance.py:175/189 的 follow-up/resume/409 断言均使用 FakeWS 与合成 SHA，不经过真实节点、真实 worktree 与推送。",
   "suggested_fix": "在 test_e2e_pilot_delivery.py 增加两轮用例：首轮 deliver 记录 receipt.head_sha=A；对 review 中的 ticket 发 follow-up（retain 时直投、retain=0 时触发 resume），断言 node 的 worker.create 携带 resume.head_sha=A 且 checkout 到该 SHA；产出 B 后断言 origin 的 refs/heads/<branch> HEAD==B==receipt head、以 A 的三元组 review 返回 409 review_changed、批准 B 成功，并整段连续执行两遍。"
  },
  {
   "severity": "low",
   "file": "services/node-agent/test/result-evidence.test.mjs",
   "line": 88,
   "title": "本次改动的两个核心行为（精确 refspec 推送、异步 evidence 与 cancel 接线）没有会失败的自动化测试",
   "scenario": "(a) 把 node-agent.mjs:400 回退为改动前的 `['push','-u','origin',branch]`：node --test 53 个用例仍全过（本文件 :88 的用例自己执行 git refspec，不 import pushBranch；node-agent.mjs 无任何 export），SKEIN_E2E=1 的 4 个试点 e2e 也全过（e2e-agent 用 `checkout -B` 后提交，推送时 fix 分支顶端==HEAD，分支名推送与精确 SHA 推送结果等价）。(b) 把 collectResult 回退为改动前的同步 `git()`：node --test 与 e2e 仍全过——e2e 夹具是小仓库，唯一被拖慢的 pre-receive hook 作用在 push（push 在 4800d96 已走异步 gitAsync），且没有任何 cancel 用例；大仓库上心跳/取消再次被阻塞将无人发现，违反 WP-0 验收「慢 Git 心跳与 cancel 正常」。",
   "evidence": "result-evidence.test.mjs:88-108 通过 runGit 自行拼 `${head}:refs/heads/fix/sk-0002`，生产代码 pushBranch 位于 node-agent.mjs:395 且未导出；collectResult 的 workerId→busy 接线（node-agent.mjs:410-416）没有任何测试覆盖；test_e2e_pilot_delivery.py:124-144 只对 push 加 pre-receive sleep；test/result-evidence.test.mjs:60-80 的慢读用例注入假 runner，不经过 gitAsync/busy/releaseWorker。",
   "suggested_fix": "(a) 把 pushBranch（或 refspec 构造）抽到可导入模块，用「evidence 采集后本地分支又前进」的场景直接测生产函数；或让 e2e-agent 退出时故意让分支顶端与 HEAD 分离，使分支名推送与精确 SHA 推送产生可区分的结果。(b) 在 e2e 中拖慢 evidence 读取（大仓库或包装 git 的慢 log/diff），期间断言心跳/last_seen 持续推进，并在采集窗口内发送 cancel，断言 worker.released 在 10s 内且不产生 result 帧（结果只落一次）；或将 node-agent 的 runner 接线抽成可注入模块后单测。"
  }
 ]
}

=== review:e2e  agent=a724e7f264fd56af3 ===
{
 "findings": [
  {
   "severity": "high",
   "file": ".github/workflows/ci.yml",
   "line": 58,
   "title": "新增的 pilot 交付 e2e 完全不在 CI 中执行，WP-0“CI 用 3s 版本”落空",
   "scenario": "任何人都可以回归 node-agent 的推送/证据采集或 channel 的 PR 重试逻辑而 CI 全绿：e2e job 只点名 tests/test_e2e_real_node.py，control job 的 python -m pytest -q 不设 SKEIN_E2E，于是 test_e2e_pilot_delivery.py 的 4 个用例在 CI 上只会被 skip，只有开发者本机显式 SKEIN_E2E=1 才会运行。计划 WP-0 明确要求“真实节点 e2e：A→B 两轮、push 失败后重推、PR 500 后重启恢复、60s 慢 Git；CI 用 3s 版本”（docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:231），本次 diff 却没有改 .github。",
   "evidence": ".github/workflows/ci.yml:58 `- run: SKEIN_E2E=1 python -m pytest -q -m e2e tests/test_e2e_real_node.py` 只列了一个文件；services/control/tests/test_e2e_pilot_delivery.py:41-44 的 skipif 要求 SKEIN_E2E=1；Makefile:19 的 pytest 不带该变量；git diff 4800d96..842c68f 不含任何 .github 变更（本机 SKEIN_E2E=1 手工运行 4 passed，说明只是没接线，不是不能跑）。",
   "suggested_fix": "把 tests/test_e2e_pilot_delivery.py 加入 e2e job 的 pytest 参数（或去掉路径限定、保留 -m e2e 让整个 tests 目录按标记选择），并在 job 环境中显式设置 SKEIN_E2E_SLOW_GIT=3。"
  },
  {
   "severity": "medium",
   "file": "services/control/tests/test_e2e_pilot_delivery.py",
   "line": 139,
   "title": "慢 Git 测试只在推送结束后查 node_online，无法证明推送期间心跳存活，也测不到本次“异步证据采集”的改动",
   "scenario": "把 collectResult 的 run 改回同步 git()（即回退 WP-0 的异步证据采集），或让任何操作在推送期间阻塞事件循环：节点状态只在 websocket 断开时才置 offline（channel.py:129-132），离线宽限 60s（repair.py:16、channel.py:167），CI 的慢推送只有 3s；deliver() 返回时推送早已结束、心跳已经恢复，assert made.node_online() 仍为 true，整个文件全绿。更关键的是，本测试唯一拖慢的是 push，而 push 在 WP-0 之前就是异步的（4800d96 的 pushBranch 已是 await gitAsync），小 fixture 上的证据采集只有毫秒级且发生在 push 之前，所以这个测试在改动前的代码上同样会通过——它证明不了本次改动引入的“大仓证据采集不阻塞心跳”。",
   "evidence": "test_e2e_pilot_delivery.py:139 `assert made.node_online()`；e2e_support.py:329 `HEARTBEAT_INTERVAL_MS: \"1000\"`；channel.py:132 仅在 socket 断开时 scheduler.set_status(..., \"offline\")；repair.py:16 NODE_GRACE_S=60.0；git show 4800d96:services/node-agent/node-agent.mjs 中 pushBranch 已使用 await gitAsync，只有 collectResult 里的 log/diff/rev-parse 是同步 git()。",
   "suggested_fix": "在 slow hook 生效期间反复轮询 /internal/nodes 的 last_seen（或经审计/日志采集心跳时间戳），断言推送窗口内 last_seen 持续推进、最大间隔 < 2×heartbeat；同时让“慢”发生在证据采集上（大仓 fixture 或注入延迟的 runner），而不是只慢 push，否则覆盖不到本次改动的行为。"
  },
  {
   "severity": "medium",
   "file": "services/control/tests/test_e2e_pilot_delivery.py",
   "line": 136,
   "title": "elapsed >= SLOW_GIT_S 是同义反复，不能证明 pre-receive hook 真的拖慢了推送",
   "scenario": "删掉 e2e_support.py:219-220 的 slow_hook 安装（或 hook 因权限/平台原因没有执行）时，整个 deliver（agent 运行 + pytest 验证 + 控制面复验 + 轮询）实测约 9.9s，仍然远大于默认 SLOW_GIT_S=3，断言照样通过；注释宣称的 “The push really went through the sleeping hook” 不成立。结果是慢 Git 演练即使完全没有变慢也全绿——SLOW_GIT_S 被误配（例如 pilot 想跑 60 却传了别的值）同样不会被发现。",
   "evidence": "本机实测：无 hook 的正常 deliver 9.91s，安装 5s hook 后 14.09s；阈值 SLOW_GIT_S = max(1.0, float(os.environ.get(\"SKEIN_E2E_SLOW_GIT\", \"3\")))（test_e2e_pilot_delivery.py:25），断言只比较总耗时（test_e2e_pilot_delivery.py:136）。",
   "suggested_fix": "让 hook 把开始/结束时间戳写入一个标记文件（如 $GIT_DIR/../slow-hook.log），测试断言标记存在且其区间 >= SLOW_GIT_S；或先测一次无 hook 的基线，再断言带 hook 的 elapsed >= 基线 + SLOW_GIT_S。"
  },
  {
   "severity": "medium",
   "file": "services/control/tests/test_e2e_pilot_delivery.py",
   "line": 120,
   "title": "WP-0 要求的“慢 Git 期间 cancel 正常”没有任何 e2e 覆盖",
   "scenario": "WP-0 交付写明“节点心跳与 cancel 不被大仓阻塞”（计划第 227-228 行），验收写明“慢 Git 心跳与 cancel 正常”（第 246 行），pilot 验收文档第 7 节还要求 “a cancel during collection must be honoured”。本文件只测心跳（且如上所述是弱断言），全文件没有任何 /internal/tickets/{id}/cancel 调用；如果 cancel 帧在慢推送期间被排到事件循环之后、或节点没有及时释放 worker/杀掉 busy 子进程（node-agent.mjs 的 busy 登记与 releaseWorker 路径回归），没有任何测试会变红。",
   "evidence": "test_e2e_pilot_delivery.py:120-144 只做 deliver 与 approve；grep 两个 e2e 文件均无 “cancel”；node-agent.mjs 的 cancel 处理（t=='cancel' 分支、releaseWorker、gitAsync 的 onChild 登记）因此没有系统级覆盖。",
   "suggested_fix": "增加用例：slow hook 生效时发起 deliver，等节点进入推送（例如看到 progress/日志或轮询 dispatch 状态）后 POST /internal/tickets/{id}/cancel，断言 10s 内返回、dispatch 进入 failed/cancelled、worker 被释放、节点日志显示 cancel，且结果不会二次落库。"
  },
  {
   "severity": "medium",
  

=== review:channel  agent=a197771c359e3ae40 ===
{
 "findings": [
  {
   "severity": "medium",
   "file": "C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/control/src/skein/channel.py",
   "line": 967,
   "title": "forge 的 open_for 返回 None 时状态永远不变：不记 pr_error、不退避，回执永远显示“PR 正在创建”，验收被 pr_required 永久卡死",
   "scenario": "配置了 forge（SKEIN_FORGE=github 且 SKEIN_GITHUB_TOKEN 已设），但某节点的 repo_target 不在 SKEIN_GITHUB_REPOS 中（键缺失、slug 为空，或只配了 token 没配 repos）。节点推送成功，dispatch 为 done/pushed=1/pr_url=''；PullRequestService._target_for() 返回 None，open_for 返回 None，_open_pr 在 `if pr is None: return` 处直接返回，既不写 pr_error/pr_retry_count/pr_next_attempt_at 也不写审计。此后每 60s 的 pr_recovery_loop 都会重新选中该行（pr_next_attempt_at 恒为 0，永远“到期”且按升序排在最前），调用一次 forge、attempted 仍加 1 并打印 “recovered or retried 1 draft PR(s)”，但行状态永不变。结果：回执 pr_error 为空，控制台 TicketDetailView.vue:627 永久显示“分支已推送，PR 正在创建。”；由于 pr_enabled 为真，store.apply_review 的 require_pr（store.py:401）让验收永远返回 409 pr_required，操作员从 UI/审计都看不到原因。若此类行累计 ≥50 个，它们会占满 recover 查询 LIMIT 50 的窗口（所有 pr_next_attempt_at=0 的行排最前），真正可重试（next_attempt_at>0）的 PR 永远轮不到。",
   "evidence": "channel.py:913-930 recover_pending_prs 的查询与 attempted += 1；channel.py:967-968 `if pr is None: return`（对比 969-1005：成功与异常分支都写库并写审计）。实测（tests rig + 一个 open_for 恒返回 None 的假 forge）：一次 pushed 交付后行为 {pushed:1, pr_url:'', pr_error:'', pr_retry_count:0, pr_next_attempt_at:0.0}，连续 3 次 recover_pending_prs() 每次都再次调用 forge 且返回 attempted=1，行状态不变；ticket_detail 的 receipt.pr_error 为空；store.apply_review(require_pr=True) 返回 \"pr_required\"；audit 表无 pr/pr_error 行。计划 §4 WP-0（docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:229-230）要求“失败可查询、可退避”。",
   "suggested_fix": "把 open_for 返回 None 当作可诊断的失败：写入 pr_error（如“repo target 未配置 forge/仓库映射”）并走同一退避（或标记为不可自动恢复、不再每轮扫描），同时不要把它计入 attempted；更根本的做法是在配置加载时校验每个可调度的 repo_target 都能在 SKEIN_GITHUB_REPOS 找到非空 slug。"
  },
  {
   "severity": "medium",
   "file": "C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/deploy/scripts/install-control.sh",
   "line": 37,
   "title": "SKEIN_MIGRATION_BACKUP 不在安装器的 OPTIONAL 透传列表，试点按文档流程部署/重装时升级前备份静默失效",
   "scenario": "按 docs/deployment.md 推荐的 systemd 路径执行 `sudo SKEIN_MIGRATION_BACKUP=1 bash deploy/scripts/install-control.sh`（或按 pilot.md 手工把该键写进 /etc/skein/env 后再跑一次安装器）。emit_optional 只输出 OPTIONAL 列表中的键，该键不在列表 → 值被丢弃；且安装器用 `> \"$SKEIN_ENV\"` 整体重写 env 文件（只留 .bak），手写的那行也会被删掉。结果控制面以默认 0 启动：后续 P1 的 v4/v5→v6 升级不会生成 `<db>.pre-vN-<ts>.bak`，docs/deployment-profiles/pilot.md:46 声明的试点安全网在无人察觉的情况下被关闭。",
   "evidence": "install-control.sh:37-59 的 OPTIONAL 列表没有 SKEIN_MIGRATION_BACKUP；install-control.sh:108-114 逐项 emit_optional 且整体重写 $SKEIN_ENV。config.py:261 读取该键、__main__.py:55 传给 db.migrate；docs/deployment-profiles/pilot.md:46 要求设为 1；计划 docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:242-243 明确“安装器只透传调用环境中的值，不默认写 1”。",
   "suggested_fix": "在 OPTIONAL 中加入 \"SKEIN_MIGRATION_BACKUP\"（只透传调用环境中的值，不默认写 1），并补一条安装器测试或对 env 文件内容的断言。"
  },
  {
   "severity": "low",
   "file": "C:/Users/ASUS/Desktop/SSE-Agent/skein/.claude/worktrees/busy-boyd-73311a/services/console/src/views/TicketDetailView.vue",
   "line": 627,
   "title": "未配置 forge 的部署也会永久显示“分支已推送，PR 正在创建。”",
   "scenario": "默认部署不设置 SKEIN_FORGE（.env.example 中该项是注释），节点 PUSH_BRANCH=1 把分支推送成功：dispatch 为 pushed=1、pr_url=''、pr_error=''。回执没有“是否配置了 forge/是否期望 PR”的字段，本 commit 新增的模板分支 `v-else-if=\"!prError\"` 就显示“分支已推送，PR 正在创建。”，而该部署根本不会创建 PR（__main__.build 只在 forges 非空时构造 pr_service，recover_pending_prs 也直接返回 0）。旧模板没有这个分支，因此这是本次改动新引入的、对验收人持续误导的状态文案。",
   "evidence": "TicketDetailView.vue:619-627（新增的 v-else-if 分支）；ui_api.py:188-195 的 receipt 只暴露 pr_url/pr_base/pr_error/pr_retry_count/pr_next_attempt_at，没有 pr_expected/forge 配置信息；__main__.py:80-83 仅在 forges 非空时创建 PullRequestService；channel.py:913-914 `if self._pr is None: return 0`；.env.example:103-114 中 SKEIN_FORGE 默认注释。",
   "suggested_fix": "在回执里增加 `pr_expected`（pr_service 已配置且该 repo_target 有仓库映射时为 true），控制台仅在 pr_expected 为真时显示“正在创建”，否则显示“未配置 PR 服务”或不显示。"
  },
  {
   "severity": "low",
   "file": "C:/Users/ASUS

=== review:rules  agent=add19023c5250f734 ===
{
 "findings": [
  {
   "severity": "high",
   "file": "docs/deployment-profiles/pilot.md",
   "line": 37,
   "title": "试点 env 模板使用行内注释，按 systemd 加载后控制面无法启动、安全网失效",
   "scenario": "按 pilot.md 的 `Control plane (/etc/skein/env, mode 600)` 模板原样写入 /etc/skein/env 并启动 skein-control：`SKEIN_AUTH_PROVIDER` 的值会变成 `headers        # behind the team's authenticating proxy`（systemd 的 EnvironmentFile 只在行首识别 #/;，行内注释属于值或导致整行被忽略），Config.from_env 的 AUTH_BUILTINS 校验失败，serve() 以 `invalid configuration: SKEIN_AUTH_PROVIDER must be ...` 退出并被 Restart=always 反复拉起，试点根本无法启动。即使运维修掉这一行，`:46` 的 `SKEIN_MIGRATION_BACKUP=1           # pilot safety net...` 经 _flag 解析为 False，升级前备份静默关闭；`:58` 的 `PUSH_BRANCH=1   # ...` 在 docker --env-file 等非 shell 加载器下也不等于 '1'，推送被静默禁用。",
   "evidence": "pilot.md:37/46/58 的三条赋值带行内注释；deploy/systemd/skein-control.service:9 用 `EnvironmentFile=@SKEIN_ENV@` 读取 /etc/skein/env；systemd 的 env-file 解析器仅在行首识别 # 与 ;，未加引号的值会保留行内 # 文本（systemd src/basic/env-file.c；Red Hat Bug 989236 明确 inline comment 不受支持）。config.py 对 provider 执行 `provider not in AUTH_BUILTINS and not provider.startswith(\"module:\")` 时抛 ValueError。计划 WP-0 要求试点 profile 提供可用的控制面与节点 env 模板。",
   "suggested_fix": "把注释移到独立行，模板中只保留 `KEY=VALUE`；并在 check-docs 或测试中禁止 env 模板行内注释（可加一条简单 lint）。"
  },
  {
   "severity": "medium",
   "file": ".github/workflows/ci.yml",
   "line": 58,
   "title": "新增的试点 e2e 从未在 CI 运行",
   "scenario": "精确 head 推送、PR 退避与重启恢复、慢 Git 心跳等行为发生回归时 CI 仍然全绿：services/control/tests/test_e2e_pilot_delivery.py 的 4 个用例都带 `pytestmark = pytest.mark.e2e` 且 `skipif(SKEIN_E2E != \"1\")`，而 CI 的 e2e job 只按路径执行 `tests/test_e2e_real_node.py`；普通 control job 的 `python -m pytest -q` 中这些用例只会被跳过。",
   "evidence": "计划 WP-0 第 231 行要求“真实节点 e2e：A→B 两轮、push 失败后重推、PR 500 后重启恢复、60s 慢 Git；CI 用 3s 版本”；test_e2e_pilot_delivery.py:9-11 也写明 `SKEIN_E2E_SLOW_GIT`（seconds, default 3）与“CI runs 3”；但 ci.yml:58 只有 `SKEIN_E2E=1 python -m pytest -q -m e2e tests/test_e2e_real_node.py`，且本 diff 未修改 ci.yml。本地 `SKEIN_E2E=1 pytest tests/test_e2e_pilot_delivery.py` 4 个用例可通过，说明只是未接线。",
   "suggested_fix": "在 e2e job 的 pytest 命令中加入 `tests/test_e2e_pilot_delivery.py`（或去掉路径过滤，仅保留 `-m e2e`），默认 SKEIN_E2E_SLOW_GIT=3 即满足 CI 的 3s 版本。"
  },
  {
   "severity": "medium",
   "file": "docs/deployment.md",
   "line": 86,
   "title": "部署文档仍称旧库在启动时被拒绝并需换新库，与 v5 原地迁移相反",
   "scenario": "运维按 deployment.md 升级已有 v4 安装：文档要求“备份后从一个全新的 SKEIN_DB 启动”，于是主动丢弃/重建现有数据库；而本次改动后 migrate() 接受 0/3/4/5，并对 v3/v4 原地增量升级。文档也完全不提默认 SKEIN_MIGRATION_BACKUP=0（无升级前备份）以及新的回滚/恢复路径，升级行为变化没有反映到这份运维主文档。",
   "evidence": "docs/deployment.md:86-88 仍写 “The database schema is a clean baseline, not a migration chain. A database from an older schema version is rejected at startup; back it up, start with a fresh SKEIN_DB...”，与 db.py:485-505 的新行为矛盾；docs/configuration.md 已同步更新措辞，但部署文档未动。docs/control-plane.md:11 与 77-79 也仍写 “Older databases are rejected, not migrated”（该文件按 §7.1 归 WP-1，但 WP-0 合入后同样失真）。",
   "suggested_fix": "改写 deployment.md 的 Upgrade and rollback 段：说明 v3/v4 原地 additive 升级、仅拒绝更新版本的数据库、SKEIN_MIGRATION_BACKUP 默认 0 与试点设 1、以及用备份或 restore-skein.py 回滚；同时更新 docs/control-plane.md 的 Data 段（或明确将其纳入 WP-1 且随本次发布同步）。"
  },
  {
   "severity": "medium",
   "file": "deploy/scripts/install-control.sh",
   "line": 37,
   "title": "安装器白名单漏掉 SKEIN_MIGRATION_BACKUP，试点安全网被静默丢弃",
   "scenario": "按计划以 `SKEIN_MIGRATION_BACKUP=1 bash deploy/scripts/install-control.sh` 部署试点：安装器只遍历 OPTIONAL 白名单生成 /etc/skein/env，键不在名单里，调用环境中的值被静默丢弃；首次 v4→v5 启动不会生成 `<db>.pre-v5-<ts>.bak`，试点 profile 声称的“显式安全网”实际不存在。之后手工追加也会在下一次安装器重跑时被覆盖（安装器注明重跑会重写 env 文件）。",
   "evidence": "install-control.sh:37-59 的 OPTIONAL 列表没有 SKEIN_MIGRATION_BACKUP，:113 `for name in \"${OPTIONAL[@]}\"; do emit_optional ...` 只写该名单里的变量；计划 WP-0 第 242-243 行明确“试点 profile 显式设为 1（安装器只透传调用环境中的值，不默认写 1）”，pilot.md:46 也写了 SKEIN_MIGRATION_BACKUP=1。",
   "suggested_fix": "把 SKEIN_MIGRATION_BACKUP 加入 OPTIONAL（仅透传，不默认写 1）。若按 §7.1 该文件归 WP-1，则需在 pilot.md 的安装步骤中写明手工追加，并提示安装器重跑会覆盖 /etc/skein/env。"
  },
  {
   "severity": "medium",
   "file": "deploy/sc

=== verify:migrate(backup=True) 在普通 sqlite3 连接上崩溃：新  agent=a69c0ffa96bcad381 ===
{
 "real": true,
 "reason": "已实测复现：在由 tests/fixtures/schema_v4.sql 构建的 v4 库上用普通 sqlite3.connect 打开并调用 db.migrate(conn, backup=True)，抛出 TypeError: tuple indices must be integers or slices, not str（db.py:498 → db.py:424 _backup_before_upgrade → db.py:329 database_path 的 row[\"name\"]），user_version 保持 4、无 .bak、迁移完全中止；同连接 backup=False 则成功升级到 5。database_path 的 row[\"name\"] 是旧代码，但对它的调用 db.py:424 是本次 diff 新增。本次变更的 test_migrations.py:201-210 明确声明 \"migrate() must not depend on the row factory\"，db.py:459-460 注释也重申支持普通连接，计划 work-packages.md:836 亦把兼容普通 sqlite3 连接列为要求，因此这是变更自己引入的契约回归。减轻因素：__main__.py:55 的生产路径用 db.connect()（带 row_factory），试点 profile 不会崩溃，影响限于直接传普通连接并启用 backup 的调用方（仓库中 restore-skein.py:213 表明普通连接是真实运维模式）。失败场景成立，维持 medium。",
 "corrected_severity": "medium"
}

=== verify:preflight 在控制面不可达时抛 traceback，不输出 JSON 证  agent=a883538369d73f9b3 ===
{
 "real": true,
 "reason": "发现属实，已在当前代码上复现。`SKEIN_TOKEN=dummy python -I deploy/scripts/pilot_acceptance.py --base http://127.0.0.1:1 preflight` 实测：stderr 完整 traceback、stdout 为空、exit=1。根因确如所述：`Control.request`（deploy/scripts/pilot_acceptance.py:67-77）只捕 `HTTPError`，第 68 行 `urlopen` 抛出的 `urllib.error.URLError` 直接传出；`cmd_preflight` 第 116-120 行对 `/health/ready` 捕获了 `URLError/OSError` 并记录 \"FAIL ready\"，但第 122 行 `/internal/nodes` 在同样不可达条件下未受保护，崩溃于第 68 行；`main` 第 395-399 行只捕 `RuntimeError`（python -I 验证 `issubclass(URLError, RuntimeError)` 为 False，URLError 是 OSError 子类），故无人接住。这违反 docstring 第 5 行 \"Evidence is JSON on stdout\"、第 19 行 \"2 = usage/environment error\" 的契约，也违反计划 WP-0（docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:223-224）\"输出 JSON 证据\" 的交付要求；docs/pilot-acceptance.md 称 preflight \"Run before every session\"，控制面不可达正是它被设计来诊断的场景。影响不限于 preflight：deliver 的 dispatch/wait_for_review 循环、verify、followup、expect-stale 全部经同一 `Control.request`，服务中途重启同样 traceback 而非输出失败证据（已用 expect-stale + --review-headers 复现第 300→68 行崩溃、stdout 为空）。注意 finding 证据中的原样命令 `expect-stale --ticket t`（不带 --review-headers）实际走 RuntimeError 分支输出 JSON 退 1、不会 traceback，但这只是复现命令笔误，核心场景（preflight 在控制面不可达时崩溃）稳定可复现，缺陷成立。严重度维持 medium：属运维 CLI 的契约/可用性缺陷，无生产数据影响。",
 "corrected_severity": "medium"
}

=== verify:manifest 校验可为空操作：空/截断的 manifest 或未覆盖所选备份  agent=afe3ce7df70daf7de ===
{
 "real": true,
 "reason": "已实测复现，非推测。restore-skein.py:74-86 的 verify_manifest 对 len(parts)!=2 的行无条件 continue（77-78），且从不要求 manifest 至少包含一条有效条目，也从不要求被选中的 skein-<stamp>.db（以及存在的 blobs.tar.gz）出现在清单中；循环零次或只校验无关文件后仍然无条件打印 \"verify: manifest ... matches\"（86 行），随后 restore() 照常 move_aside + copyfile（190-197）。我用与 backup-skein.sh 相同格式构造合法 SQLite 备份并分别以 (a) 空 manifest、(b) 只有一个 token 的截断行、(c) 仅列出同目录 unrelated.txt 且校验和正确的 manifest 运行 `python -I deploy/scripts/restore-skein.py`，三种情况均输出 \"verify: manifest skein-20261207-030000.sha256 matches\"、exit 0 且目标库被恢复（实测 stdout/退出码）。这与脚本第 70 行 \"a backup without checksums is not restorable\" 的既定策略以及 docs/pilot-acceptance.md:79 \"The restore verifies checksums ... before touching anything\" 的书面承诺相矛盾；触发条件真实存在——backup-skein.sh 先用 mv 落地 .db、最后才用重定向写 manifest（backup-skein.sh:47-51），磁盘满/中断会留下完整 .db + 空或半行 manifest（set -e 只中止脚本，不清理文件；且 restore 默认选最新的这类备份）。现有测试只覆盖 \"manifest 行存在但校验和不符\"（test_restore_refuses_a_tampered_backup）和 manifest 文件缺失，未覆盖空/截断/不覆盖所选备份的情形。严重度 medium 恰当：并非\"完全未校验\"（PRAGMA integrity_check 与恢复后校验仍会跑，旧库先改名保留），但 checksum 保证恰在其应发挥作用的损坏备份场景下静默失效，且面向运维人员宣称已通过校验。",
 "corrected_severity": "medium"
}

=== verify:SKEIN_MIGRATION_BACKUP 不在安装器的 OPTIONAL 透  agent=ad90a64ecbec2876a ===
{
 "real": true,
 "reason": "无法反驳，缺陷成立。核实链：(1) config.py:261 `migration_backup=_flag(source, \"SKEIN_MIGRATION_BACKUP\", False)`，实测 Config.from_env({}) 得到 False、传 \"1\" 得到 True，缺键即默认关闭；(2) __main__.py:55 将其传给 db.migrate，db.py:497-498 只有 backup 为真才调用 _backup_before_upgrade 写 `<db>.pre-v5-<ts>.bak`，因此键被丢弃后升级不会留快照；(3) install-control.sh:37-59 的 OPTIONAL 列表确无 SKEIN_MIGRATION_BACKUP，我用该文件 36-82 行原样提取后在 shell 中执行 emit_optional 循环：`SKEIN_MIGRATION_BACKUP=1` 输出为空，而对照键 SKEIN_LOG_FORMAT=json 正常输出，证明值被静默丢弃；113-114 行 `} > \"$SKEIN_ENV\"` 整体重写 env 文件，手工加的行在任何一次安装器重跑后也会消失；systemd 单元仅有 `EnvironmentFile=@SKEIN_ENV@`，被丢弃的值没有其他途径进入服务。(4) docs/deployment-profiles/pilot.md:46 明确声明该键为试点安全网，计划 242-243 行写明“安装器只透传调用环境中的值，不默认写 1”——当前实现连透传都不存在，属计划 WP-0 的实现缺口；pilot.md:64 又让试点沿用 deployment.md 的 systemd 安装路径，而 deployment.md 演示的正是 `sudo VAR=... bash install-control.sh` 的配置方式，安装器头部注释也承诺调用环境变量会写入 env 文件，因此失败场景在推荐部署路径上真实可发生。唯一可辩点是“纯手写 /etc/skein/env 且不再重跑安装器”时配置生效，但安装器自述幂等、deployment.md 以调用环境变量为配置入口，手工行不稳定，故不影响结论。修复只需在 OPTIONAL 中补一行。严重度 medium 恰当：不破坏运行，但使试点升级前的安全网（P1 v5→v6 迁移）在无人察觉中被关闭。",
 "corrected_severity": "medium"
}

=== verify:新增的 pilot 交付 e2e 完全不在 CI 中执行，WP-0“CI 用 3  agent=aea5f1ae57fbecb79 ===
{
 "real": true,
 "reason": "无法反驳，缺陷成立。证据：(1) 计划 WP-0 交付项 docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:231 明确要求“真实节点 e2e……CI 用 3s 版本”，§9.2 第 924 行亦称这些 e2e 的放行证据以 Linux CI/试点主机为准。(2) .github/workflows/ci.yml:58 的 e2e job 只点名 tests/test_e2e_real_node.py；本地 --collect-only 复现只收集 1 个测试、pilot_delivery 命中 0；control job（ci.yml:37）的 python -m pytest -q 不设 SKEIN_E2E。(3) 本地 env -u SKEIN_E2E 运行 test_e2e_pilot_delivery.py 输出 4 skipped，证明 CI 会全绿而 4 个 pilot e2e 从不执行（skipif 见该文件 41-44/59-62/82-85/120-123 行）。(4) git diff 4800d96..842c68f 不含任何 .github/Makefile 变更，两端 ci.yml 第 58 行完全相同。(5) 测试 docstring 第 11 行自称 “the pilot runs 60, CI runs 3”，e2e_support.py:65-66 自配 git 身份、e2e job 已有 node+npm install，说明只是漏接线而非无法在 CI 运行。后果：WP-0 的推送精确 head、证据采集、PR 500 后重启重试等核心路径若不接 CI，回归可全绿通过。",
 "corrected_severity": "high"
}

=== verify:tarfile.extractall(filter="data") 在项目声明支  agent=a84cc9c6a696404fd ===
{
 "real": true,
 "reason": "核实成立（未能推翻）。事实链全部验证：(1) CPython 源码核对：v3.10.11 与 v3.11.3 的 TarFile.extractall 签名均为 (path='.', members=None, *, numeric_owner=False)，不含 filter；v3.10.12（及 3.11.4）才回移 filter 参数，因此在 3.10.0–3.10.11 / 3.11.0–3.11.3 上 deploy/scripts/restore-skein.py:205 的 extractall(..., filter=\"data\") 必然抛 TypeError。(2) 版本承诺真实存在：services/control/pyproject.toml:10 requires-python=\">=3.10\"，docs/deployment.md:17 \"Python 3.10+\"，且 docs/pilot-acceptance.md:78 明确要求运维用 `python -I deploy/scripts/restore-skein.py` 执行备份演练（脚本 docstring 也自称 stdlib-only、python -I 可运行）；Debian 12 默认 Python 3.11.2 正落在失败区间，依赖（fastapi/uvicorn 等）也无 3.10.12+ 的额外门槛。(3) 破坏顺序成立：restore-skein.py:190 move_aside(db)、196 copyfile 已替换目标库，200 才 move_aside(blob_root)，205 才解压；main:228-233 捕获 Exception → fail(3)，退出码 3 被文档定义为 \"verification failure\"。(4) 我按旧签名模拟该解释器差异并用真实脚本端到端复现：输出 `restore: TypeError: ... unexpected keyword argument 'filter'`，EXIT_CODE 3；目标 DB 已被替换为新库、blobs 目录被改名为 blobs.pre-restore-*.bak、新 blob 未解压、旧 blob 只在 .bak 中——正是半恢复状态。(5) 测试覆盖不到：test_backup_restore.py 用 sys.executable -I 跑子进程，CI 矩阵 [\"3.10\",\"3.13\"] 装的是最新补丁（≥3.10.12，含 filter），本地 3.11.11 也含 filter（inspect.signature 已确认）。(6) 该脚本在本审查范围内新增：4b86d37 于 4800d96..842c68f 中新增 237 行。综上，缺陷真实且可复现，严重级别 medium 恰当（需特定但受声明的解释器版本 + 带 blob 的备份；后果为服务处于半恢复状态，可从 .bak 手工恢复，非永久数据丢失）。",
 "corrected_severity": "medium"
}

=== verify:SKEIN_MIGRATION_BACKUP 未加入安装器透传列表，试点的升级前  agent=ad75c46d1da57c84e ===
{
 "real": true,
 "reason": "缺陷成立。核实证据：(1) C:\\Users\\ASUS\\Desktop\\SSE-Agent\\skein\\.claude\\worktrees\\busy-boyd-73311a\\deploy\\scripts\\install-control.sh 第 37-59 行 OPTIONAL 数组不含 SKEIN_MIGRATION_BACKUP（4800d96 与当前 842c68f 均如此，文件在本 diff 中未改），第 100-114 行用 `> \"$SKEIN_ENV\"` 整体重写 env 文件，仅写基础键+OPTIONAL，未知键（含手工写入）被丢弃（旧文件仅存 .bak）。(2) 实测复现：复制安装器（仅将 Windows 下失败的 `install -d -m 700` 换成 mkdir，写 env 逻辑原样），以 SKEIN_MIGRATION_BACKUP=1 运行，生成的 env 文件确认无该键。(3) services/control/src/skein/config.py:261 `_flag(source, \"SKEIN_MIGRATION_BACKUP\", False)`，python -I 验证 absent→False；services/control/src/skein/__main__.py:55 将该值传给 db.migrate(backup=...)，键缺失则升级前备份不发生；systemd unit 通过 EnvironmentFile 只读 env 文件，安装器是仓库内唯一生成该文件的工具。(4) docs/deployment-profiles/pilot.md:46 要求试点设 1；计划 docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:243 明写“安装器只透传调用环境中的值，不默认写 1”，而当前安装器根本不透传该键，WP-0 自述的配置契约未实现；docs/deployment.md:23 推荐安装器且其头部声明可幂等重跑，故“导出后跑安装器”或“手写 env 后重跑安装器”都会静默关闭试点安全网，preflight 验收也不检查此配置。唯一反驳点是计划所有权表把 install-control.sh 归 WP-1，但这与 WP-0 配置条款冲突，且缺陷在试点窗口即生效，维护者会修（把键加入 OPTIONAL 与头部注释列表即可），维持 medium。",
 "corrected_severity": "medium"
}

=== verify:运行中服务检测默认关闭，且 BEGIN IMMEDIATE 锁探测对 WAL 空  agent=af7fbaa582065de54 ===
{
 "real": true,
 "reason": "经代码核对与实测，该 finding 成立，无法驳倒。1) C:\\Users\\ASUS\\Desktop\\SSE-Agent\\skein\\.claude\\worktrees\\busy-boyd-73311a\\deploy\\scripts\\restore-skein.py:187 在未传 --control-url 且未导出 SKEIN_CONTROL_URL 时 control_url=\"\"（SKEIN_CONTROL_URL 的文档默认值就是空，docs/configuration.md:24；该脚本独立于 skein 配置，不读 .env.example），于是 :137 的 /health/ready 探测整体跳过。而 docs/pilot-acceptance.md §7 的验收命令恰好只传 --backup-dir/--db，并明确要求 \"Repeat with the control plane running: the restore must refuse\"。2) 剩余防线是 :146-159 的 BEGIN IMMEDIATE 探测。我在 Windows 与 WSL Ubuntu 上用 python -I 实测：另一进程以 WAL 打开库并空闲（甚至持有读事务）时，直接调用脚本自身的 refuse_when_running(\"\", Path(db)) 均正常返回、判为未运行；只有对方显式持有写事务时才 exit 4（db.py:319-323 的 connection 为 isolation_level=None + WAL，空闲服务不持写锁，故该探测基本只碰运气）。3) 在 WSL Ubuntu 上按文档命令端到端复现：控制面模拟进程保持 db 打开期间，真实脚本 restore exit 0，依次输出 moved aside、removed stale -wal/-shm、\"restore: done\"；随后该进程通过旧连接成功提交新工单，进程关闭后恢复出的 skein.db 仅含备份时的行，新写入连同被删除的 WAL inode 一起丢失——与 finding 描述的 Linux rename/unlink 语义及数据分叉完全一致（Windows 仅因文件占用在 :167 rename 处抛 PermissionError 以 exit 3 中止，且不是预期的 exit 4；试点目标平台为 Linux）。4) :140-145 还把 2 秒超时当作 \"no service answered\"（已确认 socket.timeout is TimeoutError，且 TimeoutError/URLError 均为 OSError 子类），服务过载时同样漏判。该脚本系本次 diff 新增（4b86d37，不在 4800d96 中），违反 WP-0 \"拒绝在服务运行时恢复\"的交付要求，且会造成备份点之后写入丢失，维持 high。",
 "corrected_severity": "high"
}

=== verify:WP-0 交付项「真实节点 e2e：A→B 两轮」缺失，同票候选 A→B 与旧候  agent=a80e466ad55b0ebc2 ===
{
 "real": true,
 "reason": "尝试反驳后证据仍成立。计划 §4 WP-0 交付项明确要求「真实节点 e2e：A→B 两轮、push 失败后重推、PR 500 后重启恢复、60s 慢 Git；CI 用 3s 版本」（docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:231），验收要求「A→B 连续两遍…旧候选 409」（同文件:244-245）；1207 §3 P0 把 A→B 定义为真实 Worker 交付 A、释放后续办 B、审批指向 B 且批准 A 返回 409（docs/zh-CN/architecture-mvp-20261207.zh-CN.md:90、:107）。实测 pytest --collect-only 全部 e2e 仅 5 个用例：test_e2e_pilot_delivery.py 的 4 个测试（:45/:63/:86/:124）每张 ticket 只投递一轮，全文无 follow-up/resume；test_e2e_real_node.py 的 fix/fake 是两张独立 ticket，也无 resume/409。唯一覆盖 resume.head_sha 与 review_changed 的是 FakeWS 单测：test_candidate_continuity.py:35 用合成 SHA（\"a\"*40/\"b\"*40）走进程内 websocket；test_pilot_acceptance.py:175/189 的 review_ticket() 用 FakeWS，:228 断言合成 \"abc1234\"——均不经过真实 node-agent、真实 worktree checkout 和真实 push。具体失败场景：channel.py:510/594 写入并下发 resume_head_sha，节点按该 SHA 精确 checkout 后推送；若该链路回归（如节点未按 resume.head_sha checkout 或推错 head），现有自动化测试全绿而 P0 验收已失效，这正是 WP-0 该交付项要防的。对抗性检查：docs/pilot-acceptance.md 的「CI cannot produce it」只针对真实试点部署验收，无法解释同一 e2e 交付项的 push 失败、PR 500、慢 Git 三项均已落为 test_e2e_pilot_delivery.py 的离线自动化用例（且计划注明 CI 用 3s 版本）；.github/workflows/ci.yml:58 至今只跑 test_e2e_real_node.py；工作流 WP 分解（.claude/plan-workflow/work-packages.md:39/93）明确计划了 test_two_round_delivery_resumes_and_rejects_the_superseded_candidate，当前树中不存在。缺项属实，medium 合理。",
 "corrected_severity": "medium"
}

=== verify:forge 的 open_for 返回 None 时状态永远不变：不记 pr_e  agent=ac7a13b1319fb074d ===
{
 "real": true,
 "reason": "无法反驳，该失败场景在当前代码上端到端可复现。我按 finding 的配置（forge 已启用、SKEIN_GITHUB_REPOS 未包含该 repo_target）用真实 PullRequestService(GitHubClient(\"tok\", http=…), repos={}) 走完整链路验证：\n\n1) 机制成立：channel.py:967-968 在 open_for 返回 None 时直接 return，既不写 pr_error/pr_retry_count/pr_next_attempt_at，也不写审计；对比 969-1005 成功与异常分支均落库。节点实测 result 里没有 remote 字段（node-agent.mjs 的 collectResult 返回体只有 repo_target 等），因此 forge.py:280-288 的 _target_for 完全依赖 SKEIN_GITHUB_REPOS 映射；键缺失/slug 为空时 forge.py:363-365 的 open_for 恒返回 None。db.py:108-110 三列默认 ''/0/0，_persist_done_result（channel.py:770-782）不触碰它们。\n\n2) 复现结果：一次 pushed 交付后 dispatch 行为 (done, pushed=1, pr_url='', pr_error='', pr_retry_count=0, pr_next_attempt_at=0)；连续 3 次 recover_pending_prs() 每次 attempted=1、open_for 再次被调用、行状态与 updated_at 均不变。查询条件（channel.py:916-921）中 pr_next_attempt_at=0 恒 <= now 且按升序排最前，api.py:314-326 每 60s 循环并打印 \"recovered or retried 1 draft PR(s)\"，与 finding 描述一致。若此类 0 值行 ≥50，确实会占满 LIMIT 50 窗口而饿死 next_attempt_at>0 的到期行（排序上 0 永远先于正数）。\n\n3) 可观察后果成立：ui_api 回执 pr_error 为空，本 diff 新增的 TicketDetailView.vue:627 于是永久渲染“分支已推送，PR 正在创建。”；api.py:187/591-592 的 require_pr=pr_enabled=True 使 store.py:401-403 返回 pr_required，实测 store.apply_review(…, require_pr=True) 返回 \"pr_required\"，且 audit 表无 pr/pr_error 行。配置场景真实存在：docs/configuration.md 中 token 与 SKEIN_GITHUB_REPOS 相互独立、后者默认 {}，而 dispatch 只校验节点上报的 repo_targets（channel.py:1877-1878），不校验其是否在 GitHub 映射中，所以“只配 token 不配 repos / 键名不匹配 / 某节点第二个仓库未映射”都能触发。\n\n4) 范围与规格：计划 WP-0（docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:230）明确要求“失败可查询、可退避”，该失败类既不记错也不退避，正是本 diff 引入的持久化重试语义（以及新增误导管状文案）的缺口；静默 return 行本身虽是旧代码，但新增 UI 与“可查询可退避”承诺使其落在评审范围内。\n\n唯一措辞不精确处：finding 所述“调用一次 forge”实指每轮调用 PullRequestService.open_for（真实 GitHubClient 在 _target_for 处就返回，不发网络请求，也不会调用 create）；这不妨碍结论。严重度维持 medium：需配置不匹配触发，但一旦触发即验收被 409 永久卡死、UI 误导且无审计线索，WP-0 试点场景（repos 默认为空、仅 token 即可启用 PR）很容易踩中。",
 "corrected_severity": "medium"
}

=== verify:试点 env 模板使用行内注释，按 systemd 加载后控制面无法启动、安全网  agent=a18ee490132a81ac2 ===
{
 "real": true,
 "reason": "无法反驳，失败场景在当前代码上可精确复现。systemd 的 env-file 解析器（src/basic/env-file.c，已核对 main 分支源码）只在 PRE_KEY 状态（行首、跳过前导空白后）把 #/; 识别为注释；进入 VALUE 状态后除换行与反斜杠外所有字符都计入值，只截掉尾部空白。按该规则原样解析 pilot.md:31-47 的模板，实测得到 SKEIN_AUTH_PROVIDER='headers        # behind the team's authenticating proxy'，services/control/src/skein/config.py:222-226 因该值不在 AUTH_BUILTINS 且不以 module: 开头抛出 ValueError；__main__.py:124-125 的 serve() 将其转为 SystemExit('invalid configuration: ...')，配合 deploy/systemd/skein-control.service:9 的 EnvironmentFile=@SKEIN_ENV@ 与 :11 的 Restart=always，控制面持续崩溃重启、试点无法启动。只修好 provider 行后复跑：config.py:23-24 的 _flag 把系统d 解析出的 '1           # pilot safety net: copy the db before an upgrade' 判为 False（config.py:261），升级前备份被静默关闭；节点模板 pilot.md:58 的 PUSH_BRANCH 经同一解析为 '1                       # requires the verifier above'，node-agent.mjs:39 的 env.PUSH_BRANCH === '1' 为 false，推送被静默禁用。pilot.md 为本次 diff 新增（133aa38，在 4800d96..842c68f 范围内），而计划 WP-0（super-agent-mvp-change-plan §4 第 221 行）明确要求“控制面与节点 env 模板”且 SKEIN_MIGRATION_BACKUP 在试点显式置 1，故属新增的可复现缺陷而非风格问题；后果是试点部署不可启动且安全网/推送静默失效，维持 high。",
 "corrected_severity": "high"
}

=== verify:部署文档仍称旧库在启动时被拒绝并需换新库，与 v5 原地迁移相反  agent=a61ec84961161d759 ===
{
 "real": true,
 "reason": "属实（尝试反驳后仍成立）。docs/deployment.md:86-89 的“Upgrade and rollback”段落仍是旧措辞：“The database schema is a clean baseline, not a migration chain. A database from an older schema version is rejected at startup; back it up, start from a fresh SKEIN_DB…”。而当前代码（842c68f）db.SCHEMA_VERSION=5（db.py:19），migrate() 在 db.py:485-505 接受 user_version 0/3/4/5，对 v3/v4 原地增量升级（v5 步骤 db.py:455-470），启动路径 __main__.py:55 直接调用 db.migrate(conn, backup=cfg.migration_backup)；SKEIN_MIGRATION_BACKUP 默认 False（config.py:63、261）。本次 diff 已同步更新 docs/configuration.md:25（明确“受支持的旧 schema 原地升级”）和 .env.example:22，却未动 deployment.md；同一 diff 新增的 docs/deployment-profiles/pilot.md:46 还设置 SKEIN_MIGRATION_BACKUP=1（升级前复制），说明试点就是走原地升级。我运行了 services/control/tests/test_migrations.py（10 passed），其中 test_v4_upgrade_preserves_rows_and_adds_only_the_v5_columns 证明 v4→v5 保行升级是本次改动的明确行为。因此运维按 README:176 指向的部署文档升级已有 v4 安装时，会被要求“从全新的 SKEIN_DB 启动”，无谓丢弃本可原地保行升级的数据库（tickets/dispatches/audit 等），失败场景成立。反驳点核查：(1) 4800d96 时对 v3 已存在类似过时描述，但“已有 v4 安装”这一具体错误是本次 v5 迁移新引入的（此前 v4 就是当前版本）；(2) §11 明确把 docs/deployment.md 列入本次交付需修改的文件，WP-1 契约文档清单未包含它，不能视为已计划覆盖；(3) docs/control-plane.md:11、77-79 同样过时，但该文件归 WP-1，只是次要佐证。严重度维持 medium：文档与已交付行为直接矛盾，可能诱发不必要的库重建；因文档同时要求先备份，故非必然永久丢数据。",
 "corrected_severity": "medium"
}

=== verify:elapsed >= SLOW_GIT_S 是同义反复，不能证明 pre-rec  agent=a1a455de46d3a9b12 ===
{
 "real": true,
 "reason": "复现成立，该断言无法证明 hook 真的拖慢了推送。在 services/control/tests/e2e_support.py:219-220 禁用 slow_hook 安装后，实际运行 `SKEIN_E2E=1 python -m pytest tests/test_e2e_pilot_delivery.py::test_slow_pushes_keep_heartbeats_alive` 仍然 1 passed（call 31.9s，此前带 hook 的基线 31.3s），即“hook 安装被删掉”的回归不会被发现。用 e2e_support 的 PilotStack 直接复刻测试体测量内部 elapsed：不装 hook 的完整 deliver 9.88s（与 finding 的 9.91s 一致），装 3s hook 后 12.66s；而 elapsed 覆盖 agent 运行、pytest 验证、控制面复验（fetch + trusted check）和多轮轮询，基线远大于默认 SLOW_GIT_S=3（test_e2e_pilot_delivery.py:25），所以 test_e2e_pilot_delivery.py:136 的 `assert elapsed >= SLOW_GIT_S` 在 CI 3s 模式下无论如何都为真，无法区分 hook 是否执行；`The push really went through the sleeping hook` 的注释和失败信息 “hook did not run” 与实际验证能力不符。全仓除这三处外没有其他机制确认 pre-receive hook 真的运行（grep SKEIN_E2E_SLOW_GIT/slow_hook 仅命中测试自身），该测试本应是 WP-0 “慢 Git 心跳正常” 在 CI 的自动化证据，hook 若因安装被删、core.hooksPath 或平台原因未执行，测试仍全绿，且 pilot 把 SKEIN_E2E_SLOW_GIT 传成小值（如预期 60 却落到默认 3）同样无法暴露。修复方向：断言 push 本身的耗时（从节点证据/日志取 push 区间）或 `elapsed >= 无 hook 基线 + SLOW_GIT_S`，或让 hook 写入可检查的标记/时间戳。仅测试自身缺陷、不影响生产行为，medium 合适。",
 "corrected_severity": "medium"
}

=== verify:新增的试点 e2e 从未在 CI 运行  agent=adb2596cacd539fa2 ===
{
 "real": true,
 "reason": "无法反驳，缺陷成立。(1) .github/workflows/ci.yml:58 的 e2e job 仅按显式路径运行 tests/test_e2e_real_node.py，且 git diff 4800d96..842c68f -- .github 为空，本 diff 未接线；实测 `python -m pytest -q --collect-only -m e2e tests/test_e2e_real_node.py` 只收集 1 个用例，不含任何 pilot 用例。(2) control job 的 `python -m pytest -q` 实测 `tests/test_e2e_pilot_delivery.py` 为 4 skipped（SKEIN_E2E 未设，skipif 生效），CI 全绿。(3) 计划 WP-0 明确要求：docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:231 写“CI 用 3s 版本”；.claude/plan-workflow/work-packages.md:39 写“CI e2e job 运行两个 e2e 文件”并把 .github/workflows/ci.yml 列入该子任务改动文件；test_e2e_pilot_delivery.py:10-11 自身声称“CI runs 3”。(4) 测试本身可用：实测 SKEIN_E2E=1 运行 test_a_pushed_delivery_opens_a_draft_pr_and_approves 通过（31.7s），说明只是未接线。失败场景成立：精确 head 推送、PR 退避与重启恢复、慢 Git 心跳等新行为的回归不会被 CI 捕获，属于 WP-0 要求的 CI 交付项缺失/规格违反。medium 合理：非生产代码 bug，而是关键 e2e 覆盖未进入 CI。",
 "corrected_severity": "medium"
}

=== verify:WP-0 要求的“慢 Git 期间 cancel 正常”没有任何 e2e 覆盖  agent=adf6e92fdb15ae35a ===
{
 "real": false,
 "reason": "证据事实成立（services/control/tests/test_e2e_pilot_delivery.py:124-144 的慢 Git 用例只断言心跳/推送成功，且两个 e2e 文件确无 cancel 调用），但“WP-0 要求该场景有 e2e 覆盖”这一前提不成立，且所述失败场景在当前代码上不可复现。\n\n1) 计划把慢 Git 的 e2e 范围与验收方式分开写：docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:231 的“真实节点 e2e”清单是“A→B 两轮、push 失败后重推、PR 500 后重启恢复、60s 慢 Git”，不含 cancel；第 246 行“慢 Git 心跳与 cancel 正常”属于验收，而本 diff 同时新增的 docs/pilot-acceptance.md:71-76 §7 明确把“a cancel during collection must be honoured”列为真实试点部署的人工验收步骤，文档开头（第 3-6 行）也声明这些证据面向真实 pilot 部署、不在离线测试套件中断言。因此 cancel 由试点验收清单覆盖，新增 e2e 未覆盖它不构成 WP-0 的规格违背，只是可选的加固测试。\n\n2) 我按该场景实际跑了当前代码：用 e2e_support 的 Repos+PilotStack（真实 node-agent.mjs @842c68f）在 origin 的 pre-receive 钩子 sleep 10s 让 push 挂起，push 开始后 POST /internal/tickets/{id}/cancel 返回 200；dispatch 变为 failed(detail=cancelled)，ticket 回到 staged，无 candidate/回执；等过原 push 时窗后仍无迟到 result 或候选。原因是 cancel 帧（node-agent.mjs:800-805）进入 cancelled 集合并走 releaseWorker（681-717），经 gitAsync onChild（153-163）登记的 busy 子进程被杀，collectResult/runTask 的 turnAbandoned 检查（410-444、582-585）阻止了迟到结果。也就是说节点在慢推送期间确实及时取消了 worker，finding 担心的“cancel 帧被排到事件循环之后 / worker 未释放”在当前代码上并不发生，没有可复现缺陷。\n\n结论：这是一个“多一个测试更好”的覆盖建议，不是会让 WP-0 验收失败的真实缺陷；按“只报真实缺陷”的标准应判 real=false。"
}

=== verify:fake forge 硬编码 draft: True，e2e 从不校验 draf  agent=a7ab6579750adbe12 ===
{
 "real": true,
 "reason": "实测复现成立。e2e_support.py:160-175 的 FakeForge 解析请求体时只取 head/base，记录与响应硬编码 \"draft\": True（我以 python -I 直接 POST draft:False，返回与记录仍为 True）；test_e2e_pilot_delivery.py:45-56 不读 forge.pulls、无 draft 断言，全仓 grep 仅 e2e_support.py 内部使用 forge.pulls。变异实验：将 __main__.py:87 改为 draft=False 后运行 SKEIN_E2E=1 pytest tests/test_e2e_pilot_delivery.py::test_a_pushed_delivery_opens_a_draft_pr_and_approves，结果 1 passed（31.78s，基线 27.0s 同样通过），test_forge.py 17 个用例也全过；已还原该行。PullRequestService 在 src 中仅由 __main__.py:83-88 装配，测试中无人设置 SKEIN_GITHUB_PR_DRAFT、也无 build() 的 forge 装配覆盖（test_forge.py:24-43/289 只测默认值）。WP-0 验收明文要求\"PR 为 draft\"（计划 243-245 行），而该验收项没有任何可失败的测试守住：draft 接线或 SKEIN_GITHUB_PR_DRAFT 默认值被改坏时，试点会静默创建 ready-for-review PR 且全部测试仍绿；deploy/scripts/pilot_acceptance.py:229 名为 pr-draft 的检查也只校验 pr_url，同样不校验 draft。当前产品行为本身正确（config.py:98/290、forge.py:204/263 默认 True），属新 e2e 对验收项的覆盖缺失/spec violation，maintainer 只需让 fake 记录 body.get(\"draft\") 并断言即可修复，severity 维持 medium。注：工作树中 services/node-agent/node-agent.mjs 的改动来自并发其他会话的变异实验，我未触碰。",
 "corrected_severity": "medium"
}

=== verify:新增的试点交付 e2e 未接入 CI，WP-0「CI 用 3s 版本」的验收门槛  agent=a25af97cf116bff87 ===
{
 "real": true,
 "corrected_severity": "medium",
 "reason": "真实。基于 842c68f 核验：(1) .github/workflows/ci.yml:58（C:\\Users\\ASUS\\Desktop\\SSE-Agent\\skein\\.claude\\worktrees\\busy-boyd-73311a\\.github\\workflows\\ci.yml）e2e job 命令确为 `SKEIN_E2E=1 python -m pytest -q -m e2e tests/test_e2e_real_node.py`，实测该命令只收集 1 个用例；且 .github/ 在整个 diff 4800d96..842c68f 中未被修改（ci.yml 最后一次提交 2ea6f4e 在范围外）。(2) services/control/tests/test_e2e_real_node.py:192 设 `\"PUSH_BRANCH\": \"0\"`，而 services/node-agent/node-agent.mjs:39,418 表明 PUSH_BRANCH=0 时不会调用 pushBranch，CI 的 e2e 完全不执行推送路径。(3) 全仓唯一 PUSH_BRANCH=\"1\" 的测试栈在 services/control/tests/e2e_support.py:325，只被新增的 test_e2e_pilot_delivery.py 的 4 个用例使用；control job 的裸 `python -m pytest -q` 实测 326 passed、5 skipped（1 个 real_node + 4 个 pilot 全部因 SKEIN_E2E 未设置而 skip），与 finding 数字一致；我以 SKEIN_E2E=1 实跑 pilot 的 2 个用例均通过（32s/35s），说明测试本身可运行，缺的只是 CI 接线。(4) docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:231 WP-0 交付明确要求「CI 用 3s 版本」，测试文件第 9-11 行也自称 \"CI runs 3\"，实现清单 .claude/plan-workflow/work-packages.md:39 写明「CI e2e job 运行两个 e2e 文件」，但 ci.yml 未加第二个文件——WP-0 的 CI 3s 验收门槛确实不存在。仅一处举例需更正：finding 称「破坏 channel.py 的 pr_error 落库，CI 仍全绿」不成立——同一 diff 在 test_channel.py 新增了 test_a_failed_pr_call_is_recorded_and_backed_off_durably / test_repeated_pr_failures_back_off_progressively，control job 会断言 pr_error/pr_retry_count 落库、退避与重启收敛；该举例瑕疵不影响核心结论：新增试点交付 e2e（PUSH_BRANCH=1、真实 origin、慢 pre-receive、forge 500 持久重试）从未在 CI 运行。严重度维持 medium。"
}

=== verify:运行中服务的拒绝只在提供 control-url 时生效，文档化的钻取命令可覆盖  agent=a6916dbb4cda06d3c ===
{
 "real": true,
 "reason": "已复现，无法反驳。restore-skein.py:137 仅在 control_url 非空时探测健康接口，:187 只从 --control-url 或环境变量 SKEIN_CONTROL_URL 取值；docs/pilot-acceptance.md:78 的钻取命令两者都没有，而 :81 要求服务运行时必须拒绝。控制面用 WAL 且 autocommit（db.py:319-323），空闲连接不持写锁；实测（Windows 与 WSL Ubuntu）另一进程对打开中的 WAL 库执行 BEGIN IMMEDIATE 均成功。按文档命令在 Linux（WSL）上用保持连接的“运行中服务”做端到端复现：restore 退出码 0，输出 aside: existing database moved to ...bak，删掉 -wal/-shm 后拷入备份并打印 restore: done；“服务”连接随后仍向改名后的旧文件成功写入并读回，而 skein.db 路径上是较旧备份，重启即回滚到恢复点、丢失之后的写入——与验收“Repeat with the control plane running: the restore must refuse”和 WP-0“拒绝在服务运行时恢复”直接相反。现有测试（test_backup_restore.py:134-164）只覆盖显式传 --control-url 的拒绝路径，不涉及此场景。",
 "corrected_severity": "medium"
}

=== verify:安装器白名单漏掉 SKEIN_MIGRATION_BACKUP，试点安全网被静默  agent=aa9d570835c58f0a2 ===
{
 "real": true,
 "reason": "无法推翻，场景在当前代码上成立。核实过程（工作树 C:\\Users\\ASUS\\Desktop\\SSE-Agent\\skein\\.claude\\worktrees\\busy-boyd-73311a）：\n\n1) 安装器确实丢值。deploy/scripts/install-control.sh:37-59 的 OPTIONAL 白名单没有 SKEIN_MIGRATION_BACKUP；第 100-114 行生成 /etc/skein/env 时只写 SKEIN_DB/SKEIN_BLOB_ROOT/SKEIN_HOST/SKEIN_PORT/SKEIN_CONTROL_URL/SKEIN_REQUIRE_AUTH/SKEIN_TOKEN(+缺省 NODE_TOKENS) 加白名单变量；脚本头 9-10 行还承诺 .env.example 里的变量放进调用环境就会原样写入。我用桩（install/systemctl/crontab/curl）实跑了该脚本（SKEIN_ENV 指向临时文件、调用环境带 SKEIN_MIGRATION_BACKUP=1），生成的 env 文件里没有 SKEIN_MIGRATION_BACKUP（grep 计数 0），与 finding 一致。\n\n2) 后果链路成立。deploy/systemd/skein-control.service:8 用 EnvironmentFile=@SKEIN_ENV@ 喂环境；config.py:261 仅从 os.environ 读 _flag(source, \"SKEIN_MIGRATION_BACKUP\", False)；__main__.py:55 以 backup=cfg.migration_backup 调 db.migrate。用 tests/fixtures/schema_v4.sql 建 v4 库实测：backup=False 时 migrate 升到 user_version=5 且不产生任何 .bak；backup=True 时才生成 skein.db.pre-v5-<ts>.bak。所以经安装器传入的值被丢弃后，首次 v4→v5 启动没有 pre-v5 备份。\n\n3) 规格冲突真实存在。计划 docs/zh-CN/super-agent-mvp-change-plan-20261207.zh-CN.md:242-243 明写“试点 profile 显式设为 1（安装器只透传调用环境中的值，不默认写 1）”，pilot.md:46 把 SKEIN_MIGRATION_BACKUP=1 标为 pilot safety net；而 deployment.md:23 推荐的部署方式正是 install-control.sh，且其 :99 会备份并覆写 env，手工追加的键在安装器重跑后失效。计划 §7.1 把 install-control.sh 划给 WP-1、且试点（M0）先于 WP-1，但 WP-1 的补缺口清单并未列出该键，因此不能据此认定 finding 不成立——这是本变更新增键与自带文档承诺之间的直接不一致，修法很小（白名单加一行，或改文档明确手工写 env 文件）。\n\n缓解因素：pilot.md 的 env 模板本身可手工写入并在首次启动生效，故不是“任何路径都不存在安全网”；但按计划与 deployment.md 的安装器路径（把变量放调用环境重跑安装器）在现存代码上会静默丢弃，失败场景可实际发生，维持 medium。",
 "corrected_severity": "medium"
}

=== verify:慢 Git 测试只在推送结束后查 node_online，无法证明推送期间心跳存  agent=a7cd3c0a9acafef06 ===
{
 "real": true,
 "reason": "经代码核对与实测，finding 的失败场景在当前代码上成立，无法反驳。1) 实测复现：把 node-agent.mjs 的 collectResult 改回 WP-0 之前的同步 git()（log/diff/rev-parse），`SKEIN_E2E=1 pytest tests/test_e2e_pilot_delivery.py::test_slow_pushes_keep_heartbeats_alive` 仍然通过（31.8s）。2) 更强的对照实验：在 collectResult 中插入 5s 同步忙等（模拟大仓证据读取；e2e_support.py:329 心跳间隔为 1000ms，期间跳过约 5 次心跳），整个 test_e2e_pilot_delivery.py 4 个用例仍全绿（133.9s）。原因与 finding 所述一致：deliver() 要等 ticket 进入 review 且控制面独立校验落定才返回（e2e_support.py:418-449），此时推送早已结束、心跳早已恢复；node_online() 读取 /internal/nodes 返回的原始 status 列（api.py:544-560），该列只在 WebSocket 断开时被 channel.py:129-132 置为 offline，心跳只用 scheduler.touch 更新 last_seen，而 last_seen 的 60s 窗口（scheduler.py ONLINE_WINDOW_S、repair.py:16）在 CI 3s 慢推下不可能触发；uvicorn 默认 ws ping 超时（20s+20s）也不会在这种时长内关连接。3) 回退范围核对：git show 4800d96:services/node-agent/node-agent.mjs 中 pushBranch 已是 `await gitAsync`（仅 refspec 由 `-u origin branch` 改为精确 `<head_sha>:...`），WP-0 唯一改成异步的是 collectResult 的三个只读 git 调用（见 diff），而本测试通过 pre-receive hook 拖慢的只有 push，因此它根本无法覆盖本次\"大仓证据采集不阻塞心跳\"的改动——在改动前/回退后的代码上同样会通过，无法提供 WP-0 验收项\"慢 Git 心跳不被大仓阻塞\"的有效证据。finding 引用的行号（test_e2e_pilot_delivery.py:139、channel.py:132、repair.py:16、e2e_support.py:329）均准确。属测试有效性缺陷（P0 验收证据缺失），维持 medium。实验后已用 git checkout 恢复 node-agent.mjs，工作区干净。",
 "corrected_severity": "medium"
}

