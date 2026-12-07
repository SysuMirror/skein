"""Pilot-delivery e2e: pushing nodes, a forge, failures, slow Git and A→B rounds.

Everything test_e2e_real_node.py proves, plus the P0 pilot sections that need a real
remote: the node pushes fix branches to a bare origin, the control plane opens draft
PRs through a fake-but-real-HTTP forge, a broken remote is a visible and unreleasable
state that recovers, a 500ing forge leaves durable retry state that a restart
converges, two deliveries A→B on one thread make the old candidate stale, and slow
pushes keep heartbeats alive.

Run with ``SKEIN_E2E=1 python -m pytest tests/test_e2e_pilot_delivery.py -q`` after
``npm install`` in services/node-agent. ``SKEIN_E2E_SLOW_GIT`` (seconds, default 3)
stretches every push to the origin — the pilot runs 60, CI runs 3.
"""

from __future__ import annotations

import contextlib
import os
import threading
import time
from pathlib import Path

import pytest
from e2e_support import FakeForge, PilotStack, Repos

pytestmark = pytest.mark.e2e

SLOW_GIT_S = max(1.0, float(os.environ.get("SKEIN_E2E_SLOW_GIT", "3")))


@pytest.fixture()
def stack(tmp_path: Path):
    repos = Repos(tmp_path)
    forge = FakeForge()
    made = PilotStack(tmp_path, repos, forge)
    try:
        made.start()
        yield made
    finally:
        forge.stop()
        made.stop()


@pytest.mark.skipif(
    os.environ.get("SKEIN_E2E") != "1",
    reason="set SKEIN_E2E=1 to run the real node + repository e2e",
)
def test_a_pushed_delivery_opens_a_draft_pr_and_approves(stack: PilotStack):
    ticket_id, detail = stack.deliver("Fix the calculator for PR delivery")
    receipt = detail["receipt"]
    assert receipt["pushed"] is True, detail
    assert receipt["pr_url"].startswith("http://forge.test/pull/")
    assert receipt["pr_base"] == "main"
    # The forge was asked for a draft PR, and the delivery records that exact PR.
    assert stack.forge.pulls and stack.forge.pulls[0]["draft"] is True, stack.forge.pulls
    # The remote branch ends exactly at the head the receipt names.
    assert stack.repos.remote_head(f"refs/heads/{receipt['branch']}") == receipt["head_sha"]
    assert stack.repos.clone  # the working clone exists for the assertions above
    approved = stack.review(ticket_id, "approve")
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "done"


@pytest.mark.skipif(
    os.environ.get("SKEIN_E2E") != "1",
    reason="set SKEIN_E2E=1 to run the real node + repository e2e",
)
def test_a_broken_remote_is_visible_unreleasable_and_recovers(stack: PilotStack):
    stack.repos.break_origin()
    broken_id, broken = stack.deliver("Deliver while the remote is gone")
    receipt = broken["receipt"]
    assert receipt["pushed"] is False
    assert receipt["push_error"], "the push failure must be visible on the receipt"
    # A delivery that never reached the remote cannot be approved: the control
    # plane's own check of the candidate head fails (it fetches from the origin),
    # or the delivery gate refuses it.
    refused = stack.review(broken_id, "approve")
    assert refused.status_code == 409, refused.text
    assert "control_verification_required" in refused.text or "delivery_required" in refused.text

    stack.repos.restore_origin()
    ticket_id, recovered = stack.deliver("Deliver after the remote returns")
    receipt = recovered["receipt"]
    assert receipt["pushed"] is True, recovered
    assert stack.repos.remote_head(f"refs/heads/{receipt['branch']}") == receipt["head_sha"]
    approved = stack.review(ticket_id, "approve")
    assert approved.status_code == 200, approved.text


@pytest.mark.skipif(
    os.environ.get("SKEIN_E2E") != "1",
    reason="set SKEIN_E2E=1 to run the real node + repository e2e",
)
def test_a_500ing_forge_leaves_durable_state_that_a_restart_converges(
    tmp_path: Path, stack: PilotStack
):
    stack.forge.fail_next_creates(1)
    ticket_id, detail = stack.deliver("Deliver while the forge 500s")
    receipt = detail["receipt"]
    assert receipt["pushed"] is True
    assert receipt["pr_url"] == ""
    assert "forge exploded" in str(receipt.get("pr_error") or ""), detail
    assert int(receipt.get("pr_retry_count") or 0) >= 1
    # Without a draft PR the delivery is not approvable.
    refused = stack.review(ticket_id, "approve")
    assert refused.status_code == 409, refused.text

    # A control-plane restart retries the pending PR at startup and converges. The
    # durable backoff (unit-tested) would hold the retry for 30s; the operator here
    # marks it due now, as the manual retry path does.
    stack.force_pr_retry(ticket_id)
    stack.restart_control()
    deadline = time.monotonic() + 30
    recovered = None
    while time.monotonic() < deadline:
        recovered = stack.detail(ticket_id)
        if (recovered.get("receipt") or {}).get("pr_url"):
            break
        time.sleep(0.5)
    receipt = (recovered or {}).get("receipt") or {}
    assert receipt.get("pr_url", "").startswith("http://forge.test/pull/"), recovered
    assert receipt.get("pr_error") == "" and receipt.get("pr_retry_count") == 0
    approved = stack.review(ticket_id, "approve")
    assert approved.status_code == 200, approved.text
    assert stack.forge.create_calls >= 2  # the failed call plus the retry


@pytest.mark.skipif(
    os.environ.get("SKEIN_E2E") != "1",
    reason="set SKEIN_E2E=1 to run the real node + repository e2e",
)
def test_two_rounds_a_then_b_on_one_thread_make_the_old_candidate_stale(
    stack: PilotStack,
):
    """A→B: deliver A, release, follow up on the same thread for B, then review.

    Approving A after B landed must fail with 409 review_changed; approving B — the
    candidate a person actually saw — must succeed and finish the ticket.
    """
    ticket_id, first = stack.deliver("Round A: fix the calculator")
    first_candidate = first["review"]["candidate"]
    assert first_candidate["head_sha"] == first["receipt"]["head_sha"]

    second = stack.followup(ticket_id, "Round B: also cover negative numbers")
    assert second["ticket"]["id"] == ticket_id, "the follow-up must stay on the ticket"
    second_candidate = second["review"]["candidate"]
    assert second_candidate["candidate_id"] != first_candidate["candidate_id"]
    assert second_candidate["head_sha"] != first_candidate["head_sha"], (
        "the resumed worker must produce a new head on top of A's"
    )
    assert second_candidate["head_sha"] == second["receipt"]["head_sha"]
    assert (
        stack.repos.remote_head(f"refs/heads/{second['receipt']['branch']}")
        == second_candidate["head_sha"]
    )

    stale = stack.review(ticket_id, "approve", candidate=first_candidate)
    assert stale.status_code == 409, stale.text
    assert "review_changed" in stale.text

    approved = stack.review(ticket_id, "approve", candidate=second_candidate)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "done"


@pytest.mark.skipif(
    os.environ.get("SKEIN_E2E") != "1",
    reason="set SKEIN_E2E=1 to run the real node + repository e2e",
)
def test_slow_pushes_keep_heartbeats_alive(tmp_path: Path):
    repos = Repos(tmp_path)
    forge = FakeForge()
    made = PilotStack(tmp_path, repos, forge)
    try:
        made.start(slow_git_s=SLOW_GIT_S)
        # Sample the control plane's last_seen for the node while the delivery runs;
        # a node blocked on synchronous Git would stop heartbeating for the whole push.
        samples: list[tuple[float, float]] = []
        stop = threading.Event()

        def sample() -> None:
            while not stop.is_set():
                # Sampling must never fail the test; a missed tick is just a gap.
                with contextlib.suppress(Exception):
                    samples.append((time.time(), float(made.node_row()["last_seen"])))
                stop.wait(0.25)

        sampler = threading.Thread(target=sample, daemon=True)
        sampler.start()
        try:
            ticket_id, detail = made.deliver("Deliver through a slow push", timeout=120.0)
        finally:
            stop.set()
            sampler.join(timeout=5)
        receipt = detail["receipt"]
        assert receipt["pushed"] is True, detail

        # The pre-receive hook really stalled this push: it recorded its own start/end.
        events = repos.hook_events()
        starts = [stamp for kind, stamp in events if kind == "start"]
        ends = [stamp for kind, stamp in events if kind == "end"]
        assert starts and ends, f"the slow hook never ran (events={events})"
        push_start, push_end = min(starts), max(ends)
        assert push_end - push_start >= SLOW_GIT_S * 0.8, f"hook did not stall: {events}"

        # Heartbeats advanced *inside* the push window: the node stayed live on the
        # WebSocket while Git ran, rather than going quiet until the push finished.
        inside = [
            (stamp, seen)
            for stamp, seen in samples
            if push_start + 0.5 <= stamp <= push_end - 0.5
        ]
        assert len(inside) >= 2, (
            f"no heartbeat samples inside the push window {push_start}..{push_end}: {samples}"
        )
        advance = inside[-1][1] - inside[0][1]
        assert advance >= 0.5, f"last_seen did not advance during the push: {inside}"

        assert repos.remote_head(f"refs/heads/{receipt['branch']}") == receipt["head_sha"]
        approved = made.review(ticket_id, "approve")
        assert approved.status_code == 200, approved.text
    finally:
        forge.stop()
        made.stop()
