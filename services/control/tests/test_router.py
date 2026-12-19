import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from skein import context, db, routing, store
from skein.auth import Principal
from skein.llm import ChatResult, ModelError
from skein.router import Router


class FakeHub:
    def __init__(self):
        self.dispatched = []
        self.cancelled = []
        self.delivered = []

    def available_repo_targets(self):
        return ["app"]

    async def dispatch_ticket(self, ticket_id, repo_target):
        self.dispatched.append((ticket_id, repo_target))
        return {"ok": True, "dispatch_id": "d-1", "worker_id": "w-1"}

    async def cancel_ticket(self, ticket_id):
        self.cancelled.append(ticket_id)
        return True

    async def deliver(self, trigger_id):
        self.delivered.append(trigger_id)
        return SimpleNamespace(
            state="delivering", reason="direct", direct=True, retryable=False
        )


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


def test_offline_rules_chat_lists_commands(conn):
    router = Router(conn, FakeHub(), model_client=None, mode="rules")
    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "what is running?"))
    assert "/status" in result["reply"] and "/dispatch" in result["reply"]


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
    asyncio.run(router.chat(Principal(sub="u1"), "primary", f"dispatch {code}"))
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


def test_model_tick_sends_summary_acceptance_and_scope_to_the_model(conn):
    ticket_id = make_ticket(conn)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    conn.execute(
        "UPDATE tickets SET summary = 'A staged ticket with rich context' WHERE id = ?",
        (ticket_id,),
    )
    store.set_ticket_acceptance(conn, ticket_id, ["always reject self-votes"])
    store.set_ticket_scope(conn, ticket_id, {"allow": ["backend/**"], "deny": ["docs/**"]})
    model = FakeModel(
        {
            "reply": "Dispatching.",
            "actions": [{"tool": "dispatch", "args": {"ticket": code, "repo_target": "app"}}],
        }
    )
    hub = FakeHub()
    router = Router(conn, hub, model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0

    asyncio.run(router.tick())

    user_text = model.requests[0][1]["content"]
    staged = json.loads(user_text.split("Staged tickets:\n", 1)[1])
    assert staged[0]["code"] == code
    assert staged[0]["summary"]
    assert staged[0]["acceptance"] == ["always reject self-votes"]
    assert staged[0]["scope"] == {"allow": ["backend/**"], "deny": ["docs/**"]}


def test_model_tick_flag_conflict_holds_both_tickets_and_skips_dispatch(conn):
    first = make_ticket(conn, "event-1")
    second = make_ticket(conn, "event-2")
    codes = {
        row["id"]: row["code"]
        for row in conn.execute("SELECT id, code FROM tickets").fetchall()
    }
    hub = FakeHub()
    model = FakeModel(
        {
            "reply": "These two demand opposite rules.",
            "actions": [
                {
                    "tool": "dispatch",
                    "args": {"ticket": codes[first], "repo_target": "app"},
                },
                {
                    "tool": "flag_conflict",
                    "args": {
                        "tickets": [codes[first], codes[second]],
                        "reason": "allow self-vote vs forbid self-vote",
                    },
                },
            ],
        }
    )
    router = Router(conn, hub, model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0
    assert asyncio.run(router.tick()) == []
    assert hub.dispatched == []
    pending = conn.execute(
        "SELECT action, state, reason, args FROM routing_decisions"
        " WHERE state = 'pending_human'"
    ).fetchall()
    assert len(pending) == 1
    assert pending[0]["action"] == "flag_conflict"
    assert pending[0]["reason"] == "allow self-vote vs forbid self-vote"
    args = json.loads(pending[0]["args"])
    assert set(args["tickets"]) == {codes[first], codes[second]}
    assert set(args["staged_ids"]) == {first, second}

    # Next tick: both are held, so the model is not even asked to dispatch them.
    router._last_model_tick = 0.0
    model.payload = {
        "reply": "Dispatch both.",
        "actions": [
            {"tool": "dispatch", "args": {"ticket": codes[first], "repo_target": "app"}},
            {"tool": "dispatch", "args": {"ticket": codes[second], "repo_target": "app"}},
        ],
    }
    assert asyncio.run(router.tick()) == []
    assert hub.dispatched == []
    assert model.calls == 1

    # A person resolves it by rejecting one ticket; the remaining one is released.
    conn.execute("UPDATE tickets SET status = 'rejected' WHERE id = ?", (first,))
    router._last_model_tick = 0.0
    model.payload = {
        "reply": "Dispatch the remaining ticket.",
        "actions": [
            {"tool": "dispatch", "args": {"ticket": codes[second], "repo_target": "app"}},
        ],
    }
    assert asyncio.run(router.tick())
    assert hub.dispatched == [(second, "app")]
    hold = conn.execute(
        "SELECT state FROM routing_decisions WHERE action = 'flag_conflict'"
    ).fetchone()
    assert hold["state"] == "done"


def test_model_tick_records_no_action_as_pending_stall_and_resolves_after_act(conn):
    ticket_id = make_ticket(conn)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    model = FakeModel(
        {
            "reply": "I cannot decide between these staged tickets yet.",
            "actions": [{"tool": "inspect", "args": {"ticket": code}}],
        }
    )
    hub = FakeHub()
    router = Router(conn, hub, model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0
    assert asyncio.run(router.tick()) == []
    assert hub.dispatched == []
    rows = conn.execute(
        "SELECT action, reason, args FROM routing_decisions WHERE state = 'pending_human'"
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["action"] == "tick_stalled"
    assert "model_no_action" in rows[0]["reason"]
    assert "cannot decide" in rows[0]["reason"]
    args = json.loads(rows[0]["args"])
    assert args["ticket_ids"] == [ticket_id]
    assert args["ignored_tools"] == ["inspect"]

    # The same stalled batch does not create a second pending card.
    router._last_model_tick = 0.0
    asyncio.run(router.tick())
    assert conn.execute(
        "SELECT COUNT(*) FROM routing_decisions WHERE state = 'pending_human'"
    ).fetchone()[0] == 1

    # A later tick that actually dispatches clears the stall card.
    router._last_model_tick = 0.0
    model.payload = {
        "reply": "Dispatching now.",
        "actions": [{"tool": "dispatch", "args": {"ticket": code, "repo_target": "app"}}],
    }
    assert asyncio.run(router.tick())
    assert hub.dispatched == [(ticket_id, "app")]
    assert conn.execute(
        "SELECT COUNT(*) FROM routing_decisions WHERE state = 'pending_human'"
    ).fetchone()[0] == 0


def test_chat_flag_conflict_records_pending_human_decision(conn):
    first = make_ticket(conn, "event-1")
    second = make_ticket(conn, "event-2")
    codes = [
        conn.execute("SELECT code FROM tickets WHERE id = ?", (tid,)).fetchone()["code"]
        for tid in (first, second)
    ]
    model = FakeModel(
        {
            "reply": "这两个需求互相冲突，请确认保留哪一个。",
            "actions": [
                {
                    "tool": "flag_conflict",
                    "args": {
                        "tickets": codes,
                        "reason": "opposite self-vote rules",
                    },
                }
            ],
        }
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")
    result = asyncio.run(
        router.chat(
            Principal(sub="u1"),
            "primary",
            "这两张冲突，请判断 " + " ".join(codes),
        )
    )
    assert "冲突" in result["reply"]
    pending = conn.execute(
        "SELECT action, state, reason, args FROM routing_decisions"
        " WHERE state = 'pending_human'"
    ).fetchall()
    assert len(pending) == 1
    assert pending[0]["action"] == "flag_conflict"
    assert pending[0]["reason"] == "opposite self-vote rules"
    assert set(json.loads(pending[0]["args"])["tickets"]) == set(codes)


def test_model_tick_inspects_history_before_deciding(conn):
    staged = make_ticket(conn, "event-staged")
    old = make_ticket(conn, "event-old")
    conn.execute(
        "UPDATE tickets SET title = 'Existing self-vote rule', status = 'done' WHERE id = ?",
        (old,),
    )
    codes = {
        row["id"]: row["code"]
        for row in conn.execute("SELECT id, code FROM tickets").fetchall()
    }
    hub = FakeHub()
    model = SequenceModel(
        [
            {
                "reply": "Checking the existing rule first.",
                "actions": [
                    {"tool": "inspect", "args": {"ticket": codes[old]}}
                ],
            },
            {
                "reply": "History checked; dispatching the staged ticket.",
                "actions": [
                    {
                        "tool": "dispatch",
                        "args": {"ticket": codes[staged], "repo_target": "app"},
                    }
                ],
            },
        ]
    )
    router = Router(conn, hub, model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0

    dispatched = asyncio.run(router.tick())

    assert model.calls == 2
    assert hub.dispatched == [(staged, "app")]
    assert dispatched and dispatched[0]["ticket"] == codes[staged]
    followup_text = model.requests[1][-1]["content"]
    assert "Tool results:" in followup_text
    assert codes[old] in followup_text
    tools = json.loads(
        conn.execute("SELECT tool_calls FROM router_turns").fetchone()["tool_calls"]
    )
    assert [item["tool"] for item in tools] == ["inspect", "dispatch"]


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
    assert '"kind": "brief"' in followup_messages[-1]["content"]
    row = conn.execute(
        "SELECT prompt_tokens, completion_tokens FROM router_turns"
    ).fetchone()
    assert row["prompt_tokens"] == 20
    assert row["completion_tokens"] == 10


def test_chat_search_finds_tickets_across_threads_and_answers_from_results(conn):
    thread_id = store.ensure_thread(conn, "community", "seer-thread")
    ticket_id = store.create_ticket(
        conn,
        title="AI seer uses a stale check result",
        summary="On later nights the seer check comes from the previous night.",
        thread_id=thread_id,
        source="community",
        external_id="seer-1",
    )
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    model = SequenceModel(
        [
            {
                "reply": "Searching.",
                "actions": [
                    {"tool": "search", "args": {"query": "seer stale", "limit": 5}}
                ],
            },
            {"reply": "Found it.", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(
        router.chat(Principal(sub="u1"), "primary", "any old seer tickets?")
    )

    assert model.calls == 2
    assert result["tools"] == ["search"]
    assert result["actions"][0]["count"] == 1
    assert result["actions"][0]["results"][0]["code"] == code
    assert result["actions"][0]["results"][0]["thread_key"] == "seer-thread"
    assert code in model.requests[1][-1]["content"]


def test_chat_chains_search_into_inspect_before_answering(conn):
    thread_id = store.ensure_thread(conn, "community", "vote-thread")
    ticket_id = store.create_ticket(
        conn,
        title="Vote result omits the eliminated seat",
        thread_id=thread_id,
        source="community",
        external_id="vote-1",
    )
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    model = SequenceModel(
        [
            {
                "reply": "Searching.",
                "actions": [{"tool": "search", "args": {"query": "eliminated seat"}}],
            },
            {
                "reply": "Reading it.",
                "actions": [{"tool": "inspect", "args": {"ticket": code}}],
            },
            {"reply": "It is staged.", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(
        router.chat(Principal(sub="u1"), "primary", "what happened to the vote ticket?")
    )

    assert model.calls == 3
    assert result["reply"] == "It is staged."
    assert result["tools"] == ["search", "inspect"]
    assert code in model.requests[2][-1]["content"]
    assert '"kind": "brief"' in model.requests[2][-1]["content"]
    row = conn.execute(
        "SELECT prompt_tokens, completion_tokens FROM router_turns"
    ).fetchone()
    assert row["prompt_tokens"] == 30
    assert row["completion_tokens"] == 15


def test_chat_followup_rounds_cannot_run_side_effecting_actions(conn):
    ticket_id = make_ticket(conn)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    hub = FakeHub()
    model = SequenceModel(
        [
            {
                "reply": "Looking.",
                "actions": [{"tool": "inspect", "args": {"ticket": code}}],
            },
            {
                "reply": "Cancelling it.",
                "actions": [{"tool": "cancel", "args": {"ticket": code}}],
            },
        ]
    )
    router = Router(conn, hub, model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "status?"))

    assert hub.cancelled == []
    assert result["tools"] == ["inspect"]
    assert [item["tool"] for item in result["actions"]] == ["inspect"]


def test_chat_search_without_model_reply_answers_from_directory(conn):
    ticket_id = make_ticket(conn)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    model = SequenceModel(
        [
            {
                "reply": "",
                "actions": [{"tool": "search", "args": {"query": "button"}}],
            },
            {"reply": "", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "find the button"))

    assert code in result["reply"]
    assert "Status: staged" in result["reply"]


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


# --- WP-4: decision ledger, deterministic chat, idempotency ------------------


def seed_dispatch(conn, ticket_id, *, when=None):
    now = when or time.time()
    conn.execute(
        "INSERT INTO dispatches (id, ticket_id, node_id, worker_id, repo_target,"
        " state, created_at, updated_at) VALUES (?, ?, 'n1', 'w', 'app', 'done', ?, ?)",
        (db.new_id(), ticket_id, now, now),
    )
    conn.commit()


def ticket_code(conn, ticket_id):
    return str(
        conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()[0]
    )


def test_deterministic_commands_resolve_before_any_model_call(conn):
    model = ExplodingModel()
    router = Router(conn, FakeHub(), model_client=model, model="m", mode="model")
    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "/status"))
    assert "Tickets" in result["reply"] and "Online repository targets" in result["reply"]
    assert result["replayed"] is False and result["actions"] == []
    assert model.calls == 0
    turn = conn.execute(
        "SELECT state, model FROM router_turns WHERE session_id = 'primary'"
    ).fetchone()
    assert turn["state"] == "done" and turn["model"] == "deterministic"


def test_rules_chat_never_calls_the_model(conn):
    model = ExplodingModel()
    router = Router(
        conn,
        FakeHub(),
        model_client=model,
        model="m",
        mode="rules",
    )
    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "please fix everything"))
    assert "/status" in result["reply"] and "/dispatch" in result["reply"]
    assert model.calls == 0


def test_ticket_command_reports_and_unknown_ref_is_visible(conn):
    router = Router(conn, FakeHub(), mode="rules")
    ticket_id = make_ticket(conn)
    code = ticket_code(conn, ticket_id)
    ok = asyncio.run(router.chat(Principal(sub="u1"), "primary", f"/ticket {code}"))
    assert code in ok["reply"] and "staged" in ok["reply"]
    missing = asyncio.run(router.chat(Principal(sub="u1"), "primary", "/ticket SK-NOPE"))
    assert "No ticket matches" in missing["reply"]


def test_dispatch_and_cancel_commands_record_decisions(conn):
    ticket_id = make_ticket(conn)
    hub = FakeHub()
    router = Router(conn, hub, mode="rules")
    code = ticket_code(conn, ticket_id)
    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", f"/dispatch {code}"))
    assert result["actions"] and result["actions"][0].get("ok") is True
    assert len(result["decisions"]) == 1
    decision = result["decisions"][0]
    assert decision["action"] == "dispatch" and decision["state"] == "done"
    assert str(decision["ticket_id"]) == ticket_id
    conn.commit()
    cancelled = asyncio.run(router.chat(Principal(sub="u1"), "primary", f"/cancel {code}"))
    assert cancelled["actions"][0].get("cancelled") is True
    assert hub.cancelled == [ticket_id]


def test_cancel_command_closes_a_staged_ticket_without_a_live_dispatch(conn):
    ticket_id = make_ticket(conn)
    code = ticket_code(conn, ticket_id)

    class NoLiveDispatch(FakeHub):
        async def cancel_ticket(self, ticket_id):
            self.cancelled.append(ticket_id)
            return False

    hub = NoLiveDispatch()
    router = Router(conn, hub, mode="off")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", f"/cancel {code}"))

    assert result["actions"][0].get("cancelled") is True
    assert result["actions"][0].get("closed") is True
    assert result["reply"] == f"cancel {code}: closed"
    assert hub.cancelled == [ticket_id]
    ticket = conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    assert ticket["status"] == "rejected"
    decision = conn.execute(
        "SELECT decision FROM authorization_decisions WHERE work_id = ?", (ticket_id,)
    ).fetchone()
    assert decision["decision"] == "reject"
    again = asyncio.run(router.chat(Principal(sub="u1"), "primary", f"/cancel {code}"))
    assert again["actions"][0].get("error") == "no_live_dispatch"
    assert again["reply"] == f"cancel {code}: no_live_dispatch"


def test_paused_tick_clears_stale_ticket_confirmations_and_keeps_live_ones(conn):
    closed = make_ticket(conn, external_id="stale-confirm-1")
    live = make_ticket(conn, external_id="live-confirm-2")
    conn.execute("UPDATE tickets SET status = 'done' WHERE id = ?", (closed,))
    now = time.time()
    rows = [
        ("c-stale-dispatch", "dispatch", f"dispatch_confirm:{closed}", closed),
        ("c-stale-cancel", "cancel", f"cancel_confirm:{closed}", closed),
        ("c-live-cancel", "cancel", f"cancel_confirm:{live}", live),
    ]
    for decision_id, action, key, ticket_id in rows:
        conn.execute(
            "INSERT INTO routing_decisions (id, action, state, replay_key, ticket_id,"
            " created_at) VALUES (?, ?, 'pending_human', ?, ?, ?)",
            (decision_id, action, key, ticket_id, now),
        )
    router = Router(conn, FakeHub(), mode="off")
    router.set_paused(True)

    assert asyncio.run(router.tick()) == []

    states = {
        row["id"]: (row["state"], row["result"])
        for row in conn.execute("SELECT id, state, result FROM routing_decisions")
    }
    assert states["c-stale-dispatch"][0] == "done"
    assert "cleared" in states["c-stale-dispatch"][1]
    assert states["c-stale-cancel"][0] == "done"
    assert states["c-live-cancel"][0] == "pending_human"


def test_chat_replays_by_client_message_id(conn):
    model = FakeModel({"reply": "one", "actions": []})
    router = Router(conn, FakeHub(), model_client=model, model="m", mode="model")
    first = asyncio.run(
        router.chat(Principal(sub="u1"), "primary", "hello", client_message_id="cm-1")
    )
    assert first["replayed"] is False and first["reply"] == "one"
    second = asyncio.run(
        router.chat(Principal(sub="u1"), "primary", "hello again", client_message_id="cm-1")
    )
    assert second["replayed"] is True and second["reply"] == "one"
    assert model.calls == 1
    turns = conn.execute(
        "SELECT COUNT(*) FROM router_turns WHERE session_id = 'primary'"
    ).fetchone()[0]
    assert turns == 1


def test_one_running_turn_blocks_the_session(conn):
    conn.execute(
        "INSERT INTO router_sessions (id, summary, created_at, updated_at)"
        " VALUES ('primary', '', 1.0, 1.0)"
    )
    conn.execute(
        "INSERT INTO router_turns (id, session_id, state, started_at)"
        " VALUES ('t-running', 'primary', 'running', ?)",
        (time.time(),),
    )
    conn.commit()
    model = ExplodingModel()
    router = Router(conn, FakeHub(), model_client=model, model="m", mode="model")
    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "/status"))
    assert result.get("busy") is True and model.calls == 0


def test_model_failure_parks_one_deduped_pending_decision(conn):
    router = Router(conn, FakeHub(), model_client=BrokenModel(), model="m", mode="model")
    first = asyncio.run(router.chat(Principal(sub="u1"), "primary", "do something"))
    assert first.get("degraded") is True
    assert first["decisions"] and first["decisions"][0]["state"] == "pending_human"
    assert first["decisions"][0]["reason"] == "model_unavailable"
    second = asyncio.run(router.chat(Principal(sub="u1"), "primary", "try again"))
    assert second["decisions"] == []  # the parked decision is deduplicated
    pending = conn.execute(
        "SELECT COUNT(*) FROM routing_decisions WHERE state = 'pending_human'"
    ).fetchone()[0]
    assert pending == 1


def test_model_chosen_unknown_ref_is_rejected_not_executed(conn):
    make_ticket(conn)
    model = FakeModel(
        {"reply": "ok", "actions": [{"tool": "dispatch", "args": {"ticket": "SK-NOPE"}}]}
    )
    hub = FakeHub()
    router = Router(conn, hub, model_client=model, model="m", mode="model")
    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "dispatch the thing"))
    assert result["actions"][0]["error"] == "unknown ticket reference"
    decision = result["decisions"][0]
    assert decision["state"] == "rejected" and decision["validation_error"] == "unknown_ref"
    assert hub.dispatched == []


def test_low_confidence_parks_the_action(conn):
    ticket_id = make_ticket(conn)
    code = ticket_code(conn, ticket_id)
    model = FakeModel(
        {
            "reply": "sure",
            "actions": [
                {"tool": "dispatch", "args": {"ticket": code}, "confidence": 0.2}
            ],
        }
    )
    hub = FakeHub()
    router = Router(
        conn, hub, model_client=model, model="m", mode="model", min_confidence=0.5
    )
    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "dispatch it"))
    assert "parked" in result["actions"][0]["error"]
    assert hub.dispatched == []
    row = conn.execute(
        "SELECT state, reason FROM routing_decisions WHERE action = 'dispatch'"
    ).fetchone()
    assert row["state"] == "pending_human" and row["reason"] == "below_min_confidence"


def test_rules_tick_excludes_over_budget_sources_before_the_limit(conn):
    # Two staged tickets from different sources; the older one's source already
    # spent its daily budget, so it must not consume the single batch slot.
    over = make_ticket(conn, "event-over")
    fine_thread = store.ensure_thread(conn, "chat", "thread-fine")
    fine = store.create_ticket(
        conn,
        title="Still fundable",
        thread_id=fine_thread,
        source="chat",
        external_id="event-fine",
    )
    seed_dispatch(conn, over)  # the older ticket's source is over budget today
    hub = FakeHub()
    router = Router(conn, hub, mode="rules", max_batch=1, max_per_source_per_day=1)
    dispatched = asyncio.run(router.tick())
    assert [item["ticket"] for item in dispatched] == [ticket_code(conn, fine)]
    assert hub.dispatched == [(fine, "app")]


def test_rules_tick_asks_a_human_once_when_no_target_exists(conn):
    class NoTargets(FakeHub):
        def available_repo_targets(self):
            return []

    router = Router(conn, NoTargets(), mode="rules")
    assert asyncio.run(router.tick()) == []
    assert asyncio.run(router.tick()) == []  # deduplicated
    rows = [
        dict(row)
        for row in conn.execute("SELECT action, state, reason FROM routing_decisions")
    ]
    assert rows == [
        {"action": "ask_human", "state": "pending_human", "reason": "no_repo_target"}
    ]

    recovered = Router(conn, FakeHub(), mode="rules")
    make_ticket(conn)
    assert asyncio.run(recovered.tick())
    cleared = conn.execute(
        "SELECT state, result FROM routing_decisions WHERE action = 'ask_human'"
    ).fetchone()
    assert cleared["state"] == "done"
    assert "repo target online" in cleared["result"]


def test_model_tick_records_decisions_and_rejects_out_of_batch(conn):
    staged = make_ticket(conn, "event-staged")
    outside = make_ticket(conn, "event-outside")
    store.transition_ticket(conn, outside, ("staged",), "review")
    staged_code = ticket_code(conn, staged)
    outside_code = ticket_code(conn, outside)
    model = FakeModel(
        {
            "reply": "note",
            "actions": [
                {"tool": "dispatch", "args": {"ticket": staged_code}},
                {"tool": "cancel", "args": {"ticket": outside_code}},
            ],
        }
    )
    hub = FakeHub()
    router = Router(conn, hub, model_client=model, model="m", mode="model")
    router._last_model_tick = 0.0
    dispatched = asyncio.run(router._model_tick())
    assert dispatched and hub.dispatched == [(staged, "app")]
    rows = {
        str(row["action"]): dict(row)
        for row in conn.execute(
            "SELECT action, state, validation_error FROM routing_decisions"
        )
    }
    assert rows["dispatch"]["state"] == "done"
    assert rows["cancel"]["state"] == "rejected"
    assert rows["cancel"]["validation_error"] == "ticket_not_in_batch"
    assert hub.cancelled == []


def test_state_reports_degradation_and_pending_work(conn):
    idle = Router(conn, FakeHub(), mode="model", model_client=None, model="m")
    state = idle.state()
    assert state["effective_mode"] == "rules"
    assert state["degraded_reason"] == "model_unavailable"
    assert state["pending_decisions"] == 0
    assert state["recorded_triggers"] == 0

    ready = Router(conn, FakeHub(), mode="model", model_client=FakeModel({}), model="m")
    assert ready.state()["degraded_reason"] == ""
    assert Router(conn, FakeHub(), mode="rules").state()["effective_mode"] == "rules"
    assert Router(conn, FakeHub(), mode="off").state()["effective_mode"] == "off"


def _failed_dispatch(conn, ticket_id, *, age_s=0.0):
    now = time.time() - age_s
    conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, detail, created_at, updated_at)"
        " VALUES (?, ?, 'n1', ?, 'app', 'failed', 'API Error: gateway down', ?, ?)",
        ("d-" + db.new_id()[:8], ticket_id, "w-" + db.new_id()[:8], now, now),
    )


def _hold(conn, ticket_id):
    return conn.execute(
        "SELECT state FROM routing_decisions WHERE replay_key = ?",
        (f"dispatch_blocked:{ticket_id}",),
    ).fetchone()


def test_rules_tick_backs_off_after_a_failed_dispatch(conn):
    ticket_id = make_ticket(conn)
    hub = FakeHub()
    router = Router(conn, hub, model_client=None, mode="rules")
    _failed_dispatch(conn, ticket_id)

    assert asyncio.run(router.tick()) == []
    assert hub.dispatched == []

    conn.execute("UPDATE dispatches SET updated_at = updated_at - 301 WHERE ticket_id = ?", (ticket_id,))
    assert asyncio.run(router.tick())
    assert [item[0] for item in hub.dispatched] == [ticket_id]


def test_rules_tick_holds_a_ticket_after_repeated_failures(conn):
    ticket_id = make_ticket(conn)
    hub = FakeHub()
    router = Router(conn, hub, model_client=None, mode="rules")
    for _ in range(3):
        _failed_dispatch(conn, ticket_id, age_s=600)

    assert asyncio.run(router.tick()) == []
    assert hub.dispatched == []
    hold = _hold(conn, ticket_id)
    assert hold is not None and hold["state"] == "pending_human"
    args = json.loads(
        conn.execute(
            "SELECT args FROM routing_decisions WHERE replay_key = ?",
            (f"dispatch_blocked:{ticket_id}",),
        ).fetchone()["args"]
    )
    assert args["failures"] == 3
    assert args["last_error"] == "API Error: gateway down"
    assert args["last_dispatch_id"].startswith("d-")

    # A second tick neither dispatches nor writes a second decision.
    asyncio.run(router.tick())
    assert hub.dispatched == []
    assert conn.execute(
        "SELECT COUNT(*) FROM routing_decisions WHERE replay_key = ?",
        (f"dispatch_blocked:{ticket_id}",),
    ).fetchone()[0] == 1

    conn.execute("UPDATE tickets SET status = 'done' WHERE id = ?", (ticket_id,))
    asyncio.run(router.tick())
    assert _hold(conn, ticket_id)["state"] != "pending_human"


def test_pending_reply_shows_the_ticket_code_and_last_failure(conn):
    ticket_id = make_ticket(conn)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    for _ in range(3):
        _failed_dispatch(conn, ticket_id, age_s=600)
    router = Router(conn, FakeHub(), mode="rules")
    asyncio.run(router.tick())

    reply = asyncio.run(router.chat(Principal(sub="u1"), "primary", "/pending"))["reply"]

    assert f"dispatch on {code} (repeated_dispatch_failures)" in reply
    assert "last error: API Error: gateway down" in reply


def test_model_tick_cannot_dispatch_a_held_ticket(conn):
    ticket_id = make_ticket(conn)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    for _ in range(3):
        _failed_dispatch(conn, ticket_id, age_s=600)
    hub = FakeHub()
    model = FakeModel({"reply": "dispatch it", "actions": [{"tool": "dispatch", "args": {"ticket": code}}]})
    router = Router(conn, hub, model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0

    assert asyncio.run(router.tick()) == []
    assert hub.dispatched == []
    assert _hold(conn, ticket_id)["state"] == "pending_human"


def test_chat_accepts_flat_action_arguments(conn):
    ticket_id = make_ticket(conn)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    hub = FakeHub()
    model = SequenceModel(
        [
            {
                "reply": "On it.",
                "actions": [
                    {"tool": "create_ticket", "title": "Flat args", "summary": "created"},
                    {"tool": "dispatch", "ticket": code, "repo_target": "app"},
                ],
            },
            {"reply": "unused", "actions": []},
        ]
    )
    router = Router(conn, hub, model_client=model, model="test", mode="model")
    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", f"create one, then dispatch {code}"))

    assert hub.dispatched == [(ticket_id, "app")]
    assert conn.execute(
        "SELECT COUNT(*) FROM tickets WHERE title = 'Flat args'"
    ).fetchone()[0] == 1
    assert all("error" not in item for item in result["actions"])


def test_chat_reports_failed_actions_instead_of_the_models_success_story(conn):
    model = FakeModel(
        {
            "reply": "Done! Created and dispatched.",
            "actions": [{"tool": "create_ticket", "args": {}}],
        }
    )
    hub = FakeHub()
    router = Router(conn, hub, model_client=model, model="test", mode="model")
    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "create one"))

    assert hub.dispatched == []
    assert result["reply"].startswith("Not every action completed:")
    assert "title is required" in result["reply"]
    assert "Done!" not in result["reply"]


def test_chat_answers_a_status_question_without_relying_on_the_model(conn):
    ticket_id = make_ticket(conn)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    model = SequenceModel([{"reply": "", "actions": []}, {"reply": "", "actions": []}])
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(
        router.chat(Principal(sub="u1"), "primary", f"{code} 现在什么状态？")
    )

    assert result["tools"] == ["inspect"]
    assert code in result["reply"]
    assert "Status: staged" in result["reply"]
    assert result["actions"][0]["context"]["slices"][0]["kind"] == "brief"


class PlainTextModel:
    async def complete(self, model, messages):
        return ChatResult("The build is still running; nothing failed.", 10, 5)


def test_chat_keeps_a_plain_text_answer(conn):
    model = PlainTextModel()
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "all good?"))

    assert result["reply"] == "The build is still running; nothing failed."


def test_chat_can_dispatch_a_ticket_it_created_in_the_same_turn(conn):
    hub = FakeHub()
    model = SequenceModel(
        [
            {
                "reply": "Creating and dispatching.",
                "actions": [
                    {
                        "tool": "create_ticket",
                        "title": "Blood moon",
                        "summary": "On every third night the wolves may kill one extra player.",
                        "thread_key": "bm",
                    },
                    {"tool": "dispatch", "ticket": "bm", "repo_target": "app"},
                ],
            },
            {"reply": "unused", "actions": []},
        ]
    )
    router = Router(conn, hub, model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "add the rule and dispatch"))

    assert len(hub.dispatched) == 1
    assert [item["tool"] for item in result["actions"]] == ["create_ticket", "dispatch"]
    assert all("error" not in item for item in result["actions"])


def test_chat_create_ticket_stores_structured_acceptance(conn):
    model = SequenceModel(
        [
            {
                "reply": "Created it.",
                "actions": [
                    {
                        "tool": "create_ticket",
                        "title": "Witch rule",
                        "summary": "The witch cannot poison a player she saved.",
                        "acceptance": [
                            "  the witch cannot poison her saved player ",
                            "",
                            "a test covers the saved-player case",
                        ],
                    }
                ],
            },
            {"reply": "unused", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "create it"))

    ticket = conn.execute("SELECT id, acceptance FROM tickets").fetchone()
    assert json.loads(ticket["acceptance"]) == [
        "the witch cannot poison her saved player",
        "a test covers the saved-player case",
    ]
    bundle = context.build_ticket_context(conn, str(ticket["id"]))
    brief = next(item for item in bundle["slices"] if item["kind"] == "brief")
    assert "Acceptance: the witch cannot poison her saved player; " in brief["text"]
    assert "error" not in result["actions"][0]


def test_chat_create_ticket_stores_scope_rules(conn):
    model = SequenceModel(
        [
            {
                "reply": "Created it.",
                "actions": [
                    {
                        "tool": "create_ticket",
                        "title": "Backend only",
                        "summary": "Change only the backend handler.",
                        "scope": {"deny": ["frontend"]},
                    }
                ],
            },
            {"reply": "unused", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "create it"))

    ticket = conn.execute("SELECT id, scope FROM tickets").fetchone()
    assert json.loads(ticket["scope"]) == {"allow": [], "deny": ["frontend"]}
    bundle = context.build_ticket_context(conn, str(ticket["id"]))
    brief = next(item for item in bundle["slices"] if item["kind"] == "brief")
    assert "Scope: do not change: frontend" in brief["text"]
    assert "error" not in result["actions"][0]


def test_chat_create_ticket_rejects_a_malformed_scope_without_creating(conn):
    model = SequenceModel(
        [
            {
                "reply": "Created it.",
                "actions": [
                    {
                        "tool": "create_ticket",
                        "title": "Bad scope",
                        "summary": "Should not be created.",
                        "scope": {"include": ["src"]},
                    }
                ],
            },
            {"reply": "unused", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "create it"))

    assert result["actions"][0]["error"].startswith("invalid scope")
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0


def test_chat_create_ticket_stores_execution_overrides(conn):
    model = SequenceModel(
        [
            {
                "reply": "Created it.",
                "actions": [
                    {
                        "tool": "create_ticket",
                        "title": "Slow feature",
                        "summary": "A feature with a tighter budget.",
                        "execution": {
                            "verify_command": "python -m pytest -q tests/test_feature.py",
                            "task_timeout_ms": 480000,
                            "strict_tools": True,
                        },
                    }
                ],
            },
            {"reply": "unused", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "create it"))

    ticket = conn.execute("SELECT id, execution FROM tickets").fetchone()
    assert json.loads(ticket["execution"]) == {
        "verify_command": "python -m pytest -q tests/test_feature.py",
        "task_timeout_ms": 480000,
        "strict_tools": True,
    }
    bundle = context.build_ticket_context(conn, str(ticket["id"]))
    brief = next(item for item in bundle["slices"] if item["kind"] == "brief")
    assert "Execution: verify: python -m pytest -q tests/test_feature.py" in brief["text"]
    assert "error" not in result["actions"][0]


def test_chat_create_ticket_rejects_malformed_execution_without_creating(conn):
    model = SequenceModel(
        [
            {
                "reply": "Created it.",
                "actions": [
                    {
                        "tool": "create_ticket",
                        "title": "Bad execution",
                        "summary": "Should not be created.",
                        "execution": {"task_timeout_ms": 1},
                    }
                ],
            },
            {"reply": "unused", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "create it"))

    assert result["actions"][0]["error"].startswith("invalid execution")
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0


def test_chat_split_ticket_creates_children_and_marks_the_parent_split(conn):
    parent = make_ticket(conn, external_id="split-1")
    code = ticket_code(conn, parent)
    model = SequenceModel(
        [
            {
                "reply": "Splitting it into two.",
                "actions": [
                    {
                        "tool": "split_ticket",
                        "args": {
                            "ticket": code,
                            "parts": [
                                {
                                    "title": "Part one",
                                    "summary": "Add the rule engine handler.",
                                    "acceptance": ["handler unit test passes"],
                                    "scope": {"allow": ["backend/**"]},
                                    "execution": {"task_timeout_ms": 480000},
                                },
                                {
                                    "title": "Part two",
                                    "summary": "Wire the handler into the night phase.",
                                },
                            ],
                        },
                    }
                ],
            },
            {"reply": "unused", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(
        router.chat(Principal(sub="u1"), "primary", f"把 {code} 拆成两张小工单")
    )

    action = result["actions"][0]
    assert "error" not in action
    assert action["count"] == 2
    assert (
        conn.execute("SELECT status FROM tickets WHERE id = ?", (parent,)).fetchone()[
            "status"
        ]
        == "split"
    )
    children = conn.execute(
        "SELECT * FROM tickets WHERE parent_ticket_id = ? ORDER BY created_at, rowid",
        (parent,),
    ).fetchall()
    assert [row["title"] for row in children] == ["Part one", "Part two"]
    assert all(row["status"] == "staged" for row in children)
    assert all(row["source"] == "chat" for row in children)
    first = children[0]
    assert json.loads(first["acceptance"]) == ["handler unit test passes"]
    assert json.loads(first["scope"]) == {"allow": ["backend/**"], "deny": []}
    assert json.loads(first["execution"]) == {"task_timeout_ms": 480000}
    assert action["children"] == ", ".join(row["code"] for row in children)
    assert "Actions taken:" in result["reply"] and "split_ticket" in result["reply"]
    keys = conn.execute(
        "SELECT th.thread_key FROM threads AS th JOIN tickets AS t ON t.thread_id = th.id"
        " WHERE t.parent_ticket_id = ? ORDER BY th.thread_key",
        (parent,),
    ).fetchall()
    assert [row["thread_key"] for row in keys] == [
        "thread-split-1#part-1",
        "thread-split-1#part-2",
    ]
    bundle = context.build_ticket_context(conn, str(parent))
    brief = next(item for item in bundle["slices"] if item["kind"] == "brief")
    assert "Split into: " + children[0]["code"] in brief["text"]
    child_bundle = context.build_ticket_context(conn, str(children[0]["id"]))
    child_brief = next(item for item in child_bundle["slices"] if item["kind"] == "brief")
    assert f"Part of: {code}" in child_brief["text"]


def test_chat_split_can_reference_a_ticket_created_in_the_same_turn(conn):
    model = SequenceModel(
        [
            {
                "reply": "Creating and splitting.",
                "actions": [
                    {
                        "tool": "create_ticket",
                        "title": "Blood moon",
                        "summary": "Big feature.",
                        "thread_key": "bm",
                    },
                    {
                        "tool": "split_ticket",
                        "ticket": "bm",
                        "parts": [
                            {"title": "Handler", "summary": "Add the handler."},
                            {"title": "Wiring", "summary": "Wire it in."},
                        ],
                    },
                ],
            },
            {"reply": "unused", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "create and split it"))

    assert [item["tool"] for item in result["actions"]] == ["create_ticket", "split_ticket"]
    assert all("error" not in item for item in result["actions"])
    parent = conn.execute("SELECT id FROM tickets WHERE title = 'Blood moon'").fetchone()[
        "id"
    ]
    assert (
        conn.execute("SELECT status FROM tickets WHERE id = ?", (parent,)).fetchone()[
            "status"
        ]
        == "split"
    )
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM tickets WHERE parent_ticket_id = ?", (parent,)
        ).fetchone()[0]
        == 2
    )


def test_chat_split_of_a_ticket_not_named_in_the_message_parks_for_confirmation(conn):
    parent = make_ticket(conn, external_id="split-2")
    code = ticket_code(conn, parent)
    model = SequenceModel(
        [
            {
                "reply": "Splitting.",
                "actions": [
                    {
                        "tool": "split_ticket",
                        "args": {
                            "ticket": code,
                            "parts": [{"title": "A"}, {"title": "B"}],
                        },
                    }
                ],
            },
            {"reply": "unused", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "拆分那张工单"))

    assert result["actions"][0]["error"].startswith("not split")
    assert (
        conn.execute("SELECT status FROM tickets WHERE id = ?", (parent,)).fetchone()[
            "status"
        ]
        == "staged"
    )
    assert (
        conn.execute("SELECT COUNT(*) FROM tickets WHERE parent_ticket_id != ''").fetchone()[0]
        == 0
    )
    hold = conn.execute(
        "SELECT state, reason FROM routing_decisions WHERE replay_key = ?",
        (f"split_ticket_confirm:{parent}",),
    ).fetchone()
    assert (hold["state"], hold["reason"]) == ("pending_human", "ticket_not_named")


def test_chat_split_validates_parts_before_creating_anything(conn):
    parent = make_ticket(conn, external_id="split-3")
    code = ticket_code(conn, parent)
    for parts, expected in [
        ([{"title": "Only one"}], "parts must be a list of 2 to 8"),
        ([{"title": "Okay"}, {"title": ""}], "part 2: title is required"),
        (
            [{"title": "Okay"}, {"title": "Bad", "execution": {"task_timeout_ms": 1}}],
            "part 2: invalid execution",
        ),
    ]:
        model = SequenceModel(
            [
                {
                    "reply": "Splitting.",
                    "actions": [
                        {"tool": "split_ticket", "args": {"ticket": code, "parts": parts}}
                    ],
                },
                {"reply": "unused", "actions": []},
            ]
        )
        router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")
        result = asyncio.run(router.chat(Principal(sub="u1"), "primary", f"拆分 {code}"))
        assert result["actions"][0]["error"].startswith(expected)
        assert (
            conn.execute("SELECT status FROM tickets WHERE id = ?", (parent,)).fetchone()[
                "status"
            ]
            == "staged"
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM tickets WHERE parent_ticket_id != ''"
            ).fetchone()[0]
            == 0
        )


def test_chat_split_refuses_a_ticket_that_is_not_staged(conn):
    ticket_id = make_ticket(conn, external_id="split-4")
    code = ticket_code(conn, ticket_id)
    store.transition_ticket(conn, ticket_id, ("staged",), "review")
    model = SequenceModel(
        [
            {
                "reply": "Splitting.",
                "actions": [
                    {
                        "tool": "split_ticket",
                        "args": {
                            "ticket": code,
                            "parts": [{"title": "A"}, {"title": "B"}],
                        },
                    }
                ],
            },
            {"reply": "unused", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", f"拆分 {code}"))

    assert result["actions"][0]["error"].startswith("not_staged")


def test_chat_reports_a_ticket_that_admission_did_not_create(conn):
    model = SequenceModel(
        [
            {
                "reply": "Created it.",
                "actions": [{"tool": "create_ticket", "title": "Too thin", "summary": "s"}],
            },
            {"reply": "unused", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "create one"))

    assert result["actions"][0].get("error", "").startswith("ticket_not_created")
    assert result["reply"].startswith("Not every action completed:")


def test_chat_retries_once_when_the_model_returns_no_answer(conn):
    class EmptyThenAnswer:
        def __init__(self):
            self.calls = 0

        async def complete(self, model, messages):
            self.calls += 1
            if self.calls == 1:
                return ChatResult("", 10, 90)
            return ChatResult('{"reply": "Here is the answer.", "actions": []}', 10, 20)

    model = EmptyThenAnswer()
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "please answer"))

    assert model.calls == 2
    assert result["reply"] == "Here is the answer."
    row = conn.execute("SELECT prompt_tokens, completion_tokens FROM router_turns").fetchone()
    assert (row["prompt_tokens"], row["completion_tokens"]) == (20, 110)


def test_chat_does_not_dispatch_a_ticket_the_person_did_not_name(conn):
    named = make_ticket(conn, external_id="named-1")
    other = make_ticket(conn, external_id="other-1")
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (other,)).fetchone()["code"]
    hub = FakeHub()
    model = SequenceModel(
        [
            {"reply": "Dispatching.", "actions": [{"tool": "dispatch", "args": {"ticket": code}}]},
            {"reply": "unused", "actions": []},
        ]
    )
    router = Router(conn, hub, model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "派一下那张工单"))

    assert hub.dispatched == []
    assert "not dispatched" in result["actions"][0]["error"]
    hold = conn.execute(
        "SELECT state, reason FROM routing_decisions WHERE replay_key = ?",
        (f"dispatch_confirm:{other}",),
    ).fetchone()
    assert (hold["state"], hold["reason"]) == ("pending_human", "ticket_not_named")
    assert named  # the other staged ticket was never touched


def test_dispatch_all_clears_parked_confirmations_and_dispatches_every_staged_ticket(conn):
    first = make_ticket(conn, external_id="all-1")
    second = make_ticket(conn, external_id="all-2")
    in_review = make_ticket(conn, external_id="all-3")
    store.transition_ticket(conn, in_review, ("staged",), "review")
    conn.execute(
        "INSERT INTO routing_decisions (id, action, state, replay_key, reason, ticket_id,"
        " created_at) VALUES ('p-1', 'dispatch', 'pending_human', ?, 'ticket_not_named', ?, ?)",
        (f"dispatch_confirm:{second}", second, time.time()),
    )
    hub = FakeHub()
    router = Router(conn, hub, mode="off")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "/dispatch all"))

    assert hub.dispatched == [(first, "app"), (second, "app")]
    assert "2 dispatched" in result["reply"]
    assert [item["tool"] for item in result["actions"]] == ["dispatch", "dispatch"]
    parked = conn.execute(
        "SELECT state, result FROM routing_decisions WHERE id = 'p-1'"
    ).fetchone()
    assert parked["state"] == "done"
    assert "ticket acted on" in parked["result"]


def test_dispatch_all_reports_a_ticket_the_node_could_not_take(conn):
    first = make_ticket(conn, external_id="all-5")
    second = make_ticket(conn, external_id="all-6")
    codes = {
        row["id"]: row["code"]
        for row in conn.execute("SELECT id, code FROM tickets WHERE id IN (?, ?)", (first, second))
    }

    class OneSlot(FakeHub):
        async def dispatch_ticket(self, ticket_id, repo_target):
            self.dispatched.append((ticket_id, repo_target))
            if len(self.dispatched) > 1:
                return {"ok": False, "reason": "no_node", "repo_target": repo_target}
            return {"ok": True, "dispatch_id": "d-1", "worker_id": "w-1"}

    hub = OneSlot()
    router = Router(conn, hub, mode="off")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "/dispatch all"))

    assert result["reply"] == (
        f"dispatch all: 1 dispatched to app ({codes[first]}). "
        f"Not dispatched: {codes[second]}: no_node."
    )
    assert [action.get("ok") for action in result["actions"]] == [True, False]


def test_dispatch_all_asks_for_a_target_when_several_repositories_are_online(conn):
    class TwoTargets(FakeHub):
        def available_repo_targets(self):
            return ["app", "api"]

    ticket_id = make_ticket(conn, external_id="all-4")
    hub = TwoTargets()
    router = Router(conn, hub, mode="off")

    asked = asyncio.run(router.chat(Principal(sub="u1"), "primary", "/dispatch all"))
    assert hub.dispatched == []
    assert "/dispatch all <repo_target>" in asked["reply"]

    chose = asyncio.run(router.chat(Principal(sub="u1"), "primary", "/dispatch all api"))
    assert hub.dispatched == [(ticket_id, "api")]
    assert "1 dispatched" in chose["reply"]


def test_naming_a_parked_ticket_in_a_command_resolves_its_confirmation(conn):
    ticket_id = make_ticket(conn, external_id="named-3")
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    conn.execute(
        "INSERT INTO routing_decisions (id, action, state, replay_key, reason, ticket_id,"
        " created_at) VALUES ('p-2', 'dispatch', 'pending_human', ?, 'ticket_not_named', ?, ?)",
        (f"dispatch_confirm:{ticket_id}", ticket_id, time.time()),
    )
    hub = FakeHub()
    router = Router(conn, hub, mode="off")

    asyncio.run(router.chat(Principal(sub="u1"), "primary", f"/dispatch {code}"))

    assert hub.dispatched == [(ticket_id, "app")]
    row = conn.execute("SELECT state FROM routing_decisions WHERE id = 'p-2'").fetchone()
    assert row["state"] == "done"


def test_chat_dispatches_a_ticket_the_person_named_and_records_the_actions(conn):
    ticket_id = make_ticket(conn, external_id="named-2")
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    hub = FakeHub()
    model = SequenceModel(
        [
            {"reply": "On it.", "actions": [{"tool": "dispatch", "args": {"ticket": code}}]},
            {"reply": "It is running now.", "actions": []},
        ]
    )
    router = Router(conn, hub, model_client=model, model="test", mode="model")

    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", f"把 {code} 派出去"))

    assert [item[0] for item in hub.dispatched] == [ticket_id]
    assert result["reply"].startswith("It is running now.")
    assert "Actions taken:" in result["reply"]
    assert "[done] dispatch" in result["reply"]


def test_chat_remembers_and_recalls_through_memory_tools(conn):
    model = SequenceModel(
        [
            {
                "reply": "Noted.",
                "actions": [
                    {
                        "tool": "remember",
                        "args": {
                            "content": "Prefer backend-only fixes for werewolf",
                            "scope": "global",
                            "key": "werewolf-scope",
                            "tags": ["preference"],
                        },
                    }
                ],
            },
            {
                "reply": "Checking.",
                "actions": [
                    {"tool": "recall", "args": {"query": "backend-only"}}
                ],
            },
            {"reply": "You prefer backend-only fixes.", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")
    first = asyncio.run(
        router.chat(Principal(sub="u1"), "primary", "remember: prefer backend-only fixes")
    )
    assert first["tools"] == ["remember"]
    assert first["actions"][0]["memory"]["key"] == "werewolf-scope"
    second = asyncio.run(
        router.chat(Principal(sub="u1"), "primary", "what did I ask you to remember?")
    )
    assert second["tools"] == ["recall"]
    assert second["reply"] == "You prefer backend-only fixes."
    assert "backend-only fixes" in model.requests[2][-1]["content"]


def test_chat_recall_without_model_reply_answers_from_memory(conn):
    from skein import memory

    memory.remember(conn, "Release notes go in CHANGELOG.md", key="changelog")
    model = SequenceModel(
        [
            {
                "reply": "",
                "actions": [{"tool": "recall", "args": {"query": "release notes"}}],
            },
            {"reply": "", "actions": []},
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")
    result = asyncio.run(router.chat(Principal(sub="u1"), "primary", "where do notes go?"))
    assert "CHANGELOG.md" in result["reply"]


def test_chat_remember_validates_scope_and_followup_cannot_write_memory(conn):
    model = SequenceModel(
        [
            {
                "reply": "Saving.",
                "actions": [
                    {
                        "tool": "remember",
                        "args": {"content": "x", "scope": "ticket", "scope_id": ""},
                    }
                ],
            }
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")
    failed = asyncio.run(router.chat(Principal(sub="u1"), "primary", "remember this"))
    assert failed["actions"][0]["error"]
    assert "scope_id is required" in failed["actions"][0]["error"]

    ticket_id = make_ticket(conn)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    side_effect = SequenceModel(
        [
            {
                "reply": "Looking.",
                "actions": [{"tool": "inspect", "args": {"ticket": code}}],
            },
            {
                "reply": "Saving.",
                "actions": [{"tool": "remember", "args": {"content": "side effect"}}],
            },
        ]
    )
    router2 = Router(conn, FakeHub(), model_client=side_effect, model="test", mode="model")
    result = asyncio.run(router2.chat(Principal(sub="u1"), "primary", "status?"))
    assert [item["tool"] for item in result["actions"]] == ["inspect"]
    from skein import memory

    assert memory.recall(conn, "side effect") == []


def _active_ticket_with_worker(conn):
    ticket_id = make_ticket(conn, "event-active")
    thread_id = conn.execute(
        "SELECT thread_id FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()["thread_id"]
    store.bind_thread(conn, thread_id, "ticket", ticket_id)
    now = time.time()
    conn.execute(
        "INSERT INTO workers"
        " (id, node_id, repo_target, ticket_id, thread_id, state, last_seen,"
        "  created_at, updated_at)"
        " VALUES ('w-report', 'n1', 'app', ?, ?, 'busy', ?, ?, ?)",
        (ticket_id, thread_id, now, now, now),
    )
    assert store.claim_writer(
        conn, thread_id=thread_id, ticket_id=ticket_id, worker_id="w-report"
    )
    conn.execute(
        "UPDATE tickets SET status = 'running', updated_at = ? WHERE id = ?",
        (now, ticket_id),
    )
    return ticket_id, thread_id


def _worker_report(conn, ticket_id, *, proposal=None, needs_decision=True):
    recorded = routing.record_worker_report(
        conn,
        ticket_id=ticket_id,
        worker_id="w-report",
        dispatch_id="d-1",
        report={
            "kind": "proposal",
            "severity": "warning",
            "summary": "Scope needs to change to finish the ticket",
            "proposal": proposal or {"summary": "extend the plan"},
            "needs_decision": needs_decision,
        },
    )
    assert recorded is not None
    return str(recorded["decision"]["id"])


def test_router_tick_escalates_worker_proposal_to_human(conn):
    ticket_id, _thread_id = _active_ticket_with_worker(conn)
    report_id = _worker_report(
        conn,
        ticket_id,
        proposal={"scope": {"allow": ["backend/**"], "deny": []}},
    )
    model = FakeModel(
        {
            "reply": "Escalating the scope proposal.",
            "actions": [
                {
                    "tool": "decide_report",
                    "args": {
                        "report": report_id,
                        "decision": "escalate",
                        "message": "Recommend allowing backend/** only and steering the worker.",
                        "reason": "scope changes need client approval",
                    },
                }
            ],
        }
    )
    hub = FakeHub()
    router = Router(conn, hub, model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0

    assert asyncio.run(router.tick()) == []
    report = routing.worker_report(conn, report_id)
    assert report["state"] == "pending_human"
    assert report["resolution"]["decision"] == "escalate"
    assert "Recommend allowing" in report["resolution"]["recommendation"]
    assert hub.delivered == []
    assert routing.pending_count(conn) == 1


def test_router_tick_approves_small_report_and_steers_worker(conn):
    ticket_id, _thread_id = _active_ticket_with_worker(conn)
    report_id = _worker_report(
        conn,
        ticket_id,
        proposal={"summary": "Run only the focused test file first"},
        needs_decision=True,
    )
    model = FakeModel(
        {
            "reply": "Proposal is within manager authority.",
            "actions": [
                {
                    "tool": "decide_report",
                    "args": {
                        "report": report_id,
                        "decision": "approve",
                        "message": "Approved: run the focused test first, then finish.",
                        "reason": "within current scope",
                    },
                }
            ],
        }
    )
    hub = FakeHub()
    router = Router(conn, hub, model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0

    assert asyncio.run(router.tick()) == []
    assert len(hub.delivered) == 1
    report = routing.worker_report(conn, report_id)
    assert report["state"] == "done"
    assert report["resolution"]["decision"] == "approve"
    assert report["resolution"]["steer"]["state"] == "delivering"
    trigger = conn.execute(
        "SELECT state, reason, text FROM triggers WHERE source = 'router' ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    assert trigger["state"] == "delivering"
    assert "Approved: run the focused" in trigger["text"]
    assert routing.pending_count(conn) == 0


def test_router_cannot_self_approve_supervisor_scope_proposal(conn):
    ticket_id, _thread_id = _active_ticket_with_worker(conn)
    report_id = _worker_report(
        conn,
        ticket_id,
        proposal={"scope": {"allow": ["backend/**"], "deny": []}},
    )
    model = FakeModel(
        {
            "reply": "I will approve this myself.",
            "actions": [
                {
                    "tool": "decide_report",
                    "args": {
                        "report": report_id,
                        "decision": "approve",
                        "message": "approved",
                    },
                }
            ],
        }
    )
    router = Router(conn, FakeHub(), model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0

    assert asyncio.run(router.tick()) == []
    report = routing.worker_report(conn, report_id)
    assert report["state"] == "pending_human"
    assert report["resolution"] == {}
    tools = json.loads(
        conn.execute("SELECT tool_calls FROM router_turns").fetchone()["tool_calls"]
    )
    assert tools and tools[0]["error"] == "must_escalate_supervisor_approval"


class BlankThenModel:
    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    async def complete(self, model, messages):
        self.calls += 1
        if self.calls == 1:
            return ChatResult("", 10, 5)
        return ChatResult(json.dumps(self.payload), 10, 5)


def test_model_tick_retries_an_empty_model_answer_once(conn):
    ticket_id = make_ticket(conn)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    model = BlankThenModel(
        {
            "reply": "Dispatching after retry.",
            "actions": [{"tool": "dispatch", "args": {"ticket": code, "repo_target": "app"}}],
        }
    )
    hub = FakeHub()
    router = Router(conn, hub, model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0

    asyncio.run(router.tick())

    assert model.calls == 2
    assert hub.dispatched == [(ticket_id, "app")]
    assert conn.execute(
        "SELECT COUNT(*) FROM routing_decisions WHERE action = 'tick_stalled'"
    ).fetchone()[0] == 0


class ProseThenJsonModel:
    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    async def complete(self, model, messages):
        self.calls += 1
        if self.calls == 1:
            return ChatResult("Let me inspect the ticket first.", 10, 5)
        return ChatResult(json.dumps(self.payload), 10, 5)


def test_model_tick_corrects_prose_only_answer_into_json(conn):
    ticket_id = make_ticket(conn)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()["code"]
    model = ProseThenJsonModel(
        {
            "reply": "Dispatching.",
            "actions": [{"tool": "dispatch", "args": {"ticket": code, "repo_target": "app"}}],
        }
    )
    hub = FakeHub()
    router = Router(conn, hub, model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0

    asyncio.run(router.tick())

    assert model.calls == 2
    assert hub.dispatched == [(ticket_id, "app")]


def test_router_can_approve_an_info_concern_that_mentions_no_scope_change(conn):
    ticket_id, _thread_id = _active_ticket_with_worker(conn)
    report_id = _worker_report(
        conn,
        ticket_id,
        proposal={"summary": "No scope change needed; optional cleanup later."},
        needs_decision=False,
    )
    model = FakeModel(
        {
            "reply": "Approving the concern as no action needed.",
            "actions": [
                {
                    "tool": "decide_report",
                    "args": {
                        "report": report_id,
                        "decision": "approve",
                        "message": "No scope change needed; continue the current plan.",
                    },
                }
            ],
        }
    )
    hub = FakeHub()
    router = Router(conn, hub, model_client=model, model="test", mode="model")
    router._last_model_tick = 0.0

    asyncio.run(router.tick())

    report = routing.worker_report(conn, report_id)
    assert report["state"] == "done"
    assert report["resolution"]["decision"] == "approve"


def test_chat_accepts_a_natural_confirmation_of_a_parked_dispatch(conn):
    ticket_id = make_ticket(conn, external_id="natural-1")
    code = ticket_code(conn, ticket_id)
    payload = {
        "reply": "Dispatching.",
        "actions": [{"tool": "dispatch", "args": {"ticket": code}}],
    }
    hub = FakeHub()
    model = SequenceModel([payload, payload])
    router = Router(conn, hub, model_client=model, model="test", mode="model")

    first = asyncio.run(router.chat(Principal(sub="u1"), "primary", "派一下那张工单"))
    assert first["actions"][0]["error"].startswith("not dispatched")
    assert hub.dispatched == []

    second = asyncio.run(router.chat(Principal(sub="u1"), "primary", "确认"))
    assert "error" not in second["actions"][0]
    assert hub.dispatched == [(ticket_id, "app")]


def test_chat_accepts_a_ticket_named_by_its_title(conn):
    ticket_id = make_ticket(conn, external_id="title-1")
    code = ticket_code(conn, ticket_id)
    hub = FakeHub()
    model = SequenceModel(
        [
            {
                "reply": "Dispatching.",
                "actions": [{"tool": "dispatch", "args": {"ticket": code}}],
            }
        ]
    )
    router = Router(conn, hub, model_client=model, model="test", mode="model")

    result = asyncio.run(
        router.chat(Principal(sub="u1"), "primary", "请派发 Fix the button 这张票")
    )

    assert "error" not in result["actions"][0]
    assert hub.dispatched == [(ticket_id, "app")]


def test_chat_state_exposes_workspace_staged_work_and_worker_reports(conn):
    ticket_id = make_ticket(conn, external_id="workspace-1")
    code = ticket_code(conn, ticket_id)
    report_id = _worker_report(
        conn,
        ticket_id,
        proposal={"summary": "Need a different plan."},
        needs_decision=True,
    )
    router = Router(conn, FakeHub(), model_client=None, mode="rules")

    state = router._state_context()

    assert [item["code"] for item in state["staged_tickets"]] == [code]
    assert state["staged_tickets"][0]["title"] == "Fix the button"
    assert [item["id"] for item in state["open_worker_reports"]] == [report_id]
    assert state["open_worker_reports"][0]["needs_decision"] is True
