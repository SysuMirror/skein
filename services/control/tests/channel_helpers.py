"""Shared node-channel fixtures for the protocol and transaction tests."""

import asyncio
import json
from types import SimpleNamespace

from starlette.websockets import WebSocketDisconnect

from skein import scheduler, store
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


def subscribed_worker(client, conn):
    hub = client.app.state.hub
    ws = FakeWS()
    scheduler.upsert_node(
        conn, "n1", name="node", repo_targets=["app"], capabilities=["steer"], max_workers=2
    )
    hub._sockets["n1"] = ws
    _, dispatch = dispatched(conn, hub, ws, external_id="1")
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": dispatch["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, dispatch["worker_id"]),
        )
    )
    return ws


def steer_frames(ws):
    return [frame for frame in ws.sent if frame.get("t") == "worker.steer"]


FIRST_RESULT = {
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
}


def worker_row(conn, worker_id):
    return conn.execute("SELECT * FROM workers WHERE id = ?", (worker_id,)).fetchone()


class FakePR:
    """Records each external PR call so a replay can prove it made none."""

    def __init__(self):
        self.calls = []

    def open_for(self, ticket, result):
        self.calls.append(result.get("head_sha"))
        return SimpleNamespace(
            url=f"https://example.com/pull/{len(self.calls)}",
            base="main",
            repo="example-org/app",
            number=100 + len(self.calls),
        )
