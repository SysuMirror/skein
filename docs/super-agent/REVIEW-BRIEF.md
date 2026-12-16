# Skein / Super Agent 评审简报

> **交接对象**：外部架构 / 产品 / Agent 系统评审者
> **日期**：2026-12-05
> **代码基线**：`develop` @ `2ea6f4e`，schema v4；本简报中的 schema v5 是提案，不是已实现
> **文档性质**：研究材料与问题清单，不是最终设计，也不是实现说明
> **目的**：把“我们为什么走到这里、用户到底在问什么、哪些结论只是提案、哪些还没有答案”完整交给下一位思考者

---

## 0. 给评审者的三句话

1. **Skein 当前是一个 Ticket 交付系统，不是 Super Agent。** 它能把事件变成工单、派给节点上的 coding agent、验证、开 draft PR、等人验收；但 Router 只是可选旁路，Session 不是一等公民，node agent 是常驻有状态宿主。
2. **目标是把中心对象从 Ticket 换成 Dialogue / Conversation / Worker**：一个 Router、多个对白、多个内部会话、多个沙箱 Worker，Ticket 保留为交付/验收单元。这个方向已经有多份 ADR 和 HTML 动画，但边界仍有争议。
3. **真正难的不是“让模型多聪明”，而是上下文工程、记忆生命周期、跨渠道披露和人的注意力分配。** 请重点挑战这几个地方，而不是只评价架构图好不好看。

### 阅读状态标记

| 标记 | 含义 |
|---|---|
| `[用户问题]` | 用户直接提出的问题/质疑 |
| `[当前实现]` | 代码在 `2ea6f4e` 上真实存在的行为 |
| `[提案]` | 我们提出的目标设计，未实现 |
| `[争议]` | 两路独立分析存在分歧，或尚未定论 |
| `[待验证]` | 需要实验/评测才能决定 |
| `[已修正]` | 早期提案后来被发现有问题并修正 |

### 给评审者的具体任务

请不要直接接受本简报的提案。建议按下面顺序输出一份**决策备忘录**：

1. 先回答第 8 节的 **P0 五问**：Router 的形态、TaskSpec 作者、出站生成、直通不变量、默认工作集。每个问题给出：你的选择、理由、失败场景、需要什么证据。
2. 再指出本简报中你认为**错误或自相矛盾**的地方，尤其是 ADR-0002/0003 和“Router 工作集”部分。
3. 然后给一个**最小垂直切片**：先做哪 3-5 个对象/接口，能在不破坏现有 Ticket 闭环的情况下验证你的判断。
4. 最后列出你认为最危险的 3 个失败模式，以及一个可量化的验证指标。
5. 可以挑战“Super Agent”这个目标本身：如果它不成立，请直接说。

---

## 1. 背景、目标与硬约束

### 1.1 项目是什么

Skein（雁阵）是一个控制面：把来自论坛、聊天、Issue、CI、监控、邮件等来源的事件，经过 connector / trigger / thread / ticket，变成 coding agent 的工单；节点上的 agent 产出分支、commit、diff、验证证据和 draft PR；最后由人验收。Skein 不 merge 代码。

代码结构：

```text
services/control       Python/FastAPI 控制面，唯一写 SQLite 的进程
services/node-agent    Node 守护进程，反向 WebSocket 拨入，跑 coding agent
services/console       Vue 3 + naive-ui 控制台，由控制面在 /console/ 托管
deploy/                Docker、systemd、pod、nginx、备份脚本
docs/                  设计/运维/中文文档；docs/super-agent/ 是本轮架构讨论
```

当前分支 `develop`，HEAD `2ea6f4e feat: gate push on independent verification and add a real-node e2e`，schema 4。

### 1.2 用户的目标

用户想把一个“废弃项目”救活成开源产品，核心是 **Super Agent**：

- 人在不同地方（控制台、GitHub、IM、学院反馈等）面对的始终是**同一个 Agent**；
- 不需要人在多个 Session 之间手动切换、记上下文；
- Agent 能主动感知环境事件，自己推进值得处理的事项；
- 最终仍然是 coding 工单：agent 改代码、提交分支、验证、开 PR，人验收；
- 系统要能接多个仓库、多个小平台，甚至这些平台之间互相耦合，作为 Super Agent 的“磨刀石”；
- 开源、部署无关、不绑定某个论坛或某个内部平台。

### 1.3 硬约束

- **不能连接真实服务器、仓库、Pod 做实验**：只能本地实验，不能影响任何线上系统。
- **服务器现场状态未知**：本轮没有连接任何服务器 / Pod / 仓库；PPT 里的服务器状态是检查清单，不是实时快照。
- **核心部署无关**：不能把真实域名、地址、凭据、内部 hostname 写进 diff。
- **开源中立**：具体来源/平台是 connector / profile，不是核心假设。
- **授权唯一入口**：权限判断只在 `skein/access.py`，路由里不复制角色判断。
- **测试离线**：外部服务必须 fake。
- **每个配置键**都要进 `.env.example` 和 `docs/configuration.md`，默认值复现旧行为。
- **不破坏现有 Ticket 闭环**：新架构可以并行落地，但不能让现有验收链路失效。

### 1.4 已经发生过的迭代（为什么会有这份简报）

- 控制台首页从“收件箱”重做为 formation deck（今日/态势/编队/流程/行动/活动）。
- 登录鉴权中间件化：移除 token/local login，改为外部 SSO（HTTP session verifier、trusted headers、`module:` 插件）。
- 候选连续性 / resume：worker 被释放后，follow-up 从当前候选 head 起新 worker；工单进入 `revising`；旧 approval 409。
- 独立验证：node 先跑 `VERIFY_COMMAND`，控制面再用 `LocalVerifier` 在 disposable worktree 复跑同一 head；push 被门控在“独立验证 + 验收门”之后；e2e 的 `fake` 模式专门验证“改弱测试”会被抓。
- 控制台“今日”首页、PPT、架构图、消息流 HTML。
- 两轮 Grok 最高思考评审、三路独立分析、ADR-0001/2/3、schema v5 提案。

但用户有一个很直接的吐槽：**“这几天更新了个寂寞啊。”** 因为上述工作大多在加固 Ticket 交付系统，而不是把 Super Agent 的 Router / Conversation / Worker 主对象真正立起来。这个判断是成立的，本简报不回避。

---

## 2. 用户提出的核心问题（按主题整理）

> 下面尽量保留用户原话的力度；括号里是我们的解读。很多问题没有最终答案，请评审者独立判断。

### A. 产品定位与开源

**A1. 这个废弃项目能不能救活成一个开源产品？**

> “这个项目是一个废弃项目 我们想重新救活一下 首先就是我们希望他能是一个开源项目 就是面向很多人开放的，所以可能得做一些调整，把一些个性化的东西都接口化。”

- 关注：概念层要抽象，不能把某个社区平台 / 学院 / 某个论坛写死。
- 关注：Super Agent 理念要作为产品叙事，而不是又一个 ticket tracker。

**A2. 我们的定位是不是“一个会接需求的 coding agent”？**

> “其实我们的项目很简单，就是一个会接需求的coding agent 无论是人工会话还是自我感知，最后都是会变成coding 工单，然后让我们的agent去进行coding，然后提交分支，依赖我们的自动部署去部署测试环境，然后再进行检验（当然，这里是不是可以优化一下，比如用一些沙箱之类的），不然全部推测试环境，我们的测试环境要爆炸了 还会影响到我们的正常的工作和修改 我们的感知域前面做的很乱，甚至影响到了我们的k8s的宿主机，这是不对的。”

- 关注：自动部署 + 共享测试环境会被 agent 打爆；需要沙箱 / 隔离验证。
- 关注：感知域（监控、事件源）曾经影响 K8s 宿主机，说明执行边界必须收窄。

**A3. 我们和 Super Agent 的距离到底在哪？**

> “让我们的grok开最高思考锐评一下我们当前的项目距离一个生产级别的super agent还有哪些差距。”

后续 Grok / 三路分析的共识：当前是 ticket-delivery 系统；Router 不是持续序列点；Worker 与节点生命周期绑死；没有真正的 Conversation / Context Bundle / memory lifecycle。

### B. Router / Session / Worker 架构

**B1. node agent 到底是什么？**

> “node agent的作用是什么，我没看懂。”
>
> “所以他不是驻场runner啊，他应该是一个在沙箱里的worker啊。”

- 早期回答把 node agent 说成“驻场 runner”，用户立刻指出这不对。
- 更准确的拆法：node agent 是 **Execution Host / sandbox host**；Worker 是沙箱里的逻辑执行；Claude Code 是 Agent Runtime；Conversation 是持久上下文。
- 争议：node agent 是否还需要存在？如果 Worker 直接跑在 K8s Job / 沙箱里，node agent 可以退化成可选宿主。

**B2. 为什么 node agent 部署在对方服务器 / Pod 里感觉没用？**

> “但是我们似乎把node agent部署在对方服务器上没啥用吧，他就是个pod，重启了我们的node agent还没了，而且我们的服务器还是走的自动部署。”

- 关键问题：如果 Pod 文件系统是临时的，worktree/HOME/outbox 都会丢；未 commit 的工作直接丢失。
- 关键问题：业务应用的 auto-deploy 会把 node agent 一起滚动重启；node agent 不应和业务 Pod 共用生命周期。
- 关键问题：如果目标服务器只允许短生命周期进程，node agent 模型不适用；应使用自己的稳定 runner 或云端沙箱。

**B3. 我们是不是把 Router 做成转发器了？**

> “相当于我们的router层是个转发嘛吗，为什么GitHub的pr直接跳过了router层？检测到这个pr不也得router加工一下过去？”

- 这是用户最尖锐的问题之一。
- 目标答案：Router 不是转发器；直通跳过的是**语义路由模型调用**，不是 ingress/权限/审计；路由决定在订阅建立时已经做过；评论是证据，不是新的路由信息。
- 但如果 Router 只是把消息丢给 Conversation，它确实退化成转发器；必须有绑定、受众、TaskIntent、披露、升级。

**B4. Session 和 Worker 到底是什么关系？**

> “router层下面有多个会话，会话下面有多个worker。”
>
> “会话和真正干活的worker我觉得其实是分开的，哎你自己看看他们是怎么解决的吧。”

- 论文的 Worker Session 同时承载上下文和执行；用户直觉把“会话”和“worker”分开。
- 我们的拆分：Dialogue（人对白）/ Conversation（任务上下文）/ Worker（一次执行）。
- 争议：Conversation 是否需要一个 Controller？Worker 是否可以在同一 Conversation 内复用？

**B5. 人的会话和 Router 的会话是什么关系？**

> “我们的人要和我们的router对话的时候，是router结合会话的记录给人去做返回，还是如何去做返回？我觉得这个其实挺奇怪的。还是说人的会话其实是对应router下面的一个会话的？”
>
> “比如人和router沟通一个事情，开一个新会话，router也会开一个新会话，但是这会话间上下文又独立，对于router来说这似乎又不太对啊。”

- 这是本简报最核心的交互悖论。
- 目标答案：人的对白是 **Dialogue**，不是内部 Conversation；Router 每轮装工作集（对白尾部 + 目录 + 全局记忆 + 原始事件）；回答时用 Response Bundle；内部 Conversation 独立是设计，不是 bug。
- 争议：Router 应该是一个常驻 Session，还是“确定性 ingress + 无状态语义 Router + 确定性披露”的一层？

**B6. 我们要怎么把人的注意力解放出来？**

> “我们想要把人给解放出来，我们的交互形式要怎么优化呢？”

- 论文说人只能同时跟进 3-5 个活跃 Session。
- 目标：不再让用户管理 Session，而是管理“待决策/待验收”的收件箱 + 一个连续前台 + 案件卷宗。
- 争议：一条前台 vs 多个案件房间；任务卡 vs 聊天；默认展开 trace 还是隐藏。

**B7. Router 是同一个人的“大脑”，但它知道对谁说什么吗？**

> “我觉得这个挺像模拟人啊，一个人可能会接多个工作，同时处理多个事情。router就是这个人的大脑，无论是哪个用户还是同一个用户在哪个地方和这个router说话，这个router都是同一个人。只不过这个router知道什么话该和什么人说，什么信息能输出什么信息不能输出。这个其实挺重要的。”

- 这是“同一 Agent”与“披露策略”的核心：一个身份、一套全局目录，但不同渠道/受众的可见性不同。
- 目标：Router 负责受众/披露；Worker 不直接对外说话；Public GitHub 与私有 Console 不共享原文。
- 争议：一个 Router 实例服务多人，还是按用户/团队分片；全局记忆如何隔离/回滚。

**B8. A+B→C 用树状组合、公共池，还是“闻讯补记录”？**

> “比如一个人他问了A问题，对应a会话，然后问了B问题，对应b会话，然后C问题如果他其实是涉及A+B的，这个又要怎么调度，这其实挺有意思的。我们是采用树状组合的方式还是采用公共池的方式，还是采用闻讯补记录的方式？”

- 目标：Conversation Graph + 显式 Context Bundle + 按需检索；不是严格树，也不是全局公共池。
- 只是问状态：`answer`，不建 C；只有持久工作才建 C。
- 目标：每条切片带 source/version/audience；A/B 不被静默改写；C 发现错误写 memory proposal。
- 争议：C 的默认权限（摘要 vs 全文）、并行 Worker 的触发条件、`related_to` 是否自动 inline。

**B9. 工单制度要不要保留？**

> “然后我们的工单制度这些其实都挺对的。”

- 方向：保留 Ticket 作为交付/验收单元；只把 Ticket 从“系统中心”降为“Conversation/Worker 的产物”。
- 不改变：候选、验证、人工验收、draft PR、Skein 不 merge。
- 争议：Ticket 是否仍然对用户可见为“工单”，还是只在案件卷宗里作为交付卡。

### C. 节点、沙箱、执行与部署

**C1. 自动部署和 node agent / Worker 是什么关系？**

> “我们的服务器还是走的自动部署。”

- 需要分清：auto-deploy 是环境动作，不是 Worker 生命周期；agent push 不应直接触发共享环境部署。
- 需要 gate：人工验收/合并后；或只部署到一次性 preview。
- 需要确认：auto-deploy 的是控制面本身（可以重启，SQLite/blobs 持久），还是目标业务应用（必须防止 agent 分支绕过验收）。

**C2. 沙箱在哪里跑？**

- 目标：每个 Worker 一个沙箱（容器/microVM/K8s Job/worktree+进程），状态在控制面，沙箱可丢弃。
- 争议：node agent 继续作为 sandbox host，还是直接使用 K8s Job/Operator；本地/远程/间歇在线设备怎么统一。

### D. 上下文、记忆、模型与交互

**D1. 每次调用 AI 都要给全量上下文吗？**

> “我可以理解，其实每一次调用ai都要给到我们的ai全量的上下文 就是我们从api调用的角度来看是这样的吧。”

- 目标答案：不是。API 无状态；每次 prompt 是 state 的投影；full context 是范畴错误。Context 需要选择、授权、版本化、预算。
- 关键：Router 工作集 vs Conversation 记忆 vs Worker Context Bundle vs Response Bundle。

**D2. 我们的机制是不是本质上很依赖上下文工程？**

> “那么我们的这个机制 其实很看重我们的上下文工程 你可以从这个角度去思考。”

- 是。上下文装配契约、记忆生命周期、来源/受众/版本，是产品的核心，不是附属。
- 关注：如何避免 summary-of-summary、过期事实、跨受众泄露、上下文污染。

**D3. 直接用 Claude 会不会太重？用 Pi 自定义会不会更好，但 Pi 可能更蠢？**

> “如果我们单纯使用我们的Claude 的话，会不会比较重 如果我们用pi然后来自定义会不会好一些，不过这又涉及到了，我们的pi可能会比较蠢，需要更大的工作量的情况了。”

- 需要先分清“模型”和“harness”：Claude Code 是强 harness；Pi Agent 是极简、model-agnostic harness；Pi 本身不是模型。
- 目标：按错误代价分档；Router 小模型 + 规则 + 校验 + 升级；Worker Claude Code；Pi 只做低风险试验。
- 争议：Router 用 Claude 是否值得；小模型在开放披露/承诺上是否可靠；Pi 的默认 bash 开放/缺少权限/缺 subagent 的工程成本。

**D4. 怎么让用户准确无感地对话，AI 又能拿到干净准确的上下文？**

> “如何让用户准确无感的对话，ai又能拿到干净而又准确的上下文，其实才是最难的事情。”

- 这是本项目的核心难题。
- 需要：Context Contract、确定性装配、原文/摘要来源、受众字段、记忆版本、负向约束、stale 检测、人工修正。

**D5. 原论文在这块处理得也不够好，你怎么看？**

> “包括原论文在这里的处理其实也有点不是很好，你可以重新回顾super agent的文章。”

- 论文强在双层、订阅直通、窗口当 cache、异步、计算/状态/环境分离。
- 弱在：上下文来源/受众/有效期、记忆生命周期/遗忘、多用户隐私、post-session UI（§8.2 自己承认）、出站披露、模型分层。

### E. 具体交互场景

**E1. 用户说“修图床”，Router 怎么回？**

> “比如，我们的用户说要修图床，对吧，他和我们的router对话，router要怎么回复他？直接说他收到了然后后台异步？用户无法看到完整的过程？”

- 目标：不是说“收到”就消失；先说明假定/理解，再做只读 recon 或计划，给任务卡、里程碑、证据；完整 trace 在卷宗里按需看。
- 争议：先问几个问题还是先猜；ack 的时机；默认展示多少过程。

**E2. 很久以前的会话 A（修图床）很老了，怎么办？**

> “如果我们很久以前有一个修图床的会话A，但是会话A的历史已经很老了，那要怎么办？归档然后凝练记忆吗？”

- 目标：active → idle → cooling → archived → sealed；归档是状态不是删除；摘要 derived，带 source；re-entry 显示 stale banner（继续/fork/新开）。
- 争议：什么时候恢复原会话，什么时候 fork，什么时候只引用摘要。

**E3. 会话 A 的方向错了，用户想要干净上下文，怎么办？**

> “又或者如过有一个会话A，但是会话A的方向是错的 然后用户不想要这个方向，想要干净的上下文，又该怎么办。”

- 目标：fork A'，暂停写订阅、取消在跑 Worker、写 memory versions、展示 kept/dropped diff、用 exclude list 组新 Bundle；旧方向写成 durable negative constraint，防止 agent 重提。
- 争议：fork vs reset vs redact/forget 的产品边界；运行中 Worker 是 steer 还是 cancel。

**E4. Router 是意图识别，还是帮人写提示词转发给 Conversation？**

> “router承担的工作是意图识别还是帮我们的人工写提示词转发给我们的conversation呢？”

- 目标：Router 做路由级意图、绑定、TaskIntent、允许的上下文范围、披露、升级；**不写 prompt**；Conversation Controller 编译最终 ExecutionTaskSpec + Bundle。
- 争议：TaskSpec 的作者是 Router 还是 Conversation/Controller（Grok 与三路分析在此有分歧）。

**E5. 人工怎么监督 Conversation？**

> “我们的人工如果要监督conversation要怎么监督呢？”

- 目标：收件箱（待决策/验收/高风险/披露例外）+ 案件卷宗（目标/规格/状态/证据）+ Memory Inspector + trace 按需 + 审批门 + steer/pause/takeover。
- 争议：监督粒度、默认展开多少、trust gradient、权限。

**E6. 人工怎么及时调整持久记忆？**

> “还有就是，我们有些会话可能处理的不是很好，因为我们是一个持久的。我们的人工怎么及时调整这个记忆，这个应该就是控制面那里做的了。”

- 目标：Memory Inspector：按 Conversation 看块、版本 diff、来源、影响哪些 Bundle；split/merge/fork/redact/forget。
- 目标：Worker 只能提交 memory candidates，不能直接钉住；人工确认后写 `memory_versions`。
- 目标：运行中的 Worker 不能热改已发出的上下文；新 Bundle 下一步生效，旧快照可审计。
- 争议：自动写入的范围、敏感内容的审批、负向约束的表示。

### F. 架构落地与文档

**F1. 你先把当前架构讲清楚，再用动画演示怎么调整。**

> “你可以先讲当前的架构，再动画演示你打算怎么调整。”

- 已交付（12-05 原型图，现已移除）：`skein-architecture-map.html`、`skein-message-flow.html`；当前维护的架构图见 [../architecture-map.html](../architecture-map.html)。
- 动画问题：用户要求看到节点移动、消失、合并，以及不同距离的信息流；后续 HTML 已经按场景/消息包/consume/reply 重做。

**F2. ADR 是什么？**

- Architecture Decision Record，架构决策记录。
- 已写 ADR-0001/0002/0003；具体见 [ADR-0001](ADR-0001-layers.md) 等。

**F3. 把问题整理成很长的 MD，交给另一个人思考。**

> “现在先这样，你回顾我们所有的问题，和你们所有的架构建议，主要还是我提出来的问题，整理成一个非常非常长的md文档，我们要把这些问题交给另一个人来思考 你一定要补充好完整的上下文。”

- 本文件即此交付物。

### G. 其他产品/过程问题（背景，不是核心架构）

这些问题在过程中出现过，放在这里是为了让评审者理解上下文：

- **登录/鉴权**：用户要求移除旧的 token/local login，改为一个外部鉴权中间件，允许接入第三方体系；于是有了 `auth_middleware.py` + `auth_providers/`（http/headers/module 插件）。
- **视觉/控制台**：用户认为登录页、雁群视觉、首页收件箱“太丑/太简陋”，要求优化；于是控制台重做为 formation deck（今日/态势/编队/流程/行动）。
- **控制台迁移**：用户要求“继续迁控制台”，把旧的页面/交互迁到新的 API 和 Router/Ticket 模型。
- **P0 修复**：用户要求“开始修 P0”；包括 dispatch/review 重设计、状态词表、深链、验收路径等。
- **无历史包袱**：用户明确“不保留任何冗余代码，任何旧版本适配，不要被历史包袱拖累”；这影响了 schema 清理和旧表删除。
- **推送/仓库**：用户问“你推送到的是哪个仓库？”、“推送到 develop 分支”；实际 remote 是 `SysuMirror/skein`，分支 `develop`。
- **PPT/服务器状态**：用户要求用 PPT 重新理解 Skein 以及服务器上的状态，因为“对这个东西已经失去掌控了”；PPT 明确区分了“代码可证明”与“服务器现场未知”，没有连接任何服务器。
- **代码仓库结构**：用户要求细讲仓库结构；已交付文字导览。
- **ADR 命名**：用户问“ADR 是什么”；已在 F2 解释。

这些问题的意义：用户不是只要一张架构图；他在试图重新建立对系统的**控制感**。控制感来自：单一路由、可核验的证据、可修正的记忆、可监督的交付，而不是更多页面。

---

## 3. 当前系统（as-is）

### 3.1 代码地图

```text
skein/
├─ README.md / README.zh-CN.md
├─ AGENTS.md / CONTRIBUTING.md
├─ Makefile / docker-compose.yml / .env.example
├─ services/
│  ├─ control/                  Python/FastAPI 控制面
│  │  ├─ src/skein/             api, access, auth, triggers, admission,
│  │  │                         store, db, channel, scheduler, router,
│  │  │                         verifier, forge, notify, ui_api, ...
│  │  ├─ tests/                 30+ pytest 文件
│  │  └─ dev.sh / pyproject.toml
│  ├─ node-agent/               Node 守护进程 + worker 运行时
│  │  ├─ node-agent.mjs         主循环
│  │  ├─ state-file/outbox/recovery/steer-inbox/verify/git-run/sandbox/...
│  │  └─ test/                  48 个 node:test
│  └─ console/                  Vue 3 + Vite + naive-ui
├─ deploy/                      docker / pod / systemd / nginx / scripts / dev
├─ docs/                        architecture / control-plane / worker-runtime / ...
│  └─ super-agent/              本轮架构提案 + ADR
├─ examples/
├─ .github/
└─ .claude/launch.json
```

关键文件（只列本轮讨论涉及的）：

| 路径 | 作用 |
|---|---|
| `services/control/src/skein/triggers.py` | 唯一 ingest 路径：幂等、Thread、admission、Ticket/direct-through |
| `services/control/src/skein/admission.py` | 程序层准入策略（ignore/record/process） |
| `services/control/src/skein/store.py` | Ticket 状态守卫、候选、review evidence、apply_review |
| `services/control/src/skein/channel.py` | 节点 WebSocket、dispatch/resume、result、candidate、verification、PR、steer/release |
| `services/control/src/skein/scheduler.py` | 节点注册、repo target、容量、dispatch 状态 |
| `services/control/src/skein/router.py` | 当前可选 Router：chat + rules/model proactive tick |
| `services/control/src/skein/verifier.py` | LocalVerifier：disposable worktree 独立复验 |
| `services/control/src/skein/forge.py` | GitHub draft PR（不 merge） |
| `services/control/src/skein/notify.py` | connector 回调 outbox |
| `services/control/src/skein/ui_api.py` | 控制台读模型、SSE、ticket detail |
| `services/control/src/skein/api.py` | FastAPI 组装根、路由、后台循环 |
| `services/control/src/skein/access.py` | 唯一权限矩阵 |
| `services/control/src/skein/db.py` | schema、WAL、write/read 连接、审计 |
| `services/node-agent/node-agent.mjs` | 节点主循环、worker 生命周期、Claude Code 调用 |
| `services/node-agent/outbox.mjs` / `recovery.mjs` / `steer-inbox.mjs` | 结果补发、恢复、follow-up |
| `services/node-agent/verify.mjs` / `sandbox.mjs` / `worker-env.mjs` | 验证、systemd-run、allowlist |
| `services/console/src/live.ts` | SSE + polling fallback |
| `services/console/src/views/TicketDetailView.vue` | candidate-bound review、409 处理 |
| `docs/super-agent/ADR-0003-schema.md` | v5 表定义与迁移 |

### 3.2 当前请求链

```text
Connector
  → POST /api/v1/triggers
  → triggers.ingest: (source, external_id) 去重 / Thread / admission
  → Ticket(staged)
  → 人工或 Router dispatch
  → ChannelHub.dispatch_ticket
  → node worker.create + worktree/HOME
  → dispatch → Claude Code → commit → push?
  → VERIFY_COMMAND
  → result
  → control: dispatch done + node verification + candidate + ticket(review)
  → control verification (SKEIN_VERIFIER=local)
  → Human review
  → done / rejected
  → connector callback outbox
```

### 3.3 Ticket 状态

```text
staged → assigned → running → review → done / rejected
                         ↘ revising → review
```

- 失败结果：有候选回 `review`，无候选回 `staged`；没有 `failed` Ticket 终态。
- 终态不会被迟到 result 复活；`transition_ticket` 有状态守卫。
- `candidates` 每个 Ticket 最多一个 `ready`；旧候选 `superseded`，不删除。
- 验收绑定 candidate/dispatch/head；旧值 409 `review_changed` / `followup_pending`。

### 3.4 候选连续性（已实现）

- `590dbc6 feat(control): resume follow-ups from the current candidate`。
- Worker 被释放后，follow-up 触发 `resume` 派工；新 worker checkout 当前候选 head；Ticket `revising`；旧 approval 409。
- `ticket.candidate` outbox 事件；node `createWorker` 支持 `resume`。
- 这为 Conversation / Worker 的持久性提供了基础原语，但仍绑在 Ticket 上。

### 3.5 独立验证（已实现）

- `2ea6f4e feat: gate push on independent verification and add a real-node e2e`。
- Node `VERIFY_COMMAND` 写 `verifications`；控制面 `LocalVerifier` 在 disposable worktree 复跑 `SKEIN_VERIFIER_COMMAND`，写 `control_verifications`。
- 控制面验证是 honesty check，不是 sandbox；只对可信仓库启用。
- 节点注册 `PUSH_BRANCH=1` 必须同时有 verifier + review gate，否则拒绝。
- e2e `E2E_MODE=fix` / `fake`；fake 故意改弱测试，必须被控制面独立验证抓住。
- 这是“让自主执行可信”的底座，不是 Super Agent 本身。

### 3.6 Router 当前实现

- `router.py` 是可选模块：`off / rules / model`。
- `rules`：恰好一个 repo target 在线时，自动派发 staged Ticket。
- `model`：chat + throttled proactive tick；可 `create_ticket / dispatch / cancel / inspect`；控制面重新校验。
- 不在所有消息主路径；没有 Conversation / Dialogue 概念；`router_sessions` 只是聊天摘要，不是任务上下文。

### 3.7 node agent 当前实现

- 长驻、有状态：`node-state.json`、`pending-frames.json`、transcript queue。
- 每 dispatch 一个 worktree + HOME；worker 在本地跑 Claude Code。
- 有 outbox / ack / recovery / steer / verify / optional systemd-run sandbox。
- 默认隔离是节点/容器边界；per-worker sandbox 是 opt-in。
- 这正是用户质疑的“驻场 runner”形态：它把 Host、Worker 运行时和会话状态混在一起。

### 3.8 控制台当前实现

- Vue 3 + Vite + naive-ui；Home（formation deck）、Tickets、Agent、Nodes、Workers、Fleet、Events、Calls、Signals、Connectors、About。
- SSE `/internal/stream` + `/internal/snapshot` polling fallback；外部 Cookie 鉴权，前端不保存 token。
- 首页是“今日/态势/编队/流程/行动/活动”，不是 session 列表。
- Ticket detail 冻结 candidate/dispatch/head；`review_changed` 409；revising 不允许 approve。

### 3.9 测试 / CI

- Control：30+ pytest 文件，离线；`test_channel.py` ~45 tests，`test_api.py` 32，`test_candidate_continuity.py`，`test_e2e_real_node.py`。
- Node：48 个 `node:test`，覆盖 outbox/state/recovery/steer/worker-env/sandbox/git/verify/transcript。
- Console：`vue-tsc + vite build`；没有单元测试；`console-smoke.mjs` 冒烟。
- CI：control（3.10/3.13）、e2e、node-agent、console、docs links。
- `docs/status.md` 是实现状态的权威；`docs/architecture.md` 是架构契约。

### 3.10 当前限制

- GitHub 只通过 `forge.py` 开 draft PR；issue/PR 评论还不是输入事件（Roadmap）。
- 学院反馈没有 channel；只能另写 connector。
- Router 不是全局序列点；没有 Conversation 对象。
- `subscriptions` 只服务 ticket follow-up/steer，不是通用 Thread 订阅。
- `workers` 是节点执行记录，不是逻辑 Worker Session。
- 没有 Context Bundle / Response Bundle / memory versions / negative constraints / retention。
- `conversation_messages` / `router_sessions` 等目标表尚未实现（schema v5 是提案）。

---

## 4. 目标模型（to-be proposal）

> 以下是提案，不是已实现。请评审者重点挑战“边界”和“默认行为”。

### 4.1 五个层

```text
0  Channel / Dialogue      Console、GitHub、学院反馈、未来 IM/邮件
1  Router                  确定性 ingress/序点 + 无状态语义判断 + 确定性披露
2  Conversation            持久任务上下文（案件卷宗）
3  Worker                  沙箱里的 Claude Code，一次执行
4  Delivery                Ticket → Verification → Human → Draft PR / Auto-deploy
    State                   Control DB / blobs / audit
```

### 4.2 对象定义

| 对象 | 是什么 | 不做什么 |
|---|---|---|
| **Channel** | 消息面适配器：Console、GitHub、反馈、IM/邮件 | 不做路由、不保存会话、不执行业务 |
| **Dialogue** | 某个人在某渠道与 Router 的连续对白；存原话、焦点、最近尾部 | 不是任务上下文；不是内部 Conversation |
| **Router** | 策略层：ingress/序点、意图、绑定、TaskIntent、上下文范围、披露、升级 | 不写 Worker prompt、不读所有正文、不直接改代码、不做最终 TaskSpec |
| **Conversation** | 案件卷宗：消息、决策、约束、开放问题、Thread 订阅、产物、Worker、记忆 | 不直接对用户说话；不拥有沙箱 |
| **Conversation Controller** | 控制面协调：组装 Bundle、TaskSpec、Worker 生命周期、memory commit、通知 Router | 不是用户可见 Agent；不替代 Router 的对外回复 |
| **Worker** | 一次逻辑执行：Conversation + TaskSpec + Context Bundle + Sandbox + Agent Runtime + 预算 | 不保存长期记忆；不直接对外发言 |
| **Sandbox** | 容器 / microVM / K8s Job / worktree+进程 | 不保存会话 |
| **Execution Host** | node agent / K8s operator / runner：创建/回收 Sandbox、启动 Claude Code | 不是 Worker；不保存会话 |
| **Agent Runtime** | 沙箱里的 Claude Code（或其他 coding agent） | 不拥有跨任务记忆 |
| **Ticket** | 交付/验收单元：候选、验证、review、draft PR、auto-deploy | 不是 Router 记忆；不是 Conversation 替代品 |

### 4.3 Router 层：确定性 ingress + 语义 Router + egress

**Ingress / Sequencer（确定性代码，每个事件必过）**

- 幂等键、actor、audience、thread_key；
- 权限、admission、订阅匹配、排序、预算、审计；
- 单写者订阅检查；
- 观察索引（事件 id、thread、conversation、类型，不含正文）；
- 决定 direct-through 还是交给语义 Router。

**Semantic Router（小模型/Claude，按风险升级）**

默认工作集只有：

```text
身份与受众策略
+ 本渠道 Dialogue 尾部（约 2k token）
+ 目录卡片 top 8（标题/状态/一行摘要/开放问题数/订阅键/更新时间）
+ 该主体的钉住全局记忆（约 1k）
+ 当前原始事件
```

- **不每轮塞授权切片**。
- 输出 `RoutingDecision`：`answer / route / compose / create / dispatch / ask_human / ignore`。
- 引用必须真实存在；低置信度升级；升级时带同一份工作集，不再重复检索。
- `answer` 只在拿到授权 Response Bundle 后说话；`create` 只在出现持久目标/订阅/Ticket 时发生；`dispatch` 输出 TaskIntent。
- 目录卡片由库表投影，不另请模型写摘要。

**Egress / Disclosure（确定性 policy + 可选 Router 模型）**

- 机械状态（commit、CI、样例 URL）：Conversation Controller 按模板发出，过脱敏器；不是每条都让 Router 模型重写。
- 承诺、结论、跨受众内容：Router 模型只能看到 Response Bundle，按渠道/受众生成；仍过确定性 egress policy。
- Worker 永远不直接回 GitHub；代码面走 forge 和 Ticket 权限。
- 出站永远过披露门；直通只作用于入站。

### 4.4 Dialogue / Conversation / Workspace

- **Dialogue**：人对 Router 的连续对白；按“人 × 渠道”；存原话；新窗口/分屏是新的焦点，不是新 Router。
- **Conversation**：内部任务上下文；可持久、可归档、可 fork；默认隐藏。
- **Workspace / View**：UI 上的工作台/标签；是透镜，不是记忆边界；可以绑定一个或多个 Conversation。
- **不要 1:1**：一个 Dialogue 可以绑多个 Conversation；一个 Conversation 可以被多个参与者/Dialogue 看到。
- **不要“新聊天 = 新 Router”**：这是本设计最危险的失败模式。

### 4.5 Context Bundle / Response Bundle

**Context Bundle（给 Worker）**

```text
ContextBundle
  id, conversation_id, purpose, token_budget
  items[]:
    source_type: message|memory|artifact|ticket|pr|thread
    source_id, source_conversation_id
    snapshot_sha / version
    rank, reason
    redaction
  as_of, permissions, expires_at
```

装配顺序：

1. 权限与受众；
2. 钉住决策/约束（含 negative constraints）；
3. 任务目标/非目标/验收；
4. 最近相关消息；
5. 图邻居 `derived_from` / `supersedes` 的卡片；
6. 检索切片；
7. 产物引用（不粘贴）；
8. 预算裁剪；溢出写事件，不静默截断；
9. 渲染；代码组装，模型解释。

**Response Bundle（给 Router 回复）**

```text
ResponseBundle
  conversation_id, status
  summary (derived, with source spans)
  decisions, open_questions, decisions_needed
  evidence refs, artifacts, links
  disclosure_level, confidence
  next_action
```

- 没有来源的句子不能进 Response Bundle；
- Router 只做措辞和渠道格式，不做事实；
- Worker 不能直接拿 Response Bundle 对外说话。

### 4.6 Message flow

```text
Console / GitHub / Feedback
  → Channel adapter normalize
  → ingress (idempotency / actor / audience / permissions / admission / subscription / audit)
  → direct-through? → Conversation append raw event → Controller
  → else → semantic Router → RoutingDecision → Conversation / TaskIntent / human
  → Conversation Controller → TaskSpec + Context Bundle → Worker
  → Worker (sandbox, Claude Code) → result + artifacts + memory candidates
  → Conversation memory + Response Bundle
  → Router / egress policy → reply to source Dialogue
```

### 4.7 A + B → C

- **只是问“A 和 B 当时怎么定”**：`answer`；Router 用 Response Bundle 回答；**不建 C**。
- **要改承诺/偏好**：写全局记忆或已有 Conversation 的 memory version；**不建 C**。
- **是一件新工作、且同时依赖 A/B**：才建 C，边 `derived_from`，组 Context Bundle，拉 Worker。
- **并行 Worker** 只在权限边界不同、工具轨迹长到必须隔离时使用；不要因为“两个话题”就并行。
- C 发现 A/B 有错：`memory_proposal`，不改 A/B 钉住块；运行中 Worker 用新 Bundle；涉及安全/权限直接停。

### 4.8 记忆生命周期

```text
active → idle → cooling → archived → sealed
                  ↘ fork A' (forked_from, A' supersedes A)
```

- **cooling**：离开默认目录 top-k；Thread 键仍能绑回；原文冷存。
- **archived**：禁止新 Worker；保留目录卡片、钉住决策、产物引用；原文在 blob；摘要 `derived=true`，带 source id/span。
- **sealed**：遗忘/法务；正文墓碑，审计保留；派生 Bundle 里的原文副本按保留期墓碑化，只留 sha 和删除事件。
- **re-entry**：显示 stale banner：继续 / fork / 只回答一次；不静默续用。
- **摘要**：派生索引，不自动升格为 fact；仓库状态优先 PR/commit/CI；摘要必须有源。
- **negative constraints**：被否决的方向 + 理由必须 durable、pinned；否则 agent 会重提错误方向。

### 4.9 方向错了 / clean context

1. 暂停写订阅；取消在跑 Worker，销毁未提交沙箱；不要只 steer“忽略旧方案”。
2. 当前记忆版本整包写 `memory_versions`。
3. 给用户 diff：保留的约束、丢弃的假设、隔离的事实、仍存在的 PR。
4. Fork A'，`forked_from` + `supersedes`；旧卷宗 archived；新 Bundle 用 exclude list 排除隔离块。
5. 只向用户展示 diff；`redact` / `forget` / `reset` 是不同操作，不要合成“清空”按钮。

### 4.10 人工监督

- **Inbox**：待决策、高风险、披露例外、假定被挑战、验收；按 blocking/urgency/staleness 排序。
- **Case file**：目标、规格、状态、决策、开放问题、Worker、证据、PR/CI、谱系、门历史。
- **Memory Inspector**：块、版本 diff、来源、影响 Bundle；split/merge/fork/redact。
- **Trace**：从卷宗按需打开，默认不推给聊天流。
- **审批**：只读自动；push/verifier-gated；PR gate；merge/deploy 人类专属。
- **控制**：steer 是 TaskSpec 差量；pause 停调度；takeover 接管渠道发言权，同时围栏 Worker。
- **指标**：第一条真实状态 p95、绑定精确率/召回、私有 span 泄漏、规格重做率、每 Ticket 人工打断次数、过期事实引用率、暂停后仍在跑的 Worker、目录滞后。

### 4.11 模型 / harness 分档

| 层 | 建议 |
|---|---|
| 直通、幂等、脱敏、模板状态帖、目录投影 | 确定性代码 |
| 意图标签、绑定候选、越界判断、记忆候选抽取 | 小模型 + JSON schema + 引用完整性校验 |
| 含糊意图、高风险 TaskSpec、跨受众披露、对外承诺、start clean 取舍 | Claude 一档 |
| Bundle 组装 | 确定性代码；冲突升级 |
| 记忆凝练 | 小模型起草，钉住前升级/人工 |
| Worker | Claude Code（默认）；Pi Agent 低风险试验 |

- **Claude 直用不一定太重**：贵的是沙箱 Claude Code 和 GitHub/CI 火流；Router 每天几十轮用前沿模型通常划算；小模型在开放披露/承诺上会“schema 正确、内容捏造”。
- **Pi 不是模型**：Pi Agent 是极简 model-agnostic harness；默认只有 read/write/edit/bash，权限/plan/subagent/git 要扩展；默认 bash 开放；token 可控但工程量大。适合低风险 A/B，不宜作为 Router，也不宜默认替代 Claude Code。
- **Router 不写 prompt**：输出 TaskIntent；Controller 用版本化模板编译 ExecutionTaskSpec + Bundle + 工具策略；用户原话以引用进入约束。

### 4.12 GitHub / 反馈 / auto-deploy

- GitHub 双面：消息面（issue/PR/review/CI）+ 代码面（push/draft PR/review）。
- 入站订阅直通；出站永远过 Router/披露；Worker 不能直接回公开 PR。
- 学院反馈是 periodic channel；批量进 Router，绑定 Conversation，不是另一套系统。
- Auto-deploy 是环境动作，不是 Worker 生命周期；只应在人工验收/合并后；agent push 不应直接触发共享环境部署。

---

## 5. 已形成的 ADR 与 schema 提案

> 这些是当前文档，不是已实现代码。README 是叙事，ADR 是决策账本。

- [Super Agent 架构提案](README.md)
- [ADR-0001 分层与执行宿主](ADR-0001-layers.md)
- [ADR-0002 记忆与跨会话路由](ADR-0002-memory-and-routing.md)
- [ADR-0003 Schema v5](ADR-0003-schema.md)

### 5.1 ADR-0001 要点

- 一个 Router；Conversation 持久；Worker 逻辑执行；Sandbox 隔离；Execution Host 基础设施；Agent Runtime = Claude Code；Ticket 交付。
- node agent 从“有状态 worker 宿主”降级为 sandbox host / endpoint daemon。
- 论文的 Worker Session 被拆成 Conversation + Worker（产品化拆分）。

### 5.2 ADR-0002 要点

- Router memory = 目录/策略/全局承诺；Conversation memory = 任务细节；Worker working memory = 临时。
- 记忆分层、Conversation graph、Context Bundle、A+B→C、人工修正。
- **需要修正的地方**：
  - Router 不应直接 `conversation.read` / 做权限检查；Context Broker/Controller 组装，权限在 `access.py`。
  - A+B 不默认建 C；只有持久工作才建。
  - 出站不一定都由 Router 模型生成；按言语行为分级 + 确定性 egress。

### 5.3 ADR-0003 要点

新表：`conversations`、`conversation_messages`、`conversation_participants`、`conversation_threads`、`conversation_edges`、`context_bundles`、`context_bundle_items`、`memory_blocks`、`memory_versions`、`sandboxes`、`artifacts`。

现有表：`workers` 扩 `conversation_id/sandbox_id/context_bundle_id/agent_runtime`；`tickets` 加 `conversation_id/origin_worker_id/kind`；`triggers` 加 `channel/conversation_id/channel_message_id`；`dispatches` 加 context pointers；`nodes` 加 kind/sandbox_provider；`router_messages` 加 conversation/channel/external id；`transcript_turns` 加 conversation/sandbox。

**Schema 缺口（对账发现）**：

- `conversation_threads` 需要“同一 Thread 只有一个 active write subscription”的不变量（否则直通双写）。
- `memory_blocks` 需要 `valid_from`、`superseded_by`、`confidence`、`trust`；否则装配无法优先新事实。
- 需要 retention/compaction；`conversation_messages` 原文会膨胀；原文进 blob，DB 留索引/摘要。
- 需要 `routing_decisions` / ingress event log；当前只有 `router_turns`，没有可重放的路由决策。
- 需要 negative constraints 的 durable 表示。
- ADR-0003 把 `router_sessions` 迁成 `kind=router` 的 Conversation 是**错误**的；Dialogue 应独立保留，不能并进 Conversation。

---

## 6. 两路独立分析对账

### 6.1 Grok 独立报告

完整报告：`.claude/grok-context-review.md`（未入库的本地评审记录）

核心判断：

- Router 不是转发器，也不该是一条常驻大会话；是策略和工作集装配器。
- 已订阅 GitHub PR 评论可以跳过模型推理，但不能跳过策略钩子；直通要同时满足：单一写者、事件在接受集、幂等键；新参与者/跨仓库/密钥样貌/“停/换目标”进入接管集。
- Router 加工的是决定，不是评论正文；原文进 `conversation_messages`，Router 只写索引/观察。
- 入站/出站按言语行为切开：机械状态由 Controller 模板；承诺/结论/跨受众由披露门/Router 模型；Worker 不能回 GitHub。
- 全量上下文是客户端选择；五种材料不能进同一次调用：Dialogue 尾部、目录卡片、全局记忆、Context Bundle、Response Bundle。
- Router 默认工作集只有前三样 + 原始事件；不要每轮塞授权切片。
- 模型按错误代价分档：确定性代码 / 小模型（封闭动作）/ Claude（高风险/开放生成）/ Claude Code Worker / 小模型+人工记忆凝练。
- Claude Router 不一定太重；贵的是 Claude Code 沙箱和 GitHub/CI 火流；小模型在开放披露/承诺上会 schema 正确但内容捏造。
- 旧会话状态：active → idle → cooling → archived → sealed；fork A' 不复制 transcript；摘要 derived，带 source。
- 方向错：pause 写订阅、cancel Worker、memory versions、diff、fork A'、exclude list；不要只 steer“忽略旧方案”；negative constraint 必须 durable。
- “修图床”：先说明假定、只读 recon、最多问一个问题、任务卡、只在四类时刻推送、trace 留在卷宗。
- 对论文批评：上下文缺来源/受众/有效期；§8.2 UI 未解；记忆无 proposal/version/forget；多用户折进一个 Session；出站披露缺失。
- 选“策略 Router”（丙）：入站确定性投递、出站按言语行为分级、导航/正文/发言三张授权分开。

### 6.2 我这边三路独立分析

三路视角：Router 语义 / Context & memory / UX & supervision。核心结论：

- Router 不是转发器，但也不该是每条消息都过的 LLM 大脑；拆成确定性 ingress/sequencer + 无状态语义 Router + egress。
- 直通跳过语义判断，不跳过 ingress/权限/审计；Router 异步观察（索引，不含正文）以维持目录、去重、冲突检测。
- Context 是 state 的投影，不是全量；原文 verbatim，Router 解释只是 metadata；Bundle 有 source/version/trust/sensitivity；禁止 summary-of-summary。
- TaskSpec 归属：三路分析更倾向 Conversation/Controller 拥有最终 TaskSpec，Router 只给路由决定 + 原始事件；Grok 让 Router 提交 TaskSpec；这是主要分歧（见下）。
- 旧会话：re-entry 显式 stale；archive 是状态；fork 带 keep-list；negative constraint；运行中 Worker 目标/事实错了就 cancel/respawn，steer 只是建议。
- 人类监督：case file/inbox，不是聊天记录；typed gates；trust gradient；收件箱深度 ≤3-5，不是打开会话数。
- 失败模式：跨受众泄露、入站 prompt injection、静默截断/摘要漂移、被否决方向复活、静默误路由、echo loop、Router 热路径宕机、case file 退化成第二份 transcript。

### 6.3 一致的部分

1. Router 不是转发器；直通跳过语义路由，不跳过 ingress/权限/审计。
2. 全量上下文是范畴错误；state 完整，context 是投影。
3. Router 默认工作集只有对白尾部 + 目录 + 全局记忆 + 原始事件；不每轮塞切片。
4. 小模型只在封闭动作空间可用；开放披露/承诺需要 Claude 一档。
5. 旧会话要冷却/归档/墓碑，不能自动摘要后静默续用。
6. 方向错了要 fork + 负向约束 + 停 Worker，不是删聊天记录。
7. 人工监督的主界面是收件箱/卷宗，不是 trace。

### 6.4 真正的分歧

| # | 分歧 | Grok | 三路分析 | 建议 |
|---|---|---|---|---|
| 1 | TaskSpec 作者 | Router 提交 TaskSpec | Conversation/Controller 拥有最终 TaskSpec | Router 出 TaskIntent；Controller 出 ExecutionTaskSpec；Prompt Compiler 编译 |
| 2 | 出站生成 | 按言语行为分级；机械状态用 Controller 模板 | 之前倾向所有回复由 Router/egress | 所有出站过确定性 egress；生成按言语行为分级；Worker 永不直接发 |
| 3 | Router 形态 | 策略 Router；不是常驻大会话 | 确定性 ingress + 无状态语义 Router | 层，不是单个增长进程；小团队可跑一个语义实例 |
| 4 | A+B→C | 问状态就回答，不建 C | 同上 | 只有持久目标/订阅/Ticket 才建 C；ADR-0002 收窄 |
| 5 | ADR-0003 migration | Dialogue 独立，不要把 router_sessions 并成 Conversation | 同上 | 修 ADR-0003；Dialogue 单独保留 |
| 6 | 订阅不变量 | 同一 Thread 单一写者 | 同上 | 加 schema 唯一约束/服务层检查 |

---

## 7. 关键场景走查

### 7.1 “修图床”

```text
用户 09:12：修图床

Router 09:12：按“文档图片打不开”处理，先不换服务商。
  我先查当前配置、最近失败请求和影响页面；能改就开 draft PR。
  任务卡：图床可用性。要改成换服务商，回“换”。
  [去查] [不是这个] [别查了]

（只读 recon Worker，≤3 分钟）

Router 09:15：定位到了：昨晚 nginx 把 client_max_body_size
  从 20m 改成 1m，>1MB 上传 413；CDN/存储正常。
  建议改回 20m + 加一条上传回归检查；低风险、单文件、可回滚，
  约 10 分钟出 draft PR，不合并。
  [批准执行] [先只给 diff] [换个修法]

Router 09:27：Draft PR #128 已开，6 个样例 URL 返回 200，
  独立验证通过，等你审。没有合并，没有换供应商。
  [查看 PR] [再验证] [打回]
```

原则：

- ack 必须在 Conversation/plan/recon 之后；不是撒谎。
- 歧义高但猜错可逆：先假定、说清假定、立刻开工；不可逆/成本不对称才先问，最多一个问题。
- 用户默认只看“目标、假定、状态、唯一需要人做的下一步”；卷宗/Memory Inspector/trace/审批拉开才看。
- 推送只在四类时刻：假定可能错、被阻塞、高风险动作、完成。
- “完整过程”在 case file，不在聊天流；这是注意力管理，不是隐瞒。
- Ticket 原验收门继续是重门；人不批准每一次 TaskSpec。

### 7.2 旧会话 A

```text
active → idle → cooling → archived → sealed
                  ↘ fork A' (forked_from, A' supersedes A)
```

- cooling 离开默认目录 top-k；Thread 键仍能绑回；原文冷存。
- archived 禁止新 Worker；卡片剩一行；钉住决策保留但不自动 inline。
- sealed 正文墓碑，审计保留；派生 Bundle 原文副本按保留期墓碑化。
- re-entry：显示 stale banner：继续 / fork / 只回答一次。
- 摘要 derived，带消息 id / blob sha；没有源的摘要不能升格为 fact。
- 仓库状态优先 PR/commit/CI，其次摘要。

### 7.3 方向错了 / start clean

1. 暂停写订阅；取消 Worker；销毁未提交沙箱；不要只 steer“忽略旧方案”。
2. 当前记忆版本整包写 `memory_versions`。
3. 给人差量：保留约束、丢弃假设、隔离事实、仍存在的 PR。
4. Fork A'，`forked_from` + `supersedes`；旧卷宗 archived；新 Bundle 用 exclude list。
5. 只向用户展示 diff。

- `redact` 去敏感字段，审计在，明文不在。
- `forget` 走 sealed 级联。
- `reset` 是换新工作集；不要合成“清空”按钮。
- 负向约束必须 durable、pinned；否则错误方向会复活。

### 7.4 GitHub PR 直通

- 首个事件/未订阅：Router 决定绑到哪个 Conversation、受众、允许范围；写 `conversation_threads`。
- 后续评论：单写者 + 接受集 + 幂等键 → 原文 append，Controller 入队，Router 只写索引；不调用语义 Router。
- 冲突/新参与者/跨仓库/密钥/“停/换目标” → 重新接管 Router。
- 出站：Controller 机械状态模板 / Router 模型承诺/结论 / 确定性 egress；Worker 永不直接回。
- Router 观察索引，不观察正文；否则旁路会长成第二个全量大 脑。

### 7.5 A+B→C

- 问状态：`answer`，用 Response Bundle，不建 C。
- 改承诺/偏好：写 memory，不建 C。
- 新工作依赖 A/B：建 C，`derived_from`，Context Bundle，Worker；并行只在权限边界/长轨迹时。
- C 发现 A/B 错误：`memory_proposal`，不改钉住块；运行 Worker 用新 Bundle；安全/权限直接停。

### 7.6 学院反馈

- Feedback Channel（periodic）→ Router → 绑定/创建 Conversation → Worker 汇总 → Response Bundle → Router → 反馈 digest。
- 不是另一套控制面；不直接写 Ticket。
- 公开渠道回复不能出现反馈原文/私有 span。

---

## 8. 给评审者的开放问题（按优先级）

> 请按“先拍板什么”排序；不要一次解决所有问题。

### P0：先定 Router 的定位与契约

1. **Router 是层还是进程？** 是“确定性 ingress/序点 + 无状态语义 Router + egress”，还是一个常驻 Session？如果是一个 Session，如何避免它长成巨型大脑/单点瓶颈？
2. **TaskSpec 谁写？** Router 出 TaskIntent，Conversation Controller 出 ExecutionTaskSpec，Prompt Compiler 编译？还是 Router 直接出 TaskSpec？请给出理由和失败场景。
3. **出站生成怎么分？** 所有回复都由 Router 模型生成，还是机械状态用 Controller 模板、承诺/结论/跨受众才由 Router 模型 + egress？如何保证“所有出站都过披露”？
4. **直通不变量是什么？** 同一 Thread 是否只允许一个 active write subscription？公开 PR 评论者是否有权 steer 一个有写权限的 Worker？如何防 echo loop / CI 洪流？
5. **Router 默认工作集到底是什么？** 对白尾部 + 目录 top-k + 全局记忆 + 原始事件，是否足够？什么情况下才允许读授权切片？如何保证可重放？

### P1：上下文工程与记忆

6. **Context Contract** 的字段和装配顺序；Router/Worker/Response 三份包分别装什么；如何做权限、预算、来源、版本、脱敏、stale。
7. **记忆 schema**：`valid_from`、`superseded_by`、`confidence`、`trust`、negative constraints、memory proposals、retention/compaction；如何避免 summary-of-summary。
8. **旧会话生命周期**：active/idle/cooling/archived/sealed 的阈值；何时 resume、fork、只引用摘要；归档摘要如何核验。
9. **方向错了**：fork/reset/redact/forget 的产品边界；如何展示 kept/dropped；运行中 Worker 怎么处理。
10. **人工监督**：收件箱/卷宗/Memory Inspector/trace 的默认展开；审批门；trust gradient；指标；如何避免人变成监工。

### P2：模型、平台、落地

11. **模型/harness**：Router 用 Claude 还是小模型；Pi Agent 是否值得做 Worker harness；如何建 200 条 routing eval；如何按错误代价分档。
12. **Multi-tenant / global memory**：一个部署一个 Router？按团队/用户分片？全局承诺/偏好如何隔离/回滚？
13. **Auto-deploy**：只允许人工验收/合并后？preview 环境？agent 分支如何不触发共享环境？
14. **GitHub 权限**：GitHub App 还是 token；哪些事件入站；actor 级写权限；公开/私密受众。
15. **最小垂直切片**：先做 ingress + Dialogue + Conversation + TaskIntent + 一个 Worker + Response Bundle + 一个 UI 收件箱；还是先修 ADR/schema？成功指标是什么？

---

## 9. 建议的最小落地顺序（提案）

1. **冻结 Router 契约**：ingress / semantic / egress；`RoutingDecision`、`TaskIntent`、`ResponseBundle`、`routing_decisions`。
2. **修 ADR-0002/0003 的已知问题**：Router 不直接读/鉴权；A+B 不默认建 C；Dialogue 独立；单写者订阅；memory versions/negative constraints/retention。
3. **Schema v5 additive**：新表/列；v4→v5 迁移；保持 Ticket 闭环。
4. **一个垂直切片**：Console Dialogue → ingress → Router → Conversation → Worker（只读/低风险）→ Response Bundle → 回 Console；先不碰 GitHub/PR。
5. **加评测**：routing eval、context recall/precision、stale fact、private span leak、rework、human interrupts。
6. **再接 GitHub / 反馈 / auto-deploy**，每步有独立 gate。

---

## 10. 附录

### A. 当前 vs 目标（ASCII）

```text
当前：
Console(近)   GitHub(远端, 仅PR)   学院反馈(周期)
      \              |                 /
       Trigger → Thread → Ticket ← Router(可选)
                         ↓
                 ChannelHub → node-agent(有状态) → Worker
                         ↓
                 Verification → Human → GitHub PR

目标：
Console(近)   GitHub(远端)   学院反馈(周期)
      \             |              /
          Channel adapters / ingress
                    ↓
      Router（确定性 ingress + 语义 + egress）
                    ↓
      Conversation A/B/C（持久上下文、Thread 订阅）
                    ↓
      Worker（沙箱 Claude Code）×N
                    ↓
      Ticket → Verification → Human → Draft PR / Auto-deploy
                    ↓
      Control DB / blobs（状态、记忆、证据）
```

### B. Schema v5 表摘要

| 表 | 用途 |
|---|---|
| `conversations` | 持久任务上下文 |
| `conversation_messages` | 原始消息（可归档/blob） |
| `conversation_participants` | 参与者/渠道 |
| `conversation_threads` | Conversation ↔ Thread 订阅（单写者不变量待补） |
| `conversation_edges` | derived_from/related_to/supersedes/forked_from |
| `context_bundles` / `context_bundle_items` | Worker 的授权上下文切片 |
| `memory_blocks` / `memory_versions` | 策展记忆 + 版本/审计 |
| `sandboxes` | 执行环境 |
| `artifacts` | diff/PR/report/transcript 引用 |
| `workers` 扩展 | 逻辑 Worker（conversation/sandbox/bundle/runtime） |
| `tickets` 扩展 | conversation/origin worker/kind |
| `triggers` 扩展 | channel/conversation/channel message |
| `routing_decisions`（待补） | 路由决策审计/重放 |
| `ingress_events`（待补） | 幂等事件/观察索引 |

完整 SQL 见 [ADR-0003](ADR-0003-schema.md)。

### C. 产物索引

- [Super Agent 架构提案](README.md)
- [ADR-0001](ADR-0001-layers.md) / [ADR-0002](ADR-0002-memory-and-routing.md) / [ADR-0003](ADR-0003-schema.md)
- [当前架构图](../architecture-map.html)（维护中的 HTML 图；12-05 的 `skein-architecture-map.html` / `skein-message-flow.html` 原型图已移除）
- `skein-reorientation-2026-12-05.pptx`（PPT 复盘）
- `.claude/grok-context-review.md`（Grok 本轮独立报告）
- `.claude/grok-interaction-review.md`（Grok 交互专题）
- `docs/architecture.md`、`docs/control-plane.md`、`docs/worker-runtime.md`、`docs/status.md`

### D. 参考资料

- **Super-agent 设计探索**（本地 `super-agent.txt`）：双层 Router/Worker、订阅直通、Inline & Spill、链式召回、异步 ReAct、计算/状态/环境分离、Watchdog；§8.2 承认 post-session UI 未解。
- [Anthropic — Effective context engineering for AI agents](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- [Anthropic — How we built our multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system)
- [OpenAI Agents SDK — Sessions](https://openai.github.io/openai-agents-python/sessions/)
- [LangGraph — Checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers)
- [Letta — Memory overview](https://docs.letta.com/guides/agents/memory)
- [Generative Agents (Park et al.)](https://arxiv.org/abs/2304.03442)
- [Blackboard Architecture for LLM Multi-Agent Systems](https://arxiv.org/abs/2507.01701)
- [RouteLLM](https://arxiv.org/html/2406.18665v3)
- [CRE-Router: Cluster, Route, Escalate](https://arxiv.org/pdf/2606.27457v2)
- [MEMOIR: A Training-Free Memory Lifecycle for Long-Horizon LLM Agents](https://arxiv.org/html/2611.07631v1)
- [Pi Agent: minimal model-agnostic coding harness](https://ai-deck.app/blog/pi-agent/)
- [Calm Agent: Reframing Agent Interaction around Intermittent Human Attention](https://arxiv.org/html/2611.32009v1)
- [Interaction Models: Chat-based vs Task-based Interfaces](https://shshell.com/blog/ai-agents-module-9-lesson-2-interaction-models)
- [Agentic UI Patterns](https://kanopylabs.com/blog/agentic-ui-patterns-designing-ai-agent-interfaces)
