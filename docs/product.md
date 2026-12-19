# What Skein is for

> One sentence, one loop, three work surfaces. Product decisions defer to this page.

## One sentence

**Turn an event from any source into a reviewed coding-agent change a person can accept.**

Not "another agent platform", and not a ticket tracker. Skein does one thing: starting from a
real event — a chat message, an issue, a forum post, a monitoring alert — it turns the
accepted ones into tickets, dispatches isolated coding workers, verifies the result, and
delivers a draft pull request with evidence back to a human.

## Who it is for

- Maintainers of a small team — typically one to three people.
- Who answer three questions every day: **what needs me now? who is doing what? where is it
  stuck?**
- Whose feedback is scattered across a forum, a chat, an issue tracker, CI and monitoring,
  and who do not want to hand their code or their gate to a hosted agent.
- Without assuming a dedicated SRE, multi-tenancy, or anyone with time to read long logs.

## The loop

```text
event from any source (chat / issue / forum / CI / monitoring / email / webhook)
      │
      ▼
connector (verify, normalize, idempotent external id)
      │
      ▼
trigger → thread → ticket (deduplicated; a thread groups follow-ups)
      │
      ▼
dispatched to an isolated coding-agent worker on a node
      │
      ▼
delivery (branch, commits, diffstat, verification evidence)
      │
      ▼
human acceptance (approve / reject)
```

The human gate is hard. The system may collect, judge and execute automatically; it does
**not** merge code for anyone.

**Current state:** connectors submit triggers through `POST /api/v1/triggers` (plus the
signed GitHub webhook); deterministic admission creates, records or ignores them; Thread
write bindings route follow-ups to the same worker; and the Router (`off` / `rules` /
`model`) answers in the console, dispatches staged tickets and, with
`SKEIN_ROUTER_INTAKE=1`, makes batched intake decisions. See [status.md](status.md) and the
[roadmap](../ROADMAP.md).

## Three work surfaces

The main navigation has three entries, answering three different questions:

| Surface | Question | Contains |
| --- | --- | --- |
| **Today** | What should I do now? | Awaiting review, stuck dispatches, what is running |
| **Tickets** | Where did this get to? | Ticket list, detail, dispatch, review, delivery card |
| **Operations** | Who is running what, where is it stuck? | Overview map, recent dispatches, nodes, worker sessions, event stream, signals |

Internal mechanics (admission policies, Router memory, execution overrides) do not get a
user-facing page; they are either data or need a more precise entry point than a generic
settings page.

## What it is not

- Not a chatbot: chat is one possible source; the main interface is tickets and state.
- Not a coding-agent harness or an IDE: the worker is an adapter around an agent you
  already use.
- Not CI/CD: it does not merge or release for you.
- Not a general multi-tenant agent platform.
- Not tied to one forum, chat, or issue tracker. Those are connectors and deployment
  profiles, not the core.
- Not a dashboard: metrics exist only where they point at an action. The Today map is
  navigation — every point opens the object it represents.

## Product principles

1. **One screen answers "who is doing what, where is it stuck".**
2. **Every number opens the object behind it.**
3. **The system stays quiet; it speaks when a person needs to act.**
4. **Human review is the hard gate; buttons state their consequence.**
5. **An empty state says what to do next, not just "no data".**
6. **Failures are visible**: failed dispatches and failed PRs say why, on screen and in the
   audit trail.
7. **Zero configuration works**: with nothing configured, the core loop still runs.
8. **A source is an adapter, not a core assumption**: the same product works for a
   community forum, a GitHub-only team, or an internal monitoring system.

## What success looks like

- Time from an event arriving to a human accepting the change.
- How long accepted-for-review items wait.
- First-pass acceptance rate.
- The share of events that should not have been opened as tickets.
- How many things get stuck (dispatch timeouts, offline nodes).
- How many times a day a person has to intervene.
- Cross-repository change success (once ChangeSets exist).
