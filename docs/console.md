# Console

> Vue 3 + naive-ui; built into `services/console/dist` and served by the control plane at
> `/console/`. The console is the Super Agent workbench and calls `/internal/agent/*` and
> `/api/session`; there is no other core. UI copy is Chinese today; English-first is roadmap.

## Pages

| Route | Page | Data | What you can do |
| --- | --- | --- | --- |
| `/chat/:threadId?` (default `/chat`) | 对话 | `/threads`, `/threads/{id}`, `/threads/{id}/messages`, `/state`, `/todos`, `/works`, `/sessions`, `/sessions/{ref}` | Left conversation list (search, new, rename, archive/restore, archived toggle, todo badges); message stream (optimistic bubble, 处理中 indicator, 202 send, poll for reply, hidden-tab pause); attached project-session chips opening a layer-by-layer drawer (goal, summary, works with「查看执行轨迹」, attached conversations, session memory, detach) plus「＋ 关联已有项目」select; when the conversation has an active worker subscription, the composer shows a「强制交给 Router」switch (default messages direct-through to the worker inbox, with an explanatory notice instead of a fake pending reply); right rail with core state, cross-conversation todos and newest works |
| `/works`, `/works/:ref` | 工作项 | `/internal/agent/works`, `/works/{ref}`, `/reports`, `/sessions` | Status filter (including 排队中), project-session filter and keyword search; 「新建工作项」 with acceptance lines, scope allow/deny, plan-first and optional project session; pending-report strip; detail with 概览 / 执行轨迹 / 决策账本 tabs, layered path 对话 → 项目会话 → 工作项 → Worker Session, worker sessions, chronological event/report/submission timeline, overlap warning, dispatch/steer/cancel, submission card with branch/head/base_sha/changed files/verification + rerun/scope check + gate override, reports and ledger |
| `/memories` | 记忆 | `/internal/agent/memories`, `/sessions`, `/works` | Filter by visible scope (global / project session / work) and pinned-only, keyword recall, add with scope target and pin, edit content/tags, toggle pin, forget |
| `/activity` | 流水 | `/internal/agent/state`, `/events`, `/decisions`, `/watchdog/findings` | Events (type, source, actor, status, payload; failed events offer 「重试」 to an operator), decision ledger, Watchdog findings with resolve/reopen |
| `/about` | 这是什么 | — | The three session layers, proactive feedback and guarantees (readable signed out) |

## Interaction conventions

- **Sign-in is external.** The console loads signed out and asks `/api/session`; the landing
  page links to the deployment's login URL. No password or session lives in the console.
- **The workbench hides what a role cannot do; the server enforces it regardless.** A
  member sees everything read-only and can file work items; an admin/owner gets dispatch,
  review decisions, conversation control and memory management. Permission names follow
  `access.py`: `read`, `work.file`, `work.operate`, `work.review`, `agent.chat`,
  `memory.manage`.
- **Conversations are the user-facing objects.** Worker sessions are never managed directly;
  a work detail only shows its session trail and ledger.
- **Gates are visible.** Approving a submission whose effective verification failed or whose
  changed files violate scope requires checking 「越过门禁通过」 and writing a note; the
  ledger records `gate_overrides`. Approval never merges.
- **Async replies.** Sending a message returns immediately; the console shows the optimistic
  bubble and a processing indicator, then polls until a new message arrives (up to 30 s) and
  pauses polling while the tab is hidden. `/internal/agent/chat` remains available for simple
  clients.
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
`localStorage`). The layout collapses to a top navigation bar under 900 px; the chat rail
hides under 1240 px and the conversation list stacks under 900 px.
