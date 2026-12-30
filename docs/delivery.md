# Preview and delivery

By default approval records a verdict and leaves Git to the operator. To opt in, use
a local or container driver with independent acceptance and executable verification.
Point `SKEIN_AGENT_DELIVERY` at a trusted launcher outside the repository, for example
`["/opt/control/bin/deliver"]`. Restart the control process. Use one control writer
per repository. Configure protected branches, allowed reviewers and deployment policies
in the hosting service as well.

## Reviewer workflow

1. A passing submission starts a candidate deployment. Failed tests, scope violations,
   unresolved acceptance checks and pending instructions block approval. There is no
   override in this mode. A person can retry a failed preview from the work detail.
2. Open the preview and review the change. Approve to integrate that exact commit,
   return it with feedback or reject it. A changed integration tip sends the work back
   to the same worker even when Git could merge cleanly. The worker must include the new
   tip as an ancestor. Verification runs against the new base and a fresh human verdict
   is required. Old previews are retired.
3. Release is a separate signed-in decision covering the **whole current integration
   tip**. Confirm the range first. Older work items cannot release a superseded tip.
   Check the production deployment before reporting success.

Read `delivery` on `GET /internal/agent/works/{ref}`. Send its `submission_id` and
`head_sha` with every review decision and as the JSON body of
`POST /internal/agent/works/{ref}/delivery/preview` or `.../delivery/release`.
Both operations require `work.review`. HTTP 409 indicates a blocked or conflicting
operation. Refresh before retrying. Never retry an approval against a different
submission automatically.

## Private adapter contract

The control process starts the configured argv directly, with only PATH, SYSTEMROOT
and LANG when available. It sends one JSON object on stdin with `action`, `work_id`,
`submission_id`, `base_sha` and `head_sha`. Return one JSON object on stdout
within 180 seconds and 8 KiB. Every success must echo `head_sha`. Other output is
discarded. Use a nonzero exit for failures. Persist diagnostics privately.

| Action | Required response and work |
| --- | --- |
| `preview` | Create an immutable branch and draft PR, deploy the exact revision, verify the deployed SHA and smoke tests. Return `state=ready`, `smoke=true`, `preview_url` and `pr_url`. |
| `integrate` | Verify candidate, integration tip and preview health again. Advance only from the expected base to the approved SHA. Confirm integration deployment and record the PR merge. Return `state=integrated`. If a preview expired before any push attempt, return `state=preview_failed`. On base drift return `state=conflict` or `state=stale` with `target_sha` available to the worker. |
| `close` | Close the unmerged PR if present and retire only this preview. Return `state=closed`. |
| `release` | Require the current integration tip, advance the production branch safely, then verify the deployed SHA and health. Return `state=released`. |

Make all actions idempotent by submission and SHA. An interrupted push can succeed
before the health check or response fails. Retry the same action to reconcile the
remote state. Skein blocks rejection during uncertain integration. Use the host's
incident and rollback procedures if a deployment remains unhealthy.

### Optional Git helper

[git_delivery.py](../deploy/scripts/git_delivery.py) implements one fast-forward
policy with Git 2.38 or newer and a trusted bare mirror. Set the mirror's `origin`
to the protected repository and `worker` to a read-only source of candidate objects.
Keep the worker base synchronized with the integration branch. Use a dedicated
credential helper scoped to origin. The adapter can instead use a hosting service's
native merge queue when branch policy requires it.

```python
import json
import sys
from git_delivery import deliver
from private_settings import mirror, provider

task = json.load(sys.stdin)
print(json.dumps(deliver(task, mirror, provider, integration="develop", production="main")))
```

Implement these methods in the private deployment layer. Raise on any failed check.

- `pull_request(branch, target, sha)` creates or finds the draft and returns its URL.
- `preview(branch, sha)` waits for the signed push webhook or redeploys an expired
  environment and returns its URL. `check(branch, sha)` verifies identity and smoke tests.
- `sync_base(sha)` imports the trusted tip into the worker Git object store before repair and updates the starting branch after integration.
- `merged(branch, sha)` verifies or records the host's merge and removes the preview.
  `close(branch, sha)` handles unmerged candidates, including partial deployments.

## Trust boundary

- Keep repository addresses, credentials, webhook validation, IAM, manifests and
  smoke checks outside the open-source tree and worker mounts. Use a separate
  identity for deployment. A local driver running under the same OS user is for
  trusted experiments only. Use isolated compute for untrusted changes.
- Run preview code with no delivery or production credentials, separate test data,
  per-revision storage and network limits. Require sign-in at the preview gateway.
  The launch URL is restricted to reviewers. Use HTTPS without credentials, query strings,
  fragments or bearer paths. Plain HTTP is accepted only on loopback for testing.
- Validate webhook signatures and repository identity, deduplicate events, isolate
  branch namespaces and expire abandoned environments independently. Verify the
  deployed SHA at each gate. The generic core never requests adapter URLs directly.
- The reference helper expects one integration writer and fast-forward branches.
  Enforce branch protection and prevent unreviewed writes at the host. For multiple
  writers or protected merge queues, use the hosting service's own atomic controls.

## Full application previews

The console opens `GET /internal/agent/works/{ref}/preview/{submission_id}/{head_sha}`.
Access requires a signed-in human with `work.review`, a pending submission, current
passing checks and a live deployment. Every entry is audited. Read-only clients
receive deployment status without the target URL. The response is never cached.
Redirect destinations must enforce their own login on every request.

The control process expires every ready preview seven days after it became ready.
The command can return an earlier integer `expires_at` in Unix seconds, validated
up to 31 days in the future; the earlier of the two limits applies. Access stops at
that instant. The control process looks for due environments at startup and every
30 seconds. Each project keeps at most three ready previews. When a new preview
becomes ready beyond that limit, the least recently used preview (last opened,
otherwise created) is expired. Implement the idempotent `expire` action to stop
processes, close connections and delete per-preview storage.
Return `{"state":"expired","head_sha":"..."}`. Keep the pending submission and PR.
An interrupted cleanup is retried after restart. Set an independent host deadline
as well so the runtime exits if control is down. A reviewer can start an expired,
evicted or failed preview again from the work detail. The Git provider can return a
pair of URL and deadline from `preview` and implement `expire(branch, sha)`.

For an existing artifact that requires a human verdict only, the adapter can
explicitly return `preview_only: true`. The PR URL is optional in this mode.
Approval calls `close`, records the verdict and leaves both branches untouched.
A preview-only submission cannot be released.

### Private runtime and console mounting

A trusted host can register an asynchronous `agent.delivery.preview_handler`
before starting the control service. Return `embedded: true` and a deadline
instead of a preview URL. The handler receives the submission ID, commit, signed-in
subject and either `None` for the initial GET or a JSON byte string for a POST.
It returns a Starlette response. Each request passes the same access and version
checks. Keep the handler outside the candidate checkout. Serve only a trusted
shell on the control origin. Run candidate JavaScript on a separate origin or
in an opaque sandboxed frame. Restrict messages, methods and paths to the
specific application and bind connections to the user and runtime instance.
Never forward login cookies, master tokens or arbitrary headers to the guest.

A separate control instance can be mounted under a prefix. For example, compile
the console with Vite base `/review/console/`, strip `/review` at the private
gateway and use the existing identity provider. An operator may inject
`<meta name="skein-review-portal" content="/review/">` into the primary console
HTML to show a same-origin navigation shortcut for reviewers. The gateway
must enforce authentication independently. No prefix or shortcut is required
for the default installation.

### Linux reference runner

[preview_sandbox.py](../deploy/scripts/preview_sandbox.py) starts a process with
a fresh user, network and PID namespace, an isolated filesystem root, loopback
networking, dropped capabilities, no privilege escalation and resource limits.
It requires Linux with user namespaces, util-linux, iproute2 and Python. Supply
an absolute guest executable. For example, run
`python3 -I preview_sandbox.py --root "$ROOTFS" /usr/bin/python -I /app/server.py`.
Use a clean private root per revision with pinned dependencies, a separate
build workspace and no live keys, host mounts, control sockets or shared home.
Close inherited descriptors. Use only scoped sockets for required services.
Manage the entire process group, enforce a deadline and remove the root on exit.
Per-process resource limits do not cap aggregate usage. Use cgroups, disk
quotas and stronger VM isolation for untrusted multi-tenant workloads.

## Project execution profiles

Runnable projects are Project Hub repository entries; there is no separate catalog file or
environment binding. An operator authorizes execution with a connection in the Project Hub
policy that supplies `checkout_root` and a `profile.agent` object. Agent keys use lower-case
names without the `SKEIN_AGENT_` prefix and accept native JSON arrays and objects. Use local
or container execution, independent acceptance, verification and delivery:

```json
{
  "title": "Product stack",
  "repositories": ["team/app"],
  "branches": ["develop"],
  "modes": ["stack"],
  "checkout_root": "/srv/checkouts",
  "command": ["/opt/private/provision"],
  "profile": {
    "agent": {
      "worker": "local",
      "command": ["/srv/sample/run-isolated", "{prompt}"],
      "verify": "/srv/sample/check-isolated",
      "acceptance": "repair",
      "delivery": ["/srv/sample/deliver"]
    }
  }
}
```

Execution connections require one branch, one non-inspect mode and an absolute
`checkout_root`. Enabling execution for a project calls the connection runner with
`operation: "provision"`, verifies that the prepared checkout at `checkout_root/<project id>`
reports the expected main-branch commit, builds the project config and registers its runtime
on the single shared Super Agent. Importing a repository enables execution automatically when exactly one authorized execution
connection matches; otherwise an administrator calls `POST /internal/hub/{key}/execution`
with `{"connection": "<connection id>"}`. Failed provisioning or activation is stored as a
visible execution error that can be retried.

Project settings replace host worker settings; the Router model, authentication and
permissions are shared. Use separate instances for different trust or access boundaries.
Restrict access to the policy as tightly as to executable code. Keep delivery credentials
out of workers, tests and preview guests.

Interactive previews are served from isolated artifacts built at the submitted commit.
Opening the authenticated preview route records `preview_opened_sha` and
`preview_opened_by`; approving a ready submission requires that evidence for the matching
`submission_id` and `head_sha` (`preview_not_verified` otherwise), while `pr_url` remains
the separate code-review link. Adapters that cannot build a real interactive preview return
`preview_failed` with a reason rather than a code page.

Submissions record their target project and delivery obligation (`delivery_required` and
the delivery command) in `submission_targets`. Approval requires the matching
`submission_id` + `head_sha`, fails closed with `delivery_target_unavailable` or
`delivery_config_changed` when that runtime is missing or reconfigured, and integrates the
original submission once. Preview creation uses `preview_eligible` (valid revisions, tests
and scope checks passed), while integration still requires full acceptance; this lets a
human inspect the isolated preview before acceptance evidence is complete. Each runtime's
delivery adapter reaps only previews belonging to its own project, and work-level
serialization locks the runtime's adapter so follow-ups during integration are rejected or
left for the Router rather than dropped.

All projects share one conversation list, Router, store and `/internal/agent` API; each work
item records its target project (`work_projects`) and uses that project's driver, worktrees
under `projects/<project id>/workers/` beside `SKEIN_DB`, verification, acceptance and
delivery adapter. One conversation can dispatch works to several repositories. A passed
submission launches its project's configured adapter. Approving the matching preview invokes
integration against the adapter's configured target. A changed target requires a new check
and human decision.

For embedded previews only, add `"preview_handler": "trusted_module:serve"` alongside
`agent` in the connection's `profile`. Install that module on the control process import
path. Its async callable receives submission ID, head SHA, authenticated subject and request
body bytes (`None` for GET) and returns a Starlette response. Never serve untrusted scripts
in the control origin. Isolate guests and validate all messages. The Git adapter accepts
`(None, expires_at)` from the provider for this mode; the control plane still caps the
deadline at the seven-day preview TTL and enforces the per-project LRU limit.
