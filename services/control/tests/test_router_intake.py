import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from skein import db, routing, triggers
from skein.api import create_app
from skein.config import Config
from skein.connectors import ConnectorStore
from skein.llm import ChatResult, ModelError
from skein.router import Router


@pytest.fixture()
def conn(tmp_path):
    conn = db.connect(tmp_path / "intake.db")
    db.migrate(conn)
    yield conn
    conn.close()


class ScriptedModel:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.requests = []

    async def complete(self, model, messages):
        self.calls.append(model)
        self.requests.append(messages)
        response = self.responses[min(len(self.calls) - 1, len(self.responses) - 1)]
        if isinstance(response, Exception):
            raise response
        content = response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)
        return ChatResult(content, 11, 7)


class FakeHub:
    def __init__(self):
        self.delivered = []

    def available_repo_targets(self):
        return ["werewolf"]

    async def deliver(self, trigger_id):
        self.delivered.append(trigger_id)
        return SimpleNamespace(state="delivering", retryable=False, direct=True)


class FakeNotifier:
    def __init__(self):
        self.replies = []

    def queue_ticket_reply(self, ticket_id, event, **kwargs):
        self.replies.append((ticket_id, event, kwargs))


def queue(conn, external_id, *, thread_key="thread-1", title="Fix the button", text="The button is off screen."):
    return triggers.ingest(
        conn,
        triggers.TriggerIn(
            source="community",
            external_id=external_id,
            thread_key=thread_key,
            title=title,
            actor="user:1",
            text=text,
            mentioned=True,
        ),
        router_intake=True,
    )


def test_intake_queues_new_thread_process_events_and_keeps_fast_paths(conn):
    result = queue(conn, "event-1")
    assert result.state == "queued"
    assert result.reason == "router_intake"
    assert result.ticket_id == ""
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0
    row = conn.execute("SELECT * FROM triggers WHERE id = ?", (result.trigger_id,)).fetchone()
    assert row["state"] == "queued"
    assert not row["batch_id"]
    payload = json.loads(row["payload"])
    assert payload["_skein"]["title"] == "Fix the button"

    replay = triggers.ingest(
        conn,
        triggers.TriggerIn(
            source="community",
            external_id="event-1",
            thread_key="thread-1",
            title="Fix the button",
            actor="user:1",
            text="The button is off screen.",
            mentioned=True,
        ),
        router_intake=True,
    )
    assert replay.created is False
    assert replay.trigger_id == result.trigger_id
    assert replay.state == "queued"

    # Existing work keeps the deterministic fast path even with semantic intake on.
    first = triggers.ingest(
        conn,
        triggers.TriggerIn(
            source="community",
            external_id="existing",
            thread_key="thread-live",
            text="Change the wording.",
            mentioned=True,
        ),
        router_intake=False,
    )
    follow = triggers.ingest(
        conn,
        triggers.TriggerIn(
            source="community",
            external_id="existing-followup",
            thread_key="thread-live",
            text="Please also update the test.",
            mentioned=True,
        ),
        router_intake=True,
    )
    assert first.ticket_id
    assert follow.state == "routed"
    assert follow.ticket_id == first.ticket_id
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1


def test_intake_tick_batches_ticket_record_and_ignore_decisions(conn):
    ticket_trigger = queue(conn, "batch-ticket", thread_key="t-1", title="Knight bug", text="Knight cannot counter.")
    record_trigger = queue(conn, "batch-record", thread_key="t-2", title="Unclear", text="Maybe something about roles.")
    ignore_trigger = queue(conn, "batch-ignore", thread_key="t-3", title="Spam", text="buy cheap stuff")
    model = ScriptedModel(
        [
            {
                "decisions": [
                    {
                        "trigger": ticket_trigger.trigger_id,
                        "action": "ticket",
                        "reason": "actionable bug",
                        "title": "Fix knight counter",
                        "summary": "Knight counter must trigger once.",
                        "acceptance": ["knight counter test passes"],
                        "scope": {"allow": ["backend/**"], "deny": ["frontend/**"]},
                        "execution": {
                            "verify_command": "cd backend && python -m pytest -q",
                            "task_timeout_ms": 240000,
                            "strict_tools": True,
                        },
                    },
                    {"trigger": record_trigger.trigger_id, "action": "record", "reason": "ambiguous"},
                    {"trigger": ignore_trigger.trigger_id, "action": "ignore", "reason": "spam"},
                ]
            }
        ]
    )
    hub = FakeHub()
    notifier = FakeNotifier()
    router = Router(
        conn, hub, model_client=model, model="m", mode="model", intake=True, notifier=notifier
    )

    executed = asyncio.run(router._intake_tick())

    assert len(model.calls) == 1
    prompt = model.requests[0][1]["content"]
    assert ticket_trigger.trigger_id in prompt
    assert "Knight bug" in prompt
    assert [item["action"] for item in executed] == ["ticket", "record", "ignore"]
    assert hub.delivered == []

    ticket_row = conn.execute("SELECT * FROM triggers WHERE id = ?", (ticket_trigger.trigger_id,)).fetchone()
    assert ticket_row["state"] == "routed"
    assert ticket_row["reason"] == "router_ticket"
    assert ticket_row["batch_id"].startswith("in-")
    ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_row["ticket_id"],)).fetchone()
    assert ticket["title"] == "Fix knight counter"
    assert ticket["summary"] == "Knight counter must trigger once."
    assert json.loads(ticket["acceptance"]) == ["knight counter test passes"]
    assert json.loads(ticket["scope"]) == {"allow": ["backend/**"], "deny": ["frontend/**"]}
    assert json.loads(ticket["execution"])["task_timeout_ms"] == 240000
    assert json.loads(ticket["execution"])["strict_tools"] is True
    binding = conn.execute(
        "SELECT work_kind, work_id FROM thread_bindings WHERE thread_id = ? AND state = 'active'",
        (ticket["thread_id"],),
    ).fetchone()
    assert (binding["work_kind"], binding["work_id"]) == ("ticket", ticket["id"])

    recorded = conn.execute("SELECT * FROM triggers WHERE id = ?", (record_trigger.trigger_id,)).fetchone()
    assert recorded["state"] == "recorded"
    assert recorded["reason"] == "router_record"
    assert recorded["ticket_id"] is None
    ignored = conn.execute("SELECT * FROM triggers WHERE id = ?", (ignore_trigger.trigger_id,)).fetchone()
    assert ignored["state"] == "ignored"
    assert ignored["reason"] == "router_ignore"
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1
    assert notifier.replies == [(ticket["id"], "ticket.received", {})]

    decisions = conn.execute(
        "SELECT action, scope, ticket_id, model FROM routing_decisions ORDER BY rowid"
    ).fetchall()
    assert [row["action"] for row in decisions] == [
        "intake_ticket",
        "intake_record",
        "intake_ignore",
    ]
    assert {row["scope"] for row in decisions} == {"intake"}
    assert decisions[0]["ticket_id"] == ticket["id"]
    assert {row["model"] for row in decisions} == {"m"}

    turns = conn.execute("SELECT * FROM router_turns WHERE session_id = 'intake'").fetchall()
    assert len(turns) == 1
    assert turns[0]["state"] == "done"
    assert turns[0]["batch_size"] == 3
    assert set(json.loads(turns[0]["trigger_ids"])) == {
        ticket_trigger.trigger_id,
        record_trigger.trigger_id,
        ignore_trigger.trigger_id,
    }
    assert turns[0]["prompt_tokens"] == 11
    assert turns[0]["completion_tokens"] == 7


def test_intake_falls_back_to_ticket_for_missing_or_invalid_decision(conn):
    queued = queue(conn, "fallback-1", title="Remember my title")
    model = ScriptedModel([{"decisions": [{"trigger": queued.trigger_id, "action": "nonsense"}]}])
    router = Router(conn, FakeHub(), model_client=model, model="m", mode="model", intake=True)

    executed = asyncio.run(router._intake_tick())

    assert executed[0]["action"] == "ticket"
    row = conn.execute("SELECT * FROM triggers WHERE id = ?", (queued.trigger_id,)).fetchone()
    assert row["state"] == "routed"
    ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (row["ticket_id"],)).fetchone()
    assert ticket["title"] == "Remember my title"
    assert ticket["summary"].startswith("The button is off screen")
    decision = conn.execute(
        "SELECT validation_error FROM routing_decisions WHERE action = 'intake_ticket'"
    ).fetchone()
    assert decision["validation_error"] == "invalid_model_decision"


def test_intake_model_error_keeps_triggers_queued_and_parks_a_decision(conn):
    queued = queue(conn, "model-down")
    model = ScriptedModel([ModelError("gateway down"), {"decisions": []}])
    router = Router(conn, FakeHub(), model_client=model, model="m", mode="model", intake=True)

    assert asyncio.run(router._intake_tick()) == []
    row = conn.execute("SELECT state FROM triggers WHERE id = ?", (queued.trigger_id,)).fetchone()
    assert row["state"] == "queued"
    hold = conn.execute(
        "SELECT state, replay_key FROM routing_decisions WHERE replay_key = 'model_unavailable:intake'"
    ).fetchone()
    assert (hold["state"], hold["replay_key"]) == ("pending_human", "model_unavailable:intake")
    turn = conn.execute("SELECT state FROM router_turns WHERE session_id = 'intake'").fetchone()
    assert turn["state"] == "failed"
    # Backoff: the next tick does not hammer the failing gateway.
    assert asyncio.run(router._intake_tick()) == []
    assert len(model.calls) == 1


def test_intake_attaches_to_a_ticket_that_appeared_while_the_trigger_waited(conn):
    queued = queue(conn, "waited", thread_key="shared-thread", text="Second thought from the reporter.")
    created = triggers.ingest(
        conn,
        triggers.TriggerIn(
            source="community",
            external_id="owner-event",
            thread_key="shared-thread",
            title="Original report",
            text="Original request.",
            mentioned=True,
        ),
        router_intake=False,
    )
    model = ScriptedModel(
        [
            {
                "decisions": [
                    {"trigger": queued.trigger_id, "action": "ticket", "title": "Should not create a second ticket"}
                ]
            }
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="m", mode="model", intake=True)

    executed = asyncio.run(router._intake_tick())

    assert executed[0]["state"] == "routed"
    assert executed[0]["reason"] == "router_followup"
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1
    trigger_row = conn.execute("SELECT * FROM triggers WHERE id = ?", (queued.trigger_id,)).fetchone()
    assert trigger_row["ticket_id"] == created.ticket_id
    ticket = conn.execute("SELECT summary FROM tickets WHERE id = ?", (created.ticket_id,)).fetchone()
    assert "[followup] Second thought from the reporter." in ticket["summary"]


def test_public_api_queues_when_router_intake_is_enabled(tmp_path):
    conn = db.connect(tmp_path / "intake-api.db")
    db.migrate(conn)
    connectors = ConnectorStore(conn)
    issued = connectors.issue("inbox", purpose="test", source="community")
    app = create_app(
        conn,
        str(tmp_path / "blobs"),
        "unit-token",
        connectors=connectors,
        llm_base="http://127.0.0.1:1/v1",
        llm_key="test-key",
        router_model="test-model",
        router_mode="model",
        router_intake=True,
    )
    client = TestClient(app)
    response = client.post(
        "/api/v1/triggers",
        json={
            "title": "Queued request",
            "text": "Please triage me first.",
            "source": "community",
            "external_id": "queued-1",
            "mentioned": True,
            "requester": "user:1",
        },
        headers={"Authorization": f"Bearer {issued.key}"},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["created"] is True
    assert body["ticket"] is None
    assert body["trigger"]["state"] == "queued"
    assert body["trigger"]["reason"] == "router_intake"
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0
    row = conn.execute("SELECT state FROM triggers WHERE external_id = 'queued-1'").fetchone()
    assert row["state"] == "queued"
    conn.close()


def test_router_intake_config_requires_model_mode_and_gateway():
    base = {
        "SKEIN_ROUTER": "model",
        "SKEIN_ROUTER_MODEL": "test-model",
        "SKEIN_LLM_BASE": "http://127.0.0.1:1/v1",
        "SKEIN_LLM_KEY": "test-key",
        "SKEIN_ROUTER_INTAKE": "1",
    }
    assert Config.from_env(base).router_intake is True
    assert Config.from_env({}).router_intake is False
    with pytest.raises(ValueError, match="SKEIN_ROUTER_INTAKE"):
        Config.from_env({**base, "SKEIN_ROUTER": "off"})
    with pytest.raises(ValueError, match="SKEIN_ROUTER_INTAKE"):
        Config.from_env({**base, "SKEIN_ROUTER_MODEL": ""})
    with pytest.raises(ValueError, match="SKEIN_ROUTER_INTAKE"):
        Config.from_env({**base, "SKEIN_LLM_KEY": ""})


def test_intake_prompt_includes_workspace_tickets_and_reports(conn):
    existing = triggers.ingest(
        conn,
        triggers.TriggerIn(
            source="community",
            external_id="existing-1",
            thread_key="thread-existing",
            title="Existing self-vote rule",
            text="Keep the self-vote rule.",
            mentioned=True,
        ),
    )
    existing_ticket = conn.execute(
        "SELECT id, code FROM tickets WHERE id = ?", (existing.ticket_id,)
    ).fetchone()
    routing.record_worker_report(
        conn,
        ticket_id=str(existing_ticket["id"]),
        worker_id="w-existing",
        dispatch_id="d-existing",
        report={
            "kind": "proposal",
            "severity": "warning",
            "summary": "Existing worker concern",
            "proposal": {"summary": "extend scope"},
            "needs_decision": True,
        },
    )
    queued = queue(conn, "incoming-1", thread_key="thread-incoming", title="New request", text="Fix another thing.")
    model = ScriptedModel(
        [
            {
                "decisions": [
                    {
                        "trigger": queued.trigger_id,
                        "action": "ticket",
                        "reason": "new actionable work",
                        "title": "Fix another thing",
                        "summary": "Fix another thing.",
                    }
                ]
            }
        ]
    )
    router = Router(conn, FakeHub(), model_client=model, model="m", mode="model", intake=True)

    asyncio.run(router._intake_tick())

    prompt = model.requests[0][1]["content"]
    assert "Workspace state:" in prompt
    assert str(existing_ticket["code"]) in prompt
    assert "Existing self-vote rule" in prompt
    assert "Existing worker concern" in prompt
    assert "Inbound events:" in prompt and queued.trigger_id in prompt
