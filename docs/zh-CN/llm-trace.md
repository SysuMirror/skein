# 模型调用留痕

> 不依赖外部观测平台；雁阵把记录存在 SQLite 里，并在控制台展示。

## 1. 存什么

SQLite 表 `llm_calls`：

| 字段 | 说明 |
| --- | --- |
| `session_id` | 调用方自定义的聊天 thread / 业务会话 ID（最多 128 字符） |
| `actor` | 调用归属者；连接器上报固定记为 `connector:<name>`，内部调用由请求体提供 |
| `source` | 调用方自定义的来源标签，例如 `ops` |
| `model` | 模型名 |
| `prompt` / `response` | 截断到 16000 字符 |
| `prompt_tokens` / `completion_tokens` | 调用方上报的用量；未知时为 0 |
| `latency_ms` | 调用耗时（毫秒） |
| `status` / `error` | `ok` / `error` 与可选错误文本 |
| `created_at` | 服务端时间 |

## 2. 谁在写

目前没有任何组件自动调用 `llm_trace.record`，记录只来自显式上报：

- **内部服务**：持有控制面主令牌的调用方可通过 `POST /internal/llm/calls`
  （`ops.ingest`）写入，自行提供 `actor`、`source` 与 `session_id`。
- **连接器**：只有配置 `SKEIN_API_TRACE=1`（默认 `0`）时才开放
  `POST /api/v1/llm/calls`。记录固定归属 `actor=connector:<name>`，请求体可带
  `source`、`session_id`、模型与用量；该路由按连接器限流。
- **Router**：模型轮次的 token 用量记录在 `router_turns`，不写入 `llm_calls`。
- **Worker**：不上报单次模型调用；token 用量出现在回执的 `tokens_used`，会话记录见
  transcript（[architecture.md](../architecture.md)）。
- **Watchdog agent**：模型调用不写入 `llm_calls`。

## 3. 接口

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| POST | `/internal/llm/calls` | `ops.ingest` | 记录一次调用 |
| GET | `/internal/llm/calls?session_id=&source=&limit=` | `read` | 调用明细；`limit` 限制在 1–500 |
| GET | `/internal/llm/sessions?limit=` | `read` | 按 `(session_id, actor, source)` 聚合：调用数、tokens、最近模型/状态 |
| POST | `/api/v1/llm/calls` | 连接器密钥 | 以连接器身份上报；`SKEIN_API_TRACE=1` 之外返回 404 |

## 4. 控制台

「运行 → 会话」（`/calls`）：

- 左边按会话列出：来源、调用数、tokens、归属者、最近时间；
- 右边是每次调用：模型、延迟、tokens、状态；展开看输入/输出。

## 5. 配置与存储

`llm_calls` 表随 schema 自动创建；`SKEIN_API_TRACE` 只控制连接器上报入口。

**`prompt` / `response` 里可能有用户原文，且目前永久保留**——在包含敏感对话的部署中启用
留痕前请注意磁盘与合规要求。自动清理与脱敏尚未实现。
