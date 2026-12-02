# Skein 控制台前端可执行 Backlog（2026-12-02）

说明：以下 8 项改造均基于 `services/console/src/` 实读结果整理，面向当前后端 API 契约设计，不依赖破坏性后端重构，每项均可独立一次实施并经 `npm run build`（`vue-tsc --noEmit && vite build`）及手工烟测验收。

---

## [x] FE-01

- **status**: `[x]` 已完成：放通未登录 `/about` 并提供简洁壳层与返回登录页按钮；二级导航改为前缀匹配；全仓 8 处 `var(--dim)` 统一改为 `var(--muted)`；`CallsView.vue` 补齐 `.ghost` 刷新按钮样式。
- **id**: `FE-01`
- **title**: 修复落地页 `/about` 不可达、二级导航深链高亮丢失与全局未定义样式变量
- **files**:
  - `services/console/src/App.vue`
  - `services/console/src/styles.css`
  - `services/console/src/views/AboutView.vue`
  - `services/console/src/views/CallsView.vue`
  - `services/console/src/views/AgentView.vue`
  - `services/console/src/views/WorkersView.vue`
  - `services/console/src/views/EventsView.vue`
  - `services/console/src/views/ConnectorsView.vue`
- **change**:
  1. 在 `App.vue:171` 将 `landing` 计算条件改为 `store.booted && !store.connected && route.path !== "/about"`，并在未登录查看 `/about` 时提供简洁壳层或直接渲染 `<router-view />`；在 `AboutView.vue:11` 当 `!store.connected` 时按钮文案改为“返回登录页”并跳 `/inbox`。
  2. 在 `App.vue:389` 将二级导航激活判断改为 `route.path === item.key || route.path.startsWith(`${item.key}/`)`，同步应用于 `:class` 和 `:aria-current`。
  3. 在 `styles.css:1-21` 的 `:root` 补齐 `--dim: #5e6a94;`（或统一将 8 处 `var(--dim)` 替换为 `var(--muted)`），清理 `styles.css:146`、`AgentView.vue:362`、`WorkersView.vue:396,416`、`EventsView.vue:362,391`、`ConnectorsView.vue:367,398` 的变量失效问题。
  4. 在 `CallsView.vue` 补齐 `.ghost` 按钮样式（或提取全局按钮基础类到 `styles.css`），修复 `CallsView.vue:84` 刷新按钮退化为浏览器默认灰按钮的问题。
- **acceptance**:
  - 未登录状态打开落地页，点击“这是什么？”可正常展示 `AboutView`，点击返回可回到落地页。
  - 浏览器直接打开 `/console/#/nodes/demo-node` 和 `/console/#/workers/w-1` 时，“运行 -> 节点”和“运行 -> Worker”保持高亮与 `aria-current="page"`。
  - 全仓搜索 `var(--dim)` 不存在未定义引用；`CallsView` 刷新按钮与其他页视觉一致；`npm run build` 零报错。
- **risk**: 低。改动集中在壳层条件与样式变量，需核对未登录进入 `/about` 时不触发 `live.start()`（已有 `store.connected` 守卫保护）。

---

## [x] FE-02

- **status**: `[x]` 已完成：`live.ts` 改用 setup store 管理 `closer`、处理 503 降级并新增 `refreshNow()` 接入顶栏刷新；首页/总览/节点/Worker/信号/工单/事件统一优先消费 `live.snapshot` 并在 SSE 在线时停止重复轮询；为 `TicketsView`、`EventsView` 抽屉与 `CallsView` 补齐递增序号竞态守卫且消除后台静默刷新闪烁。
- **id**: `FE-02`
- **title**: 统一 SSE 与轮询回退策略，消除重复拉取并为工单/会话列表补齐竞态保护
- **files**:
  - `services/console/src/live.ts`
  - `services/console/src/App.vue`
  - `services/console/src/views/HomeView.vue`
  - `services/console/src/views/FleetView.vue`
  - `services/console/src/views/NodesView.vue`
  - `services/console/src/views/WorkersView.vue`
  - `services/console/src/views/EventsView.vue`
  - `services/console/src/views/SignalsView.vue`
  - `services/console/src/views/TicketsView.vue`
  - `services/console/src/views/CallsView.vue`
- **change**:
  1. 在 `live.ts` 中将 `closer` 生命周期纳入 store 管理；收到 HTTP 503 时同步置 `useConsoleStore().authDown = true`；增加 `refreshNow()`（拉一次 `/internal/snapshot` 更新 `snapshot` 与 `updatedAt`）供顶栏 `App.vue:369` 的“刷新”按钮同时刷新会话与实时快照。
  2. `HomeView.vue` 与 `FleetView.vue` 挂载时若 `live.snapshot` 已存在则直接使用，不再重复并发调用 2-5 个 REST；仅在无快照或用户手动点刷新、或 SSE 非 `open` 轮询回退时走 REST。
  3. `NodesView.vue`、`WorkersView.vue`、`SignalsView.vue` 订阅 `live.snapshot`（分别读取 `topology.nodes`、`topology.workers`、`signals`），仅在 `live.state !== "open"` 时启用定时轮询，停止 SSE 在线下的每 10 秒无条件轮询；`EventsView.vue` 将轮询间隔从 5s 放宽至 15s 且在未设筛选时优先消费 `live.snapshot.triggers` 或在页面不可见时暂停轮询。
  4. `TicketsView.vue` 监听 `live.snapshot?.tickets`（当前无状态筛选时直接同步，有状态筛选时同步过滤或按 `updated_at` 触发轻刷新），并为 `load()` 加入递增 `seq` 竞态守卫；为 `CallsView.vue:49` 的 `open(sessionId)` 加入 `seq` 竞态守卫，且定时刷新会话列表时不重复强制闪烁 `callsLoading`。
- **acceptance**:
  - 登录进入控制台待 SSE 显示“实时”后，在首页/总览/节点/Worker/信号之间切换，DevTools Network 面板在 30 秒内不再出现每 5-10 秒周期性 `/internal/nodes`、`/internal/workers`、`/internal/signals` 请求。
  - 点击顶栏“刷新”会拉取最新快照并更新顶栏时间戳与当前页数据。
  - 在 `/tickets` 页后台新建或变更工单状态后，无需手工点刷新即可在 3 秒内看到变化；快速连点状态筛选或切换 `CallsView` 左侧会话不会发生旧请求覆盖新结果。
- **risk**: 中。`live.snapshot` 对 `tickets`（100）、`triggers`（20）、`workers`（500）有后端条数上限，当 `EventsView` 需要查 200 条或按条件筛选时仍需保留显式 REST 分支，不能盲目用 20 条快照覆盖 200 条列表。

---

## [ ] FE-03

- **status**: `[ ]` 本轮跳过：`HomeView.vue`（2,153 行）及千行样式拆分与首页 KPI/模块结构重排改动面过大，在无浏览器视觉回归环境下容易引入版式错位，且违背本轮“克制改动、保持现有组件边界”的要求，留待下轮专项处理并结合视觉走查验收。
- **id**: `FE-03`
- **title**: 瘦身拆分 `HomeView.vue`（2,153 行）并修复 `FlowRibbon` 跳转与 `FormationMap` 空翼/溢出边界
- **files**:
  - `services/console/src/views/HomeView.vue`
  - `services/console/src/components/FormationMap.vue`
  - `services/console/src/components/HomeLanes.vue`（新增）
  - `services/console/src/components/HomeRail.vue`（新增）
  - `services/console/src/home.ts`
- **change**:
  1. 将 `HomeView.vue` 中的三条工作通道（待验收/待派/卡住）拆出为 `HomeLanes.vue`，将右侧三块面板（阵中动态/机器与 Worker/验收账本）拆出为 `HomeRail.vue`，主视图只保留数据装配与协调。
  2. 移除 `HomeView.vue:630-637` 页头与顶栏重复的“实时/连接中/轮询”指示器；精简同一计数在首屏的 5 次重复渲染（去掉或折叠与大数字瓷砖完全重叠的 `FlowRibbon` 重复计数，或在保留 `FlowRibbon` 时将“待验收”链接改为 `/tickets?status=review`、“已验收”改为 `/tickets?status=done`）。
  3. 修正 `HomeView.vue` 对“今日”数字的口径：明确仅展示受 100 张快照约束的“近期验收/驳回”，或去掉无全量后端支持的 `today.feedback` 误导性计算（`home.ts:151`）。
  4. 修复 `FormationMap.vue:188-199` 双重 `.find()`（直接把 `ticketId` 存入 `DispatchArc`）、移除第 313 行无效的 `transform-origin="center"`、修复第 337-338 行告警徽章固定 `width="88"`（改为按文本长度计算宽度或改用纯文本不用警告符号 U+26A0），并在 `nodes.length === 0` 时在两翼区域渲染清晰的“尚未接入执行节点”空态提示。
- **acceptance**:
  - `HomeView.vue` 行数压至 500 行以内，职责清晰无重复逻辑。
  - 首屏不再出现两处“实时/刷新”控件；点击待验收/已验收快捷入口准确带入 `?status=` 筛选。
  - `FormationMap` 在 0 节点时显示空翼说明，在 `stuck.length >= 10` 时告警文字不超出外框边界。
- **risk**: 低。纯视图结构拆分与 SVG 边界修正，需核对 `HomeLanes` 派工与选仓库事件透传正常。

---

## [x] FE-04

- **status**: `[x]` 已完成：`MeshGraph.vue` 按 `${displayKey}@${width}x${height}` 缓存 `Built` 布局并用 `Map` 消除 $O(W(N+T))$ 查找；支持 `prefers-reduced-motion: reduce` 静态落位与 `width < 40` 停算；工单直达 `/tickets/:id`、节点/Worker 提供顶部“打开详情”链接与双击直达；统一复用 `labels.ts`、删除 `.legend__item--violet` 与冗余 `TopologyBoard.vue`。
- **id**: `FE-04`
- **title**: 重构 `MeshGraph.vue` 布局计算与对象直达导航，移除冗余 `TopologyBoard.vue`
- **files**:
  - `services/console/src/components/MeshGraph.vue`
  - `services/console/src/views/FleetView.vue`
  - `services/console/src/components/TopologyBoard.vue`（删除）
- **change**:
  1. 在 `MeshGraph.vue` 中将 `layout(width, height)` 从每帧 `step()` 抽离为结构/尺寸变更时才重建一次的缓存对象，并提前建好 `nodeById` / `ticketById` `Map` 消除 `workerTitle()` 的 $O(W(N+T))$ 线性查找。
  2. 在 `wake()` 中检测 `window.matchMedia("(prefers-reduced-motion: reduce)").matches`：开启减动效时同步迭代固定步数（如 60 步）直接 `publish()` 静态布局，不启动 `requestAnimationFrame` 循环。
  3. 修复 `tick()` 在 `width < 40` 时的无限 rAF 递归（直接 `stop()`，待 `ResizeObserver` 检测到容器宽度 >= 40 再 `wake()`）。
  4. 修复 `pick(glyph)`（`MeshGraph.vue:211-217`）：点击工单直达 `/tickets/${encodeURIComponent(glyph.id)}`；点击节点/Worker 选中后在顶部信息条提供“打开详情”按钮（或双击/回车直达 `/nodes/:id`、`/workers/:id`）；同步更新图例提示文案。
  5. 替换 `MeshGraph.vue:753-782` 的本地状态文案，统一复用 `labels.ts`，删除未使用的 `.legend__item--violet`；在 `FleetView.vue` 中直接引入 `MeshGraph.vue` 并删除 `TopologyBoard.vue`。
- **acceptance**:
  - 在 20 张工单 + 多节点 + 50 个 Worker 拓扑下，单帧 JS 耗时明显下降且收敛后零 rAF 占用；容器隐藏/宽度为 0 时不空转 rAF。
  - 开启系统“减少动态效果”后进入 `/fleet`，拓扑图一次性静止落位。
  - 点击图中工单直接进入对应 `/tickets/:id` 详情页；节点与 Worker 可从图上直达详情页；`TopologyBoard.vue` 已删除且构建通过。
- **risk**: 中。力导图缓存需确保节点/工单标签文字更新（`displayKey` 变化但 `structureKey` 不变）时同步刷新缓存的 `label`/`title`/`color` 而不重启物理抖动。

---

## [x] FE-05

- **status**: `[x]` 已完成：`labels.ts` 导出 `NODE_STALE_S = 60` 与 `statusTone()`，统一全站 60s 心跳阈值与中文状态映射；清理 `WorkersView`/`NodeDetailDrawer`/`SignalsView` 的英文透出与过期空态文案；全站补齐工单/节点/Worker 下钻链接；`TicketDetailView` 去掉 `/internal/topology` 冗余拉取、补齐回执 `head_sha`/`base_commit`/`commits` 并优化返回行为。
- **id**: `FE-05`
- **title**: 统一全站状态标签、60 秒心跳阈值与对象下钻链接，并修复 `TicketDetailView` 证据缺字段与冗余拉取
- **files**:
  - `services/console/src/labels.ts`
  - `services/console/src/views/NodesView.vue`
  - `services/console/src/components/NodeCard.vue`
  - `services/console/src/components/NodeDetailDrawer.vue`
  - `services/console/src/views/WorkersView.vue`
  - `services/console/src/views/FleetView.vue`
  - `services/console/src/views/EventsView.vue`
  - `services/console/src/views/SignalsView.vue`
  - `services/console/src/components/SignalCard.vue`
  - `services/console/src/views/TicketDetailView.vue`
- **change**:
  1. 在 `labels.ts` 新增共享常量 `NODE_STALE_S = 60` 与共享函数 `statusTone(status)`；将 `NodesView.vue:11` 的 `HEARTBEAT_STALE_S = 45` 统一为 `NODE_STALE_S`（60s），删除 `NodesView.vue:75-125` 的 50 行 `zhStatus()`、`FleetView.vue:12-19` 与 `EventsView.vue:59-66` 的本地 `STATE_LABEL`，以及 `NodeCard.vue:24-37` 重复的 `tone` 判断。
  2. 修正 `WorkersView.vue:187,210,225` 与 `NodeDetailDrawer.vue:84,102,116` 的英文状态透出，统一用 `workerStatusLabel`/`dispatchStatusLabel`/`statusLabel`。
  3. 修正 `SignalsView.vue:107-120` 混搭字段标签（统一为中文“工单”“节点”“详情”“已等待”）与第 241 行过时文案（去掉已删的“作业失败、写回失败”），扩展 `SignalCard.vue` 支持字段带可选 `to?: string` 路由跳转，使 `ticket_id` 和 `node_id` 可直接点击打开详情。
  4. 为 `FleetView.vue:184-198` 最近派工行、`NodeDetailDrawer.vue:99-119` 的 Worker 与派工行、`WorkersView.vue:204,208` 的节点与工单 ID、`EventsView.vue:246-250` Thread 抽屉工单、`TicketDetailView.vue:484-508` 技术表中的 Worker 与节点 ID 补全路由链接。
  5. 在 `TicketDetailView.vue` 中：将 `load()` 第 119 行的 `fetchTopology()` 改为优先读取 `live.snapshot?.topology.nodes`、无快照时再调 `fetchNodes()`；在交付证据卡（第 427-440 行）补回 `head_sha`、`base_commit` 与 `commits` 字段；返回按钮在浏览器有站内来源时调用 `router.back()` 否则回 `/tickets`。
- **acceptance**:
  - 节点在线/过期判定在首页、编队图、节点页三处 100% 一致（均为 60s）。
  - 全站任意页面不再出现裸英文状态词（`idle`/`busy`/`dispatched`/`online`）或 `ticket_id`/`node_id` 英文标签。
  - 从总览、节点抽屉、Worker 详情、事件抽屉、信号页、工单技术表均可直接点到对应工单/节点/Worker 详情；打开工单详情不再触发 `/internal/topology` 请求，且交付证据卡展示 `head_sha` 与 `commits`。
- **risk**: 低。改动面涉及多文件但模式高度一致，需逐页核对 `router-link` 在暗黑主题下的对比度与下划线样式。

---

## [x] FE-06

- **status**: `[x]` 已完成：`AgentView` 保留 `lastFailedText` 实现真正重试、展示 `actions`/`tools` 执行摘要与工单链接并修正 `staged` 文案；`EventsView` 改为纯前端模糊过滤来源；`TicketsView` 补齐非 HTTPS 安全的 `randomId()` 与 `ticket.file` 建单门禁；`ConnectorsView` 补齐 `connector.manage` 门禁、`useDialog()` 确认框、已吊销行禁用、密钥复制/关闭与文档文案修正。
- **id**: `FE-06`
- **title**: 修复 `AgentView` 重试空转、`EventsView` 搜索失效、`TicketsView` 非 HTTPS 建单崩溃与 `ConnectorsView` 权限交互缺陷
- **files**:
  - `services/console/src/views/AgentView.vue`
  - `services/console/src/views/EventsView.vue`
  - `services/console/src/views/TicketsView.vue`
  - `services/console/src/views/ConnectorsView.vue`
- **change**:
  1. `AgentView.vue`：记录 `lastFailedText`，请求失败时保留可重试文本，使 `ErrorBar @retry` 真正重发失败消息（并避免把上一条重复 push 进 `messages`）；扩展本地消息类型以展示 `body.actions` / `body.tools` 执行结果，如包含 `ticket_id` 则提供直达链接；修正第 19 行建议文案里的英文词 `staged` 为“待派”。
  2. `EventsView.vue`：将来源输入框从“每键直传后端精确匹配”改为纯前端过滤（已拉取 200 条）或增加 300ms 防抖且仅在回车/选定已知来源时传给后端 `source` 参数，彻底解决输入中途列表必空的问题。
  3. `TicketsView.vue`：编写 `randomId()`（优先 `crypto.randomUUID()`，回退 `crypto.getRandomValues` / 时间戳随机串）替换第 106-107 行的裸 `crypto.randomUUID()`；用 `store.can("ticket.file")` 控制“建单”按钮可见性。
  4. `ConnectorsView.vue`：在模板和 `onMounted` 中增加 `store.can("connector.manage")` 门禁（无权限时显示说明而不发 `/internal/connectors` 触发 403）；将第 88、99 行的 `window.confirm` 替换为 Naive UI `useDialog()`；对 `item.revoked_at != null` 的行禁用回调输入框和“保存”按钮；给一次性密钥/回调密钥区添加“复制”和“关闭”按钮；将第 249 行原始文字 `[docs/connectors.md]` 改为可读中文说明。
- **acceptance**:
  - 拦截 `/internal/router/chat` 返回 500 后，点 `ErrorBar`“重试”能重发刚才那句话；成功返回带 `actions` 时界面展示工具执行摘要。
  - 在 `/events` 来源框输入 `com` 能筛选出 `community`，且连续打字不会每键发 HTTP 请求。
  - 在 `http://127.0.0.1` 或局域网 HTTP IP 打开 `/tickets` 点击建单不报 `randomUUID` 错误。
  - 普通成员直接打开 `#/connectors` 看到无权限提示且 Network 无 403；管理员轮换/吊销走暗黑弹窗，已吊销连接器回调区置灰不可保存，新密钥可一键复制。
- **risk**: 低。注意 `navigator.clipboard.writeText` 在非 HTTPS 下也可能不可用，复制按钮需配 `execCommand('copy')` 回退或选中提示。

---

## [x] FE-07

- **status**: `[x]` 已完成：新增基于 `NModal` 的 `RepoTargetPicker.vue`（支持 Esc/遮罩关闭、打开自动聚焦与 `:focus-visible`）替换 `HomeView` 与 `TicketDetailView` 手写弹窗；`NodeDetailDrawer` 补齐焦点移入/恢复与 `:focus-visible`；`EventsView` 表格包一层 `.scroll` 并支持行级键盘 Enter/Space 打开抽屉；`styles.css` 补齐全局 `prefers-reduced-motion: reduce` 与移动端 `.main` 内边距/隐藏 `.hud-corner`。
- **id**: `FE-07`
- **title**: 补齐弹窗/表格可访问性、全局减动效支持与移动端响应式排版
- **files**:
  - `services/console/src/components/RepoTargetPicker.vue`（新增）
  - `services/console/src/views/HomeView.vue`
  - `services/console/src/views/TicketDetailView.vue`
  - `services/console/src/components/NodeDetailDrawer.vue`
  - `services/console/src/views/EventsView.vue`
  - `services/console/src/styles.css`
- **change**:
  1. 新增 `RepoTargetPicker.vue`（基于 Naive UI `NModal` 或支持 Esc 关闭、遮罩点击关闭、打开自动聚焦与 `:focus-visible` 的对话框），替换 `HomeView.vue:1042-1058` 和 `TicketDetailView.vue:538-554` 两处重复的手写 `.picker` 弹窗。
  2. 为 `NodeDetailDrawer.vue` 增加打开时将焦点移入关闭按钮/抽屉容器、关闭时恢复触发元素焦点，并为 `.drawer__close` 补 `:focus-visible` 轮廓。
  3. 为 `EventsView.vue:196-221` 的表格外层增加横向滚动容器（`.scroll { overflow-x: auto; }`），并使每行可通过键盘聚焦与回车打开 Thread 抽屉（在外部编号/首列放语义 `<button>` 或给 `<tr>` 加 `tabindex="0"` 与 `@keydown.enter.prevent`/`@keydown.space.prevent`）。
  4. 在 `styles.css` 的 `@media (prefers-reduced-motion: reduce)` 中补齐 `.boot__dot`、`.conn.live .conn__dot`、`.conn.push .conn__dot`、`.topbar__clock time` 停止动画；在 `@media (max-width: 1180px)` 与 `@media (max-width: 640px)` 中同步收窄 `.main` 左右内边距（如 `8px 18px 24px` / `8px 12px 20px`）并在 `< 640px` 隐藏装饰性 `.hud-corner`。
- **acceptance**:
  - 仓库选择弹窗与节点详情抽屉均可按 `Escape` 和点遮罩关闭，全键盘 Tab 操作清晰可见焦点框。
  - 仅用键盘 Tab + Enter 即可在 `/events` 表格中打开 Thread 抽屉。
  - 在浏览器模拟 `prefers-reduced-motion: reduce` 时，页面无任何持续闪烁或位移动画。
  - 在 375px 手机宽度下打开首页、工单、事件、节点页，无页面级横向滚动条且四角装饰线不遮挡文字。
- **risk**: 低。纯前端交互与响应式补强，不改变接口行为。

---

## [ ] FE-08

- **status**: `[ ]` 本轮跳过：按优先级序“重复逻辑”排在最后，且跨 12+ 文件抽取统一时间格式化与 API 类型收紧改动面偏散（其中弹窗与 `statusTone` 重复已在 FE-07/FE-05 解决），留待下轮独立整理并在有端到端界面核对时统一替换。
- **id**: `FE-08`
- **title**: 清理死代码、统一 API 类型契约与公共时间/派工工具模块
- **files**:
  - `services/console/src/api.ts`
  - `services/console/src/format.ts`（新增）
  - `services/console/src/dispatch.ts`（新增）
  - `services/console/src/store.ts`
  - `services/console/src/home.ts`
  - `services/console/src/views/HomeView.vue`
  - `services/console/src/views/TicketDetailView.vue`
  - `services/console/src/components/PlaceholderView.vue`（删除）
- **change**:
  1. 修正 `api.ts`：`Dispatch.pushed` 类型改为 `boolean | number`（贴合 SQLite `0|1` 返回）；`request()` 仅在 `init.body !== undefined` 时设置 `Content-Type: application/json`；完善 `dispatchTicket()` 返回类型为 `Promise<DispatchResult>`（含 `repo_targets?: string[]`、`dispatch_id?: string`、`worker_id?: string`、`node_id?: string`）；删除未使用的 `ControlEvent` 别名与未引用的 `fetchVerifications`（或确认是否预留，暂未用则清理）。
  2. 新建 `src/format.ts`，集中提供 `formatStamp`、`formatShortStamp`、`formatAge`、`timeAgo`（统一秒/毫秒归一化），替换分散在 `App.vue`、`HomeView.vue`、`TicketDetailView.vue`、`TicketsView.vue`、`FleetView.vue`、`NodesView.vue`、`WorkersView.vue`、`EventsView.vue`、`CallsView.vue`、`SignalsView.vue`、`ConnectorsView.vue`、`NodeDetailDrawer.vue` 中的 10+ 份重复时间函数。
  3. 新建 `src/dispatch.ts`，集中定义 `DISPATCH_ERRORS`、错误文本映射与调用 `api.ts:dispatchTicket` 的封装，替换 `HomeView.vue:57-63,536-565` 和 `TicketDetailView.vue:33-39,136-159` 中绕过 `api.ts` 的裸 `request()` 重复代码。
  4. 删除零引用的 `PlaceholderView.vue`、`home.ts:47` 的 `runningTickets` 和 `store.ts:120` 的 `ensureFresh`；同时移除 `FleetView.vue:243-277` 中重复声明的 `.metric` 死 CSS 规则。
- **acceptance**:
  - `services/console/src/` 内不存在裸调用 `/internal/tickets/.../dispatch` 的代码，统一走 `dispatchTicket()`。
  - `PlaceholderView.vue` 与上述未引用导出已删除；时间格式化函数单一来源。
  - `cd services/console && npm run build`（`vue-tsc --noEmit && vite build`）零错误零类型警告通过。
- **risk**: 低。纯内部模块整理与类型收紧，需在替换时间格式化函数时核对各页原有展示格式（含年份 vs 月日时分 vs 相对时间）不要意外截断年份或秒数。
