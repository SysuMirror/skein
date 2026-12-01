# 中文文档（译文）

**英文文档是权威版本**（仓库根目录的 `docs/`）。这里是它们的中文译文，可能落后于英文版：
本目录保留的是各文档翻译时的原文，之后英文版新增的内容（例如身份与访问层、助手接入、
Docker 演示）不会自动出现在这里。

## 现状

| 文档 | 状态 |
| --- | --- |
| [architecture.md](architecture.md) | 译文，对应开源前的版本；登录鉴权、助手与通知均已重写，见英文版 |
| `authentication.md` | 暂无译文；英文版见 [../authentication.md](../authentication.md) |
| `assistants.md` | 暂无译文；英文版见 [../assistants.md](../assistants.md) |
| [console.md](console.md) | 译文，对应开源前的版本；已被英文版取代，仅作历史参考（登录方式与页面均已改变） |
| `configuration.md` | 暂无译文；英文版见 [../configuration.md](../configuration.md) |
| [control-plane.md](control-plane.md) | 译文，对应开源前的版本（模块与路由已有更新） |
| [deploy-case-study.md](deploy-case-study.md) | 译文 |
| [deployment.md](deployment.md) | 译文（安装、登录鉴权与部署方式已有更新） |
| `extending.md` | 暂无译文；英文版见 [../extending.md](../extending.md) |
| [llm-trace.md](llm-trace.md) | 译文 |
| [permission-model.md](permission-model.md) | 译文（已被英文版 authentication.md 取代，仅作历史参考） |
| [product.md](product.md) | 译文 |
| `quickstart.md` | 暂无译文；英文版见 [../quickstart.md](../quickstart.md) |
| `release-workflow.md` | 暂无译文；英文版见 [../release-workflow.md](../release-workflow.md) |
| [sandbox.md](sandbox.md) | 译文 |
| [worker-runtime.md](worker-runtime.md) | 译文 |

## 约定

- 新增或修改文档先改英文版；中文译文可以随后跟上，不必与英文版逐句对应。
- 译文里使用的产品名与英文版一致（Skein、Worker、Ticket、Node），首次出现时给出中文说明。
- 接口错误码、环境变量名、路径一律保持原文。
