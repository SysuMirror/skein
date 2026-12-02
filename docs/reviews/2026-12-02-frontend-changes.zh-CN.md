# Skein 控制台前端优化变更记录（2026-12-02）

- 仓库：`C:/Users/ASUS/Desktop/SSE-Agent/skein`（分支 `develop`，基线 `202860c`）
- 范围：仅改动 `services/console/` 源码与 `docs/reviews/` 评审记录，不改后端、不改 API 契约、不新增运行时依赖、不执行 `git commit`。
- 完成项（6 项）：`FE-01`、`FE-02`、`FE-04`、`FE-05`、`FE-06`、`FE-07`
- 跳过项（2 项）：`FE-03`、`FE-08`

---

## 1. 变更清单

### 新增文件（1 个）
- `services/console/src/components/RepoTargetPicker.vue`：基于 Naive UI `NModal` 的共享仓库目标选择弹窗，支持 Esc 关闭、遮罩点击关闭、打开后自动聚焦首个仓库按钮与 `:focus-visible` 焦点轮廓（FE-07）。

### 删除文件（1 个）
- `services/console/src/components/TopologyBoard.vue`：移除仅透传 props 的冗余包装层，`FleetView.vue` 直接引用 `MeshGraph.vue`（FE-04）。

### 修改文件（22 个）
- `services/console/src/App.vue`：放通未登录态 `/about`（独立 `.public-page` 壳层，不触发 `live.start()`）；二级导航改用前缀匹配 `subnavActive()` 同步高亮与 `aria-current="page"`；顶栏“刷新”同时刷新会话与 `/internal/snapshot` 快照，顶栏时间戳取两者最新值（FE-01、FE-02）。
- `services/console/src/styles.css`：将 `.boot` 中的未定义 `var(--dim)` 替换为 `var(--muted)`；新增 `.public-page` 布局规则；补齐 `@media (prefers-reduced-motion: reduce)` 覆盖 `.boot__dot`、`.landing__frame`、`.conn.live .conn__dot`、`.conn.push .conn__dot`、`.topbar__clock time`；在 `max-width: 1180px` 与 `max-width: 640px` 中收窄 `.main`/`.topbar`/`.subnav` 左右内边距并在 `< 640px` 隐藏 `.hud-corner`（FE-01、FE-07）。
- `services/console/src/live.ts`：改为 Pinia setup store 托管 SSE `closer` 生命周期；处理 HTTP 503 置 `store.authDown = true`（连接恢复时复位）；新增 `refreshNow()` 拉取 `/internal/snapshot` 更新 `snapshot`、`updatedAt` 与 `refreshing`（FE-02）。
- `services/console/src/labels.ts`：新增共享常量 `NODE_STALE_S = 60` 与共享函数 `statusTone()`，补齐 `STATUS_LABEL` 常用状态中文映射（FE-05）。
- `services/console/src/components/StatusTag.vue`：改为复用 `labels.ts` 的 `statusTone()`（FE-05）。
- `services/console/src/components/NodeCard.vue`：删除本地重复 `tone` 判断，改为复用 `labels.ts` 的 `statusTone()`（FE-05）。
- `services/console/src/components/FormationMap.vue`：将硬编码 60s 心跳过期判定改为复用 `NODE_STALE_S`（FE-05）。
- `services/console/src/components/MeshGraph.vue`：按 `${displayKey}@${width}x${height}` 缓存 `Built` 布局对象并预计算 `meshKeys`/`workersByHost`，用 `nodeById`/`ticketById` `Map` 消除每帧 $O(W(N+T))$ 线性查找；检测 `prefers-reduced-motion: reduce` 同步最多迭代 60 步直接出静态图；`width < 40` 时停算交由 `ResizeObserver` 唤醒；点击工单直达 `/tickets/:id`，选中节点/Worker 在顶部信息条展示可点击“打开详情”链接并支持双击直达；统一复用 `labels.ts` 状态标签并删除未使用的 `.legend__item--violet`（FE-04）。
- `services/console/src/components/NodeDetailDrawer.vue`：打开时自动聚焦关闭按钮并在关闭卸载时恢复原焦点，为 `.drawer__close` 补 `:focus-visible`；优先读取 `live.snapshot.topology` 避免冗余拉取；将英文状态替换为 `statusLabel`/`workerStatusLabel`/`dispatchStatusLabel`；为 Worker、派工中的工单与 Worker ID 补齐路由下钻链接（FE-05、FE-07）。
- `services/console/src/components/SignalCard.vue`：支持字段可选 `to` 属性渲染 `<router-link>`，并将首字段标签 `id` 改为中文“编号”（FE-05）。
- `services/console/src/views/AboutView.vue`：按 `store.connected` 切换返回按钮文案（“回到今日”/“返回登录页”）并补 `:focus-visible`（FE-01）。
- `services/console/src/views/AgentView.vue`：记录 `lastFailedText` 使 `ErrorBar` 重试真正重发失败消息且不重复推入用户气泡；扩展气泡渲染 `actions`/`tools` 执行摘要与工单直达链接；修正建议文案中的 `staged` 为“待派”；无 `router.chat` 权限时不发挂载请求；将 `var(--dim)` 改为 `var(--muted)`（FE-01、FE-06）。
- `services/console/src/views/CallsView.vue`：补齐 `.ghost` 刷新按钮样式；为 `open()` 补 `openSeq` 竞态守卫，后台 10 秒轮询改静默模式不闪烁 `callsLoading` 且在 `document.hidden` 时跳过（FE-01、FE-02）。
- `services/console/src/views/ConnectorsView.vue`：增加 `store.can("connector.manage")` 页面门禁与挂载守卫；用 Naive UI `useDialog()` 替换 `window.confirm`；对已吊销连接器禁用回调输入与保存按钮；为一次性密钥区增加带回退的“复制”按钮和“关闭”按钮；将原始 `[docs/connectors.md]` 改为可读中文说明；将 2 处 `var(--dim)` 改为 `var(--muted)`（FE-01、FE-06）。
- `services/console/src/views/EventsView.vue`：表格外层新增 `.scroll` 横向滚动容器，行增加 `tabindex="0"` 与 Enter/Space 打开 Thread 抽屉及焦点样式；移除输入来源时对后端精确 `source` 参数的联动，改为对已拉取 200 条记录纯前端模糊过滤；回退轮询放宽至 15 秒并在页面不可见或 SSE 在线时停止无条件轮询，仅快照触发签名变化时刷新列表；Thread 抽屉补 `threadSeq` 竞态守卫；移除本地 `STATE_LABEL` 改用 `labels.ts`，为表格工单列与抽屉工单列表补齐路由链接；将 2 处 `var(--dim)` 改为 `var(--muted)`（FE-01、FE-02、FE-05、FE-06、FE-07）。
- `services/console/src/views/FleetView.vue`：直接引入 `MeshGraph.vue` 替换 `TopologyBoard.vue`；挂载时复用已有 `live.snapshot` 并用序号防旧 REST 覆盖；删除本地 `STATE_LABEL` 改用 `dispatchStatusLabel`；为最近派工表的工单号与节点 ID 补齐路由下钻链接（FE-02、FE-04、FE-05）。
- `services/console/src/views/HomeView.vue`：用 `RepoTargetPicker.vue` 替换手写 `.picker` 弹窗并清理对应死样式；挂载时若 `live.snapshot` 已存在则直接使用，加 `loadSeq` 防旧 REST 覆盖新快照；心跳过期阈值改为共享 `NODE_STALE_S`（FE-02、FE-05、FE-07）。
- `services/console/src/views/NodesView.vue`：订阅 `live.snapshot.topology.nodes`，SSE 在线时停止每 10 秒 REST 轮询（仅本地推进 `nowSec`）；将 `HEARTBEAT_STALE_S = 45` 统一为 `NODE_STALE_S`（60 秒），删除 50 行本地 `zhStatus()` 改用 `labels.ts`（FE-02、FE-05）。
- `services/console/src/views/SignalsView.vue`：订阅 `live.snapshot.signals`，SSE 在线时停止每 10 秒 REST 轮询；统一中文字段名（“工单”“节点”“详情”“已等待”“类型”）并为工单/节点挂载下钻链接；修正过时的大空态文案（FE-02、FE-05）。
- `services/console/src/views/TicketDetailView.vue`：用 `RepoTargetPicker.vue` 替换手写 `.picker` 弹窗；去掉 `fetchTopology()` 冗余拉取，改为优先读 `live.snapshot.topology.nodes`、无快照时回退 `fetchNodes()`；交付证据卡补齐 `head_sha`、`base_commit`、`commits` 字段；返回按钮改为优先 `router.back()` 否则跳 `/tickets`；为技术表中的 Worker 与节点 ID 补齐路由链接（FE-05、FE-07）。
- `services/console/src/views/TicketsView.vue`：订阅 `live.snapshot.tickets` 实时更新列表，为 `load()` 补 `loadSeq` 竞态守卫；新增兼容非 HTTPS 环境的 `randomId()` 替换裸 `crypto.randomUUID()`；按 `store.can("ticket.file")` 控制建单按钮可见性（FE-02、FE-06）。
- `services/console/src/views/WorkersView.vue`：订阅 `live.snapshot.topology.workers`，SSE 在线时停止每 10 秒 REST 轮询；修复英文状态透出，改用 `workerStatusLabel`/`dispatchStatusLabel`；为详情区的节点 ID 与工单 ID 补齐路由链接；将 2 处 `var(--dim)` 改为 `var(--muted)`（FE-01、FE-02、FE-05）。

---

## 2. 每项验收方式

1. **FE-01（落地页 `/about`、二级导航高亮、变量与按钮样式）**：
   - 未登录打开落地页，点击“这是什么？”应展示 `AboutView` 且 Network 无 `/internal/stream` 连接；点击“返回登录页”应回到落地页。
   - 登录后直接访问 `#/nodes/<nodeId>` 与 `#/workers/<workerId>`，二级导航“节点”“Worker”保持高亮且 DOM 具备 `aria-current="page"`。
   - 源码搜索 `--dim` 命中数为 0；进入 `/calls` 检查右上角刷新按钮样式与其他页面一致。
2. **FE-02（SSE 与轮询统一、顶栏刷新、竞态保护）**：
   - 登录后待顶栏连接指示为“实时”，依次切换首页、总览、节点、Worker、信号、事件，观察 DevTools Network 30 秒内不再产生每 5–10 秒的周期性 REST 轮询。
   - 点击顶栏“刷新”应触发 `/api/session` 与 `/internal/snapshot` 并刷新顶栏时间戳与视图数据。
   - 在 `/tickets` 保持页面打开，通过后端新建或变更工单状态后 3 秒内自动呈现；快速连续点击状态筛选按钮或在 `/calls` 快速切换会话，不应出现旧请求覆盖新内容。
3. **FE-04（`MeshGraph` 性能与直达导航）**：
   - 进入 `/fleet`，在 DevTools Performance 录屏确认动画帧内不再反复执行布局对象重建，收敛后无持续 rAF；隐藏容器或缩窄至宽度 `< 40px` 时无 rAF 空转。
   - 在浏览器 DevTools Rendering 中勾选 `prefers-reduced-motion: reduce` 刷新 `/fleet`，拓扑图应一次静态落位。
   - 点击图中工单直接进入 `/tickets/:id`；点击节点或 Worker 后顶部出现“打开详情”链接，点击或双击节点/Worker 可直达 `/nodes/:id` 或 `/workers/:id`。
4. **FE-05（状态标签、60 秒阈值、下钻链接与工单证据）**：
   - 对比 `/inbox` 与 `/nodes` 上心跳在 46–59 秒之间的在线节点，两页均判定为在线（满 60 秒后同步转心跳过期/疑似离线）。
   - 走查总览、节点抽屉、Worker、事件、信号、工单详情页面，不再出现裸英文状态（`idle`/`busy`/`dispatched`/`online`）或混搭英文字段标签（`ticket_id`/`node_id`/`detail`）。
   - 打开 `/tickets/:id` 检查 Network 无 `/internal/topology` 请求；确认交付证据卡展示 `head_sha`、`base_commit` 与 `commits`；验证总览/节点抽屉/Worker/事件/信号/工单技术表中的实体 ID 均可点击跳转。
5. **FE-06（Agent 重试、事件搜索、非 HTTPS 建单、连接器权限与交互）**：
   - 在 `/agent` 拦截 `/internal/router/chat` 返回 500 后点击 `ErrorBar`“重试”，应重发刚才那条消息且不重复追加用户气泡；成功返回带 `actions` 时界面展示动作摘要与工单链接。
   - 在 `/events` 来源框输入 `com` 时立即筛选出 `community`，且输入过程不向后端发送请求。
   - 通过非 HTTPS 地址（如局域网 `http://<ip>`）打开 `/tickets` 点击建单，不再抛出 `crypto.randomUUID is not a function`；无 `ticket.file` 权限时不显示建单按钮。
   - 使用普通成员账号直达 `#/connectors`，应看到无权限提示且 Network 无 403 请求；管理员轮换/吊销应弹出 Naive UI 暗黑确认框；已吊销连接器回调输入框与保存按钮置灰；签发/轮换后的密钥区可一键复制并手动关闭。
6. **FE-07（弹窗/抽屉/表格可访问性、减动效与移动端响应式）**：
   - 在首页与工单详情页触发多仓库派工弹窗，确认打开后焦点自动落入首个仓库按钮，按 `Escape` 或点击遮罩均可关闭，Tab 切换可见清晰焦点框。
   - 在 `/nodes` 打开节点详情抽屉，确认焦点移入关闭按钮且关闭后焦点回到原节点卡片。
   - 在 `/events` 仅使用 Tab + Enter/Space 可打开 Thread 抽屉。
   - 模拟 `prefers-reduced-motion: reduce` 时，顶栏连接点、启动指示点、时钟与编队/拓扑图无持续循环动画。
   - 将视口调至 375px 宽，浏览首页、工单、事件、节点页，确认无页面级横向溢出、事件表格可在容器内横向滚动且四角 `.hud-corner` 已隐藏。

---

## 3. 构建验证输出（`npm ci` 与 `npm run build`）

说明：在 `services/console` 下执行 `npm ci` 随后执行 `npm run build`（`vue-tsc --noEmit && vite build`），完整标准输出共计 24 行（其中 `npm run build` 完整输出共 19 行，全部原样附下，退出码均为 `0`）：

```text
$ npm --prefix services/console ci

added 115 packages in 30s

25 packages are looking for funding
  run `npm fund` for details

$ npm --prefix services/console run build

> skein-console@0.1.0 build
> vue-tsc --noEmit && vite build

vite v8.3.8 building client environment for production...
transforming...
✓ 2749 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.41 kB │ gzip:   0.29 kB
dist/assets/index-Be6ivxPV.css   83.50 kB │ gzip:  14.75 kB
dist/assets/index-D-5U7fFr.js   547.78 kB │ gzip: 169.03 kB

[plugin builtin:vite-reporter] 
(!) Some chunks are larger than 500 kB after minification. Consider:
- Using dynamic import() to code-split the application
- Use build.rolldownOptions.output.codeSplitting to improve chunking: https://rolldown.rs/reference/OutputOptions.codeSplitting
- Adjust chunk size limit for this warning via build.chunkSizeWarningLimit.
✓ built in 1.46s
```

---

## 4. 遗留项与风险

1. **跳过项 `FE-03`（`HomeView.vue` 拆分与 `FormationMap` 边界修正）**：
   - `HomeView.vue` 仍超过 2,000 行，首屏仍有重复的页头实时指示器与计数复读，`FlowRibbon` 的“待验收/已验收”尚未带 `?status=` 参数；`FormationMap.vue` 在 0 节点时仍无空翼文字且左上角异常框仍为固定 `width="88"`（异常数 `>= 10` 时可能超出）。待下轮配齐真实浏览器走查后一并拆分调整。
2. **跳过项 `FE-08`（死代码清理、API 类型与公共时间/派工工具抽离）**：
   - `PlaceholderView.vue`、`ControlEvent`、`runningTickets`、`ensureFresh`、`fetchVerifications` 以及多文件重复的时间格式化与派工请求封装尚未清理；`api.ts` 中 `request()` 仍对 `GET` 请求附带 `Content-Type: application/json`。
3. **验证环境边界风险**：
   - 本次完成了静态代码核验、`npm ci`、`vue-tsc --noEmit` 严格类型检查与 `vite build` 生产打包，但未在运行态后端与真实浏览器中执行端到端交互和 375px 移动端视觉截屏；建议合入前在开发服务器中按第 2 节验收清单做一次手工烟测，尤其是 `EventsView` 在超过 200 条历史触发时的前端来源筛选行为、`TicketsView` 在超过 100 张工单时的状态筛选同步，以及 `MeshGraph` 在多节点高密度下的静态收敛位置。
4. **单包体积提示**：
   - 既有打包产物 `dist/assets/index-D-5U7fFr.js` 为 `547.78 kB`（gzip `169.03 kB`），触发 Vite 500 kB 提示（来自 naive-ui 等既有依赖，本次未引入新依赖）；后续如有首屏加载诉求可按路由做懒加载拆分。
