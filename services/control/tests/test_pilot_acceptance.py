"""The pilot acceptance driver talks to a real control plane over real HTTP.

The app is the normal test rig (in-process database, header authenticator) but the
driver runs as a subprocess and speaks HTTP to a live uvicorn server, exactly as an
operator would against the pilot deployment. Nothing here needs network access.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import uvicorn
from channel_helpers import FIRST_RESULT, FakePR, FakeWS, dispatched, worker_row
from helpers import NODE_TOKEN, TOKEN, make_app

from skein import scheduler

REPO_ROOT = Path(__file__).resolve().parents[3]
DRIVER = REPO_ROOT / "deploy" / "scripts" / "pilot_acceptance.py"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture()
def pilot(tmp_path):
    rig = make_app(tmp_path, name="pilot.db")
    scheduler.upsert_node(
        rig.conn, "n1", name="pilot node", repo_targets=["app"], capabilities=["steer"]
    )
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(rig.client.app, host="127.0.0.1", port=port, log_level="error", lifespan="off")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = threading.Event()
    _ = deadline  # clarity: readiness is polled on server.started below
    import time

    for _ in range(500):
        if server.started:
            break
        time.sleep(0.02)
    assert server.started
    yield rig, f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)
    rig.conn.close()


def drive(base: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "SKEIN_TOKEN": TOKEN}
    return subprocess.run(
        [sys.executable, "-I", str(DRIVER), "--base", base, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )


def review_headers() -> str:
    """Headers the header authenticator turns into a signed-in owner."""
    return json.dumps(
        {"X-Forwarded-User": "pilot-reviewer", "X-Forwarded-Role": "owner"}
    )


def review_ticket(rig) -> str:
    """Drive one ticket to review through the hub, like a node would."""
    hub = rig.client.app.state.hub
    ws = FakeWS()
    asyncio.run(
        hub._register(
            {
                "t": "node.register",
                "node_id": "n1",
                "token": NODE_TOKEN,
                "repo_targets": ["app"],
                "capabilities": ["steer"],
                "max_workers": 2,
            },
            ws,
        )
    )
    hub._pr = FakePR()
    ticket_id, result = dispatched(rig.conn, hub, ws)
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            worker_row(rig.conn, result["worker_id"]),
        )
    )
    return ticket_id


def test_preflight_passes_against_a_live_control_plane(pilot):
    _, base = pilot
    done = drive(base, "preflight", "--node", "n1", "--repo-target", "app")
    assert done.returncode == 0, done.stdout + done.stderr
    evidence = json.loads(done.stdout)
    assert evidence["section"] == "preflight" and evidence["ok"] is True
    names = {check["name"] for check in evidence["checks"]}
    assert {"ready", "nodes", "node-online", "repo-target"} <= names


def test_preflight_fails_when_the_repo_target_is_not_served(pilot):
    _, base = pilot
    done = drive(base, "preflight", "--repo-target", "not-served")
    assert done.returncode == 1
    evidence = json.loads(done.stdout)
    assert evidence["ok"] is False
    failed = {check["name"] for check in evidence["checks"] if not check["ok"]}
    assert "repo-target" in failed


def test_preflight_reports_an_unreachable_control_plane_as_json():
    """Evidence is JSON on stdout even when nothing answers; no traceback, no crash."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    done = drive(f"http://127.0.0.1:{port}", "preflight")
    assert done.returncode == 1
    evidence = json.loads(done.stdout)
    assert evidence["section"] == "preflight" and evidence["ok"] is False
    failed = {check["name"] for check in evidence["checks"] if not check["ok"]}
    assert {"ready", "nodes"} <= failed
    assert "Traceback" not in done.stderr


def test_verify_passes_the_gates_on_a_ticket_in_review(pilot):
    rig, base = pilot
    ticket_id = review_ticket(rig)
    done = drive(
        base, "verify", "--ticket", ticket_id, "--skip-control-verification"
    )
    assert done.returncode == 0, done.stdout + done.stderr
    evidence = json.loads(done.stdout)
    assert evidence["ok"] is True
    checks = {check["name"]: check for check in evidence["checks"]}
    assert checks["ticket-in-review"]["ok"]
    assert checks["verification-passed"]["ok"]
    # The master token is a machine credential; review must have refused it.
    assert checks["machine-review-refused"]["ok"]
    assert TOKEN not in done.stdout + done.stderr


def test_expect_stale_refuses_a_wrong_head(pilot):
    rig, base = pilot
    ticket_id = review_ticket(rig)
    done = drive(
        base, "expect-stale", "--ticket", ticket_id, "--review-headers", review_headers()
    )
    assert done.returncode == 0, done.stdout + done.stderr
    evidence = json.loads(done.stdout)
    assert evidence["ok"] is True
    assert evidence["response"]["status"] == 409
    assert "review_changed" in json.dumps(evidence["response"]["detail"])


def test_expect_stale_requires_human_headers(pilot):
    rig, base = pilot
    ticket_id = review_ticket(rig)
    done = drive(base, "expect-stale", "--ticket", ticket_id)
    assert done.returncode == 1
    evidence = json.loads(done.stdout)
    assert "review-headers" in evidence["error"]
    # The ticket is untouched.
    row = rig.conn.execute(
        "SELECT status FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()
    assert row["status"] == "review"


def test_followup_steers_a_retained_worker_directly(pilot):
    rig, base = pilot
    ticket_id = review_ticket(rig)
    done = drive(base, "followup", "--ticket", ticket_id, "--title", "Also cover zero")
    assert done.returncode == 0, done.stdout + done.stderr
    evidence = json.loads(done.stdout)
    assert evidence["ok"] is True
    assert evidence["ticket_id"] == ticket_id
    assert evidence["created"] is True
    # The ticket's own (source, thread_key) was reused: the trigger is on the ticket.
    assert evidence["direct"] is True
    assert any(row["id"] == evidence["trigger_id"] for row in evidence["triggers"])


def test_followup_on_a_released_worker_becomes_a_resume_request(tmp_path):
    # Retain off: after the first result the worker is released, so a follow-up
    # on the review ticket must become a resume request from its candidate.
    rig = make_app(tmp_path, name="pilot-release.db", retain_workers=False)
    scheduler.upsert_node(
        rig.conn, "n1", name="pilot node", repo_targets=["app"], capabilities=["steer"]
    )
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(rig.client.app, host="127.0.0.1", port=port, log_level="error", lifespan="off")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    import time as time_module

    for _ in range(500):
        if server.started:
            break
        time_module.sleep(0.02)
    try:
        ticket_id = review_ticket(rig)
        done = drive(
            f"http://127.0.0.1:{port}", "followup", "--ticket", ticket_id, "--title", "One more"
        )
        assert done.returncode == 0, done.stdout + done.stderr
        evidence = json.loads(done.stdout)
        assert evidence["created"] is True
        assert evidence["direct"] is False
        # The node was online, so the resume request dispatched a new worker
        # immediately — from the candidate the reviewer is revising.
        row = rig.conn.execute(
            "SELECT state, reason FROM triggers WHERE id = ?", (evidence["trigger_id"],)
        ).fetchone()
        assert (row["state"], row["reason"]) == ("routed", "resume_dispatched")
        resumed = rig.conn.execute(
            "SELECT resume_head_sha FROM dispatches WHERE ticket_id = ?"
            " ORDER BY created_at DESC LIMIT 1",
            (ticket_id,),
        ).fetchone()
        assert resumed["resume_head_sha"] == "abc1234"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        rig.conn.close()


def test_deliver_reports_a_dispatch_that_never_reaches_a_node(pilot):
    _, base = pilot
    done = drive(
        base,
        "deliver",
        "--title",
        "Pilot ticket",
        "--repo-target",
        "app",
        "--dispatch-timeout",
        "2",
        "--timeout",
        "2",
    )
    assert done.returncode == 1
    evidence = json.loads(done.stdout)
    assert evidence["section"] == "deliver" and evidence["ok"] is False
    assert "dispatch" in evidence["error"]
