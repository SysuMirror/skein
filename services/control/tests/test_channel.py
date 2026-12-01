import asyncio
import json
import time

import pytest
from starlette.websockets import WebSocketDisconnect

from skein import db, store
from skein.channel import ChannelHub
from skein.node_tokens import NodeTokenStore


class FakeWS:
    def __init__(self, incoming=None):
        self.incoming = list(incoming or [])
        self.sent = []
        self.closed = False

    async def accept(self):
        return None

    async def send_json(self, message):
        self.sent.append(message)

    async def close(self):
        self.closed = True

    async def receive_text(self):
        if not self.incoming:
            raise WebSocketDisconnect()
        item = self.incoming.pop(0)
        return item if isinstance(item, str) else json.dumps(item)


@pytest.fixture()
def rig(tmp_path):
    conn = db.connect(tmp_path / "c.db")
    db.migrate(conn)
    tokens = NodeTokenStore(conn)
    tokens.declare("n1", "node-token")
    hub = ChannelHub(conn, tokens, {"app": "/srv/app"}, retain_workers=True)
    yield conn, hub
    conn.close()


def register(hub: ChannelHub, ws: FakeWS, node_id="n1", capabilities=("steer",)):
    return asyncio.run(
        hub._register(
            {
                "t": "node.register",
                "node_id": node_id,
                "token": "node-token",
                "repo_targets": ["app"],
                "capabilities": list(capabilities),
                "max_workers": 2,
            },
            ws,
        )
    )


def make_ticket(conn, external_id="event-1"):
    thread_id = store.ensure_thread(conn, "community", f"thread-{external_id}")
    return store.create_ticket(
        conn,
        title="Fix the button",
        thread_id=thread_id,
        source="community",
        external_id=external_id,
    )


def dispatched(conn, hub, ws, external_id="event-1"):
    ticket_id = make_ticket(conn, external_id)
    result = asyncio.run(hub.dispatch_ticket(ticket_id, "app"))
    assert result["ok"], result
    asyncio.run(
        hub._on_worker_created(
            {
                "t": "worker.created",
                "worker_id": result["worker_id"],
                "dispatch_id": result["dispatch_id"],
                "session_id": "session-1",
            },
            "n1",
            conn.execute(
                "SELECT * FROM workers WHERE id = ?", (result["worker_id"],)
            ).fetchone(),
            ws,
        )
    )
    return ticket_id, result


def test_register_rejects_a_bad_token(rig):
    _, hub = rig
    ws = FakeWS()
    assert register(hub, ws, node_id="n1") == "n1"
    bad = FakeWS()
    assert asyncio.run(
        hub._register({"t": "node.register", "node_id": "n2", "token": "wrong"}, bad)
    ) is None
    assert bad.sent[-1]["reason"] == "unauthorized"


def test_pre_register_business_frames_are_rejected(rig):
    _, hub = rig
    ws = FakeWS([{"t": "result", "worker_id": "w-1", "result": {"ok": True}}])
    asyncio.run(hub.serve(ws))
    assert ws.sent == [{"t": "error", "reason": "register_required"}]
    assert ws.closed is True


def test_dispatch_is_persisted_before_send(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id = make_ticket(conn)
    result = asyncio.run(hub.dispatch_ticket(ticket_id, "app"))
    assert result["ok"]
    assert ws.sent[-1]["t"] == "worker.create"
    dispatch = conn.execute("SELECT * FROM dispatches WHERE id = ?", (result["dispatch_id"],)).fetchone()
    assert dispatch["state"] == "pending"
    worker = conn.execute("SELECT * FROM workers WHERE id = ?", (result["worker_id"],)).fetchone()
    assert worker["state"] == "creating"
    ticket = conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    assert ticket["status"] == "assigned"


def test_worker_created_creates_a_subscription_and_sends_dispatch(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    assert ws.sent[-1]["t"] == "dispatch"
    sub = conn.execute("SELECT * FROM subscriptions WHERE worker_id = ?", (result["worker_id"],)).fetchone()
    assert sub["state"] == "active"
    assert sub["ticket_id"] == ticket_id
    dispatch = conn.execute("SELECT state FROM dispatches WHERE id = ?", (result["dispatch_id"],)).fetchone()
    assert dispatch["state"] == "dispatched"


def test_result_moves_the_ticket_to_review_and_records_a_receipt(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    asyncio.run(
        hub._on_result(
            {
                "t": "result",
                "worker_id": result["worker_id"],
                "result": {
                    "ok": True,
                    "branch": "fix/sk-1",
                    "head_sha": "abc1234",
                    "pushed": True,
                    "verification": {
                        "state": "passed",
                        "command": "python -m pytest -q",
                        "exit_code": 0,
                        "log_tail": "ok",
                        "head_sha": "abc1234",
                    },
                },
            },
            conn.execute(
                "SELECT * FROM workers WHERE id = ?", (result["worker_id"],)
            ).fetchone(),
        )
    )
    ticket = conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    assert ticket["status"] == "review"
    verification = conn.execute("SELECT * FROM verifications WHERE ticket_id = ?", (ticket_id,)).fetchone()
    assert verification["state"] == "passed"
    worker = conn.execute("SELECT state FROM workers WHERE id = ?", (result["worker_id"],)).fetchone()
    assert worker["state"] == "idle"


def test_a_late_result_cannot_revive_a_terminal_ticket(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    conn.execute("UPDATE dispatches SET state = 'done' WHERE id = ?", (result["dispatch_id"],))
    conn.execute("UPDATE tickets SET status = 'done' WHERE id = ?", (ticket_id,))
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": {"ok": True}},
            conn.execute("SELECT * FROM workers WHERE id = ?", (result["worker_id"],)).fetchone(),
        )
    )
    ticket = conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    assert ticket["status"] == "done"


def test_a_frame_from_another_node_is_rejected(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws, node_id="n1")
    asyncio.run(
        hub._handle(
            {"t": "result", "worker_id": "not-mine", "result": {"ok": True}},
            "n1",
            ws,
        )
    )
    audit = conn.execute("SELECT action FROM audit WHERE action = 'channel.reject'").fetchone()
    assert audit is not None


def test_steer_requires_a_live_worker_and_the_capability(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws, capabilities=("steer",))
    _, result = dispatched(conn, hub, ws)
    ok = asyncio.run(hub.steer(result["worker_id"], "trg-1", "Please change the approach."))
    assert ok is True
    assert ws.sent[-1]["t"] == "worker.steer"
    state = conn.execute("SELECT state FROM triggers WHERE id = 'trg-1'").fetchone()
    assert state is None  # the trigger row does not exist in this direct unit test


def test_cancel_returns_the_ticket_to_staged(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    assert asyncio.run(hub.cancel_ticket(ticket_id)) is True
    ticket = conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    assert ticket["status"] == "staged"
    dispatch = conn.execute("SELECT state FROM dispatches WHERE id = ?", (result["dispatch_id"],)).fetchone()
    assert dispatch["state"] == "failed"


def test_reconcile_orphans_a_missing_worker(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    hub._reconcile_workers("n1", [])
    ticket = conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    dispatch = conn.execute("SELECT state FROM dispatches WHERE id = ?", (result["dispatch_id"],)).fetchone()
    worker = conn.execute("SELECT state FROM workers WHERE id = ?", (result["worker_id"],)).fetchone()
    assert (ticket["status"], dispatch["state"], worker["state"]) == (
        "staged",
        "failed",
        "released",
    )


def test_late_steer_does_not_rewrite_a_final_dispatch(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    now = time.time()
    conn.execute(
        "INSERT INTO triggers"
        " (id, source, external_id, thread_id, text, state, ticket_id, created_at, updated_at)"
        " SELECT 'trg-late', 'community', 'late-1', thread_id, 'late', 'delivering', id, ?, ?"
        " FROM tickets WHERE id = ?",
        (now, now, ticket_id),
    )
    conn.execute("UPDATE dispatches SET state = 'done', head_sha = 'old' WHERE id = ?", (result["dispatch_id"],))
    asyncio.run(
        hub._on_steer(
            {
                "t": "steer_applied",
                "worker_id": result["worker_id"],
                "trigger_id": "trg-late",
                "result": {"ok": True, "head_sha": "new", "pushed": True, "branch": "late"},
            },
            "steer_applied",
        )
    )
    trigger = conn.execute("SELECT state, reason FROM triggers WHERE id = 'trg-late'").fetchone()
    dispatch = conn.execute("SELECT head_sha FROM dispatches WHERE id = ?", (result["dispatch_id"],)).fetchone()
    assert (trigger["state"], trigger["reason"], dispatch["head_sha"]) == (
        "routed",
        "steer_late",
        "old",
    )
    assert any(item["t"] == "steer.ack" for item in ws.sent)


def test_result_is_acked_to_the_node(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    _ticket_id, result = dispatched(conn, hub, ws)
    worker = conn.execute("SELECT * FROM workers WHERE id = ?", (result["worker_id"],)).fetchone()
    asyncio.run(
        hub._on_result(
            {
                "t": "result",
                "worker_id": result["worker_id"],
                "result": {"ok": False, "summary": "failed"},
            },
            worker,
        )
    )
    assert any(
        item.get("t") == "result.ack" and item.get("dispatch_id") == result["dispatch_id"]
        for item in ws.sent
    )


def test_second_active_connection_and_token_mismatch_are_rejected(rig):
    _conn, hub = rig
    first = FakeWS()
    assert register(hub, first, node_id="n1") == "n1"
    second = FakeWS()
    assert register(hub, second, node_id="n1") is None
    assert second.sent[-1]["reason"] == "node_already_connected"
    other = FakeWS()
    assert register(hub, other, node_id="n2") is None
    assert other.sent[-1]["reason"] == "token_node_mismatch"


def test_reconcile_replays_the_dispatch_to_an_idle_worker(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    _ticket_id, result = dispatched(conn, hub, ws)
    unknown, replay = hub._reconcile_workers(
        "n1",
        [
            {
                "worker_id": result["worker_id"],
                "busy": False,
                "session_id": "session-1",
            }
        ],
    )
    assert unknown == []
    assert replay == [(result["worker_id"], result["dispatch_id"])]
    asyncio.run(hub._send_dispatch(result["worker_id"], result["dispatch_id"], ws))
    assert any(
        item.get("t") == "dispatch" and item.get("dispatch_id") == result["dispatch_id"]
        for item in ws.sent
    )


def test_revoking_a_token_closes_the_live_connection(rig):
    _conn, hub = rig
    ws = FakeWS()
    assert register(hub, ws, node_id="n1") == "n1"
    for token in hub._node_tokens.list():
        hub._node_tokens.revoke(token.id)
    asyncio.run(hub._handle({"t": "node.heartbeat"}, "n1", ws))
    assert ws.sent[-1]["reason"] == "node_token_revoked"
    assert ws.closed is True
