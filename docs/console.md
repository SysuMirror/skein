# Console

> Vue 3 + naive-ui; built into `services/console/dist` and served by the control plane at
> `/console/`. The console is the Super Agent workbench and calls `/internal/agent/*`
> (one global surface for all projects), `/internal/hub/*` and
> `/api/session`; there is no other core. UI copy is Chinese today; English-first is roadmap.

## Pages

| Route | Page | Data | What you can do |
| --- | --- | --- | --- |
| `/projects` | 项目 | `/internal/hub`, `/internal/agent/architecture/works` | One workspace card with three top tabs. 架构模型: modeling status (未建模 / 后台建模中 / 已就绪 / 建模失败), refresh or restart modeling, open-annotation summary by kind, `.arch` diagram tree by layer with kind badges, the selected diagram rendered as a Mermaid graph with a 图形/源码 toggle, and a collapsible 批注与讨论 panel. 工单架构改动: works that changed `.arch` with a 按工单/按图谱 toggle (the per-diagram view groups works by changed diagram and deep-links to that diagram), revision badges (与当前模型一致 / 基于旧版模型) and each row linking to its 架构改动 tab. 仓库设置: sub-pills 关联仓库 (jump to coupled projects and derived shared-environment siblings; add/remove manual links), 联调方案 (connection draft 只读检查 / 前端联调 / 整套验收, trial and preview, restore, apply), 验收沙箱, 节点日志, 配置历史 (sign-in with `project.manage` / `project.logs`). |
| `/chat/:threadId?` | 对话 | `/threads`, `/threads/{id}`, `/threads/{id}/messages`, `/questions`, `/questions/{id}/answer`, `/todos`, `/works/{ref}`, `/sessions`, `/sessions/{ref}` | One global conversation list: search and archive conversations, attach project sessions, and follow the current conversation in 后台追踪. A conversation can control several projects and tasks; the Router picks target repositories per work and uses the confirmation dialog (single/multiple choice plus free text) when the target is ambiguous. Repository-page links attach a removable target-repository chip to the next message; unanswered questions appear in 全部待办, answer drafts survive dismissal, and each message shows its real author (只有可信身份匹配当前用户时才显示「你」). Open a project session for its shared tasks, threads, and memory. Open a task or an execution for its timeline. 全部待办 covers all conversations. |
| `/works`, `/works/:ref` | 任务 | `/works`, `/works/{ref}`, `/works/{ref}/correct`, `/works/{ref}/architecture`, `/reports`, `/sessions` | Filter by status or task group, search, file and dispatch tasks (choosing the target project/repository and plan approver, defaulting to human approval), send instructions, decide reports, check overlaps, verify and review submissions, and in delivery mode open the preview, integrate by submission revision and release. Works with violated scope show the current rules and a 修正规则并新建 panel comparing old and proposed rules before creating a replacement; missing or changed delivery configuration is shown as a blocking reason. Ready previews open the commit-exact sandbox page through 进入验收, while 查看改动 opens the separate GitHub commit review link; approval stays disabled until the exact preview revision was opened, and the project 验收沙箱 list exposes the same sandbox link and reason. 概览 contains the controls. 执行轨迹 filters the timeline by worker session. 架构改动 shows what each submission changed under `.arch` (file status, node add/modify/remove chips, annotation changes) with a 图谱/对比 toggle switching between the rendered after-state Mermaid graph and the line diff, the `.arch` tree revisions at base → after, and whether the worker ran with a ready architecture model or from the original code; `?diagram=<path>` deep-links the selected diagram. 调度记录 lists decisions. |
| `/memories` | 记忆 | `/internal/agent/memories`, `/sessions`, `/works` | Filter by visible scope (global / project session / work) and pinned-only, keyword recall, add with scope target and pin, edit content/tags, toggle pin, forget |
| `/activity` | 动态 | `/internal/agent/state`, `/events`, `/decisions`, `/watchdog/findings` | Events (type, source, actor, status, payload; failed events offer 「重试」 to an operator), decision ledger, Watchdog findings with resolve/reopen |
| `/about` | 使用说明 | — | The three session layers, proactive feedback and guarantees (readable signed out) |

## Interaction conventions

- **Sign-in is external.** The console loads signed out and asks `/api/session`; the landing
  page links to the deployment's login URL. No password or session lives in the console.
- **The workbench hides what a role cannot do; the server enforces it regardless.** A
  member sees everything read-only and can file work items; an admin/owner gets dispatch,
  review decisions, conversation control and memory management. Permission names follow
  `access.py`: `read`, `work.file`, `work.operate`, `work.review`, `agent.chat`,
  `memory.manage`, `project.manage`, `project.logs`.
- **Routing.** The console sends to 调度助手 (Router) by default, setting `to_router: true`. When
  there are live subscriptions, the composer can send a follow-up to workers from this
  conversation. Selecting a project narrows delivery and Router actions to that target.
  Investigation and plan requests always go to the Router.
- **Drafts.** Text and mode belong to a conversation and target. Clearing a target
  can carry the current draft into the unselected view if that draft slot is empty.
  Existing drafts are preserved.
- **Trace.** The thread response includes tasks originating in this conversation or linked
  through live subscriptions. Sharing a project alone does not add another conversation's
  tasks. Execution numbers follow worker session creation order within each task. The
  timeline is newest first. Records without a matching worker session stay in 全部记录.
- **Decisions.** To decide a human-gated plan, choose an action on its card or in work
  detail. Free text cannot approve it. A queued approval or return has been recorded
  and is waiting for worker capacity. Check the resulting status if the base changed.
- **Gates are visible.** Approving a submission whose effective verification failed or whose
  changed files violate scope requires checking 「越过门禁通过」 and writing a note; the
  ledger records `gate_overrides`. By default approval records the verdict only.
  Projects with [integration enabled](delivery.md) merge the tested revision on
  approval. Release requires separate confirmation.
- **Async replies.** The console reloads the conversation after a send, polls more
  frequently for up to 30 seconds while waiting for the Router, and pauses background
  polling in hidden tabs. Reading older messages keeps the current scroll position.
- Pages poll their reads a few seconds apart (5–8 s) and stop on unmount.
- Deep links work for a conversation (`/chat/<threadId>`), a work item
  (`/works/W-XXXXXX`), a work's architecture changes (`/works/W-XXXXXX?tab=architecture`), a
  status filter (`/works?status=waiting`) and a project session (`/works?session=S-XXXXXX`).
- **Architecture.** The 项目 page polls `/architecture` only while modeling is running
  (1.5 s) and stops on tab hide or unmount. A work that changed architecture is listed in
  the project's 工单架构改动 and links to its work detail; the work detail shows its target
  project. Work detail reuses diagrams only for the same work, submission and revision.
  It discards stale responses. Use 刷新任务 to retry after an error.
  The 项目 page shows each project's execution state and lets an administrator
  enable or retry an authorized execution connection; its 与调度助手对话 button opens the
  same global conversation list (no project is bound to a conversation).

## What each role sees

| | member | admin | owner |
| --- | --- | --- | --- |
| Read everything (conversations, works, reports, ledger, memory, activity) | ✓ | ✓ | ✓ |
| File a work item or an event | ✓ | ✓ | ✓ |
| Dispatch / steer / cancel / verify / retry / merge or split sessions | | ✓ | ✓ |
| Decide reports; review submissions | | ✓ | ✓ |
| Create/rename/archive conversations; talk to the Router | | ✓ | ✓ |
| Remember / edit / forget memories | | ✓ | ✓ |

The master token can do everything except the actions reserved for people: deciding reports,
reviewing submissions, and talking to the Router (`HUMAN_ONLY` in `access.py`).

## Appearance

Light and dark themes (the toggle is in the sidebar; the choice is remembered in
`localStorage`). At 1100 px and below, the history and trace panels open over the
conversation. At 800 px and below, the console uses bottom tabs. The conversation list and chat
are separate screens. Tracking, filters, task creation and memory entry open from
the bottom. The activity tab separates events, decisions and findings.
