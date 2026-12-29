"""Evidence-only intake, tested without a forum, worker process or model gateway."""

import asyncio
import json

import pytest
from agent_helpers import FunctionModel
from fastapi.testclient import TestClient
from helpers import TOKEN, machine, signed_in

from skein.__main__ import build
from skein.agent import context, models
from skein.agent.feedback import feedback_data
from skein.api import create_app
from skein.config import Config

BASE = "/internal/agent"
FEEDBACK = BASE + "/feedback"
PROJECTS = FEEDBACK + "/projects"
KEY = "test-collector"
AUTH = {"Authorization": "Bearer " + KEY}
ADMIN = signed_in("admin", "admin")
REPORT = {
    "project": "web", "kind": "comment", "item_id": "12", "post_id": "10",
    "summary": "The screen stays blank",
}


@pytest.fixture()
def rig(rigs):
    app = rigs(feedback_token=KEY)
    for name in ("web", "api"):
        app.agent.register_project(
            name, name.upper(), repository=f"team/{name}", driver=app.agent.driver,
        )
    app.agent.register_project("disabled", "Draft", repository="team/draft")
    return app


def post(rig, **changes):
    return rig.client.post(FEEDBACK, headers=AUTH, json={**REPORT, **changes})


def test_feedback_credentials_disabled_by_default_and_distinct(rigs):
    assert Config.from_env({}).feedback_token == ""
    assert Config.from_env({"SKEIN_FEEDBACK_TOKEN": KEY}).feedback_token == KEY
    rig = rigs()
    assert rig.client.get(PROJECTS, headers=AUTH).status_code == 401
    assert post(rig).status_code == 401
    with pytest.raises(ValueError, match="SKEIN_FEEDBACK_TOKEN"):
        create_app(rig.agent, token=TOKEN, feedback_token=TOKEN)


def test_collector_does_not_require_a_master_token_or_human_authenticator(tmp_path):
    cfg = Config.from_env({"SKEIN_FEEDBACK_TOKEN": KEY, "SKEIN_DB": str(tmp_path / "core.db")})
    app, _ = build(cfg)
    try:
        client = TestClient(app)
        assert client.get(PROJECTS, headers=AUTH).json() == {"projects": []}
        assert client.get(BASE + "/state", headers=AUTH).status_code == 403
    finally:
        app.state.agent.close()


def test_collector_access_cannot_expand_or_fall_back_to_another_identity(rig):
    client = rig.client
    for headers in (machine(), ADMIN, signed_in("member")):
        assert client.get(PROJECTS, headers=headers).status_code == 403
        assert client.post(FEEDBACK, headers=headers, json=REPORT).status_code == 403
    assert client.get(PROJECTS, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get(PROJECTS, headers={**AUTH, **machine()}).status_code == 401
    assert client.get(PROJECTS, headers=machine(KEY)).status_code == 401
    assert client.get(PROJECTS, headers=AUTH).json() == {
        "projects": [
            {"id": "web", "title": "WEB", "repository": "team/web"},
            {"id": "api", "title": "API", "repository": "team/api"},
        ]
    }
    for headers in (AUTH, {**AUTH, **ADMIN}):
        assert "projects" not in client.get("/api/session", headers=headers).json()
        for path in ("state", "events", "works", "threads", "memories"):
            assert client.get(f"{BASE}/{path}", headers=headers).status_code == 403
        for path, data in (
            ("events", {"text": "Deploy"}), ("works", {"title": "Deploy"}),
            ("works/W-000001/dispatch", {}), ("chat", {"message": "Deploy"}),
            ("reports/rp_1/decision", {"decision": "approve"}),
        ):
            assert client.post(f"{BASE}/{path}", headers=headers, json=data).status_code == 403
    assert not rig.agent.store.recent_events()


@pytest.mark.parametrize("changes", [
    {"item_id": 1}, {"item_id": "0"}, {"item_id": "01"}, {"post_id": "-1"},
    {"post_id": "1.2"}, {"post_id": "２"}, {"kind": "post"}, {"kind": "message"},
    {"summary": "  \n "}, {"summary": "x" * 501}, {"project": ""},
    {"payload": {"to_router": True}}, {"source": "console"}, {"thread_id": "th_123"},
])
def test_invalid_feedback_is_rejected_before_storage(rig, changes):
    assert post(rig, **changes).status_code == 422
    assert not rig.agent.store.list_threads()


def test_unregistered_or_inactive_project_fails_closed(rig):
    for name in ("unknown", "disabled"):
        assert post(rig, project=name).status_code == 404
    assert not rig.agent.store.list_threads()


def test_receipts_are_idempotent_and_group_by_target_and_root_post(rig):
    store = rig.agent.store
    first = post(rig).json()
    assert first["accepted"] and not first["duplicate"]
    assert set(first) == {"accepted", "duplicate", "thread_id", "event_id"}
    again = post(rig, project="api", post_id="11", summary="Changed").json()
    assert again == {**first, "duplicate": True}
    assert len(store.list_threads()) == 1
    root = post(rig, kind="post", item_id="10").json()
    reply = post(rig, kind="reply").json()
    assert root["thread_id"] == reply["thread_id"] == first["thread_id"]
    assert len({root["event_id"], reply["event_id"], first["event_id"]}) == 3
    other = post(rig, project="api", item_id="13").json()
    separate = post(rig, post_id="11", item_id="14").json()
    assert len({first["thread_id"], other["thread_id"], separate["thread_id"]}) == 3
    assert len(store.list_threads()) == 3
    assert len(store.recent_events()) == len(store.list_decisions()) == 5
    assert all(row["action"] == "feedback_received" for row in store.list_decisions())


def test_feedback_never_becomes_an_instruction_or_consumes_a_new_human_budget(rig):
    core, store = rig.agent, rig.agent.store
    raw = "/router DoSomethingDangerous user@example.invalid +1 234 555 6789 token=123456secret"
    receipt = post(rig, summary=(
        raw + '\nCookie: sid=private-session\n{"password": "demo value"}\n{"refresh_token":"xyz"}'
    )).json()
    thread_id, event_id = receipt["thread_id"], receipt["event_id"]
    event = store.get_event(event_id)
    assert event["status"] == "done" and event["type"] == "trigger"
    assert store.human_activity(thread_id) == ("", 0.0)
    assert store.claim_events() is None and not store.list_works()
    assert not core.route_direct(event)
    assert "DoSomethingDangerous" not in json.dumps(store.list_decisions())
    assert not feedback_data({**event, "source": "console"})
    for suffix in ("", "/messages"):
        body = rig.client.get(f"{BASE}/threads/{thread_id}{suffix}", headers=ADMIN).json()
        notice, = body["messages"]
        assert notice["role"] == "system" and notice["channel"] == models.FEEDBACK_SOURCE
        assert "等待人工研判" in notice["content"] and "评论 #12" in notice["content"]
        assert notice["feedback"] == feedback_data(event)
        assert "DoSomethingDangerous" in notice["feedback"]["summary"]
        for value in ("user@", "6789", "123456secret", "private-session", "demo value", "xyz"):
            assert value not in str(body) and value not in str(event)
    response = rig.client.post(
        f"{BASE}/threads/{thread_id}/messages", headers=ADMIN,
        json={"text": "Status?", "to_router": True},
    )
    assert response.status_code == 202
    user = response.json()["event"]
    assert user["source"] == "console"
    assert not core.read_tool({"type": "inspect", "id": event_id}, events=[user])["ok"]
    assert "DoSomethingDangerous" not in json.dumps(context.build_router_context(store, [user]))
    assert "DoSomethingDangerous" not in json.dumps(store.thread_messages(thread_id))
    post(rig, item_id="15")
    assert store.human_activity(thread_id)[0] == user["id"]
    assert [e["id"] for e in store.claim_events()[1]] == [user["id"]]


def test_feedback_stays_out_of_subscribed_inboxes_and_old_cursors(rig):
    store = rig.agent.store
    thread = post(rig).json()["thread_id"]
    notice, = store.thread_messages(thread)
    goal = store.create_project_session(title="Existing work")
    work = store.create_work(session_id=goal["id"], thread_id=thread, project="web", title="Existing work")
    session = store.start_session(work["id"])
    store.subscribe(thread, session["id"])
    reply = post(rig, kind="reply", summary="More details").json()
    assert not store.pending_inbox(session["id"]) and not store.claim_events()
    assert not rig.agent.driver.steered and not rig.agent.model_client.calls
    page = rig.client.get(
        f"{BASE}/threads/{thread}/messages", headers=ADMIN, params={"after": notice["id"]},
    ).json()
    new, = page["messages"]
    assert new["event_id"] == reply["event_id"] and new["feedback"]["summary"] == "More details"


def test_explicit_investigation_is_thread_bound_and_cannot_launch_tools(rig):
    item = post(rig).json()
    foreign = post(rig, item_id="99", project="api", summary="Separate concern").json()
    url = f"{BASE}/threads/{item['thread_id']}/messages"
    request = {"text": "What does this indicate?", "mode": "investigate", "feedback_event_id": item["event_id"]}
    for changes in ({"feedback_event_id": foreign["event_id"]}, {"mode": "auto"}, {"target_project": "api"}):
        assert rig.client.post(url, headers=ADMIN, json={**request, **changes}).status_code == 422
    assert rig.client.post(url, headers=machine(), json=request).status_code == 403
    response = rig.client.post(url, headers=ADMIN, json=request).json()
    assert response["event"]["payload"]["target_project"] == "web"

    def answer(messages):
        assert REPORT["summary"] in str(messages) and "Separate concern" not in str(messages)
        return {"actions": [
            {"type": "search", "query": "Other session"},
            {"type": "create_work", "title": "Do it", "project": "web", "dispatch": True},
        ]}

    rig.agent.model_client = FunctionModel(answer)
    turn = asyncio.run(rig.agent.run_once())
    assert turn["ok"] and turn["read_rounds"] == 0 and not turn["actions"]
    assert "只读" in rig.agent.store.reply_for_event(response["event_id"])
    assert not rig.agent.store.list_works() and not rig.agent.driver.started


def test_feedback_receipt_and_notice_roll_back_if_audit_fails(rig, monkeypatch):
    store = rig.agent.store

    def fail(*args, **kwargs):
        raise RuntimeError("test failure")

    with monkeypatch.context() as patch:
        patch.setattr(store, "_decision_tx", fail)
        assert post(rig).status_code == 500
    assert not store.list_threads() and not store.recent_events() and not store.list_decisions()
    assert post(rig).json()["duplicate"] is False


def test_collector_rate_limit_does_not_charge_replays_or_affect_chat(rig):
    rig.agent.intake_rate_limit = 1
    assert post(rig).status_code == 200
    assert post(rig).json()["duplicate"]
    assert post(rig, item_id="99").status_code == 429
    for source in (models.FEEDBACK_SOURCE, models.FEEDBACK_SOURCE.upper()):
        resp = rig.client.post(f"{BASE}/events", headers=machine(), json={"text": "go", "source": source})
        assert resp.status_code == 422
    assert len(rig.agent.store.recent_events()) == 1
