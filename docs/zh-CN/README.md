# 中文文档

英文文档是权威版本；本目录只保留仍与当前代码一致的主题译文。中文译文可能滞后于英文版，
发现不一致时以英文版和代码为准。历史规划、交接记录与评审归档已移除。

## 主题译文

- [product.md](product.md) — 产品定位、核心闭环与三个工作面。
- [worker-runtime.md](worker-runtime.md) — Worker 在哪里运行、如何隔离。
- [sandbox.md](sandbox.md) — 可选的 systemd-run 沙箱。
- [llm-trace.md](llm-trace.md) — 模型调用留痕。
- [deploy-case-study.md](deploy-case-study.md) — 部署案例（指向英文示例）。

## 英文权威文档

- [../../README.md](../../README.md) — 项目入口
- [../README.md](../README.md) — 文档总目录
- [../architecture.md](../architecture.md) — 架构与边界
- [../control-plane.md](../control-plane.md) — 模块、路由、数据表
- [../status.md](../status.md) — 能力状态矩阵
- [../configuration.md](../configuration.md) — 全部环境变量
- [../authentication.md](../authentication.md) — 外部鉴权与权限矩阵
- [../connectors.md](../connectors.md) — 连接器与公共 API
- [../concepts.md](../concepts.md) — 核心概念
- [../quickstart.md](../quickstart.md) — 快速开始
- [../extending.md](../extending.md) — 扩展点
- [../release-workflow.md](../release-workflow.md) — 发布流程
- [../implementation-plan.md](../implementation-plan.md) — 工程计划
- [../../ROADMAP.md](../../ROADMAP.md) — 公开路线图

## 约定

- 新增或修改功能文档先改英文版；中文译文只在明确维护时同步。
- 产品名保持英文：Skein、Worker、Ticket、Node、Thread、Trigger、Dispatch、Receipt、Router。
- 接口错误码、环境变量名、路径保持原文。
- 文档中不写真实主机、域名、端口、账号等部署信息。
