import asyncio
import json
import time

import pytest

from skein import db, store
from skein.auth import Principal
from skein.llm import ChatResult
from skein.router import Router


class FakeHub:
    def __init__(self):
        self.dispatched = []
        self.cancelled = []

    def available_repo_targets(self):
        return ["app"]

    async def dispatch_ticket(self, ticket_id, repo_target):
        self.dispatched.append((ticket_id, repo_target))
        return {"ok": True, "dispatch_id": "d-1", "worker_id": "w-1"}

    async def cancel_ticket(self, ticket_id):
        self.cancelled.append(ticket_id)
        return True


class FakeModel:
    def __init__(self, payload):
        self.payload = payload

    async def complete(self, model, messages):
        return ChatResult(json.dumps(self.payload), 10, 5)


class ExplodingModel:
    """Fails the test if the Router calls it while the mode is off."""

    def __init__(self):
        self.calls = 0

    async def complete(self, model, messages):
        self.calls += 1
        raise AssertionError("the model must not be called in off mode")


@pytest.fixture()
def conn(tmp_path):
    conn = db.connect(tmp_path / "r.db")
    db.migrate(conn)
    yield conn
    conn.close()


def make_ticket(conn, external_id="event-1"):
    thread_id = store.ensure_thread(conn, "community", f"thread-{external_id}")
    return store.create_ticket(
        conn,
        title="Fix the button",
        thread_id=thread_id,
        source="community",
        external_id=external_id,
    )


def test_offline_chat_reports_state(conn):
    router = Router(conn, FakeHub(), model_client=None, mode="rules")
    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "what is running?"))
    assert "No model is configured" in result["reply"]


def test_off_mode_never_calls_a_configured_model(conn):
    model = ExplodingModel()
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="off")
    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "what is running?"))
    assert "No model is configured" in result["reply"]
    assert model.calls == 0


def test_rules_tick_dispatches_staged_tickets(conn):
    ticket_id = make_ticket(conn)
    hub = FakeHub()
    router = Router(conn, hub, model_client=None, mode="rules")
    dispatched = asyncio.run(router.tick())
    assert dispatched
    assert hub.dispatched == [(ticket_id, "app")]


def test_rules_tick_skips_watchdog_tickets(conn):
    """Infrastructure alerts must not become coding work for the rules Router."""
    thread_id = store.ensure_thread(conn, "watchdog", "ops-1")
    store.create_ticket(
        conn,
        title="node offline",
        thread_id=thread_id,
        source="watchdog",
        external_id="ops-1",
    )
    hub = FakeHub()
    router = Router(conn, hub, model_client=None, mode="rules")
    assert asyncio.run(router.tick()) == []
    assert hub.dispatched == []


def test_model_chat_can_create_a_ticket(conn):
    model = FakeModel(
        {
            "reply": "I opened a ticket.",
            "actions": [
                {
                    "tool": "create_ticket",
                    "args": {"title": "Fix the button", "summary": "The button is off screen."},
                }
            ],
        }
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")
    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "please fix it"))
    assert "opened a ticket" in result["reply"]
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1
    title = conn.execute("SELECT title FROM tickets LIMIT 1").fetchone()["title"]
    assert title == "Fix the button"
    assert result["tools"] == ["create_ticket"]


def test_model_chat_can_dispatch_an_existing_ticket(conn):
    ticket_id = make_ticket(conn)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    model = FakeModel(
        {
            "reply": "I dispatched it.",
            "actions": [
                {"tool": "dispatch", "args": {"ticket": code, "repo_target": "app"}}
            ],
        }
    )
    hub = FakeHub()
    router = Router(conn, hub, model_client=model, model="test", mode="model")
    asyncio.run(router.chat(Principal(sub="u1"), "primary", "dispatch it"))
    assert hub.dispatched == [(ticket_id, "app")]


def test_router_pause_is_persisted_and_stops_dispatch(conn):
    make_ticket(conn)
    hub = FakeHub()
    router = Router(conn, hub, model_client=None, mode="rules")
    router.set_paused(True, actor="test")
    assert asyncio.run(router.tick()) == []
    assert hub.dispatched == []
    assert router.state()["paused"] is True
    router.set_paused(False, actor="test")
    assert asyncio.run(router.tick())
    assert hub.dispatched


def test_router_source_budget_and_active_cap(conn):
    make_ticket(conn)
    now = time.time()
    conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, created_at, updated_at)"
        " SELECT 'd-old', id, 'n1', 'w-old', 'app', 'failed', ?, ? FROM tickets LIMIT 1",
        (now, now),
    )
    hub = FakeHub()
    router = Router(
        conn,
        hub,
        model_client=None,
        mode="rules",
        max_per_source_per_day=1,
        max_active=10,
    )
    assert asyncio.run(router.tick()) == []
    assert hub.dispatched == []
    assert router.state()["blocked"]["reason"] == "source_daily_cap"

    router = Router(conn, hub, model_client=None, mode="rules", max_active=1)
    conn.execute("UPDATE dispatches SET state = 'dispatched' WHERE id = 'd-old'")
    assert asyncio.run(router.tick()) == []
    assert hub.dispatched == []
    assert router.state()["blocked"]["reason"] == "active_cap"
