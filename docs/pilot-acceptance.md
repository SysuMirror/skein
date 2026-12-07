# Pilot acceptance (P0)

> The release evidence for the delivery pilot. Every section runs against the real pilot
> deployment of [deployment-profiles/pilot.md](deployment-profiles/pilot.md) — CI cannot
> produce it, and none of it is asserted in the offline test suite. Archive the JSON
> output of each section with the release.

The driver is `deploy/scripts/pilot_acceptance.py` (standard library only). It reads the
master token from the environment and never prints it. Human-only actions (review,
approve) are performed by a signed-in person; where a section needs to drive one
deterministically it takes `--review-headers` with the pilot authenticator's headers.

```bash
export SKEIN_TOKEN=<master token>
BASE=http://127.0.0.1:7800
python -I deploy/scripts/pilot_acceptance.py --base $BASE <command…>
```

| Command | Section | Passes when |
| --- | --- | --- |
| `preflight --node n-pilot --repo-target app` | 1. Preflight | ready, the node online, the repo target served |
| `deliver --title "…" --repo-target app` | 2. Delivery | ticket reaches `review` with a receipt (branch, head, verifications, PR) |
| `verify --ticket <id> --repo /srv/skein-node/repos/app` | 3. Gates | verifications passed; remote `refs/heads/<branch>` head == receipt head; draft PR recorded with its base; the master token is refused by review |
| `followup --ticket <id> --title "…"` | 4. Follow-up | retained worker: direct steer; released worker: resume dispatched from the candidate head |
| `expect-stale --ticket <id> --review-headers '<json>'` | 5. Stale candidate | reviewing anything but the current candidate fails `409 review_changed` |

## 1. Preflight

Run before every session. Checks `/health/ready`, that the node is online and serves the
repo target. No ticket is created.

## 2. Delivery, twice (A→B)

Run `deliver`, approve as a signed-in owner in the console, then run `deliver` again with
a different title. Both rounds must end in `review` with a receipt whose `head_sha` is
the exact remote branch head and whose draft PR has the configured base. Two consecutive
rounds prove the loop is repeatable, not lucky.

## 3. Gates on a ticket in review

`verify` re-reads the ticket and, when `--repo` points at a clone of the pilot
repository, compares `git ls-remote` output with the receipt. It also proves the review
endpoint refuses the master token (`sign_in_required`): approval is a human action.

## 4. Follow-up after review

With the worker retained, `followup` is delivered as a direct steer. Release the worker
first (or run with retain off) and the same command becomes a resume: a new worker is
dispatched from the candidate head the reviewer was revising — the ticket id never
changes.

## 5. Stale candidate

After any superseding candidate, `expect-stale` approves the previous head and must get
`409 review_changed`. A pilot run of section 2 that produces a second candidate (a
follow-up) provides the setup.

## 6. Push and PR failure recovery

These two sections are driven by breaking the environment, not by the driver:

- **Push failure**: make the remote unreachable (revoke the node's push rights or point
  `origin` at a dead URL), deliver, and observe the receipt's `pushed=false` with
  `push_error`. Restore the remote; the next delivery must succeed. The failed delivery
  must never be approvable as delivered.
- **PR failure**: revoke the forge token and deliver. The dispatch row must show the
  durable `pr_error`/`pr_retry_count` state (visible in the ticket receipt), the PR is
  not created, and after the control plane is restarted with the token restored the
  pending PR is rebuilt within the recovery window (60 s loop) and the state clears.

## 7. Slow Git and the backup drill

- **Slow Git**: with a repository big enough that evidence collection takes tens of
  seconds (or a `pre-receive` hook that sleeps), the node must keep heartbeats — the
  control plane never marks it offline — and a cancel during collection must be
  honoured. The remote branch must end at the receipt's head SHA.
- **Backup drill**: run `deploy/scripts/backup-skein.sh`, then, with the control plane
  stopped, `python -I deploy/scripts/restore-skein.py --backup-dir <dir> --db <db>`.
  The restore verifies checksums, integrity and sampled blobs before touching anything,
  moves the current database (and its `-wal`/`-shm`) aside, and the restored database
  must carry the tickets from the session. Repeat with the control plane running: the
  restore must refuse — the database probe notices the held-open WAL even when the
  command passes no `--control-url`.

## Evidence

Archive each section's JSON plus: the two review approvals (who, when), the push/PR
failure observations, heartbeat timestamps during slow Git, and the restore output. A
pilot passes when every section passes twice consecutively (A→B, then A→B again).

## 8. P2 closed loops (offline suite evidence)

The P2 loops are proven by the offline suite on this tree, not by the live driver:

- **Forum → fix → original thread**: `tests/test_forum_connector.py` (trigger submit,
  signed callback, marker/delivery dedup before posting back) composed with
  `tests/test_replies_delivery.py` (one sanitized reply per event through the outbox).
- **Recovery observe / execute**: `tests/test_recovery.py` (observe never executes;
  execute writes exactly once; restart → unknown; reconcile before retry; observation
  window; execute→rollback drill) and `tests/test_recovery_api.py` (off = 404,
  `recovery.operate` is signed-in only).
- **External PR head / 409**: `tests/test_external_pr_review.py` (new head stales old
  verdicts; approving an old head is `409 stale_head`; public comment at most once).
- **Joint degradation**: model gateway down plus recovery active —
  `tests/test_router.py::test_state_reports_degradation_and_pending_work` (explicit
  commands still answer, decisions park) alongside the recovery reconcile tests above;
  both behaviours hold in the same process because they share no state.
- **Production defaults are closed**: `SKEIN_RECOVERY=off`, `SKEIN_INCIDENTS=0`,
  `SKEIN_PR_REVIEW=off`, `SKEIN_PILOT_METRICS=0` — asserted in the config tests.

## 9. Pilot metrics

`GET /internal/metrics/pilot` (behind `SKEIN_PILOT_METRICS=1`) returns the read-only
snapshot for the weekly pilot review: sample sizes, feedback→progress ratio, channel
switches, ambiguous merges, recovery escalations, reopened incidents and
impact→probe duration. Ratios under 20 samples carry `small_sample: true` — they are
observations, not conclusions. Definitions live in [pilot-metrics.md](pilot-metrics.md).
