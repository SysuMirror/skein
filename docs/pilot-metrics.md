# 试点只读指标

`GET /internal/metrics/pilot` 把已经落库的工单、触发、故障和恢复记录收成一组只读计数。它不改任何状态，也不下结论。样本不够时响应里会标明，比例只供观察。

口径与 `services/control/src/skein/metrics.py` 里 `pilot_snapshot` 的 docstring 一致。

## 路由与开关

| 项 | 值 |
| --- | --- |
| 方法与路径 | `GET /internal/metrics/pilot` |
| 权限 | `read`（`require(access.READ)`）。member 可读；没有凭证是 401 |
| 配置 | `SKEIN_PILOT_METRICS`，布尔，默认 `0` |
| 关闭时 | 路由不注册，已登录的请求得到 404 |
| 打开时 | `1` / `true` / `yes` 注册这条路由 |

进程从环境读这个键（`config.py`），再在装配时传给 `create_app(pilot_metrics_enabled=...)`。默认关闭，和没加这条路由时的行为一样。说明见 [configuration.md](configuration.md)。

响应里的 `small_sample_threshold` 固定为 20。

## 各指标口径

`samples` 是六张表的总行数：`tickets`、`triggers`、`incidents`、`recovery_actions`、`external_prs`、`pr_reviews`。

`feedback_to_progress` 看「带反馈来源的工单里，有多少到达过 review / revising / done」。

- 分母：工单所在 thread 上，至少有一条 `triggers.source` 属于 `forum`、`community`、`console`。按工单计一次，同一工单上多条触发不重复计数。
- 分子：分母中的工单，满足下面任意一条就算到达过：`tickets.status` 现在是 `review`、`revising` 或 `done`；`audit` 里有该工单的 `action = 'review'`；该工单有 `dispatches.state = 'done'` 的派工。后两条用来近似「现在或曾经」。
- `ratio` = 分子 / 分母，保留 4 位小数。分母为 0 时是 `null`。
- `small_sample`：分母小于 20 时为 `true`。

`channel_switches` 看同一 thread 上触发来源是否换过。`triggers.source` 去重后不少于 2 的 thread 个数记在 `threads_with_multiple_sources`。`examples` 最多 5 条，按 `thread_id` 升序，每条是 `{thread_id, sources}`，`sources` 按字母排序。

`ambiguous_merges` 是 `incident_events.kind = 'ambiguous'` 的行数。故障归并时，同一个外部 id 已经属于该服务另一条活跃故障，就会在两侧写下这种事件。

`recovery_escalations` 是 `recovery_actions.state = 'escalated'` 的行数。

`reopened_incidents` 是「同一 `(service_id, environment, fingerprint)` 出现过至少两个 incident」的组合数。`fingerprint` 为空的行不参与。三条 incident 仍算一个组合。这不是把某一条 incident 从终态改回 open。

`impact_to_probe` 只收集同时满足三点的 incident：`state = 'recovered'`、`recovered_at` 非空、至少有一条 `incident_id` 相同的 `recovery_actions`。每条 incident 一个时长，秒，`recovered_at - opened_at`。多条恢复动作不把同一条 incident 算多次。

- `n`：样本条数。`n = 0` 时 `median_s` 和 `max_s` 都是 `null`。
- `median_s`：奇数取中间值；偶数取正中两个值的平均。
- `max_s`：样本里的最大时长。
- `n` 小于 20 时，这个对象额外带 `"small_sample": true`（包含 `n = 0`）。达到 20 则不加这个字段。

## 局限

这些数描述库里已经发生的事，不是试点结论。

- 分母或时长样本小于 20 时，响应会标 `small_sample`。不要把这个比例或中位数当成放行依据。
- `ratio` 只是观察值。它不衡量修复质量，也不该被当成要优化的目标。
- 「到达过 review / revising / done」是近似。当前状态能直接看到；更早的 review 只靠 `audit.action = 'review'`；更早的完成只靠存在 `state = 'done'` 的派工。没有审计行、也没有完成派工的旧状态不会被算进分子。派工完成也不等于工单状态已经是 `done`。
- `impact_to_probe` 用的是 `recovered_at - opened_at`，不是某一次探测请求自己的耗时。没有恢复动作、没有 `recovered_at`、或状态不是 `recovered` 的故障不进入样本。
- `reopened_incidents` 数的是指纹组合，不是「这条故障被重新打开」的状态迁移。空指纹永远不算。
- `channel_switches` 数的是同一 thread 上不同的 `triggers.source`，不是某个人在界面上点了另一个入口。
- `ambiguous_merges` 是事件行数。一次归并歧义会写下事件，重复计数的是事件，不是「有歧义的故障个数」。

## 示例

库是空的时候（`n = 0` 仍小于阈值，所以时长对象带 `small_sample`）：

```json
{
  "samples": {
    "tickets": 0,
    "triggers": 0,
    "incidents": 0,
    "recovery_actions": 0,
    "external_prs": 0,
    "pr_reviews": 0
  },
  "feedback_to_progress": {
    "numerator": 0,
    "denominator": 0,
    "ratio": null,
    "small_sample": true
  },
  "channel_switches": {"threads_with_multiple_sources": 0, "examples": []},
  "ambiguous_merges": 0,
  "recovery_escalations": 0,
  "reopened_incidents": 0,
  "impact_to_probe": {"n": 0, "median_s": null, "max_s": null, "small_sample": true},
  "small_sample_threshold": 20
}
```

有数据时，比例保留 4 位小数。例如分子 5、分母 9，`ratio` 为 `0.5556`，并且因为 9 小于 20，`small_sample` 仍为 `true`。四条时长 100、200、500、600 秒时，`n` 为 4，`median_s` 为 350（(200 + 500) / 2），`max_s` 为 600，同样带 `small_sample: true`。

实现与测试：`services/control/src/skein/metrics.py`，`services/control/tests/test_metrics.py`。能力表上的一行见 [status.md](status.md)。
