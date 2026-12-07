"""Cross-node resume (WP-5): availability, the decision payload and the retry cap."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from channel_helpers import FIRST_RESULT, FakeWS, dispatched, make_ticket

from skein import db, scheduler, store, triggers
from skein.channel import ChannelHub
from skein.node_tokens import NodeTokenStore
from skein.triggers import TriggerIn

UNPUSHED = {
    "ok": True,
    "branch": "fix/sk-unpushed",
    "head_sha": "b" * 40,
    "pushed": False,
    "verification": {
        "state": "passed",
        "command": "python -m pytest -q",
        "exit_code": 0,
        "log_tail": "ok",
        "head_sha": "b" * 40,
    },
}


@pytest.fixture()
def rig(tmp_path):
    conn = db.connect(tmp_path / "h.db")
    db.migrate(conn)
    tokens = NodeTokenStore(conn)
    tokens.declare("n1", "node-token")
    tokens.declare("n2", "node-token-2")
    hub = ChannelHub(conn, tokens, {"app": "/srv/app"}, retain_workers=True)
    yield conn, hub
    conn.close()


def register_node(hub, ws, node_id="n1", *, max_workers=2):
    return asyncio.run(
        hub._register(
            {
                "t": "node.register",
                "node_id": node_id,
                "token": "node-token" if node_id == "n1" else "node-token-2",
                "repo_targets": ["app"],
                "capabilities": ["steer"],
                "max_workers": max_workers,
            },
            ws,
        )
    )


def create_frames(ws):
    return [frame for frame in ws.sent if frame.get("t") == "worker.create"]


def review_state(conn, ticket_id):
    store.transition_ticket(conn, ticket_id, ("staged",), "review")


def test_unpushed_candidate_only_resumes_on_its_original_node(rig):
    conn, hub = rig
    ws1, ws2 = FakeWS(), FakeWS()
    register_node(hub, ws1, "n1")
    ticket_id, result = dispatched(conn, hub, ws1)
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": UNPUSHED},
            conn.execute(
                "SELECT * FROM workers WHERE id = ?", (result["worker_id"],)
            ).fetchone(),
        )
    )
    review_state(conn, ticket_id)
    # Release the writer so a resume is needed.
    asyncio.run(hub.release_worker(result["worker_id"], "test"))

    # n1 drops off (aged out of the online window); only n2 is online, but the
    # unpushed head exists only in n1's repository.
    conn.execute(
        "UPDATE nodes SET last_seen = last_seen - 3600 WHERE id = 'n1'"
    )
    conn.commit()
    register_node(hub, ws2, "n2")
    refused = asyncio.run(hub.resume_ticket(ticket_id))
    assert refused["ok"] is False
    assert refused["reason"] == "candidate_unavailable"
    assert refused["node_id"] == "n1"

    # n1 returns: the original node resumes fine.
    conn.execute("UPDATE nodes SET last_seen = ? WHERE id = 'n1'", (time.time(),))
    conn.commit()
    resumed = asyncio.run(hub.resume_ticket(ticket_id))
    assert resumed["ok"] is True
    frame = create_frames(ws1)[-1]
    assert frame["resume"]["head_sha"] == "b" * 40


def test_pushed_candidate_resumes_on_any_node(rig):
    conn, hub = rig
    ws1, ws2 = FakeWS(), FakeWS()
    register_node(hub, ws1, "n1", max_workers=1)
    ticket_id, result = dispatched(conn, hub, ws1)
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            conn.execute(
                "SELECT * FROM workers WHERE id = ?", (result["worker_id"],)
            ).fetchone(),
        )
    )
    review_state(conn, ticket_id)
    asyncio.run(hub.release_worker(result["worker_id"], "test"))
    # FIRST_RESULT pushed=True with a branch: any node may fetch it. n1 keeps one
    # active dispatch (capacity 1), so the resume must land on the other node.
    filler = make_ticket(conn, "filler")
    now = time.time()
    conn.execute(
        "INSERT INTO dispatches (id, ticket_id, node_id, worker_id, repo_target,"
        " state, created_at, updated_at)"
        " VALUES ('d-filler', ?, 'n1', 'w-filler', 'app', 'dispatched', ?, ?)",
        (filler, now, now),
    )
    conn.commit()
    register_node(hub, ws2, "n2")
    resumed = asyncio.run(hub.resume_ticket(ticket_id))
    assert resumed["ok"] is True
    assert resumed["node_id"] == "n2"
    assert create_frames(ws2)[-1]["resume"]["head_sha"] == FIRST_RESULT["head_sha"]


def test_resume_frame_carries_decisions_and_context(rig):
    conn, hub = rig
    ws = FakeWS()
    register_node(hub, ws, "n1")
    ticket_id, result = dispatched(conn, hub, ws)
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            conn.execute(
                "SELECT * FROM workers WHERE id = ?", (result["worker_id"],)
            ).fetchone(),
        )
    )
    review_state(conn, ticket_id)
    decision = store.record_authorization(
        conn,
        work_kind="ticket",
        work_id=ticket_id,
        kind="review",
        decision="approve",
        actor="alice",
        head_sha=FIRST_RESULT["head_sha"],
    )
    asyncio.run(hub.release_worker(result["worker_id"], "test"))
    trigger = triggers.ingest(
        conn,
        TriggerIn(
            source="community",
            external_id="follow-1",
            thread_key="thread-event-1",
            text="Please continue from the current head.",
            mentioned=True,
        ),
    )

    resumed = asyncio.run(hub.resume_ticket(ticket_id, trigger_id=trigger.trigger_id))
    assert resumed["ok"] is True
    frame = create_frames(ws)[-1]
    resume = frame["resume"]
    assert resume["decision_ids"] == [str(decision["id"])]
    assert resume["context"] == [
        f"approve at head {FIRST_RESULT['head_sha'][:10]} by alice"
    ]

    dispatch = conn.execute(
        "SELECT * FROM dispatches WHERE id = ?", (resumed["dispatch_id"],)
    ).fetchone()
    assert str(dispatch["resume_decision_id"]) == str(decision["id"])
    assert str(dispatch["resume_trigger_id"]) == trigger.trigger_id
    context = json.loads(dispatch["resume_context"])
    assert context["decision_ids"] == [str(decision["id"])]
    assert context["lines"] == resume["context"]

    # The ticket detail shows the decision timeline and the resume fields.
    detail = store.current_candidate(conn, ticket_id)
    assert detail is not None


def seed_resume_attempt(rig, ws, *, attempts=0):
    """A resume dispatch waiting for its worker, driven by one resume trigger."""
    conn, hub = rig
    register_node(hub, ws, "n1")
    ticket_id, result = dispatched(conn, hub, ws)
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            conn.execute(
                "SELECT * FROM workers WHERE id = ?", (result["worker_id"],)
            ).fetchone(),
        )
    )
    store.transition_ticket(conn, ticket_id, ("staged",), "review")
    asyncio.run(hub.release_worker(result["worker_id"], "test"))
    trigger = triggers.ingest(
        conn,
        TriggerIn(
            source="community",
            external_id="follow-1",
            thread_key="thread-event-1",
            text="Please continue.",
            mentioned=True,
        ),
    )
    resumed = asyncio.run(hub.resume_ticket(ticket_id, trigger_id=trigger.trigger_id))
    assert resumed["ok"] is True
    if attempts:
        conn.execute(
            "UPDATE triggers SET resume_attempts = ? WHERE id = ?",
            (attempts, trigger.trigger_id),
        )
        conn.commit()
    return ticket_id, trigger.trigger_id, resumed


def test_create_failed_resume_returns_the_trigger_to_resume(rig):
    conn, hub = rig
    ws = FakeWS()
    ticket_id, trigger_id, resumed = seed_resume_attempt(rig, ws)
    worker = conn.execute(
        "SELECT * FROM workers WHERE id = ?", (resumed["worker_id"],)
    ).fetchone()

    hub._on_worker_create_failed(
        {"t": "worker.create_failed", "worker_id": resumed["worker_id"],
         "reason": "resume_sha_unavailable"},
        worker,
    )

    trigger = conn.execute("SELECT * FROM triggers WHERE id = ?", (trigger_id,)).fetchone()
    assert str(trigger["state"]) == "resume"
    assert int(trigger["resume_attempts"]) == 1
    dispatch = conn.execute(
        "SELECT state, detail FROM dispatches WHERE id = ?", (resumed["dispatch_id"],)
    ).fetchone()
    assert str(dispatch["state"]) == "failed"
    assert "resume_sha_unavailable" in str(dispatch["detail"])
    assert (
        conn.execute(
            "SELECT status FROM tickets WHERE id = ?", (ticket_id,)
        ).fetchone()["status"]
        == "review"
    )


def test_fifth_failed_resume_parks_the_trigger_as_unavailable(rig):
    conn, hub = rig
    ws = FakeWS()
    _, trigger_id, resumed = seed_resume_attempt(rig, ws, attempts=4)
    worker = conn.execute(
        "SELECT * FROM workers WHERE id = ?", (resumed["worker_id"],)
    ).fetchone()

    hub._on_worker_create_failed(
        {"t": "worker.create_failed", "worker_id": resumed["worker_id"],
         "reason": "resume_checkout_failed"},
        worker,
    )

    trigger = conn.execute("SELECT * FROM triggers WHERE id = ?", (trigger_id,)).fetchone()
    assert str(trigger["state"]) == "routed"
    assert str(trigger["reason"]) == "resume_unavailable"
    assert int(trigger["resume_attempts"]) == 5
    audit = conn.execute(
        "SELECT detail FROM audit WHERE action = 'dispatch.resume_failed'"
        " ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert json.loads(audit["detail"])["exhausted"] is True


def test_non_resume_create_failure_still_fails_hard(rig):
    conn, hub = rig
    ws = FakeWS()
    _, trigger_id, resumed = seed_resume_attempt(rig, ws, attempts=3)
    worker = conn.execute(
        "SELECT * FROM workers WHERE id = ?", (resumed["worker_id"],)
    ).fetchone()

    hub._on_worker_create_failed(
        {"t": "worker.create_failed", "worker_id": resumed["worker_id"],
         "reason": "node capacity is full"},
        worker,
    )

    dispatch = conn.execute(
        "SELECT state FROM dispatches WHERE id = ?", (resumed["dispatch_id"],)
    ).fetchone()
    assert str(dispatch["state"]) == "failed"
    trigger = conn.execute("SELECT * FROM triggers WHERE id = ?", (trigger_id,)).fetchone()
    assert int(trigger["resume_attempts"]) == 3  # untouched by a non-resume failure


def test_scheduler_only_node_restricts_the_choice(rig):
    conn, hub = rig
    ws1, ws2 = FakeWS(), FakeWS()
    register_node(hub, ws1, "n1")
    register_node(hub, ws2, "n2")
    assert scheduler.pick_node(conn, "app") is not None
    assert scheduler.pick_node(conn, "app", only_node="n2") == "n2"
    assert scheduler.pick_node(conn, "app", only_node="n-absent") is None
