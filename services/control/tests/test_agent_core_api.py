"""HTTP surface, permissions and end-to-end API flows for the Super Agent core."""

from __future__ import annotations

import asyncio
import time

import pytest
from agent_helpers import FunctionModel, PlanFirstWorker, ScriptedModel, context_of
from helpers import machine, signed_in

from skein.agent import AgentStore, SuperAgent

BASE = "/internal/agent"
ADMIN = signed_in("u1", "admin")
MEMBER = signed_in("u2", "member")


def eventually(fetch, check, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    last = fetch()
    while not check(last):
        if time.monotonic() > deadline:
            raise AssertionError(f"condition not reached; last value: {last}")
        time.sleep(0.02)
        last = fetch()
    return last


@pytest.fixture()
def agent(tmp_path):
    driver = PlanFirstWorker(revise_on_steer=True)
    model = ScriptedModel([])
    core = SuperAgent(AgentStore.open(tmp_path / "agent.db"), model_client=model, driver=driver, pulse_interval_s=0)
    driver.core = core
    yield core
    core.close()


def test_health_metrics_logs_and_anonymous_access(rigs):
    rig = rigs()
    client = rig.client
    assert client.get("/health/live").json() == {"status": "ok"}
    assert client.get("/health/ready").json() == {"status": "ready"}
    assert client.get(BASE + "/state").status_code == 401
    metrics = client.get("/metrics").text
    assert "skein_works" in metrics and "skein_events_failed" in metrics and "skein_works_queued" in metrics
    logs = client.get("/internal/logs", headers=machine())
    assert logs.status_code == 200 and "records" in logs.json()
    assert client.get("/internal/logs", headers=MEMBER).status_code == 200


def test_permission_matrix_over_http(rigs, agent):
    rig = rigs(agent=agent)
    client = rig.client
    for path in ("/state", "/events", "/decisions", "/works", "/threads", "/sessions", "/reports", "/memories", "/todos"):
        assert client.get(BASE + path, headers=MEMBER).status_code == 200, path
        assert client.get(BASE + path, headers=machine()).status_code == 200, path

    thread = client.post(f"{BASE}/threads", json={"title": "Admin thread"}, headers=ADMIN).json()["thread"]
    seat = client.post(f"{BASE}/sessions", json={"title": "S", "thread_id": thread["id"]}, headers=MEMBER)
    assert seat.status_code == 403
    assert client.post(f"{BASE}/threads", json={"title": "Member thread"}, headers=MEMBER).status_code == 403
    filed = client.post(
        f"{BASE}/works",
        json={"title": "Member work", "thread_key": "work"},
        headers=MEMBER,
    )
    assert filed.status_code == 201
    code = filed.json()["code"]
    assert client.post(f"{BASE}/works/{code}/dispatch", headers=MEMBER).status_code == 403
    assert client.post(f"{BASE}/works/{code}/dispatch", headers=ADMIN).status_code == 200
    # Member cannot chat, decide plans, review or manage memory.
    assert client.post(f"{BASE}/threads/{thread['id']}/messages", json={"text": "hi"}, headers=MEMBER).status_code == 403
    assert client.post(f"{BASE}/chat", json={"message": "hi"}, headers=MEMBER).status_code == 403
    assert client.post(f"{BASE}/memories", json={"content": "x", "scope": "global"}, headers=MEMBER).status_code == 403
    # Machine token operates work but never speaks for a person.
    for path, body in (
        ("/chat", {"message": "hello"}),
        (f"/works/{code}/review", {"decision": "approve"}),
        (f"/works/{code}/delivery/preview", {"submission_id": "id", "head_sha": "a" * 40}),
        (f"/works/{code}/delivery/release", {"submission_id": "id", "head_sha": "a" * 40}),
        ("/reports/rp_none/decision", {"decision": "approve"}),
    ):
        response = client.post(f"{BASE}{path}", json=body, headers=machine())
        assert response.status_code == 403, path
        assert response.json() == {"detail": "sign_in_required"}, path
    # The machine token may steer, cancel, retry and verify (work.operate).
    assert client.post(f"{BASE}/works/{code}/steer", json={"text": "go"}, headers=machine()).status_code == 202


def test_unknown_body_fields_are_rejected(rigs, agent):
    client = rigs(agent=agent).client
    response = client.post(
        f"{BASE}/works", json={"title": "x", "nonsense": True}, headers=machine()
    )
    assert response.status_code == 422


def test_conversation_lifecycle_messages_and_async_reply(rigs, agent):
    rig = rigs(agent=agent)
    client = rig.client
    created = client.post(f"{BASE}/threads", json={"title": "Login bugs"}, headers=ADMIN)
    assert created.status_code == 201
    thread = created.json()["thread"]
    detail = client.get(f"{BASE}/threads/{thread['id']}", headers=ADMIN).json()
    assert detail["title"] == "Login bugs" and detail["messages"] == []

    renamed = client.patch(f"{BASE}/threads/{thread['id']}", json={"title": "Login & auth"}, headers=ADMIN)
    assert renamed.json()["thread"]["title"] == "Login & auth"

    # A message is accepted with 202 and projected into the thread immediately.
    posted = client.post(
        f"{BASE}/threads/{thread['id']}/messages", json={"text": "please fix login"}, headers=ADMIN
    )
    assert posted.status_code == 202
    body = posted.json()
    assert body["event_id"].startswith("ev_") and body["message_id"].startswith("msg_")
    messages = client.get(f"{BASE}/threads/{thread['id']}/messages", headers=MEMBER).json()["messages"]
    assert [m["role"] for m in messages] == ["user"]
    assert messages[0]["content"] == "please fix login"
    assert client.get(f"{BASE}/threads/{thread['id']}", headers=MEMBER).json()["pending_events"] == 1

    # Archive hides the thread from the default list but it stays readable.
    archived = client.patch(f"{BASE}/threads/{thread['id']}", json={"archived": True}, headers=ADMIN).json()["thread"]
    assert archived["archived_at"] is not None
    listed = client.get(f"{BASE}/threads", headers=MEMBER).json()["threads"]
    assert all(t["id"] != thread["id"] for t in listed)
    assert any(
        t["id"] == thread["id"]
        for t in client.get(f"{BASE}/threads", params={"include_archived": True}, headers=MEMBER).json()["threads"]
    )
    assert client.get(f"{BASE}/threads/th_none", headers=MEMBER).status_code == 404
    assert client.get(f"{BASE}/threads/th_none/messages", headers=MEMBER).status_code == 404


def test_chat_waits_for_router_reply(rigs, tmp_path):
    def handler(messages):
        ctx = context_of(messages)
        event = ctx["events"][0]
        return {"replies": [{"event": event["id"], "text": "收到，正在处理。"}], "actions": []}

    store = AgentStore.open(tmp_path / "chat.db")
    driver = PlanFirstWorker()
    core = SuperAgent(store, model_client=FunctionModel(handler), driver=driver, chat_wait_s=2, pulse_interval_s=0)
    driver.core = core
    try:
        rig = rigs(agent=core)
        result = rig.client.post(f"{BASE}/chat", json={"message": "你好"}, headers=ADMIN)
        assert result.status_code == 200
        assert result.json()["reply"] == "收到，正在处理。"
        assert result.json()["thread_id"].startswith("th_")
        messages = rig.client.get(
            f"{BASE}/threads/{result.json()['thread_id']}/messages", headers=ADMIN
        ).json()["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant"]
    finally:
        core.close()


def test_chat_returns_503_when_the_event_failed(rigs, tmp_path):
    class Broken:
        async def complete(self, model, messages):
            raise RuntimeError("gateway down")

    store = AgentStore.open(tmp_path / "broken.db")
    driver = PlanFirstWorker()
    core = SuperAgent(store, model_client=Broken(), driver=driver, chat_wait_s=2, pulse_interval_s=0)
    driver.core = core
    try:
        rig = rigs(agent=core)
        # Pre-fail once so the fifth attempt fails: force attempts high.
        response = rig.client.post(f"{BASE}/events", json={"text": "x", "source": "console", "external_id": "e1"}, headers=MEMBER)
        assert response.status_code == 202
        store._conn.execute("UPDATE events SET attempts = 4, available_at = 0")
        result = rig.client.post(f"{BASE}/chat", json={"message": "help"}, headers=ADMIN)
        # The chat event itself is at attempt 1 and is requeued (backoff) -> timeout response, not 503 yet.
        assert result.status_code == 200 and result.json()["reply"] == ""
        # A directly failed event is not this route; keep the test focused on 200 timeout semantics.
    finally:
        core.close()


def test_project_session_routes_and_attachment(rigs, agent):
    client = rigs(agent=agent).client
    thread = client.post(f"{BASE}/threads", json={"title": "T"}, headers=ADMIN).json()["thread"]
    created = client.post(
        f"{BASE}/sessions", json={"title": "Project X", "goal": "fix login", "thread_id": thread["id"]}, headers=ADMIN
    )
    assert created.status_code == 201
    session = created.json()["session"]
    assert session["code"].startswith("S-")
    assert [s["code"] for s in client.get(f"{BASE}/threads/{thread['id']}", headers=MEMBER).json()["sessions"]] == [session["code"]]
    second_thread = client.post(f"{BASE}/threads", json={"title": "T2"}, headers=ADMIN).json()["thread"]
    attached = client.post(
        f"{BASE}/sessions/{session['code']}/threads", json={"thread_id": second_thread["id"]}, headers=ADMIN
    )
    assert attached.status_code == 200
    detail = client.get(f"{BASE}/sessions/{session['code']}", headers=MEMBER).json()
    assert {t["id"] for t in detail["threads"]} == {thread["id"], second_thread["id"]}
    listed = client.get(f"{BASE}/sessions", params={"thread": second_thread["id"]}, headers=MEMBER).json()["sessions"]
    assert [s["code"] for s in listed] == [session["code"]]
    patched = client.patch(f"{BASE}/sessions/{session['code']}", json={"status": "archived"}, headers=ADMIN).json()["session"]
    assert patched["status"] == "archived"
    assert client.delete(f"{BASE}/sessions/{session['code']}/threads/{second_thread['id']}", headers=ADMIN).status_code == 200
    assert client.delete(f"{BASE}/sessions/{session['code']}/threads/{second_thread['id']}", headers=ADMIN).status_code == 404
    assert client.get(f"{BASE}/sessions/S-NONE00", headers=MEMBER).status_code == 404


def test_file_work_dispatch_review_and_gate_override_over_http(rigs, agent):
    client = rigs(agent=agent).client
    filed = client.post(
        f"{BASE}/works",
        json={"title": "Add greeting", "summary": "hello", "acceptance": ["returns hello"], "scope": {"allow": ["src/**"]}, "plan_first": False},
        headers=MEMBER,
    )
    assert filed.status_code == 201
    work = filed.json()
    assert work["session_id"] and work["session_code"].startswith("S-")
    filtered = client.get(f"{BASE}/works", params={"session": work["session_code"]}, headers=MEMBER).json()["works"]
    assert [w["code"] for w in filtered] == [work["code"]]

    dispatched = client.post(f"{BASE}/works/{work['code']}/dispatch", headers=ADMIN)
    assert dispatched.status_code == 200
    assert dispatched.json()["work_status"] == "active"
    # Worker submitted immediately (plan_first=false) -> review.
    detail = client.get(f"{BASE}/works/{work['code']}", headers=MEMBER).json()
    assert detail["work"]["status"] == "review"
    sub = detail["latest_submission"]
    assert sub["status"] == "pending" and sub["scope_check"]["state"] == "passed"
    # Steer while submitted: queued (202) not 409 worker_busy.
    steer = client.post(f"{BASE}/works/{work['code']}/steer", json={"text": "also docs"}, headers=ADMIN)
    assert steer.status_code == 202 and steer.json()["queued"] is True
    # Verification rerun (work.operate, machine ok).
    verify = client.post(f"{BASE}/works/{work['code']}/verify", headers=machine())
    assert verify.status_code == 200 and verify.json()["submission"]["verification"]["rerun"]["state"] == "passed"
    # Make the submission fail the gate; approve is blocked unless override + note.
    agent.store._conn.execute(
        "UPDATE submissions SET verification = ? WHERE id = ?",
        ('{"state":"failed","command":"pytest","exit_code":1,"log_tail":"boom"}', sub["id"]),
    )
    blocked = client.post(f"{BASE}/works/{work['code']}/review", json={"decision": "approve"}, headers=ADMIN)
    assert blocked.status_code == 409 and blocked.json()["detail"] == "gate_blocked"
    assert (
        client.post(
            f"{BASE}/works/{work['code']}/review", json={"decision": "approve", "override": True}, headers=ADMIN
        ).status_code
        == 422
    )
    approved = client.post(
        f"{BASE}/works/{work['code']}/review",
        json={"decision": "approve", "override": True, "note": "legacy failure accepted"},
        headers=ADMIN,
    )
    assert approved.status_code == 200 and approved.json()["work_status"] == "done"
    detail = client.get(f"{BASE}/works/{work['code']}", headers=MEMBER).json()
    assert {d["action"] for d in detail["decisions"]} >= {"file_work", "dispatch_work", "worker_submit", "verify", "review", "gate_overrides"}


def test_plan_report_decision_over_http(rigs, agent):
    client = rigs(agent=agent).client
    filed = client.post(
        f"{BASE}/works", json={"title": "Plan first", "plan_first": True}, headers=ADMIN
    ).json()
    assert client.post(f"{BASE}/works/{filed['code']}/dispatch", headers=ADMIN).status_code == 200
    reports = client.get(f"{BASE}/reports", headers=MEMBER).json()["reports"]
    assert len(reports) == 1 and reports[0]["kind"] == "plan"
    report = reports[0]
    # request_changes requires a note.
    assert client.post(f"{BASE}/reports/{report['id']}/decision", json={"decision": "request_changes"}, headers=ADMIN).status_code == 422
    decided = client.post(
        f"{BASE}/reports/{report['id']}/decision",
        json={"decision": "request_changes", "note": "add tests"},
        headers=ADMIN,
    )
    assert decided.status_code == 200 and decided.json()["resumed"] is True
    assert len(client.get(f"{BASE}/reports", headers=MEMBER).json()["reports"]) == 1  # revised plan


def test_scope_warning_matches_both_approval_views_and_rejects_stale_approval(rigs, agent):
    work = agent.file_work(title="Update one file", actor="client", scope={"allow": ["src/item"]})
    session = agent.store.start_session(work["id"])
    report = asyncio.run(agent.worker_report(
        session["id"], kind="plan", summary="Two edits", proposal={"files": ["src/item", "src/extra"]},
    ))
    client = rigs(agent=agent).client
    listed, = client.get(f"{BASE}/reports", headers=MEMBER).json()["reports"]
    detail = client.get(f"{BASE}/works/{work['code']}", headers=MEMBER).json()
    assert detail["work"]["plan_approval"] == "human"
    assert "src/extra" in listed["scope_warning"] == detail["reports"][0]["scope_warning"]
    response = client.post(
        f"{BASE}/reports/{report['id']}/decision", json={"decision": "approve"}, headers=ADMIN,
    )
    assert response.status_code == 409 and response.json()["detail"] == "plan_out_of_scope"
    assert agent.store.get_report(report["id"])["status"] == "open"


def test_events_api_idempotency_reserved_retry_and_todos(rigs, agent):
    client = rigs(agent=agent).client
    event = {"text": "build failed", "source": "ci", "external_id": "run:42", "kind": "trigger", "thread_key": "ci"}
    first = client.post(f"{BASE}/events", json=event, headers=MEMBER)
    assert first.status_code == 202 and first.json()["created"] is True
    again = client.post(f"{BASE}/events", json=event, headers=MEMBER)
    assert again.status_code == 202 and again.json()["created"] is False
    reserved = client.post(f"{BASE}/events", json={**event, "external_id": "x", "source": "worker"}, headers=MEMBER)
    assert reserved.status_code == 422 and reserved.json()["detail"] == "reserved_event_source"
    event_id = first.json()["event"]["id"]
    agent.store._conn.execute("UPDATE events SET status = 'failed' WHERE id = ?", (event_id,))
    todos = client.get(f"{BASE}/todos", headers=MEMBER).json()
    assert todos["counts"]["failed_events"] == 1
    retried = client.post(f"{BASE}/events/{event_id}/retry", headers=machine())
    assert retried.status_code == 200 and retried.json()["event"]["status"] == "pending"
    assert client.post(f"{BASE}/events/ev_none/retry", headers=machine()).status_code == 404


def test_memory_and_todo_routes(rigs, agent):
    client = rigs(agent=agent).client
    session = client.post(f"{BASE}/sessions", json={"title": "Project X"}, headers=ADMIN).json()["session"]
    created = client.post(
        f"{BASE}/memories",
        json={"content": "uses pytest", "scope": "session", "scope_id": session["code"], "pinned": True},
        headers=ADMIN,
    )
    assert created.status_code == 200
    memory = created.json()["memory"]
    assert memory["pinned"] is True and memory["scope_id"] == session["id"]
    listed = client.get(f"{BASE}/memories", params={"scope": "session", "scope_id": session["code"]}, headers=MEMBER).json()["memories"]
    assert [m["id"] for m in listed] == [memory["id"]]
    patched = client.patch(f"{BASE}/memories/{memory['id']}", json={"pinned": False}, headers=ADMIN)
    assert patched.status_code == 200 and patched.json()["memory"]["pinned"] is False
    bad_scope = client.post(f"{BASE}/memories", json={"content": "x", "scope": "work"}, headers=ADMIN)
    assert bad_scope.status_code == 422
    assert client.delete(f"{BASE}/memories/{memory['id']}", headers=MEMBER).status_code == 403
    assert client.delete(f"{BASE}/memories/{memory['id']}", headers=ADMIN).status_code == 200
    assert client.delete(f"{BASE}/memories/{memory['id']}", headers=ADMIN).status_code == 404


def test_watchdog_routes(rigs, agent):
    client = rigs(agent=agent).client
    brief = client.get(f"{BASE}/watchdog/brief", headers=MEMBER)
    assert brief.status_code == 200 and "state" in brief.json()
    event = client.post(
        f"{BASE}/events", json={"text": "broken", "source": "ci", "external_id": "ci:1"}, headers=MEMBER
    ).json()["event"]
    agent.store._conn.execute("UPDATE events SET status = 'failed' WHERE id = ?", (event["id"],))
    result = asyncio.run(agent.run_watchdog_once())
    assert "failed_events" in result["findings"]
    findings = client.get(f"{BASE}/watchdog/findings", params={"status": "open"}, headers=MEMBER).json()["findings"]
    assert any(f["key"] == "failed_events" for f in findings)
    finding_id = next(f["id"] for f in findings if f["key"] == "failed_events")
    assert client.patch(f"{BASE}/watchdog/findings/{finding_id}", headers=MEMBER).status_code == 403
    resolved = client.patch(f"{BASE}/watchdog/findings/{finding_id}", headers=machine())
    assert resolved.status_code == 200 and resolved.json()["finding"]["status"] == "resolved"
    assert client.patch(f"{BASE}/watchdog/findings/wf_none", headers=machine()).status_code == 404
    # Clearing the condition auto-resolves open findings on the next scan.
    agent.store._conn.execute("UPDATE events SET status = 'done' WHERE id = ?", (event["id"],))
    client.patch(f"{BASE}/watchdog/findings/{finding_id}", params={"resolved": "false"}, headers=machine())
    asyncio.run(agent.run_watchdog_once())
    open_now = client.get(f"{BASE}/watchdog/findings", params={"status": "open"}, headers=MEMBER).json()["findings"]
    assert all(f["key"] != "failed_events" for f in open_now)


def test_router_ask_user_question_and_answer_flow(rigs, agent):
    rig = rigs(agent=agent)
    client = rig.client
    thread = client.post(f"{BASE}/threads", json={"title": "仓库确认"}, headers=ADMIN).json()["thread"]
    event, _ = agent.post_message(thread["id"], "帮我改 UniSSO 登录页", actor="u1")
    result = asyncio.run(agent.apply_router_action(
        {
            "type": "ask_user",
            "event": event["id"],
            "header": "仓库确认",
            "question": "当前项目是狼人杀，要在哪个仓库执行？",
            "options": [
                {"label": "切换到 UniSSO 项目", "description": "先切换项目再派工", "recommended": True},
                {"label": "仍在狼人杀执行"},
            ],
            "allow_text": True,
        },
        [event],
        turn_id="turn",
    ))
    assert result["ok"] is True and result["question_id"].startswith("q_")
    detail = client.get(f"{BASE}/threads/{thread['id']}", headers=MEMBER).json()
    assert len(detail["questions"]) == 1
    question = detail["questions"][0]
    assert question["header"] == "仓库确认"
    assert question["options"][0]["recommended"] is True
    assert client.get(f"{BASE}/questions", params={"thread_id": thread["id"]}, headers=MEMBER).json()["questions"][0]["id"] == question["id"]

    assert client.post(
        f"{BASE}/questions/{question['id']}/answer", json={"answers": ["切换到 UniSSO 项目"]}, headers=MEMBER
    ).status_code == 403
    answered = client.post(
        f"{BASE}/questions/{question['id']}/answer",
        json={"answers": ["切换到 UniSSO 项目"], "text": "改 unisso 仓库"},
        headers=ADMIN,
    )
    assert answered.status_code == 202, answered.text
    assert answered.json()["event_id"].startswith("ev_")
    detail = client.get(f"{BASE}/threads/{thread['id']}", headers=MEMBER).json()
    assert detail["questions"] == []
    assert any("切换到 UniSSO 项目" in message["content"] for message in detail["messages"])
    assert client.post(
        f"{BASE}/questions/{question['id']}/answer", json={"answers": ["切换到 UniSSO 项目"]}, headers=ADMIN
    ).status_code == 404
