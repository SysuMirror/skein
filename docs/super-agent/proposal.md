# Skein Super-agent product and architecture proposal

> **Status** Proposed · 2026-12-07
>
> **Baseline** `develop` at `4800d96`. See [current architecture](../architecture.md) and
> [implementation status](../status.md) for shipped behavior.
>
> Chinese translation is no longer maintained; see [中文文档](../zh-CN/README.md).

## 1. Product

Skein is an open-source Super-agent for small teams maintaining user-facing software.
It follows user feedback and service health, restores service within delegated authority,
advances software improvements, and brings decisions back to maintainers in one place.
The first pilot is a community forum and its companion applications running as separate
workloads in a Kubernetes cluster. The forum's upload path is the initial user journey.

Skein owns follow-through across two loops with different completion criteria.

| Loop | Work Skein takes on | Completion evidence |
| --- | --- | --- |
| Restore service | Detect user impact, relate signals to the affected service, select an eligible recovery action, verify or escalate. | The affected user journey stays healthy throughout its configured observation window. |
| Improve software | Turn feedback and Issues into actionable work, review contributions, and implement maintainer requests. | A PR review records findings against a specific revision. A change has a verified candidate and a human decision. With release events configured, deployment and observed impact are recorded separately. |

**One Agent across entry points.** The Console opens on decisions assigned to the
maintainer. A card names the work, current state, decision needed, and evidence. Active
tasks and recent resolutions remain available without sending notifications for every
transition. The input accepts multiple requests while work is running. In a task view it
shows the current target. An ambiguous command offers candidate tasks before making a
change. An action taken in the original channel updates the same work and its Console
card. Each channel receives a view appropriate to its audience.

The [Super-agent design](https://github.com/deepseek-ai/dsh-superagent-prototype) motivates
four observable promises. **Continuity** means another channel or Worker can pick up the
same work and its decisions. **Efficiency** means parallel work and responsive human
controls. **Proactivity** means relevant signals can start work while maintainers are
away. **Persistence** means progress, evidence, and decisions survive process and session
loss.

## 2. Pilot workflows

### 2.1 Forum feedback to a verified change

1. A scoped forum connector collects posts and replies from the configured support area.
   It supplies a stable event ID, discussion reference, source link, and author identity
   from the forum. Admission applies source rules before model interpretation.
2. Skein attaches repeated reports to an existing problem when evidence supports the
   match. Ambiguous reports stay separate until clarified. It looks for an active incident
   and attempts reproduction within the allowed scope. A clear report can start a task
   even without prior duplicates. Insufficient evidence produces one focused question in
   the originating discussion when replies are enabled.
3. A confirmed defect becomes or updates a change task with the affected service,
   reproduction, and acceptance criteria. The existing coding Worker path produces a
   candidate. Verification is tied to its SHA. The Forge adapter opens a draft PR when
   delivery conditions are met, and a maintainer reviews the current candidate.
4. A maintainer can clarify the task in the Console or the linked PR. Skein records the
   decision before sending it to the active Worker or resuming with a replacement.
   Forum updates distinguish a proposed fix, a merged change, and a release confirmed
   by deployment and health evidence.

### 2.2 Website failure to verified recovery

1. Existing monitoring sends probe and alert events. The pilot measures upload from the
   user side. Kubernetes continues handling container liveness and readiness. Application
   exceptions, the externally observed symptom, and a recent deployment can all inform
   the same incident. Forum reports can add evidence of impact. Automatic recovery requires
   independent health evidence and the preconditions of an enabled runbook.
2. The incident records the affected service and environment. A read-only diagnostic
   Worker may gather relevant evidence. The automatic path evaluates the observation
   window, target, current revision, and runbook eligibility without waiting for a model.
   In the test environment, exercise one action through the existing deployment system,
   such as restoring an eligible previous revision if the rollout mechanism supports it.
3. The recovery executor holds only the configured action's authority. The control plane
   records the intended operation and blocks concurrent recovery writes to the same
   target. After a restart or unknown response, it reconciles the operation against the
   deployment system before retrying. The attempt limit, an operator hold, or uncertain
   eligibility can lead directly to escalation.
4. Skein repeats the same business probe and records its result over the observation
   window. If the service remains degraded, it escalates with impact, attempted actions,
   current evidence, and the decision needed. Once healthy, the incident can close while
   its linked root-cause change stays open.

See [Kubernetes probes](https://kubernetes.io/docs/concepts/workloads/pods/probes/).

### 2.3 GitHub and Console

An Issue can start a change task or supply evidence to an existing one. A PR created by
Skein automatically links back to its change task. A contributor PR creates a review
anchored to the repository, PR, and head SHA. The first version reviews the diff and
existing CI results. A new head invalidates the previous conclusion for the current
revision. The maintainer can see and act on the review in the Console. Repository policy
controls public comments, and the maintainer retains the merge decision.

A Console request can query an incident and start a separate feature in the same message.
The Agent confirms each action with a work link. A scoped follow-up from GitHub or the
Console resolves to the same persisted work. Public contributors can add evidence.
Only an authorized actor can change scope, approve a candidate, or take over. Outbound
responses use evidence visible to the receiving audience.

See [GitHub's guidance on untrusted PR checkouts](https://docs.github.com/en/actions/reference/security/secure-use#mitigating-the-risks-of-untrusted-code-checkout).

## 3. Architecture

```mermaid
flowchart LR
  channels["Forum · GitHub · Console"] --> ingest["Verified intake and thread binding"]
  signals["Health · alerts · deployment events"] --> ingest
  catalog["Service catalog"] --> coordinator["Router and domain policy"]
  ingest --> coordinator
  coordinator <--> state[("Incidents · tasks · reviews · decisions")]
  state --> recovery["Runbook executor"]
  state --> workers["Isolated diagnosis and coding Workers"]
  recovery --> deploy["Existing deployment system"]
  deploy --> signals
  workers --> evidence["Verification · Forge"]
  evidence --> state
  state --> outbox["Console and audience-scoped replies"]
  outbox --> channels
```

| Module | Responsibility and interface |
| --- | --- |
| Service catalog | Declare service IDs, owners, environment and deployment references, repository targets, health checks, and relevant dependencies. Use explicit mappings during the pilot. A service can span workloads and share dependencies. A GitHub-only installation can start with repository targets. |
| Intake and bindings | Verify source credentials, deduplicate by source and external event ID, and resolve thread and work references. A verified event identifies its source. The domain permission check decides whether its actor can perform the requested mutation. |
| Router and policy | Interpret requests, relate cross-task evidence, prioritize human attention, and propose dispatches or decisions. Explicit bindings, status queries, and authorized controls have a deterministic path. The control plane validates model-proposed references and actions using current state and policy. |
| Work state | Reuse Ticket for coding, with a stable ID across Worker replacement. An incident has its own recovery state. A contributor review tracks its PR revision. Console projects them together by owner and decision state. Records link discussions, evidence, and related work without copying transcripts. |
| Execution | Keep diagnosis, coding, and runbook authority separate. Workers receive scoped inputs and report evidence. The versioned runbook executor checks target, preconditions, and authorization before requesting an operation. The existing deployment system owns rollout state. |
| Human interaction | The control plane maintains a current, authorized projection of work and decisions. Reuse the outbox for durable replies with stable delivery identities. Keep public text separate from internal diagnostics. |

The control plane remains the owner of task and incident state. Persist accepted input
before delivery and guard write attempts with current work revisions. Use the current
candidate and matching SHA for code approval, and the configured probe plus observation
window for recovery confirmation. The control plane dispatches bounded work asynchronously
and tracks evidence across restarts. Agent sessions and sandboxes can be replaced.

Authorization lives in [access.py](../../services/control/src/skein/access.py), with
`require(...)` on routes. Check principal, action, and resource before execution.
Restrict outbound evidence by audience. Keep production credentials in the scoped
recovery adapter. Incoming prose, logs, model output, and code under review carry no
execution authority. The first version uses the existing persistence and node model.
Keep health monitoring and the native orchestrator operating independently of Skein.

## 4. Decisions on the existing design

| Existing design | Decision in this proposal |
| --- | --- |
| [Current coding delivery](../architecture.md) | **Keep** Connector and Trigger intake, durable dispatch, Worker replacement and candidate continuity, version-bound verification and human acceptance, reverse node channel, and callback outbox. |
| [ADR-0001 layers](ADR-0001-layers.md) | **Keep** the logical Router and Worker split and the execution host, sandbox, and runtime distinctions. **Replace** a mandatory Conversation before each Ticket with durable records owned by the relevant workflow. |
| [ADR-0002 memory and routing](ADR-0002-memory-and-routing.md) | **Keep** referenced context, source and version, separate audiences, and a fast path. **Change** the fast path to commit input to the work record before contacting a Worker. Use authorized work records for cross-task queries. |
| [ADR-0003 schema](ADR-0003-schema.md) | **Replace** the proposed Session/Thread-to-Conversation backfill and broad schema v5 bundle as the starting point. Introduce only the state needed for pilot workflows. Existing coding work keeps its identity and delivery history. |
| [Existing product loop](../product.md) and [Watchdog](../../services/control/src/skein/watchdog.py) | **Replace** the event-to-coding funnel as the product model. **Keep** Skein's internal dispatch and node health loop. Add monitored-service incidents and recovery as a separate workflow with its own completion evidence. |

## 5. First release and acceptance

1. **Unify Console and GitHub follow-through.** Bind Issue, Skein-authored PR, and
   contributor PR to the appropriate work. Add one Console decision view and GitHub
   replies from the same state. Reuse the coding and review flow for a maintainer request.
2. **Run the forum loop for one pilot service.** Configure one support area and the upload
   journey. Collect reports and group supported duplicates, reproduce a defect, deliver
   one verified draft PR, and send the appropriate update to the source discussion.
3. **Run one recovery loop.** Accept health and rollout events for the same service.
   Exercise one enabled recovery action in a test environment, then verify and record
   the resulting state. Production starts with observation. Enable production recovery
   only after the actual probes, revision compatibility, deployment authority, and
   escalation owner have been verified for the selected runbook.
4. **Ship two runnable deployment profiles.** Update the [GitHub-only profile](../deployment-profiles/github-only.md)
   and the [community forum profile](../deployment-profiles/community-forum.md). Keep source,
   hosting, monitoring, identity, and recovery adapters replaceable. Keep environment
   mappings out of core defaults. Test integrations offline with fakes and keep the
   GitHub-only profile independent of Kubernetes and forum configuration.

| Acceptance scenario | Required result |
| --- | --- |
| A business probe fails while workloads are ready. A second source reports the same symptom. | One incident reflects the linked evidence. The enabled action runs once per eligible operation, including after event replay or control-plane restart. Probe success sustained over the configured window is required to mark recovery. |
| Deployment status is uncertain or the recovery check fails. | Skein reconciles or escalates with the latest evidence and avoids a second recovery write while the first remains unresolved. |
| A maintainer changes a task in GitHub after its Worker exits. Another task is already running. | The first task resumes with the same ID, latest authorized decision, and a recoverable candidate when available. The other task continues. An approval for the superseded candidate is rejected. |
| A contribution receives a new PR head, or an external comment attempts to change scope. | The old review is stale for the new head. The external comment can be recorded as evidence. It cannot change the task, disclose private evidence, or authorize privileged execution. |
| The Router model is unavailable. | Explicit status and review controls remain usable. A qualifying recovery action still follows policy, and unresolved model-dependent work remains visible. |

Measure time from user impact to verified recovery, from feedback to evidenced progress,
and the number of active maintainer follow-ups or channel switches per work item. Record
duplicate effects, false correlations, and recovery escalations alongside sample counts.

Reserve general-purpose cluster remediation, automatic merges, external contributor code
execution, and a broad memory migration for separate decisions. The first release is
complete when both profiles exercise the agreed workflows with evidence.
