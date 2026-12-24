# What Skein is for

> One sentence, one loop, one manager. Product decisions defer to this page.

## One sentence

**Turn an event from any source into a reviewed coding-agent change a person can accept.**

Not "another agent platform", and not a ticket tracker. Skein is a Super Agent control
plane: a person acts as client/owner, one persistent **Router** acts as manager, and worker
sessions are the employees. The Router turns what the client says — and what workers report
back — into work items, plans and submissions; a person makes every acceptance decision.

## Who it is for

- Maintainers of a small team — typically one to three people.
- Who answer three questions every day: **what needs me now? who is doing what? where is it
  stuck?**
- Who want an agent to do the work without handing their code, their gate or their identity
  system to a hosted platform.
- Without assuming a dedicated SRE, multi-tenancy, or anyone with time to read long logs.

## The loop

```text
person ◀── chat / decisions / review ──▶ Console
                                            │
                                  one event stream
                                            │
                                     Router (manager)
                                   plan · assign · answer
                                            │
                          dispatch ──▶ worker session (own worktree, own branch)
                                            │
                      plan report (wait) ──▶ implement ──▶ submission (verification)
                                            │
                     person: approve / request_changes / reject  (optional preview and delivery)
```

The human gate is hard. The Router may plan, assign, answer and escalate; the system does
**not** approve a submission or merge code for anyone. Every step — reply, action, tool
call, decision — lands in one decision ledger.

**Current state:** version 2.0.0 is the rebuilt control plane: three session layers
(conversations, project sessions, worker sessions), asynchronous conversations,
subscriptions and queued steering, proactive feedback and cross-conversation todos,
concurrency queueing, verification/scope gates with overrides, scoped pinned memory,
rolling summaries, local/container/daemon drivers, intake filtering and Watchdog findings.
See [status.md](status.md) and the [roadmap](../ROADMAP.md).

## The workbench

The console has four working pages plus an about page, each answering one question:

| Page | Question | Contains |
| --- | --- | --- |
| **对话** | What does the manager say across my conversations, and what needs me? | Conversation sidebar with todo badges; message stream with attached project sessions; right rail with core state, cross-conversation todos and newest works |
| **工作项** | Where is this work, and what do I decide? | Status and project-session filters, plan decisions, submission review with verification/scope/override gates, dispatch/steer/cancel, reports, sessions, the ledger |
| **记忆** | What does the Router remember? | Scoped memories (global / project session / work): recall, pin, edit, forget |
| **流水** | What just happened? | The event stream, the decision ledger and Watchdog findings |

Internal mechanics do not get a user-facing settings page; they are either data or need a
more precise entry point.

## What it is not

- Not a chatbot: chat is one way in; the durable objects are work items, reports,
  submissions and the ledger.
- Not a coding-agent harness or an IDE: the worker runs an agent CLI you already use.
- Not CI/CD: it does not push, merge or release for you.
- Not a general multi-tenant agent platform, and not an org chart of separate agents.
- Not tied to one forum, chat, issue tracker or repository host. Those are inputs, adapters
  or deployment choices, not the core.

## Product principles

1. **One screen answers "who is doing what, where is it stuck".**
2. **Every number opens the object behind it.**
3. **The system stays quiet; it speaks when a person needs to act.**
4. **Human review is the hard gate; buttons state their consequence.**
5. **An empty state says what to do next, not just "no data".**
6. **Failures are visible**: failed workers, refused actions and timeouts say why, on screen
   and in the ledger.
7. **The ledger is the truth**: anything the Router did can be traced to an event and a
   decision.
8. **A source is an adapter, not a core assumption**.

## What success looks like

- Time from an event arriving to a human accepting the change.
- How long submissions wait for review.
- First-pass acceptance rate (approved before any `request_changes`).
- How many things get stuck (failed workers, plans waiting, budget exhausted).
- How many times a day a person has to intervene.
