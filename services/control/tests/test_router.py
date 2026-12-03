import asyncio
import json
import time

import pytest

from skein import db, store
from skein.auth import Principal
from skein.llm import ChatResult, ModelError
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
        self.calls = 0
        self.requests = []

    async def complete(self, model, messages):
        self.calls += 1
        self.requests.append(messages)
        return ChatResult(json.dumps(self.payload), 10, 5)


class SequenceModel:
    """Returns one canned payload per call, in order, and records every request."""

    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = 0
        self.requests = []

    async def complete(self, model, messages):
        self.calls += 1
        self.requests.append(messages)
        payload = self.payloads[min(self.calls - 1, len(self.payloads) - 1)]
        return ChatResult(json.dumps(payload), 10, 5)


class BrokenModel:
    """Always raises ModelError, like an unreachable gateway."""

    def __init__(self):
        self.calls = 0

    async def complete(self, model, messages):
        self.calls += 1
        raise ModelError("gateway down")


class ExplodingModel:
    """Fails the test if the Router calls it."""

    def __init__(self):
        self.calls = 0

    async def complete(self, model, messages):
        self.calls += 1
        raise AssertionError("the model must not be called")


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


def test_rules_tick_does_not_use_a_configured_model(conn):
    """Rules mode keeps dispatching by the rule, even with a model configured."""
    ticket_id = make_ticket(conn)
    hub = FakeHub()
    model = ExplodingModel()
    router = Router(conn, hub, model_client=model, model="test", mode="rules")
    dispatched = asyncio.run(router.tick())
    assert dispatched
    assert hub.dispatched == [(ticket_id, "app")]
    assert model.calls == 0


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


def test_model_tick_dispatches_a_ticket_chosen_by_the_model(conn):
    ticket_id = make_ticket(conn)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    hub = FakeHub()
    model = FakeModel(
        {
            "reply": "Dispatching the staged ticket.",
            "actions": [
                {"tool": "dispatch", "args": {"ticket": code, "repo_target": "app"}}
            ],
        }
    )
    router = Router(conn, hub, model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0
    dispatched = asyncio.run(router.tick())
    assert hub.dispatched == [(ticket_id, "app")]
    assert dispatched and dispatched[0]["ticket"] == code
    assert conn.execute("SELECT COUNT(*) FROM router_turns").fetchone()[0] == 1
    assert [message["role"] for message in model.requests[0]] == ["system", "user"]
    row = conn.execute(
        "SELECT state, model, batch_size FROM router_turns"
    ).fetchone()
    assert row["state"] == "done"
    assert row["model"] == "test"
    assert row["batch_size"] == 1


def test_model_tick_with_no_staged_tickets_never_calls_the_model(conn):
    model = ExplodingModel()
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0
    assert asyncio.run(router.tick()) == []
    assert model.calls == 0


def test_model_tick_is_throttled(conn):
    make_ticket(conn)
    model = FakeModel({"reply": "Nothing to do.", "actions": []})
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0
    assert asyncio.run(router.tick()) == []
    assert asyncio.run(router.tick()) == []
    assert model.calls == 1
    router._last_model_tick = 0.0
    assert asyncio.run(router.tick()) == []
    assert model.calls == 2


def test_model_tick_records_a_failed_turn_when_the_model_fails(conn):
    make_ticket(conn)
    model = BrokenModel()
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0
    assert asyncio.run(router.tick()) == []
    assert model.calls == 1
    row = conn.execute(
        "SELECT state, model, batch_size, error FROM router_turns"
    ).fetchone()
    assert row["state"] == "failed"
    assert row["model"] == "test"
    assert row["batch_size"] == 1
    assert "gateway down" in row["error"]


def test_chat_feeds_inspect_results_back_to_the_model(conn):
    ticket_id = make_ticket(conn)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    final_reply = "It is staged and waiting for a repository."
    model = SequenceModel(
        [
            {
                "reply": "Let me look.",
                "actions": [{"tool": "inspect", "args": {"ticket": code}}],
            },
            {"reply": final_reply, "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")
    result = asyncio.run(
        router.chat(Principal(sub="u1"), "primary", "what is happening with it?")
    )
    assert model.calls == 2
    assert result["reply"] == final_reply
    assert result["tools"] == ["inspect"]
    followup_messages = model.requests[1]
    assert followup_messages[-2]["role"] == "assistant"
    assert followup_messages[-1]["role"] == "user"
    assert "Tool results:" in followup_messages[-1]["content"]
    assert code in followup_messages[-1]["content"]
    row = conn.execute(
        "SELECT prompt_tokens, completion_tokens FROM router_turns"
    ).fetchone()
    assert row["prompt_tokens"] == 20
    assert row["completion_tokens"] == 10


def test_model_tick_does_not_create_tickets(conn):
    """A proactive tick may only dispatch or cancel existing work."""
    make_ticket(conn)
    before = conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0]
    model = FakeModel(
        {
            "reply": "I will create another one.",
            "actions": [
                {"tool": "create_ticket", "args": {"title": "sneaky ticket"}}
            ],
        }
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0
    assert asyncio.run(router.tick()) == []
    assert model.calls == 1
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == before


class RecordingHub(FakeHub):
    """FakeHub that also records a dispatch row, so budget queries see the work."""

    def __init__(self, conn):
        super().__init__()
        self.conn = conn

    async def dispatch_ticket(self, ticket_id, repo_target):
        result = await super().dispatch_ticket(ticket_id, repo_target)
        now = time.time()
        self.conn.execute(
            "INSERT INTO dispatches"
            " (id, ticket_id, node_id, worker_id, repo_target, state, created_at, updated_at)"
            " VALUES (?, ?, 'n1', 'w-1', ?, 'dispatched', ?, ?)",
            (f"d-{len(self.dispatched)}", ticket_id, repo_target, now, now),
        )
        return result


def test_model_tick_filters_a_source_over_its_daily_budget(conn):
    ticket_id = make_ticket(conn)
    now = time.time()
    conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, created_at, updated_at)"
        " VALUES ('d-budget', ?, 'n1', 'w-old', 'app', 'failed', ?, ?)",
        (ticket_id, now, now),
    )
    model = ExplodingModel()
    router = Router(
        conn,
        FakeHub(),
        model_client=model,
        model="test",
        mode="model",
        max_per_source_per_day=1,
    )
    router._last_model_tick = 0.0
    assert asyncio.run(router.tick()) == []
    assert model.calls == 0
    assert router.state()["blocked"]["reason"] == "source_daily_cap"


def test_model_tick_stops_at_the_source_budget_within_one_batch(conn):
    first = make_ticket(conn, "event-1")
    second = make_ticket(conn, "event-2")
    codes = {
        row["id"]: row["code"]
        for row in conn.execute("SELECT id, code FROM tickets").fetchall()
    }
    model = FakeModel(
        {
            "reply": "Dispatch both.",
            "actions": [
                {"tool": "dispatch", "args": {"ticket": codes[first], "repo_target": "app"}},
                {"tool": "dispatch", "args": {"ticket": codes[second], "repo_target": "app"}},
            ],
        }
    )
    hub = RecordingHub(conn)
    router = Router(
        conn,
        hub,
        model_client=model,
        model="test",
        mode="model",
        max_per_source_per_day=1,
    )
    router._last_model_tick = 0.0
    dispatched = asyncio.run(router.tick())
    assert len(dispatched) == 1
    assert len(hub.dispatched) == 1
    assert router.state()["blocked"]["reason"] == "source_daily_cap"
    tool_calls = json.loads(
        conn.execute("SELECT tool_calls FROM router_turns").fetchone()["tool_calls"]
    )
    assert len(tool_calls) == 1


def test_model_tick_stops_at_the_active_cap_within_one_batch(conn):
    first = make_ticket(conn, "event-1")
    second = make_ticket(conn, "event-2")
    codes = {
        row["id"]: row["code"]
        for row in conn.execute("SELECT id, code FROM tickets").fetchall()
    }
    model = FakeModel(
        {
            "reply": "Dispatch both.",
            "actions": [
                {"tool": "dispatch", "args": {"ticket": codes[first], "repo_target": "app"}},
                {"tool": "dispatch", "args": {"ticket": codes[second], "repo_target": "app"}},
            ],
        }
    )
    hub = RecordingHub(conn)
    router = Router(
        conn,
        hub,
        model_client=model,
        model="test",
        mode="model",
        max_active=1,
    )
    router._last_model_tick = 0.0
    dispatched = asyncio.run(router.tick())
    assert len(dispatched) == 1
    assert len(hub.dispatched) == 1
    assert router.state()["blocked"]["reason"] == "active_cap"


def test_model_tick_full_source_does_not_hide_another_source(conn):
    """A source at its daily cap must be excluded before the batch limit."""
    blocked = make_ticket(conn, "event-blocked")
    thread_id = store.ensure_thread(conn, "forum", "forum-thread")
    available = store.create_ticket(
        conn,
        title="Forum fix",
        thread_id=thread_id,
        source="forum",
        external_id="event-forum",
    )
    available_code = conn.execute(
        "SELECT code FROM tickets WHERE id = ?", (available,)
    ).fetchone()["code"]
    now = time.time()
    conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, created_at, updated_at)"
        " VALUES ('d-blocked', ?, 'n1', 'w-old', 'app', 'failed', ?, ?)",
        (blocked, now, now),
    )
    model = FakeModel(
        {
            "reply": "Dispatch the forum ticket.",
            "actions": [
                {
                    "tool": "dispatch",
                    "args": {"ticket": available_code, "repo_target": "app"},
                }
            ],
        }
    )
    hub = FakeHub()
    router = Router(
        conn,
        hub,
        model_client=model,
        model="test",
        mode="model",
        max_per_source_per_day=1,
    )
    router._last_model_tick = 0.0
    dispatched = asyncio.run(router.tick())
    assert model.calls == 1
    assert hub.dispatched == [(available, "app")]
    assert dispatched and dispatched[0]["ticket"] == available_code
    assert router.state()["blocked"]["reason"] == "source_daily_cap"
