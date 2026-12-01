import asyncio
import json

import pytest
from starlette.websockets import WebSocketDisconnect

from skein import db, store
from skein.channel import ChannelHub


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
    hub = ChannelHub(conn, "node-token", {"app": "/srv/app"}, retain_workers=True)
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
