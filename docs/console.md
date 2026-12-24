# Console

> Vue 3 + naive-ui; built into `services/console/dist` and served by the control plane at
> `/console/`. The console is the Super Agent workbench and calls `/internal/agent/*` and
> `/api/session`; there is no other core. UI copy is Chinese today; English-first is roadmap.

## Pages

| Route | Page | Data | What you can do |
| --- | --- | --- | --- |
| `/chat/:threadId?` | 对话 | `/threads`, `/threads/{id}`, `/threads/{id}/messages`, `/todos`, `/works/{ref}`, `/sessions`, `/sessions/{ref}` | Search and archive conversations, attach projects, and follow the current conversation in 后台追踪. Open a project for its shared tasks, threads, and memory. Open a task or an execution for its timeline. 全部待办 covers all conversations. |
| `/works`, `/works/:ref` | 任务 | `/works`, `/works/{ref}`, `/reports`, `/sessions` | Filter by status or project, search, file and dispatch tasks, send instructions, decide reports, check overlaps, verify and review submissions. 概览 contains the controls. 执行轨迹 filters the timeline by worker session. 调度记录 lists decisions. |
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
  `memory.manage`.
- **Routing.** The console sends to 调度助手 (Router) by default, setting `to_router: true`. When
  there are live subscriptions, the composer can send one follow-up to all subscribed
  workers. The API default for other clients is unchanged.
- **Trace.** The thread response includes tasks originating in this conversation or linked
  through live subscriptions. Sharing a project alone does not add another conversation's
  tasks. Execution numbers follow worker session creation order within each task. The
  timeline is newest first. Records without a matching worker session stay in 全部记录.
- **Gates are visible.** Approving a submission whose effective verification failed or whose
  changed files violate scope requires checking 「越过门禁通过」 and writing a note; the
  ledger records `gate_overrides`. By default approval records the verdict only.
- **Async replies.** The console reloads the conversation after a send, polls more
  frequently for up to 30 seconds while waiting for the Router, and pauses background
  polling in hidden tabs. Reading older messages keeps the current scroll position.
- Pages poll their reads a few seconds apart (5–8 s) and stop on unmount.
- Deep links work for a conversation (`/chat/<threadId>`), a work item
  (`/works/W-XXXXXX`), a status filter (`/works?status=waiting`) and a project session
  (`/works?session=S-XXXXXX`).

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
