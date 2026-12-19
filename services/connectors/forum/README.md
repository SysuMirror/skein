# 论坛 Connector（示例）

独立进程。它轮询论坛新帖，通过公开 API 提交 trigger；收到控制面的 `thread.reply` 回调后，把回复贴回原来的讨论。进程不打开控制面数据库，也不持有仓库凭证。

论坛只是来源之一。`source` 固定为 `forum`。`source=github` 由签名 webhook 保留，公开 API 会拒绝。

契约见 [连接器文档](../../../docs/connectors.md)。签名算法与 `services/control/src/skein/notify.py` 的 `sign` / `verify` 相同，时间戳容差 300 秒。

## 架构

```text
论坛 API                              本进程                              控制面
forum.example.com                     forum connector                    127.0.0.1:7800

1. 轮询
   GET /posts?since=<id>&limit=50
   <--------------------------------  Poller.tick()
   {"posts": [ ... ]}
   -------------------------------->

2. 提交
                                      post_to_trigger()
                                      POST /api/v1/triggers
                                      Authorization: Bearer <key>
                                      -------------------------------------------->

                                      201 建单，记入 seen
                                      409 trigger_conflict：同一 external_id 内容冲突
                                         视为已处理，不换新 id
                                      503 steer_pending：已记录、待投递
                                         视为已处理，不换新 id 重发
                                      其他 4xx（除 429）也记入 seen，不再提交
                                      429、5xx 和网络错误保留同一个 external_id，下轮重试

3. 回调
                                      POST /callback
                                      X-Skein-Event: thread.reply
                                      X-Skein-Webhook-Signature: v1=<hex>
                                      <--------------------------------------------
                                      先验签，再解析 JSON
                                      按 delivery_id 去重（空则用 dedup_key）
                                      200；验签失败 401；坏 body 400
                                      回贴失败 500（不记 seen，控制面重试）

4. 回贴
   POST /threads/{thread_id}/replies
   {"text": "... <!-- skein-delivery:<id> -->"}
   <--------------------------------
```

回调监听 `127.0.0.1`，路径是 `/callback`。控制面和本进程在同一台机器上时，登记的 `callback_url` 用 `http://127.0.0.1:<FORUM_CALLBACK_PORT>/callback`。

## 环境变量

全部是占位。不要把真实地址或密钥写进仓库。

| 变量 | 必填 | 默认 | 含义 |
|---|---|---|---|
| `SKEIN_BASE` | 是 | | 控制面根地址，例如 `http://127.0.0.1:7800` |
| `FORUM_CONNECTOR_KEY` | 是 | | 控制台登记 connector 后发放的 key，请求头 `Authorization: Bearer …` |
| `FORUM_CALLBACK_SECRET` | 否 | 空 | 与登记时的 callback secret 相同。空则跳过验签，并打一条 warning 日志 |
| `FORUM_CALLBACK_PORT` | 否 | `7810` | 本进程回调端口，只绑定 `127.0.0.1` |
| `FORUM_API_BASE` | 是 | | 示例论坛 API 基址，例如 `https://forum.example.com/api` |
| `FORUM_POLL_SECONDS` | 否 | `30` | 轮询间隔（秒），必须大于 0 |

## 在控制台登记

1. 打开控制台的 Connectors 页。
2. 新建 connector，填写 name 和 purpose。`source` 填 `forum`。
3. `callback_url` 指向本进程，例如 `http://127.0.0.1:7810/callback`。
4. 保存后复制只显示一次的 key，写入 `FORUM_CONNECTOR_KEY`。
5. 若登记了 callback secret，把同一个值写入 `FORUM_CALLBACK_SECRET`。

## 启动

在 `services/connectors` 目录执行，使 `forum` 可以作为包导入。

PowerShell：

```powershell
$env:SKEIN_BASE = "http://127.0.0.1:7800"
$env:FORUM_CONNECTOR_KEY = "skein_ct_replace_me"
$env:FORUM_CALLBACK_SECRET = "replace-with-callback-secret"
$env:FORUM_CALLBACK_PORT = "7810"
$env:FORUM_API_BASE = "https://forum.example.com/api"
$env:FORUM_POLL_SECONDS = "30"
python -m forum.connector
```

bash：

```bash
export SKEIN_BASE=http://127.0.0.1:7800
export FORUM_CONNECTOR_KEY=skein_ct_replace_me
export FORUM_CALLBACK_SECRET=replace-with-callback-secret
export FORUM_CALLBACK_PORT=7810
export FORUM_API_BASE=https://forum.example.com/api
export FORUM_POLL_SECONDS=30
python -m forum.connector
```

`GET http://127.0.0.1:7810/callback` 返回 `{"ok": true}`，用来确认端口已经打开。

## 示例论坛 API

这是本示例假定的接口，不是某个真实论坛产品。

- `GET {FORUM_API_BASE}/posts?since=<id>&limit=50`  
  返回 `{"posts": [ ... ]}` 或一个帖子数组。帖子字段：`id`、`thread_id`、`author`、`title`、`body`、`url`，可选 `tags`、`mentions`。`since` 是上一轮处理完的帖子 id，按 id 升序返回其后的帖子。
- `POST {FORUM_API_BASE}/threads/{thread_id}/replies`  
  JSON 正文 `{"text": "..."}`。文本末尾带 `<!-- skein-delivery:<delivery_id> -->`，论坛侧重放时本进程按这个 id 丢弃。

触发体由 `post_to_trigger` 生成：`source` 为 `forum`，`external_id` 为帖子 id，`thread_key` 为讨论 id，`links` 与 `source_url` 为帖子链接，`audience` 为 `public`。`tags` 里出现 `critical`、`high`、`low` 时用作 `severity`（同时出现时 critical 优先），否则为 `normal`。正文或 `mentions` 里出现 `@skein` 时 `mentioned` 为 true。

## 回调与人话

控制面 POST 的正文是 `thread.reply`。验签串是 `v1=` 加上 HMAC-SHA256，密钥是 callback secret，消息是 `"{unix 秒}.".encode() + 原始 body`。时间戳与当前时间相差超过 300 秒则拒绝。先验签，再解析 JSON。

同一 `delivery_id` 只回贴一次。`delivery_id` 为空时用 `dedup_key`。重复投递返回 200，不再次发帖。回贴抛错返回 500，并且不把这次投递记入 seen，控制面的 outbox 会重试。

`status_note` 把事件名变成一句给读者的中文，不包含分支名、提交 SHA 或日志：

| 事件 | 说明 |
|---|---|
| `ticket.received` | 已收到，排队处理 |
| `candidate.ready` | 已有修复提案，等待审阅 |
| `pr.opened` | 已提交修复草稿 |
| `review.approved` | 已通过验收 |
| `review.changes_requested` | 需要修改 |
| `review.rejected` | 验收未通过 |

回贴正文用回调里的 `reply.text`（已含 marker 时原样贴上；没有 marker 时按 `delivery_id` 补在末尾）。进程日志里的那一句中文来自 `status_note`。
