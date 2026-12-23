"""HTTP surface and process wiring of the Super Agent core."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from agent_helpers import (
    DirectWorker,
    FunctionModel,
    GatedWorker,
    PlanFirstWorker,
    ScriptedModel,
    context_of,
)
from helpers import machine, signed_in

from skein.agent import AgentStore, SuperAgent, models
from skein.llm import ChatResult, ModelError

BASE = "/internal/agent"
ADMIN = signed_in("u1", "admin")
MEMBER = signed_in("u2", "member")


def eventually(fetch, check, timeout: float = 5.0):
    """Poll until ``check(fetch())`` holds: the app's loop works asynchronously."""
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
    core = SuperAgent(
        AgentStore.open(tmp_path / "agent.db"),
        model_client=ScriptedModel([]),
        driver=driver,
    )
    driver.core = core
    yield core
    core.close()


def test_agent_routes_declare_their_permissions(rigs, agent):
    client = rigs(agent=agent).client
    assert client.get(f"{BASE}/state").status_code == 401

    for path in ("/state", "/events", "/decisions", "/works", "/reports", "/memories"):
        assert client.get(f"{BASE}{path}", headers=MEMBER).status_code == 200, path
    assert client.get(f"{BASE}/works/W-NONE", headers=MEMBER).status_code == 404
    assert client.get(f"{BASE}/threads/th_none/messages", headers=MEMBER).status_code == 404

    # Members may bring work in; they may not run it, judge it, talk for the owner or edit memory.
    assert client.post(f"{BASE}/events", json={"text": "hi"}, headers=MEMBER).status_code == 202
    filed = client.post(f"{BASE}/works", json={"title": "Member work"}, headers=MEMBER)
    assert filed.status_code == 201 and filed.json()["plan_first"] is True
    code = filed.json()["code"]
    for method, path, body in (
        ("post", "/chat", {"message": "hello"}),
        ("post", f"/works/{code}/dispatch", None),
        ("post", f"/works/{code}/steer", {"text": "x"}),
        ("post", f"/works/{code}/cancel", None),
        ("post", f"/works/{code}/verify", None),
        ("post", f"/works/{code}/review", {"decision": "approve"}),
        ("post", "/reports/rp_none/decision", {"decision": "approve"}),
        ("post", "/events/ev_none/retry", None),
        ("post", "/memories", {"content": "x"}),
        ("delete", "/memories/mem_none", None),
    ):
        request = getattr(client, method)
        response = (
            request(f"{BASE}{path}", json=body, headers=MEMBER)
            if body is not None
            else request(f"{BASE}{path}", headers=MEMBER)
        )
        assert response.status_code == 403, (method, path, response.text)

    state = client.get(f"{BASE}/state", headers=machine())
    assert state.status_code == 200
    assert state.json()["driver"] == "PlanFirstWorker"
    assert state.json()["works"] == {"open": 1}
    # The machine token operates work but never speaks for a person or approves anything.
    assert client.post(f"{BASE}/works/W-NONE/dispatch", headers=machine()).status_code == 404
    for path, body in (
        ("/chat", {"message": "hello"}),
        (f"/works/{code}/review", {"decision": "approve"}),
        ("/reports/rp_none/decision", {"decision": "approve"}),
    ):
        response = client.post(f"{BASE}{path}", json=body, headers=machine())
        assert response.status_code == 403, path
        assert response.json() == {"detail": "sign_in_required"}, path

    # A signed-in admin may talk to the Router; a silent Router yields an empty reply.
    talked = client.post(f"{BASE}/chat", json={"message": "admin here"}, headers=ADMIN)
    assert talked.status_code == 200
    assert talked.json()["reply"] == ""
    assert talked.json()["event"]["status"] == "done"


def test_chat_creates_work_and_a_person_approves_the_plan_over_http(rigs, agent):
    def handler(messages):
        ctx = context_of(messages)
        replies = []
        actions = []
        for event in ctx["events"]:
            if event["type"] == "message":
                replies.append({"event": event["id"], "text": "已安排员工先出方案。"})
                actions.append(
                    {
                        "type": "create_work",
                        "event": event["id"],
                        "title": "复杂功能",
                        "summary": "先分析再实施",
                        "acceptance": ["方案获批"],
                        "plan_first": True,
                        "dispatch": True,
                    }
                )
        return {"replies": replies, "actions": actions}

    agent.model_client = FunctionModel(handler)
    with rigs(agent=agent).client as client:
        talked = client.post(
            f"{BASE}/chat", json={"message": "做一个复杂功能"}, headers=ADMIN
        )
        assert talked.status_code == 200
        assert talked.json()["reply"] == "已安排员工先出方案。"
        thread_id = talked.json()["thread_id"]

        history = client.get(
            f"{BASE}/threads/{thread_id}/messages", headers=MEMBER
        ).json()["messages"]
        assert [(item["role"], item["content"]) for item in history] == [
            ("user", "做一个复杂功能"),
            ("assistant", "已安排员工先出方案。"),
        ]
        threads = client.get(f"{BASE}/threads", headers=MEMBER).json()["threads"]
        assert [(item["id"], item["channel"], item["external_key"], item["message_count"]) for item in threads] == [
            (thread_id, "console", "primary", 2)
        ]

        def works():
            return client.get(f"{BASE}/works", headers=ADMIN).json()["works"]

        work = eventually(works, lambda items: len(items) == 1 and items[0]["status"] == "waiting")[0]
        assert work["plan_first"] is True and work["acceptance"] == ["方案获批"]
        reports = eventually(
            lambda: client.get(f"{BASE}/reports", headers=ADMIN).json()["reports"],
            lambda items: len(items) == 1,
        )
        assert reports[0]["kind"] == "plan" and reports[0]["work_code"] == work["code"]

        decided = client.post(
            f"{BASE}/reports/{reports[0]['id']}/decision",
            json={"decision": "approve", "note": "按此实施"},
            headers=ADMIN,
        )
        assert decided.status_code == 200 and decided.json()["resumed"] is True

        def detail():
            return client.get(f"{BASE}/works/{work['code']}", headers=MEMBER).json()

        reviewed = eventually(detail,lambda item: item["work"]["status"] == "review")
        assert reviewed["latest_submission"]["status"] == "pending"
        assert [item["status"] for item in reviewed["sessions"]] == ["submitted"]
        assert "decide_report" in [item["action"] for item in reviewed["decisions"]]
        ledger = client.get(
            f"{BASE}/decisions", params={"work": work["code"]}, headers=MEMBER
        ).json()["decisions"]
        assert [item["action"] for item in ledger] == [
            item["action"] for item in reviewed["decisions"]
        ]

        rejected = client.post(
            f"{BASE}/works/{work['code']}/review",
            json={"decision": "reject", "note": "验收不通过"},
            headers=ADMIN,
        )
        assert rejected.status_code == 200
        assert rejected.json()["work_status"] == "cancelled"
        assert detail()["latest_submission"]["status"] == "rejected"
        again = client.post(
            f"{BASE}/works/{work['code']}/review",
            json={"decision": "approve"},
            headers=ADMIN,
        )
        assert again.status_code == 409


def test_filed_work_is_dispatched_and_cancelled_over_http(rigs, agent):
    with rigs(agent=agent).client as client:
        filed = client.post(
            f"{BASE}/works",
            json={"title": "直接下发的需求", "summary": "不经 Router", "acceptance": ["可验收"]},
            headers=MEMBER,
        )
        assert filed.status_code == 201
        work = filed.json()
        assert work["status"] == "open" and work["plan_first"] is True
        newest = client.get(f"{BASE}/events", params={"limit": 1}, headers=MEMBER).json()
        assert newest["events"][0]["type"] == "work_filed"
        assert newest["events"][0]["payload"]["work_code"] == work["code"]

        dispatched = client.post(
            f"{BASE}/works/{work['code']}/dispatch", headers=machine()
        )
        assert dispatched.status_code == 200
        assert dispatched.json()["session_status"] == "active"
        # One live session per work: a second dispatch is a conflict, not a second worker.
        assert (
            client.post(f"{BASE}/works/{work['code']}/dispatch", headers=machine()).status_code
            == 409
        )

        def detail():
            return client.get(f"{BASE}/works/{work['code']}", headers=MEMBER).json()

        waiting = eventually(detail,lambda item: item["work"]["status"] == "waiting")
        session_id = waiting["sessions"][0]["id"]
        steer = client.post(
            f"{BASE}/works/{work['code']}/steer", json={"text": "插队"}, headers=ADMIN
        )
        assert steer.status_code == 409 and steer.json()["detail"] == "no_active_worker"

        cancelled = client.post(
            f"{BASE}/works/{work['code']}/cancel", json={"note": "不做了"}, headers=ADMIN
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["work_status"] == "cancelled"
        closed = detail()
        assert closed["sessions"][0]["id"] == session_id
        assert closed["sessions"][0]["status"] == "released"
        assert [report["status"] for report in closed["reports"]] == ["rejected"]
        assert agent.driver.released == [(session_id, "work cancelled")]
        assert client.post(f"{BASE}/works/{work['code']}/cancel", headers=ADMIN).status_code == 409
        assert client.post(f"{BASE}/works/{work['code']}/dispatch", headers=ADMIN).status_code == 409


def test_invalid_requests_change_nothing(rigs, agent):
    client = rigs(agent=agent).client
    assert client.get(f"{BASE}/works", params={"status": "someday"}, headers=MEMBER).status_code == 422
    forged = client.post(f"{BASE}/events", json={"text": "x", "source": "worker"}, headers=MEMBER)
    assert forged.status_code == 422 and forged.json()["detail"] == "reserved_event_source"
    # The actor is always the caller; a body cannot name someone else.
    assert client.post(f"{BASE}/events", json={"text": "x", "actor": "别人"}, headers=MEMBER).status_code == 422
    assert client.post(f"{BASE}/works", json={"title": ""}, headers=MEMBER).status_code == 422
    assert client.post(f"{BASE}/works/W-NONE/steer", json={"text": "x"}, headers=ADMIN).status_code == 404
    assert client.post(f"{BASE}/works/W-NONE/review", json={"decision": "approve"}, headers=ADMIN).status_code == 404
    assert client.post(f"{BASE}/works/W-NONE/review", json={"decision": "maybe"}, headers=ADMIN).status_code == 422
    assert (
        client.post(
            f"{BASE}/reports/rp_none/decision", json={"decision": "approve"}, headers=ADMIN
        ).status_code
        == 404
    )
    assert client.get(f"{BASE}/decisions", params={"work": "W-NONE"}, headers=MEMBER).status_code == 404
    assert client.get(f"{BASE}/works", headers=MEMBER).json()["works"] == []
    assert client.get(f"{BASE}/events", headers=MEMBER).json()["events"] == []


def test_events_are_idempotent_and_processed_by_the_background_loop(rigs, agent):
    seen = {}

    def handler(messages):
        seen["events"] = context_of(messages)["events"]
        return {"replies": [], "actions": []}

    agent.model_client = FunctionModel(handler)
    with rigs(agent=agent).client as client:
        body = {
            "text": "nightly build failed",
            "source": "ci",
            "external_id": "run-1",
            "thread_key": "build",
            "payload": {"job": "nightly"},
        }
        first = client.post(f"{BASE}/events", json=body, headers=machine())
        again = client.post(f"{BASE}/events", json={**body, "text": "changed"}, headers=machine())
        assert first.status_code == 202 and first.json()["created"] is True
        assert again.json()["created"] is False
        assert again.json()["event"]["id"] == first.json()["event"]["id"]
        assert first.json()["event"]["actor"] == "machine"

        def events():
            return client.get(f"{BASE}/events", params={"limit": 5}, headers=MEMBER).json()["events"]

        done = eventually(events,lambda items: items[0]["status"] == "done")
        assert [item["id"] for item in done] == [first.json()["event"]["id"]]
        assert done[0]["type"] == "message" and done[0]["payload"] == {"job": "nightly"}
        assert [event["id"] for event in seen["events"]] == [first.json()["event"]["id"]]


def test_memory_is_remembered_recalled_and_forgotten(rigs, agent):
    client = rigs(agent=agent).client
    remembered = client.post(
        f"{BASE}/memories",
        json={"content": "Client prefers small, reviewed changes", "tags": ["preference"]},
        headers=ADMIN,
    )
    assert remembered.status_code == 200
    memory_id = remembered.json()["memory"]["id"]
    found = client.get(f"{BASE}/memories", params={"query": "reviewed"}, headers=MEMBER)
    assert [item["id"] for item in found.json()["memories"]] == [memory_id]
    assert client.get(f"{BASE}/memories", params={"scope": "team"}, headers=MEMBER).status_code == 422
    assert (
        client.post(
            f"{BASE}/memories", json={"content": "x", "scope": "work"}, headers=ADMIN
        ).status_code
        == 422
    )
    assert client.delete(f"{BASE}/memories/{memory_id}", headers=MEMBER).status_code == 403
    assert client.delete(f"{BASE}/memories/{memory_id}", headers=machine()).status_code == 200
    assert client.delete(f"{BASE}/memories/{memory_id}", headers=machine()).status_code == 404
    assert client.get(f"{BASE}/memories", headers=MEMBER).json()["memories"] == []
    actions = [item["action"] for item in client.get(f"{BASE}/decisions", headers=MEMBER).json()["decisions"]]
    assert actions == ["remember", "forget"]


def test_a_slow_router_returns_a_timeout_and_keeps_the_reply(rigs, agent):
    class SlowModel:
        async def complete(self, model, messages):
            await asyncio.sleep(0.2)
            ctx = context_of(messages)
            replies = [
                {"event": event["id"], "text": "慢速回复"}
                for event in ctx["events"]
                if event["type"] == "message"
            ]
            return ChatResult(json.dumps({"replies": replies, "actions": []}), 1, 1)

    agent.model_client = SlowModel()
    agent.chat_timeout = 0.05
    with rigs(agent=agent).client as client:
        timed_out = client.post(f"{BASE}/chat", json={"message": "在吗"}, headers=ADMIN)
        assert timed_out.status_code == 503
        assert timed_out.json()["detail"] == "router_reply_timeout"
        event = client.get(f"{BASE}/events", params={"limit": 1}, headers=ADMIN).json()["events"][0]
        assert event["status"] in ("pending", "processing")

        def history():
            return client.get(
                f"{BASE}/threads/{event['thread_id']}/messages", headers=ADMIN
            ).json()["messages"]

        landed = eventually(history, lambda items: items[-1]["role"] == "assistant")
        assert landed[-1]["content"] == "慢速回复"


def test_startup_recovers_the_core_and_shutdown_stops_its_workers(rigs, tmp_path):
    db_path = tmp_path / "wiring-agent.db"
    store = AgentStore.open(db_path)
    thread = store.ensure_thread("console", "main")
    interrupted = store.enqueue_event(
        source="console",
        external_id="m-crash",
        event_type="message",
        thread_id=str(thread["id"]),
        text="interrupted",
    )[0]
    store.claim_events()
    store.close()

    driver = GatedWorker()
    agent = SuperAgent(
        AgentStore.open(db_path), model_client=ScriptedModel([]), driver=driver
    )
    driver.core = agent
    with rigs(agent=agent).client as client:
        state = client.get(f"{BASE}/state", headers=ADMIN).json()
        assert state["running"] is True and state["driver"] == "GatedWorker"

        def events():
            return client.get(f"{BASE}/events", headers=ADMIN).json()["events"]

        done = eventually(events,lambda items: items[0]["status"] == "done")
        assert [item["id"] for item in done] == [interrupted["id"]]

        filed = client.post(f"{BASE}/works", json={"title": "In flight"}, headers=ADMIN).json()
        assert (
            client.post(f"{BASE}/works/{filed['code']}/dispatch", headers=ADMIN).status_code
            == 200
        )
        eventually(
            client.get(f"{BASE}/state", headers=ADMIN).json,
            lambda item: item["workers"] == 1,
        )
        session_id = client.get(
            f"{BASE}/works/{filed['code']}", headers=ADMIN
        ).json()["sessions"][0]["id"]

    assert driver.released == [(session_id, "control plane stopped")]
    reopened = AgentStore.open(db_path)
    try:
        assert reopened.get_session(session_id)["status"] == "failed"
        assert reopened.get_work(filed["id"])["status"] == "open"
    finally:
        reopened.close()


def test_verification_can_be_rerun_on_a_pending_submission_over_http(rigs, agent):
    with rigs(agent=agent).client as client:
        filed = client.post(
            f"{BASE}/works", json={"title": "复验", "plan_first": False}, headers=MEMBER
        ).json()
        code = filed["code"]
        assert client.post(f"{BASE}/works/W-NONE/verify", headers=ADMIN).status_code == 404
        assert client.post(f"{BASE}/works/W-NONE/verify", headers=machine()).status_code == 404
        not_reviewing = client.post(f"{BASE}/works/{code}/verify", headers=ADMIN)
        assert not_reviewing.status_code == 409
        assert not_reviewing.json()["detail"] == "work_not_in_review:open"

        assert client.post(f"{BASE}/works/{code}/dispatch", headers=machine()).status_code == 200
        detail = eventually(
            lambda: client.get(f"{BASE}/works/{code}", headers=MEMBER).json(),
            lambda item: item["work"]["status"] == "review",
        )
        assert "rerun" not in detail["latest_submission"]["verification"]

        rerun = client.post(f"{BASE}/works/{code}/verify", headers=ADMIN)
        assert rerun.status_code == 200
        body = rerun.json()
        assert body["verification"]["state"] == "passed"
        assert body["verification"]["command"] == "pytest -q"
        assert body["verification"]["exit_code"] == 0
        assert body["verification"]["by"] == "u1"
        assert body["submission"]["verification"]["rerun"] == body["verification"]
        assert agent.driver.verified == [(body["submission"]["session_id"], code)]

        refreshed = client.get(f"{BASE}/works/{code}", headers=MEMBER).json()
        assert refreshed["latest_submission"]["verification"]["rerun"]["state"] == "passed"
        assert refreshed["decisions"][-1]["action"] == "verify"
        assert refreshed["decisions"][-1]["actor"] == "u1"

        # The machine token may re-verify a pending submission too.
        by_machine = client.post(f"{BASE}/works/{code}/verify", headers=machine())
        assert by_machine.status_code == 200
        assert by_machine.json()["verification"]["by"] == "machine"
        approved = client.post(
            f"{BASE}/works/{code}/review", json={"decision": "approve"}, headers=ADMIN
        )
        assert approved.status_code == 200
        assert client.post(f"{BASE}/works/{code}/verify", headers=ADMIN).status_code == 409


def test_verification_rerun_reports_unsupported_driver_over_http(rigs):
    with rigs(driver=DirectWorker(), model_client=ScriptedModel([])).client as client:
        filed = client.post(
            f"{BASE}/works", json={"title": "不支持复验", "plan_first": False}, headers=ADMIN
        ).json()
        code = filed["code"]
        assert client.post(f"{BASE}/works/{code}/dispatch", headers=machine()).status_code == 200
        eventually(
            lambda: client.get(f"{BASE}/works/{code}", headers=ADMIN).json(),
            lambda item: item["work"]["status"] == "review",
        )
        refused = client.post(f"{BASE}/works/{code}/verify", headers=ADMIN)
        assert refused.status_code == 503
        assert refused.json()["detail"] == "worker_verify_not_supported"


def test_review_request_changes_over_http_resumes_the_worker(rigs, agent):
    with rigs(agent=agent).client as client:
        filed = client.post(
            f"{BASE}/works",
            json={"title": "修复登录超时", "plan_first": False},
            headers=MEMBER,
        ).json()
        code = filed["code"]
        dispatched = client.post(f"{BASE}/works/{code}/dispatch", headers=machine())
        assert dispatched.status_code == 200

        def detail():
            return client.get(f"{BASE}/works/{code}", headers=MEMBER).json()

        waiting = eventually(detail, lambda item: item["work"]["status"] == "review")
        first = waiting["latest_submission"]
        assert first["status"] == "pending" and first["head_sha"] == "sha-initial"

        missing_note = client.post(
            f"{BASE}/works/{code}/review",
            json={"decision": "request_changes"},
            headers=ADMIN,
        )
        assert missing_note.status_code == 422
        assert detail()["latest_submission"]["status"] == "pending"

        revised = client.post(
            f"{BASE}/works/{code}/review",
            json={"decision": "request_changes", "note": "补一个失败路径测试"},
            headers=ADMIN,
        )
        assert revised.status_code == 200
        body = revised.json()
        assert body["work_status"] == "active" and body["resumed"] is True
        assert body["submission"]["status"] == "revising"
        assert body["submission"]["review_note"] == "补一个失败路径测试"

        again = eventually(detail, lambda item: item["work"]["status"] == "review")
        second = again["latest_submission"]
        assert second["id"] != first["id"] and second["head_sha"] == "sha-revised"
        assert [item["status"] for item in again["sessions"]] == ["submitted"]
        review_rows = [item for item in again["decisions"] if item["action"] == "review"]
        assert [item["args"].get("decision") for item in review_rows] == [
            "request_changes"
        ]
        assert review_rows[0]["result"]["resumed"] is True

        approved = client.post(
            f"{BASE}/works/{code}/review",
            json={"decision": "approve", "note": "ok"},
            headers=ADMIN,
        )
        assert approved.status_code == 200 and approved.json()["work_status"] == "done"


def test_failed_events_are_escalated_and_retryable_over_http(rigs, agent):
    client = rigs(agent=agent).client
    agent.model_client = ScriptedModel([ModelError("gateway down")] * 20)
    event = client.post(
        f"{BASE}/events",
        json={"text": "handle me", "source": "ci", "external_id": "http-fail-1"},
        headers=machine(),
    ).json()["event"]
    for _ in range(models.MAX_EVENT_ATTEMPTS):
        agent.store._conn.execute("UPDATE events SET available_at = 0 WHERE status = 'pending'")
        turn = asyncio.run(agent.run_once())
        assert turn is not None and turn["ok"] is False

    listing = client.get(f"{BASE}/events", params={"limit": 5}, headers=MEMBER).json()["events"]
    failed_row = next(item for item in listing if item["id"] == event["id"])
    assert failed_row["status"] == "failed"
    notice = next(item for item in listing if item["type"] == "notice")
    assert notice["payload"]["reason"] == "event_attempts_exhausted"
    assert notice["payload"]["event_id"] == event["id"]
    assert client.get(f"{BASE}/state", headers=MEMBER).json()["failed_events"] == 1
    assert "skein_events_failed 1" in client.get("/metrics").text

    assert client.post(f"{BASE}/events/{event['id']}/retry", headers=MEMBER).status_code == 403
    assert client.post(f"{BASE}/events/ev_none/retry", headers=machine()).status_code == 404
    assert client.post(f"{BASE}/events/{notice['id']}/retry", headers=machine()).status_code == 409

    retried = client.post(f"{BASE}/events/{event['id']}/retry", headers=ADMIN)
    assert retried.status_code == 200
    assert retried.json()["event"]["status"] == "pending"
    assert retried.json()["event"]["attempts"] == 0
    assert client.post(f"{BASE}/events/{event['id']}/retry", headers=ADMIN).status_code == 409
    events = client.get(f"{BASE}/events", params={"limit": 5}, headers=ADMIN).json()["events"]
    assert next(item for item in events if item["id"] == notice["id"])["status"] == "ignored"
    ledger = client.get(f"{BASE}/decisions", headers=MEMBER).json()["decisions"]
    assert ledger[-1]["action"] == "retry_event" and ledger[-1]["actor"] == "u1"


def test_chat_reports_a_failed_router_turn_over_http(rigs, agent, monkeypatch):
    client = rigs(agent=agent).client
    monkeypatch.setattr(models, "MAX_EVENT_ATTEMPTS", 1)
    agent.model_client = ScriptedModel([ModelError("gateway down")] * 5)
    agent.chat_timeout = 1.0
    failed = client.post(f"{BASE}/chat", json={"message": "在吗"}, headers=ADMIN)
    assert failed.status_code == 503
    assert failed.json()["detail"] == "router_turn_failed"
    events = client.get(f"{BASE}/events", params={"limit": 5}, headers=ADMIN).json()["events"]
    chat_event = next(item for item in events if item["type"] == "message")
    assert chat_event["status"] == "failed"
    notice = next(item for item in events if item["type"] == "notice")
    assert notice["payload"]["event_id"] == chat_event["id"]


def test_health_metrics_logs_and_console_root(rigs):
    rig = rigs()
    client = rig.client
    assert client.get("/health/live").json() == {"status": "ok"}
    assert client.get("/health/ready").json() == {"status": "ready"}
    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "skein_works" in metrics.text
    assert "skein_sessions" in metrics.text
    assert "skein_uptime_seconds" in metrics.text
    assert client.get("/internal/logs").status_code == 401
    logs = client.get("/internal/logs", headers=machine())
    assert logs.status_code == 200 and "records" in logs.json()
    assert client.get("/internal/logs", headers=MEMBER).status_code == 200
