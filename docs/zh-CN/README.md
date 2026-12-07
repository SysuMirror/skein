# 中文文档

英文文档仍是权威版本；但下面标为“当前”的中文文档与当前代码同步维护，优先用于
理解系统。标为“历史译文”的是开源前翻译，可能落后于英文版，仅作参考。

## 1. 先读这些（当前）

按这个顺序读，能建立完整心智模型：

1. [系统全流程与架构-20261203.md](系统全流程与架构-20261203.md) — 当前实现的白话全景：三层架构、六个核心对象、一次交付的完整路径、失败恢复与当前边界。
2. [architecture-mvp-20261203.zh-CN.md](architecture-mvp-20261203.zh-CN.md) — MVP 评估：已达成什么、真实试点的放行条件、Super-agent MVP 的三个架构改进、下一版演示验收。
3. [迭代计划-20261203.md](迭代计划-20261203.md) — 后续迭代的具体顺序、验收标准与交付物。
4. [roadmap-20261202.zh-CN.md](roadmap-20261202.zh-CN.md) — 长期路线：0.1.x 硬化 → 0.2 连续主干 → 0.3 可验证交付与多仓 → 0.4 规模化。
5. [architecture-final.zh-CN.md](architecture-final.zh-CN.md) — 目标架构，不是当前实现；用于理解演进方向。
6. [../status.md](../status.md) — 能力状态权威表（英文），Implemented / Prototype / Roadmap 以它为准。

## 2. 交接与评审

- [handoff-20261202.zh-CN.md](handoff-20261202.zh-CN.md) — 首轮 0.1.x 交付：A → B、在途重放、验证与验收、下一步。
- [handoff-20261202-iteration2.zh-CN.md](handoff-20261202-iteration2.zh-CN.md) — 第二轮至第八轮：控制台合并、两类崩溃恢复、安全硬化、准入策略、持久化 outbox、Router 决策、真实中断演练、MVP 放行条件。
- [super-agent-mvp-change-plan-20261207.zh-CN.md](super-agent-mvp-change-plan-20261207.zh-CN.md) — Super-agent MVP 变更计划（WP-0…WP-11、数据模型、接口/配置/权限），当前迭代的执行依据。
- [handoff-20261207.zh-CN.md](handoff-20261207.zh-CN.md) — 第三轮（Super-agent P0 评审修复与 WP-1）：v5/v6 迁移、单写者订阅、e2e 与试点交付、下一步 WP-2。
- [plan-workflow-20261207/](plan-workflow-20261207/README.md) — 上述计划的规划、核对与评审过程归档（描述写作时的基线，仅供追溯）。
- [../reviews/2026-12-02-super-agent-review.zh-CN.md](../reviews/2026-12-02-super-agent-review.zh-CN.md) — 对照《Super-agent 设计探索》的深度评审与评分。
- [../reviews/2026-12-02-frontend-backlog.zh-CN.md](../reviews/2026-12-02-frontend-backlog.zh-CN.md)
- [../reviews/2026-12-02-frontend-changes.zh-CN.md](../reviews/2026-12-02-frontend-changes.zh-CN.md)

## 3. 主题文档

### 当前实现相关

- [control-plane.md](control-plane.md) — 模块、路由、数据表（旧译文，路由与模块已有更新，读前先对照代码）。
- [console.md](console.md) — 控制台页面与实时数据（旧译文，登录方式与页面已变化）。
- [deployment.md](deployment.md) — 安装、升级、备份与自检（旧译文；备份章节已按当前脚本更新）。
- [worker-runtime.md](worker-runtime.md) — Worker 在哪里运行、如何隔离。
- [sandbox.md](sandbox.md) — 可选的 systemd-run 沙箱。
- [product.md](product.md) — 产品定位与工作界面。
- [llm-trace.md](llm-trace.md) — 模型调用留痕。
- [deploy-case-study.md](deploy-case-study.md) — 部署案例。

### 历史参考

- [architecture.md](architecture.md) — 开源前架构译文。
- [permission-model.md](permission-model.md) — 已被英文版 authentication.md 取代。

## 4. 尚未翻译的英文权威文档

- [quickstart.md](../quickstart.md)
- [authentication.md](../authentication.md)
- [configuration.md](../configuration.md)
- [connectors.md](../connectors.md)
- [concepts.md](../concepts.md)
- [status.md](../status.md)
- [extending.md](../extending.md)
- [release-workflow.md](../release-workflow.md)
- [implementation-plan.md](../implementation-plan.md)
- [../ROADMAP.md](../../ROADMAP.md)

## 5. 约定

- 新增或修改功能文档先改英文版；当前状态类中文文档（本目录第 1 节）随代码同步更新。
- 产品名保持英文：Skein、Worker、Ticket、Node、Thread、Trigger、Dispatch、Receipt。
- 接口错误码、环境变量名、路径保持原文。
- 用户可见文案不写主机、pod、端口、路径等内部家底，也不写内部流程说明。
