# 控制台

> **历史译文（已归档）**：本页描述开源前的实现，可能与当前代码不一致。
> 权威英文文档见 [console.md](../console.md)，当前架构图见
> [architecture-map.html](../architecture-map.html)。

> Vue 3 + naive-ui；`services/console/dist` 由控制面挂在 `/console/`。

## 一、页面

一级导航：今日、Agent（仅管理员）、工单、运行。工作面定义见 [product.md](product.md)。

| 路由 | 页面 | 数据来源 | 能做什么 |
| --- | --- | --- | --- |
| `/inbox`（`/today` 重定向到此） | 今日 | `/internal/stream` | 编队图（两翼是节点，阵眼是人审验收闸）、此刻阵况、计数、待验收/待派/卡住、阵中动态、节点健康与验收账本 |
| `/agent` | Agent | `/internal/router/chat` | 管理员用自然语言查/操作 |
| `/tickets`、`/tickets/:id` | 工单 | `/internal/tickets`、`/internal/tickets/{id}` | 列表；建单；工单页负责派工、取消、验收，并展示交付证据、来源消息、执行与验证 |
| `/fleet` | 运行 · 总览 | `/internal/topology` | 力导网（节点 / 工单 / 会话）+ 最近派工 |
| `/nodes`、`/nodes/:id` | 运行 · 节点 | `/internal/nodes` | 在线状态、平台、容量、最后心跳 |
| `/workers`、`/workers/:id` | 运行 · Worker | `/internal/sessions` | 会话列表；transcript 时间线 |
| `/events` | 运行 · 事件 | `/internal/events` | 实时流 + 准入判定 + 按线索聚合 |
| `/calls` | 运行 · 会话 | `/internal/llm/sessions`、`/internal/llm/calls` | 每次模型调用：输入/输出/tokens/耗时 |
| `/signals` | 运行 · 信号 | `/internal/signals` | 派单超时、作业失败、节点离线 |
| `/about` | 说明 | — | 产品自述与闭环图 |

几个交互上的约定：

- **交付证据**（工单页）绑定当前候选，显示检查命令、退出码、日志尾、提交、分支、是否推送
  和目标分支。验证标记为「节点上报，控制面未复核」；没有一次通过的检查时，验收按钮不可用。
  后续修改会生成新候选，旧候选被替换；修改进行中工单为「正在修改」，不能验收，但仍可驳回
  上一版。分支未推送就直说没有 PR，不存在共享测试环境。
- **最近派工**（运行总览）列出时间、工单、平台、节点、状态与说明，失败的行整行高亮——
  派单失败必须一眼能看到原因。
- **派单在多个在线目标之间让你选**；`repo_target_required`、`no_node`、
  `already_dispatched`、`node_not_connected` 都会明确显示，不会静默失败。
- **验收是人的决定。** 机器令牌不能通过或驳回，系统也不会自动合入。
- `/workers/:id`、`/tickets/:id` 支持深链，直接打开某个对象。

## 二、实时推送

`GET /internal/stream` 每 2 秒算一次快照（summary / signals / 最近 100 张工单 / topology / 最近 20 条事件），
和上一帧比对：变了发 `event: snapshot`，没变就每 15 秒发一次 `event: ping`。

- 客户端用 `fetch` 读流，不用 `EventSource`——后者带不上身份 Cookie 和中断信号。
- 断线按 1s → 2s → … → 15s 退避重连；401 清掉连接回到落地页。
- 顶栏的状态就是这条连接：连上显示「实时」，断开显示「轮询」，此时各页按 10–15 秒轮询。
- 每次连接都会先收到一帧完整快照，所以刷新页面不依赖 REST 首屏。

## 三、登录

控制台**没有登录表单**。它向 `/api/session` 询问部署方配置的身份提供方和外部地址：

| 响应 | 落地页显示 |
| --- | --- |
| `{"provider": "http", "login_url": "…"}` | 跳转部署方登录页的按钮 |
| `{"provider": "headers"}` 且没有登录地址 | 「登录由部署方的网关处理」 |
| `{"provider": ""}` | 「尚未配置登录鉴权」 |
| 503 | 保留上次身份并显示降级提示 |

外部登录种下 Cookie 后，刷新控制台即可拿到身份。`POST /api/session/logout` 会在提供方
支持时吊销上游会话。详见 [authentication.md](../authentication.md)。

## 四、技术选型

| 项 | 选择 | 说明 |
| --- | --- | --- |
| 框架 | Vue 3 + Vite + TypeScript | 构建时 `vue-tsc` 做类型检查 |
| 组件库 | naive-ui | |
| 状态 | Pinia | |
| 图 | 自绘力导（`MeshGraph.vue`） | 数据装配层与绘制分离，换图库时只动绘制 |
| 实时 | SSE + 轮询回退 | 见第二节 |

## 五、视觉与动效

**企业级中后台（对标 Ant Design / Arco）**：冷中性灰画布、白卡片、单一蓝色主色、全无衬线
字体（Noto Sans SC / 雅黑 UI 栈），等宽只留给标识与时间戳。外壳是 Codex 式左侧边栏：品牌、
「新建会话」、主导航、最近的 Router 会话列表（每个 `/agent/<session>` 是真实可回访的会话）、
运行分组，底部是连接状态与用户。没有顶栏、没有霓虹、没有装饰性衬线。

**首页保留唯一的展示中心：雁阵编队图。** 节点停在两翼，待验收围着阵眼的人审闸，在途派工画
成飞向阵眼的虚线；每个标记都对应真实的节点、Worker、工单或派工，没有数据就保持空翼并写明
原因。

- 通道里的每一张工单都对应真实的待派、待验收、正在修改或卡住对象；空通道说明缺什么，不塞演示数据。
- 所有循环动画尊重 `prefers-reduced-motion: reduce`。
- 中文优先；原始 ID 只在排障时出现。

## 六、构建与冒烟

```bash
cd services/console && npm ci && npm run build     # 产物 dist/；控制面启动时挂载
node deploy/scripts/console-smoke.mjs               # 冒烟（需要控制面已在运行）
```

源码在 `services/console/src/`。品牌文案（「雁阵」「Worker」）直接写在组件里；
登录相关的提示按后端返回的错误码显示，不假定是哪一家 SSO。
