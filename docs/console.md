# Console

> Vue 3 + naive-ui; built into `services/console/dist` and served by the control plane at
> `/console/`. The console is the Super Agent workbench and calls `/internal/agent/*` and
> `/api/session`; there is no other core. UI copy is Chinese today; English-first is roadmap.

## Pages

| Route | Page | Data | What you can do |
| --- | --- | --- | --- |
| `/chat` (default) | 对话 | `/internal/agent/chat`, `/threads`, `/state`, `/reports`, `/works` | Talk to the Router and see its replies (a slow reply times out at 120 s and is picked up automatically when it lands); a right rail shows the core state (loop, model, driver, running workers, queued events, open reports), 「等你决定」 (open plans/reports with a link to their work item) and the newest work items |
| `/works`, `/works/:ref` | 工作项 | `/internal/agent/works`, `/works/{ref}`, `/reports` | Status filters; 「新建工作项」 (title, summary, acceptance lines, scope allow/deny, plan-first); a「待决定的上报」strip with approve / `request_changes` / reject for every open plan or report; a work item's detail with acceptance, scope, dispatch / steer / cancel, the submission for review (branch, head, changed files, verification state, command, exit code and log, 「重新验证」 for a pending submission with the latest rerun shown beside the original report, the worker's note, and approve / `request_changes` / reject), reports, sessions and the decision ledger |
| `/memories` | 记忆 | `/internal/agent/memories` | Keyword recall, scope filter, add a memory (global / thread / work, tags) and forget one |
| `/activity` | 流水 | `/internal/agent/state`, `/events`, `/decisions` | The newest events (type, source, actor, status, payload; a failed event offers 「重试」 to an admin, posting `/events/{id}/retry`) and decisions (actor, action, args, result), refreshed every 5 s; the state bar shows failed events beside queued ones |
| `/about` | 这是什么 | — | What the product is and its guarantees (also readable signed out) |

## Interaction conventions

- **Sign-in is external.** The console loads signed out and asks `/api/session`; the landing
  page links to the deployment's login URL. No password or session lives in the console.
- **The workbench hides what a role cannot do; the server enforces it regardless.** A
  member sees everything read-only, can file work items and chat is hidden; an admin/owner
  gets dispatch, review decisions, chat and memory management. The permission names follow
  `access.py`: `read`, `work.file`, `work.operate`, `work.review`, `agent.chat`,
  `memory.manage`.
- **A plan decision reaches the worker; a submission approval does not merge.** Approving
  or returning a plan resumes the worker; approving a submission records the verdict and
  releases the session's worktree, while the branch stays for a person to merge. Sending a
  submission back (退回修改, note required) marks it 待修订 and the same worker posts a new
  revision of the branch on the same card.
- **The Router is one manager.** Chat replies and actions are in the same ledger as worker
  outcomes; a system `notice` (for example an exhausted autonomy budget) arrives in the
  thread as a Router message.
- Pages poll their reads a few seconds apart (5–8 s) and stop on unmount.
- Deep links work for a work item (`/works/W-XXXXXX`) and a status filter
  (`/works?status=waiting`).

## What each role sees

| | member | admin | owner |
| --- | --- | --- | --- |
| Read everything (work items, reports, ledger, memory, activity) | ✓ | ✓ | ✓ |
| File a work item or an event | ✓ | ✓ | ✓ |
| Dispatch / steer / cancel | | ✓ | ✓ |
| Decide plans and reports; review submissions | | ✓ | ✓ |
| Talk to the Router | | ✓ | ✓ |
| Remember / forget memories | | ✓ | ✓ |

The master token can do everything except the actions reserved for people: deciding plans
or reports, reviewing submissions, and talking to the Router (`HUMAN_ONLY` in `access.py`).

## Appearance

Light and dark themes (the toggle is in the sidebar; the choice is remembered in
`localStorage`). The layout collapses to a top navigation bar under 900 px and the chat rail
stacks under the conversation under 1040 px.
