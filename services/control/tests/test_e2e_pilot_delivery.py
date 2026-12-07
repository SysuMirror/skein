"""Pilot-delivery e2e: pushing nodes, a forge, failures and slow Git.

Everything test_e2e_real_node.py proves, plus the P0 pilot sections that need a real
remote: the node pushes fix branches to a bare origin, the control plane opens draft
PRs through a fake-but-real-HTTP forge, a broken remote is a visible and unreleasable
state that recovers, a 500ing forge leaves durable retry state that a restart
converges, and slow pushes keep heartbeats alive.

Run with ``SKEIN_E2E=1 python -m pytest tests/test_e2e_pilot_delivery.py -q`` after
``npm install`` in services/node-agent. ``SKEIN_E2E_SLOW_GIT`` (seconds, default 3)
stretches every push to the origin — the pilot runs 60, CI runs 3.
"""

from __future__ import annotations

import os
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
    # A delivery that never reached the remote cannot be approved.
    refused = stack.review(broken_id, "approve")
    assert refused.status_code == 409, refused.text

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
def test_slow_pushes_keep_heartbeats_alive(tmp_path: Path):
    repos = Repos(tmp_path)
    forge = FakeForge()
    made = PilotStack(tmp_path, repos, forge)
    try:
        made.start(slow_git_s=SLOW_GIT_S)
        started = time.monotonic()
        ticket_id, detail = made.deliver("Deliver through a slow push", timeout=120.0)
        elapsed = time.monotonic() - started
        receipt = detail["receipt"]
        assert receipt["pushed"] is True, detail
        # The push really went through the sleeping hook.
        assert elapsed >= SLOW_GIT_S, f"push finished in {elapsed:.1f}s; hook did not run"
        assert repos.remote_head(f"refs/heads/{receipt['branch']}") == receipt["head_sha"]
        # Heartbeats every second survived a multi-second push: the node stayed online.
        assert made.node_online(), made.log_tail("node") + made.log_tail("control")
        approved = made.review(ticket_id, "approve")
        assert approved.status_code == 200, approved.text
    finally:
        forge.stop()
        made.stop()
