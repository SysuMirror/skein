# Skein 0.1.x 第二轮迭代交接（2026-12-02）

## 从哪里接手

- 集成树：`C:/Users/ASUS/Desktop/SSE-Agent/skein-0.1x-delivery`
- 分支：`claude/0.1x-iteration-2`，从 Codex 的 `codex/0.1x-delivery@8fdbcff` 切出
- 基线代码：`202860c`（远端 `develop`），验收代码点：Codex `1aac350`
- 本轮改动**未提交、未推送**。工作树中同时包含控制台合并、控制面崩溃恢复、节点中断恢复三块内容。

## 本轮完成

### 1. 合并原控制台工作

Codex 分支此前只带 `api.ts` 与 `TicketDetailView.vue` 的验收改动；原 `skein` 工作树中的 6 项控制台优化（FE-01/02/04/05/06/07）已合入。

- 22 个已有文件 + 1 个新组件 `RepoTargetPicker.vue`，删除 1 个冗余组件 `TopologyBoard.vue`。
- `TicketDetailView.vue` 手工合并：保留 Codex 的 review candidate / 409 冲突提示 / 单次快照，同时接入 `fetchNodes`/`live.snapshot` 取仓库目标、回执 `head_sha`/`base_commit`/`commits`、返回历史与下钻链接。
- 回执新增 `recovered` 字段：节点重启后从已提交工作恢复的交付会在证据卡上标注“未重跑 Agent”。
- `npm run build`（`vue-tsc --noEmit && vite build`）通过，产物约 549 kB / gzip 170 kB。

### 2. 控制面：草稿 PR 的跨崩溃恢复

问题窗口：回执事务已提交、Forge 还没调用；或 Forge 已建 PR、SQLite 还没写入 `pr_url`。

- `PullRequestService.open_for` 在创建前先调用可选的 `find_open(repo, head)`；重试收敛到同一 PR，不重复建单。
- `ChannelHub._open_pr` 增加单飞保护、按 dispatch 的指数退避、失败审计带 `dispatch_id`。
- `ChannelHub.recover_pending_prs` 扫描 `done + pushed + pr_url 为空 + 工单仍为 review` 的交付，补建 PR。
- `_on_result` 在节点重放已 terminal 的 dispatch 时补完 PR 步骤；因工单已离开 assigned/running 而被忽略的结果不会补建 PR。
- 启动时与之后每 60 秒在独立任务中重试，慢 Forge 调用不阻塞 15 秒的孤儿派工回收。
- `docs/extending.md` 补充 `find_open` 的可选契约。

### 3. 节点：中断 turn 的提交恢复

问题窗口：Agent 已在 worktree 提交（甚至推送），节点进程在结果写入 `pending-frames.json` 前退出；控制面重放后节点会重跑 Agent。

- 新增 `services/node-agent/recovery.mjs`：纯函数决定 `none/pending/redo/collect`，并在有提交时通过现有 `collectResult` 生成带 `recovered: true` 的结果。
- `node-agent.mjs` 在 dispatch / steer 开始时持久化 `worker.inflight`，结果落 outbox 后清除；启动时扫描带 inflight 的 worker。
- 恢复期间节点在 `node.register` 中报告 `busy`，`workerBusy()` 覆盖恢复中的 worker，避免并发启动第二个 turn；验证仍异步，心跳不中断。
- 结果已在 outbox 或已被 ack 时只清 inflight；没有提交时清 inflight 允许控制面重放；恢复失败不伪造成功。
- 新增 `test/recovery.test.mjs`，覆盖四个分支、边界值、dispatch/steer 恢复、异常与关机路径；新增 `test/interrupted.test.mjs`，用真实 git 工作树和假控制面启动 node-agent，验证中断后 `recovered: true`、零提交重放、outbox 已有时不重跑、steer 恢复和验证期间 busy。

## 验证记录（2026-12-02）

| 检查 | 结果 |
| --- | --- |
| 控制面 `python -m pytest -q` | 230 passed |
| 控制面 `ruff check src tests` | All checks passed |
| 节点 `npm test` | 44 passed（Windows，含真实 git 工作树的中断恢复集成测试） |
| 演示 `node --test deploy/docker/demo.test.mjs` | 3 passed |
| 控制台 `npm run build` | 通过，vue-tsc 零错误 |
| 文档链接 `python deploy/scripts/check-links.py` | 57 个 markdown 文件全部解析 |
| 本地烟测 | mock-auth + 控制面启动成功，`/health/ready` ready，`/console/` 200 |
| Docker compose 演示（单轮） | 通过：`SK-17C55F49` 进入 `review`，回执 `verification=passed exit=0 pushed=true`，容器已清理 |

## 尚未验证

- 真实 Docker 环境的 A → B 双轮交付、在途重放以及本轮新增的两类中断注入（回执提交后杀进程、Forge 返回后杀进程）尚未重跑；Codex 的 `1aac350` 验收记录仍然有效，本轮单轮 compose 演示已通过。
- 浏览器内交互未做（只验证了构建与 HTTP 200）；建议按 Codex 交接的 A/B 场景重跑一次。
- Linux + `systemd-run` 沙箱、慢 Git、未推送工作树、DB/Blob 联合备份恢复仍未验证。

## 下一步

1. 用真实 Docker 环境注入两类中断：回执提交后杀进程、Forge 返回后杀进程；确认重启后只补出一个 PR、结果不重复。
2. 注入节点中断：Agent 提交后杀节点进程，重启后确认 `recovered: true` 且 Agent 不再重跑。
3. 合并前确认提交边界：控制台合并、控制面崩溃恢复、节点中断恢复建议分三笔提交。
4. 按路线图继续慢 Git、备份恢复与 Linux 实机验证。

## 第二轮硬化（接续，2026-12-02）

在第一轮基础上继续处理评审中的 P0 信任边界问题：

- **手工建单与受信来源分离。** `POST /internal/tickets` 使用 `ticket.file`，只接受标题与正文，服务端固定 `source=manual` 并生成幂等键；`POST /internal/triggers` 改为 `trigger.ingest`，只允许管理员/受信自动化提交任意来源。控制台建单改走新端点。
- **请求体上限。** `BodyLimit` 已挂载：`/api/v1/*` 默认 256 KiB，`/internal/worker/turn` 默认 16 MiB；超限在解析前返回 `413 payload_too_large`。新增 `SKEIN_API_BODY_LIMIT` 与 `SKEIN_UPLOAD_BODY_LIMIT`。
- **吊销不可复活。** 环境变量重复声明同一已吊销节点令牌时，`declare` 不再清除 `revoked_at`；必须签发或轮换新令牌。
- **通配符连接器可读票。** `source="*"` 的连接器可以读取跨来源工单；限定来源的连接器仍只能读自己的。
- **Watchdog 告警不再自动变成编码任务。** `rules` Router 的自动派工跳过 `source=watchdog` 的工单，避免“告警 → 编码单 → 失败 → 再告警”的自激回路。
- **SameSite 兜底有测试。** 带会话 Cookie 的跨站写请求返回 403，同站请求放行。
- **空 worker_id 的 worker 级帧在进入处理器前拒绝并审计。** 避免未绑定 worker 的结果/进度帧打崩连接或篡改其他节点的状态。

本轮新增/修改测试后，控制面 237 项通过，Ruff 通过，控制台构建与文档链接检查通过。

硬化后复跑 Docker compose 单轮演示通过：`SK-6C95F9C4` 进入 `review`，回执 `verification=passed exit=0 pushed=true`，测试容器已清理。

## 第三轮：准入策略 API（接续，2026-12-02）

- `SourcePolicy` 新增 `allowlist`（默认 `True`，缺失或类型错误时回退默认），策略字典、kv 读取与严格校验全部覆盖该字段。
- `triggers.ingest` 不再写死 `in_allowlist=True`，改为读取来源策略的 `allowlist`；被关闭的来源仍会处理显式 @，但未点名的回复/普通消息会按 `not_allowlisted` 忽略。
- 新增 `GET /internal/admission/policies`（`read`）与 `POST /internal/admission/policies`（`trigger.ingest`）；POST 整份替换策略，审计记录操作者。
- `save_policies` 增加可选 `actor`，保持旧调用兼容。
- 控制面测试增至 246 项，Ruff 与文档链接检查通过。

## 第四轮：持久化回调 outbox（接续，2026-12-02）

- 连接器状态回调不再由后台线程“发一次就算”：`Notifier.ticket_status` 在同一事务里更新 `tickets.public_status` 并写入一条 `outbox` 行（`kind=ticket.status`，按 `ticket:public_status` 去重，密钥不入库）。
- `Notifier.flush_due` 由控制面每 5 秒在独立任务里排空：成功标记 `done`，失败按 5s 起、翻倍、封顶 300s 退避，10 次后置 `failed`；回调目标消失时直接关闭该行。
- 进程重启后 pending 行仍会被下一轮排空，空壳 outbox 表开始真正承载投递。
- 新增 8 项 outbox 测试；控制面共 254 项通过，Ruff 与文档链接检查通过。

## 第五轮：Router 契约小修（接续，2026-12-02）

- `SKEIN_ROUTER=off` 时，即使配置了模型客户端，`Router.chat` 也只返回离线状态，不再偷偷调用模型。
- `create_ticket` 把模型给出的标题写入 `TriggerIn.title`，不再塞进 payload；建单后的工单标题与模型输入一致。
- 控制面测试 255 项通过，Ruff 通过。

## 真实中断演练（接续，2026-12-03）

新增 `deploy/scripts/drill-interrupt.py`，用真实 Docker 控制面/节点和一个可切换正常、500、接受后挂起的假 Forge，连续执行三类中断。`python deploy/scripts/drill-interrupt.py all` 全部通过：

- **A1 控制面在回执提交后、PR 落库前被杀**：重启后启动恢复补建恰好一个 PR（`.../pull/1`）。
- **A2 假 Forge 已接受 PR 后挂起，控制面被杀**：节点重放结果，控制面通过 `find_open` 收敛到现有 PR，没有重复建单。
- **B 节点在 Agent 提交后、验证期间被杀**：重启后从 worktree 恢复提交，回执 `recovered=true`，提交数恰好 1，Agent 未重跑，恢复结果正常开出 PR。

演练容器与卷在脚本结束时清理。

## 第六轮：Router 决策（接续，2026-12-03）

- `SKEIN_ROUTER=model` 时，后台 `tick` 不再走规则派工：每 30 秒最多一次模型调用，把 staged 工单（排除 watchdog）交给模型选择，执行 dispatch/cancel；不调用模型时零成本。模型失败记录 failed turn 并返回空。
- 主动 tick 只允许 dispatch/cancel；即使模型返回 create_ticket 也会被过滤，不会凭空建单。
- Chat 执行 `inspect` 后，把工具结果回喂模型一次，使用第二轮 reply；第二轮 actions 不执行，token 计入同一 turn。
- 控制面 262 项测试通过，Ruff 与文档链接检查通过。

## 第七轮：模型 tick 预算与 GLM 能量源（接续，2026-12-03）

- 模型 tick 在调用模型前先过滤掉当日来源配额已满的 staged 工单；全部超额时不调用模型。执行每条 dispatch 前再复查来源日配额和全局 active 上限，避免模型一次返回多个动作绕过预算。
- 修复模型 tick 只发 system 消息导致 GLM 返回 400 的问题：改为 system 指令 + user 状态/工单上下文两条消息。
- 把 GLM 5.3 Flash 接成系统的真实模型后端（`SKEIN_LLM_BASE=https://open.bigmodel.cn/api/paas/v4`、`SKEIN_LLM_KEY`、`SKEIN_ROUTER=model`、`SKEIN_ROUTER_MODEL=glm-5.3-flash`）并实测：
  - Chat 的 inspect 回喂：模型执行 inspect 后基于工单状态回答，返回 `staged`，turn 记录 prompt/completion tokens。
  - 主动 tick：模型从 staged 工单中选择并 dispatch，`router_turns` 记录 dispatch action 与 token 用量。
- 控制面 265 项测试通过，Ruff 与文档链接检查通过。

## 第八轮：MVP 放行条件（接续，2026-12-03）

按 `architecture-mvp-20261203.zh-CN.md` 的 P0/P1 顺序处理：

- **远端交付门禁。** `SKEIN_REVIEW_REQUIRE_DELIVERY=1` 时，approve 还要求最新派工成功推送；配置了 Forge 时自动要求已记录的 draft PR URL，推送失败或 PR 未落库只能驳回。控制台补充 `delivery_required` / `pr_required` 提示。
- **systemd 安装。** `install-control.sh` 的 OPTIONAL 列表补上 `SKEIN_GITHUB_REPOS`（原来在 JSON_VARS 里但从未写出），并补上新的 body limit、Router budget、review delivery 等配置键。
- **备份恢复。** `backup-skein.sh` 同时备份 SQLite 和 `SKEIN_BLOB_ROOT`，生成 sha256 清单；没有数据库时成功跳过，不再让定时任务报错；安装脚本的 cron 传入 blob 与备份目录；部署文档补恢复步骤。
- **模型 tick 批次。** 先按来源统计并排除已满日预算的来源，再取 `LIMIT`；满额来源不再占住队首遮住其他来源。
- **慢 Git。** 节点推送与 worktree add 改为异步 `git` 子进程，事件循环和心跳不被阻塞，取消可终止推送；新增 `git-run.test.mjs`，用 1 秒 pre-receive hook 验证推送期间定时器持续触发。

验证：控制面 268 项、节点 46 项通过；Ruff、控制台构建、文档链接、两个 shell 脚本语法检查通过。真实 60 秒 Git 延迟和空环境恢复演练尚未执行。
