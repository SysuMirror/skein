"""Offline end-to-end tests for the Super Agent core."""

from __future__ import annotations

import asyncio
import json

import pytest
from agent_helpers import (
    CrashingWorker,
    DirectWorker,
    FunctionModel,
    GatedWorker,
    PlanFirstWorker,
    ScriptedModel,
    context_of,
    run,
    settle,
)

from skein.agent import AgentStore, SuperAgent, models
from skein.agent import context as core_context
from skein.agent.local_driver import LocalWorktreeWorkerDriver
from skein.agent.store import ConflictError
from skein.agent.worker import WorkerDriver, WorkerUnavailable
from skein.llm import ChatResult, ModelError


class ConcernWorker(WorkerDriver):
    """Offline worker that raises a concern and waits for a steer/submission."""

    def __init__(self):
        self.core: SuperAgent | None = None
        self.session_id = ""
        self.started = []
        self.steered = []
        self.released = []

    async def start(self, session, work):
        self.session_id = session.id
        self.started.append((session.id, work.code))
        await self.core.worker_report(  # type: ignore[union-attr]
            session.id,
            kind="concern",
            summary="Need an API version decision",
            proposal={"summary": "Use the v2 endpoint"},
            needs_decision=True,
        )

    async def resume(self, session, work, report, decision, note):
        return None

    async def steer(self, session, work, text):
        self.steered.append((session.id, text))

    async def release(self, session, work, reason):
        self.released.append((session.id, reason))


@pytest.fixture()
def core_rig(tmp_path):
    store = AgentStore.open(tmp_path / "agent-core.db")
    driver = PlanFirstWorker()
    model = ScriptedModel([])
    core = SuperAgent(store, model_client=model, driver=driver)
    driver.core = core
    yield core, model, driver
    core.close()


def _complex_handler(messages):
    ctx = context_of(messages)
    replies = []
    actions = []
    for event in ctx["events"]:
        if event["type"] == "message":
            replies.append({"event": event["id"], "text": "收到，我先让员工分析并出方案。"})
            actions.append(
                {
                    "type": "create_work",
                    "event": event["id"],
                    "title": "实现复杂功能",
                    "summary": "需要先分析再实施的复杂需求",
                    "acceptance": ["方案获批", "验证通过"],
                    "scope": {"allow": ["src/**"]},
                    "plan_first": True,
                    "dispatch": True,
                }
            )
        elif event["type"] == "report":
            for report in ctx["open_reports"]:
                if report["kind"] == "plan":
                    actions.append(
                        {
                            "type": "decide_report",
                            "report": report["id"],
                            "decision": "approve",
                            "note": "计划合理，开始实施",
                        }
                    )
        elif event["type"] == "submission":
            replies.append({"event": event["id"], "text": "已实现并提交，等待你验收。"})
    return {"replies": replies, "actions": actions}


def test_event_stream_is_idempotent_and_batches_one_router_turn(core_rig):
    core, _, _ = core_rig
    first = core.ingest(source="console", text="hello", external_id="m-1", thread_key="main")
    duplicate = core.ingest(
        source="console", text="hello again", external_id="m-1", thread_key="main"
    )
    assert duplicate["id"] == first["id"]
    assert duplicate["duplicate"] is True
    ignored = core.ingest(source="console", text="   ", external_id="m-empty", thread_key="main")
    assert ignored["status"] == "ignored"
    assert core.store.pending_event_count() == 1

    second = core.ingest(source="github", text="please fix it", external_id="gh-2", thread_key="issue-2")
    events = [
        core.store.get_event(first["id"]),
        core.store.get_event(second["id"]),
    ]

    def handler(messages):
        ctx = context_of(messages)
        return {
            "replies": [
                {"event": event["id"], "text": f"ack {event['source']}"}
                for event in ctx["events"]
            ],
            "actions": [],
        }

    core.model_client = FunctionModel(handler)
    turn = asyncio.run(core.run_once(max_batch=8))

    assert turn is not None and turn["ok"] is True
    assert set(turn["events"]) == {first["id"], second["id"]}
    assert len(turn["replies"]) == 2
    assert all(item["ok"] for item in turn["replies"])
    assert core.store.pending_event_count() == 0
    assert core.store.get_event(first["id"])["status"] == "done"
    assert core.store.get_event(second["id"])["status"] == "done"
    stored_turn = core.store.get_turn(turn["turn_id"])
    assert stored_turn is not None and stored_turn["status"] == "done"
    assert stored_turn["event_ids"] == [first["id"], second["id"]]
    messages = core.store.recent_messages(limit=10)
    assert sum(1 for m in messages if m["role"] == "assistant") == 2
    assert events and all(event is not None for event in events)
    actions = [d["action"] for d in core.store.list_decisions(limit=20)]
    assert actions.count("reply") == 2


def test_complex_plan_first_flow_from_chat_to_human_review(core_rig):
    core, _, driver = core_rig
    core.model_client = FunctionModel(_complex_handler)

    reply = run(core, core.chat("帮我做一个需要先分析再实施的复杂功能"))
    assert reply == "收到，我先让员工分析并出方案。"

    works = core.store.list_works(limit=10)
    assert len(works) == 1
    work = works[0]
    assert work["plan_first"] is True
    assert work["status"] == "waiting"
    session = core.store.live_session_for_work(work["id"])
    assert session is not None and session["status"] == "waiting"
    report = core.store.list_open_reports(limit=10)[0]
    assert report["kind"] == "plan"
    assert report["needs_decision"] is True
    assert core.store.pending_event_count() == 1
    assert len(driver.started) == 1 and driver.started[0][2] is True

    # Turn 1 approves the plan; the worker then submits, and turn 2 tells the client.
    turns = settle(core)
    assert len(turns) == 2 and all(turn["ok"] for turn in turns)
    assert core.store.pending_event_count() == 0
    report = core.store.get_report(report["id"])
    assert report is not None and report["status"] == "approved"
    work = core.store.get_work(work["id"])
    assert work is not None and work["status"] == "review"
    session = core.store.get_session(session["id"])
    assert session is not None and session["status"] == "submitted"
    submission = core.store.pending_submission_for_work(work["id"])
    assert submission is not None
    assert submission["head_sha"] == "sha-approved"
    assert core.store.get_event(turns[1]["events"][0])["type"] == "submission"
    assert core.store.reply_for_event(turns[1]["events"][0]) == "已实现并提交，等待你验收。"
    assert driver.resumed == [
        (session["id"], report["id"], "approve", "计划合理，开始实施", work["code"])
    ]

    reviewed = asyncio.run(
        core.review(work["code"], "approve", actor="reviewer", note="看过了，合并由我处理")
    )
    assert reviewed["work_status"] == "done"
    assert reviewed["submission"]["status"] == "approved"
    assert core.store.get_work(work["code"])["status"] == "done"
    assert core.store.get_session(session["id"])["status"] == "released"
    assert driver.released[-1] == (session["id"], "review approve")
    actions = [d["action"] for d in core.store.list_decisions(work_id=work["id"])]
    assert "create_work" in actions
    assert "worker_report" in actions
    assert "decide_report" in actions
    assert "worker_submit" in actions
    assert "review" in actions


def test_human_plan_approval_can_leave_and_reviewer_can_reject(core_rig):
    core, _, driver = core_rig

    def handler(messages):
        ctx = context_of(messages)
        replies = [
            {"event": event["id"], "text": "已建工作项等待方案。"}
            for event in ctx["events"]
            if event["type"] == "message"
        ]
        actions = []
        if not ctx["works"]:
            message = next(e for e in ctx["events"] if e["type"] == "message")
            actions.append(
                {
                    "type": "create_work",
                    "event": message["id"],
                    "title": "复杂迁移",
                    "plan_first": True,
                    "dispatch": True,
                }
            )
        return {"replies": replies, "actions": actions}

    core.model_client = FunctionModel(handler)
    run(core, core.chat("先做个方案"))
    # The plan event is processed with no Router action, leaving it for a person.
    settle(core)
    work = core.store.list_works(limit=5)[0]
    report = core.store.list_open_reports(limit=5)[0]
    assert work["status"] == "waiting" and report["status"] == "open"

    decided = run(
        core,
        core.decide_report(report["id"], "approve", actor="client", note="按此执行"),
    )
    assert decided["report"]["status"] == "approved"
    assert decided["resumed"] is True
    # The decision returns before the worker finishes; the run lands in review afterwards.
    assert core.store.get_work(work["id"])["status"] == "review"
    assert driver.resumed[-1][2] == "approve"

    rejected = asyncio.run(
        core.review(work["code"], "reject", actor="reviewer", note="验收不通过")
    )
    assert rejected["work_status"] == "cancelled"
    assert rejected["submission"]["status"] == "rejected"
    assert core.store.get_work(work["id"])["status"] == "cancelled"
    assert driver.released[-1][1] == "review reject"


def test_plan_rejection_cancels_work_and_does_not_implement(core_rig):
    core, _, driver = core_rig

    def handler(messages):
        ctx = context_of(messages)
        actions = []
        replies = []
        for event in ctx["events"]:
            if event["type"] == "message":
                replies.append({"event": event["id"], "text": "先调研出方案。"})
                actions.append(
                    {
                        "type": "create_work",
                        "event": event["id"],
                        "title": "需要否决的方案",
                        "plan_first": True,
                        "dispatch": True,
                    }
                )
        return {"replies": replies, "actions": actions}

    core.model_client = FunctionModel(handler)
    run(core, core.chat("这个方案先看看"))
    settle(core)
    work = core.store.list_works(limit=5)[0]
    report = core.store.list_open_reports(limit=5)[0]
    session = core.store.live_session_for_work(work["id"])

    result = asyncio.run(
        core.decide_report(report["id"], "reject", actor="client", note="方案风险太高")
    )
    assert result["report"]["status"] == "rejected"
    assert result["work_status"] == "cancelled"
    assert result["session_status"] == "released"
    assert driver.resumed == []
    assert core.store.pending_submission_for_work(work["id"]) is None
    assert core.store.get_work(work["id"])["status"] == "cancelled"
    assert core.store.get_session(session["id"])["status"] == "released"
    assert driver.released[-1] == (session["id"], "plan rejected")


def test_worker_concern_report_steering_memory_and_review(tmp_path):
    store = AgentStore.open(tmp_path / "concern.db")
    driver = ConcernWorker()
    model = ScriptedModel([])
    core = SuperAgent(store, model_client=model, driver=driver)
    driver.core = core
    try:
        def handler(messages):
            ctx = context_of(messages)
            replies = []
            actions = []
            for event in ctx["events"]:
                if event["type"] == "message":
                    replies.append({"event": event["id"], "text": "收到。"})
                    actions.append(
                        {
                            "type": "create_work",
                            "event": event["id"],
                            "title": "API 升级",
                            "dispatch": True,
                        }
                    )
                elif event["type"] == "report":
                    report = ctx["open_reports"][0]
                    work = ctx["works"][0]
                    actions.extend(
                        [
                            {
                                "type": "decide_report",
                                "report": report["id"],
                                "decision": "approve",
                                "note": "采用 v2",
                            },
                            {
                                "type": "steer_worker",
                                "work": work["code"],
                                "text": "按 v2 接口继续实现",
                            },
                            {
                                "type": "remember",
                                "scope": "global",
                                "content": "客户要求接口默认使用 v2",
                                "tags": ["preference"],
                            },
                        ]
                    )
            return {"replies": replies, "actions": actions}

        core.model_client = FunctionModel(handler)
        run(core, core.chat("升级 API"))
        turns = settle(core)
        assert len(turns) == 1 and turns[0]["ok"] is True

        report = [r for r in core.store.list_open_reports(limit=5)]
        assert report == []
        work = core.store.list_works(limit=5)[0]
        assert work["status"] == "active"
        assert driver.steered == [(driver.session_id, "按 v2 接口继续实现")]
        memories = core.store.list_memories(limit=5)
        assert len(memories) == 1 and "v2" in memories[0]["content"]
        assert memories[0]["scope"] == "global"

        # The next Router turn sees the remembered preference in its context.
        core.ingest(source="console", text="继续", external_id="m-2", thread_key="main")
        seen = {}

        def inspect_handler(messages):
            ctx = context_of(messages)
            seen["memories"] = ctx["memories"]
            return {"replies": [], "actions": []}

        core.model_client = FunctionModel(inspect_handler)
        asyncio.run(core.run_until_idle())
        assert any("v2" in m["content"] for m in seen["memories"])

        submission = asyncio.run(
            core.worker_submit(
                driver.session_id,
                branch="fix/api-v2",
                head_sha="sha-v2",
                changed_files=["src/api.py"],
                verification={"state": "passed"},
                summary="API v2 done",
            )
        )
        assert submission["status"] == "pending"
        reviewed = asyncio.run(
            core.review(work["code"], "approve", actor="reviewer", note="ok")
        )
        assert reviewed["work_status"] == "done"
    finally:
        core.close()


def test_failed_events_become_terminal_and_a_notice_reaches_the_client(tmp_path):
    store = AgentStore.open(tmp_path / "failed-events.db")
    core = SuperAgent(store, model_client=ScriptedModel([ModelError("gateway down")] * 40))
    event = core.ingest(
        source="console", text="please handle", external_id="fail-1", thread_key="main"
    )
    try:
        def failing_attempt():
            store._conn.execute("UPDATE events SET available_at = 0 WHERE status = 'pending'")
            turn = asyncio.run(core.run_once())
            assert turn is not None and turn["ok"] is False
            return turn

        for attempt in range(1, models.MAX_EVENT_ATTEMPTS):
            failing_attempt()
            stored = store.get_event(event["id"])
            assert stored["status"] == "pending"
            assert stored["attempts"] == attempt
            assert store.failed_event_count() == 0

        failing_attempt()
        stored = store.get_event(event["id"])
        assert stored["status"] == "failed"
        assert stored["attempts"] == models.MAX_EVENT_ATTEMPTS
        assert store.failed_event_count() == 1
        assert core.state()["failed_events"] == 1
        assert store.metrics()["events_failed"] == 1

        notices = [item for item in store.recent_events(limit=10) if item["type"] == "notice"]
        assert len(notices) == 1
        notice = notices[0]
        assert notice["thread_id"] == event["thread_id"]
        assert notice["payload"]["reason"] == "event_attempts_exhausted"
        assert notice["payload"]["event_id"] == event["id"]
        assert notice["payload"]["attempts"] == models.MAX_EVENT_ATTEMPTS
        assert "ModelError" in notice["text"] and "5 attempts" in notice["text"]
        decision = store.list_decisions(limit=20)[-1]
        assert decision["action"] == "event_failed"
        assert decision["actor"] == "system"
        assert decision["result"]["ok"] is False
        assert "gateway down" in decision["result"]["error"]

        # System notices are never abandoned: a still-broken model keeps one notice pending
        # instead of spawning a notice about the notice.
        for _ in range(models.MAX_EVENT_ATTEMPTS + 2):
            failing_attempt()
        pending_notice = store.get_event(notice["id"])
        assert pending_notice["status"] == "pending"
        assert pending_notice["attempts"] > models.MAX_EVENT_ATTEMPTS
        assert store.failed_event_count() == 1
        assert len([item for item in store.recent_events(limit=20) if item["type"] == "notice"]) == 1

        # Once the gateway recovers the notice is processed and explains the failure.
        def handler(messages):
            ctx = context_of(messages)
            return {
                "replies": [
                    {"event": item["id"], "text": "刚才那条消息我没能处理，请再发一次。"}
                    for item in ctx["events"]
                    if item["type"] == "notice"
                ],
                "actions": [],
            }

        core.model_client = FunctionModel(handler)
        store._conn.execute("UPDATE events SET available_at = 0 WHERE status = 'pending'")
        turn = asyncio.run(core.run_once())
        assert turn is not None and turn["ok"] is True
        assert store.get_event(notice["id"])["status"] == "done"
        assert store.reply_for_event(notice["id"]) == "刚才那条消息我没能处理，请再发一次。"
    finally:
        core.close()


def test_a_failed_event_can_be_retried_and_supersedes_its_pending_notice(tmp_path):
    store = AgentStore.open(tmp_path / "retry-event.db")
    core = SuperAgent(store, model_client=ScriptedModel([ModelError("down")] * 20))
    event = core.ingest(
        source="console", text="retry me", external_id="retry-1", thread_key="main"
    )
    try:
        for _ in range(models.MAX_EVENT_ATTEMPTS):
            store._conn.execute("UPDATE events SET available_at = 0 WHERE status = 'pending'")
            asyncio.run(core.run_once())
        assert store.get_event(event["id"])["status"] == "failed"
        notice = next(item for item in store.recent_events(limit=10) if item["type"] == "notice")
        assert notice["status"] == "pending"

        with pytest.raises(ValueError):
            core.retry_event("ev_none", actor="ops")
        with pytest.raises(ValueError):
            core.retry_event(event["id"], actor="")
        with pytest.raises(ConflictError):
            core.retry_event(notice["id"], actor="ops")

        retried = core.retry_event(event["id"], actor="ops")
        assert retried["ok"] is True
        assert retried["event"]["status"] == "pending"
        assert retried["event"]["attempts"] == 0
        assert store.get_event(notice["id"])["status"] == "ignored"
        assert store.failed_event_count() == 0
        decision = store.list_decisions(limit=20)[-1]
        assert decision["action"] == "retry_event" and decision["actor"] == "ops"
        with pytest.raises(ConflictError):
            core.retry_event(event["id"], actor="ops")

        def handler(messages):
            ctx = context_of(messages)
            return {
                "replies": [
                    {"event": item["id"], "text": "这次处理好了。"}
                    for item in ctx["events"]
                    if item["type"] == "message"
                ],
                "actions": [],
            }

        core.model_client = FunctionModel(handler)
        turn = asyncio.run(core.run_once())
        assert turn is not None and turn["ok"] is True
        assert turn["events"] == [event["id"]]
        assert store.get_event(event["id"])["status"] == "done"
        assert store.reply_for_event(event["id"]) == "这次处理好了。"
        assert store.get_event(notice["id"])["status"] == "ignored"
    finally:
        core.close()


def test_model_failure_requeues_events_and_retries(core_rig):
    core, _, _ = core_rig
    core.model_client = ScriptedModel(
        [
            ModelError("gateway down"),
            {"replies": [], "actions": []},
        ]
    )
    event = core.ingest(source="console", text="retry me", external_id="r-1", thread_key="main")

    failed = asyncio.run(core.run_once())
    assert failed is not None and failed["ok"] is False
    stored = core.store.get_event(event["id"])
    assert stored["status"] == "pending"
    assert stored["attempts"] == 1
    assert core.store.get_turn(failed["turn_id"])["status"] == "failed"

    # Simulate the backoff window elapsing.
    core.store._conn.execute("UPDATE events SET available_at = 0 WHERE id = ?", (event["id"],))
    turn = asyncio.run(core.run_once())
    assert turn is not None and turn["ok"] is True
    assert core.store.get_event(event["id"])["status"] == "done"


def test_empty_reply_and_prose_are_repaired_once(core_rig, tmp_path):
    core, _, _ = core_rig
    core.model_client = ScriptedModel(
        [
            "",
            {
                "replies": [],
                "actions": [],
            },
        ]
    )
    core.ingest(source="console", text="empty retry", external_id="e-1", thread_key="main")
    turn = asyncio.run(core.run_once())
    assert turn is not None and turn["ok"] is True
    assert core.model_client.calls == 2
    assert turn["prompt_tokens"] == 20 and turn["completion_tokens"] == 10

    prose_core = SuperAgent(
        AgentStore.open(tmp_path / "prose.db"),
        model_client=ScriptedModel(
            [
                "plain prose answer",
                json.dumps({"replies": [], "actions": []}),
            ]
        ),
    )
    try:
        prose_core.ingest(
            source="console", text="repair me", external_id="p-1", thread_key="main"
        )
        repaired = asyncio.run(prose_core.run_once())
        assert repaired is not None and repaired["ok"] is True
        assert prose_core.model_client.calls == 2
    finally:
        prose_core.close()


def test_context_is_bounded_and_keeps_current_events(core_rig):
    core, _, _ = core_rig
    events = [
        core.ingest(source="console", text=f"event {n}", external_id=f"ctx-{n}", thread_key="main")
        for n in range(2)
    ]
    for n in range(20):
        core.store.remember(scope="global", content=f"very long memory {n} " + "x" * 300)
    stored = [core.store.get_event(event["id"]) for event in events]
    bundle = core_context.build_router_context(core.store, stored, max_chars=1_500)
    assert bundle["truncated"] is True
    assert bundle["budget"]["actual_chars"] <= bundle["budget"]["max_chars"]
    assert [item["id"] for item in bundle["events"]] == [event["id"] for event in events]


def test_context_budget_keeps_the_newest_works_when_it_shrinks(tmp_path):
    store = AgentStore.open(tmp_path / "context-budget.db")
    try:
        thread = store.ensure_thread("console", "main")
        created = []
        for index in range(6):
            work = store.create_work(
                thread_id=thread["id"],
                title=f"Work {index}",
                summary=f"Summary {index} " + "x" * 180,
            )
            created.append(work)
            store._conn.execute(
                "UPDATE works SET updated_at = ? WHERE id = ?",
                (1000.0 + index, work["id"]),
            )
        event = store.enqueue_event(
            source="console",
            external_id="ctx-newest-1",
            event_type="message",
            thread_id=thread["id"],
            text="current activation",
        )[0]
        bundle = core_context.build_router_context(
            store,
            [event],
            max_chars=1_000,
            max_reports=0,
            max_messages=0,
            max_memories=0,
            max_decisions=0,
        )
        assert bundle["truncated"] is True
        assert bundle["budget"]["actual_chars"] <= bundle["budget"]["max_chars"]
        codes = [item["code"] for item in bundle["works"]]
        newest_first = [work["code"] for work in reversed(created)]
        assert 1 <= len(codes) < len(created)
        assert codes == newest_first[: len(codes)]
        assert created[0]["code"] not in codes
        assert [item["id"] for item in bundle["events"]] == [event["id"]]
    finally:
        store.close()


def test_context_clips_oversized_event_payloads(tmp_path):
    store = AgentStore.open(tmp_path / "context-payload.db")
    try:
        thread = store.ensure_thread("ci", "build")
        event = store.enqueue_event(
            source="ci",
            external_id="huge-1",
            event_type="message",
            thread_id=thread["id"],
            text="build failed",
            payload={
                "job": "nightly",
                "failed": 2,
                "details": "y" * 5000,
                "files": ["src/" + "z" * 200 for _ in range(50)],
                "extra": {"nested": "w" * 2000},
            },
        )[0]
        bundle = core_context.build_router_context(store, [event], max_chars=20_000)
        item = bundle["events"][0]
        payload = item["payload"]
        assert item["text"] == "build failed"
        assert payload["job"] == "nightly" and payload["failed"] == 2
        assert len(json.dumps(payload, ensure_ascii=False)) <= core_context.MAX_EVENT_PAYLOAD
        assert payload.get("truncated") is True
        assert len(payload["details"]) < 200
        assert len(payload["files"]) <= 4
        assert all(len(entry) <= 61 for entry in payload["files"])
        assert payload["extra"]["preview"].startswith("{\"nested\"")
    finally:
        store.close()


def test_human_gates_and_store_invariants(tmp_path):
    store = AgentStore.open(tmp_path / "guards.db")
    driver = PlanFirstWorker()
    core = SuperAgent(store, model_client=ScriptedModel([]), driver=driver)
    driver.core = core
    try:
        thread = store.ensure_thread("console", "main")
        work = store.create_work(thread_id=thread["id"], title="Guarded work")
        session = store.start_session(work["id"])
        with pytest.raises(ConflictError):
            store.start_session(work["id"])
        first_plan = asyncio.run(
            core.worker_report(session["id"], kind="plan", summary="Plan A")
        )
        with pytest.raises(ConflictError):
            asyncio.run(core.worker_report(session["id"], kind="plan", summary="Plan B"))
        with pytest.raises(ValueError):
            asyncio.run(core.review(work["code"], "approve", actor=""))
        with pytest.raises(ValueError):
            asyncio.run(core.decide_report(first_plan["id"], "maybe", actor="client"))
        with pytest.raises(ConflictError):
            asyncio.run(core.review(work["code"], "approve", actor="client"))
    finally:
        core.close()


def test_router_read_tools_chain_search_inspect_and_recall(tmp_path):
    store = AgentStore.open(tmp_path / "tools.db")
    driver = PlanFirstWorker()
    model = ScriptedModel([])
    core = SuperAgent(store, model_client=model, driver=driver)
    driver.core = core
    try:
        thread = store.ensure_thread("console", "main")
        work = store.create_work(
            thread_id=thread["id"],
            title="API upgrade",
            summary="Move the endpoint to v2",
            acceptance=["v2 works"],
        )
        store.create_work(
            thread_id=thread["id"], title="UI cleanup", summary="Unrelated UI work"
        )
        store.remember(scope="global", content="Client prefers v2 API and small changes")
        event = core.ingest(
            source="console",
            text="找一下 API 工作项和之前约定",
            external_id="tools-1",
            thread_key="main",
        )
        seen = {"calls": 0, "tool_text": ""}

        def handler(messages):
            seen["calls"] += 1
            if seen["calls"] == 1:
                ctx = context_of(messages)
                seen["event_id"] = ctx["events"][0]["id"]
                return {
                    "replies": [],
                    "actions": [
                        {"type": "search", "query": "API"},
                        {"type": "inspect", "work": work["code"]},
                        {"type": "recall", "query": "v2"},
                    ],
                }
            seen["tool_text"] = messages[-1]["content"]
            return {
                "replies": [
                    {
                        "event": seen["event_id"],
                        "text": "找到 API 升级工作项，并记起 v2 偏好。",
                    }
                ],
                "actions": [
                    {
                        "type": "remember",
                        "scope": "global",
                        "content": "已确认 API v2 偏好",
                    }
                ],
            }

        core.model_client = FunctionModel(handler)
        turn = asyncio.run(core.run_once())

        assert turn is not None and turn["ok"] is True
        assert turn["read_rounds"] == 1
        assert seen["calls"] == 2
        assert "Read-only tool results:" in seen["tool_text"]
        assert work["code"] in seen["tool_text"]
        assert "v2 API and small changes" in seen["tool_text"]
        assert core.store.reply_for_event(event["id"]) == "找到 API 升级工作项，并记起 v2 偏好。"
        actions = [item["action"] for item in core.store.list_decisions(limit=20)]
        for expected in ("search", "inspect", "recall", "remember", "reply"):
            assert expected in actions
        recalled = core.store.recall_memories("v2", limit=10)
        assert any("已确认 API v2 偏好" in item["content"] for item in recalled)
    finally:
        core.close()


def test_background_loop_wakes_on_ingest_and_stops(tmp_path):
    store = AgentStore.open(tmp_path / "loop.db")

    def handler(messages):
        ctx = context_of(messages)
        return {
            "replies": [
                {"event": event["id"], "text": "loop reply"}
                for event in ctx["events"]
                if event["type"] == "message"
            ],
            "actions": [],
        }

    core = SuperAgent(store, model_client=FunctionModel(handler))

    async def scenario():
        task = asyncio.create_task(core.run_forever(poll_interval=0.02))
        await asyncio.sleep(0)
        event = core.ingest(
            source="console",
            text="wake up",
            external_id="loop-1",
            thread_key="main",
        )
        for _ in range(200):
            current = core.store.get_event(event["id"])
            if current is not None and current["status"] == "done":
                break
            await asyncio.sleep(0.01)
        assert core.store.get_event(event["id"])["status"] == "done"
        assert core.store.reply_for_event(event["id"]) == "loop reply"
        core.stop()
        await asyncio.wait_for(task, timeout=1)
        assert task.done()

    try:
        asyncio.run(scenario())
    finally:
        core.close()


def test_plan_request_changes_revises_then_approves(tmp_path):
    store = AgentStore.open(tmp_path / "revise.db")
    driver = PlanFirstWorker()
    core = SuperAgent(store, model_client=ScriptedModel([]), driver=driver)
    driver.core = core

    def handler(messages):
        ctx = context_of(messages)
        replies = []
        actions = []
        for event in ctx["events"]:
            if event["type"] == "message":
                replies.append({"event": event["id"], "text": "先出方案。"})
                actions.append(
                    {
                        "type": "create_work",
                        "event": event["id"],
                        "title": "需要修订的复杂功能",
                        "plan_first": True,
                        "dispatch": True,
                    }
                )
        # Leave every plan report for a human decision.
        return {"replies": replies, "actions": actions}

    core.model_client = FunctionModel(handler)
    try:
        run(core, core.chat("做这个复杂功能"))
        settle(core)
        first = core.store.list_open_reports(limit=5)[0]
        work = core.store.list_works(limit=5)[0]
        session = core.store.live_session_for_work(work["id"])

        revised = run(
            core,
            core.decide_report(
                first["id"], "request_changes", actor="client", note="补上测试和回滚步骤"
            ),
        )
        assert revised["report"]["status"] == "revising"
        assert revised["resumed"] is True
        # The decision returns at once; the fake worker reports the revised plan when it runs.
        assert core.store.get_work(work["id"])["status"] == "waiting"
        assert core.store.get_session(session["id"])["status"] == "waiting"
        assert driver.resumed[-1][2] == "request_changes"
        assert core.store.pending_event_count() == 1

        # The revised plan arrives as a new open report and waits again.
        settle(core)
        open_reports = core.store.list_open_reports(limit=5)
        assert len(open_reports) == 1
        second = open_reports[0]
        assert second["id"] != first["id"]
        assert second["kind"] == "plan"
        assert core.store.get_work(work["id"])["status"] == "waiting"
        assert core.store.get_session(session["id"])["status"] == "waiting"

        approved = run(
            core,
            core.decide_report(second["id"], "approve", actor="client", note="可以实施"),
        )
        assert approved["work_status"] == "active"
        assert core.store.get_work(work["id"])["status"] == "review"
        assert driver.resumed[-1][2] == "approve"
        reviewed = asyncio.run(
            core.review(work["code"], "approve", actor="reviewer", note="通过")
        )
        assert reviewed["work_status"] == "done"
    finally:
        core.close()


def _fake_agent_repo(tmp_path):
    """A tiny git repository plus a scripted coding agent and its verification command."""
    import subprocess
    import sys

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "src").mkdir()
    (repo / "src" / "app.txt").write_text("before\n", encoding="utf-8")
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "config", "user.name", "Test"], check=True)
    subprocess.run([*git, "config", "user.email", "test@example.invalid"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)

    agent = tmp_path / "fake_agent.py"
    agent.write_text(
        """import pathlib, sys
prompt = sys.argv[1]
if 'PLAN_ONLY' in prompt:
    print('investigating')
    print('SKEIN_PLAN: {"summary":"Add greeting","steps":["edit app.txt"],"files":["src/app.txt"],"verification":"check"}')
else:
    pathlib.Path('src/app.txt').write_text('hello from agent\\n', encoding='utf-8')
    print('implemented')
""",
        encoding="utf-8",
    )
    verify = tmp_path / "verify.py"
    verify.write_text(
        "from pathlib import Path\nassert Path('src/app.txt').read_text().strip() == 'hello from agent'\n",
        encoding="utf-8",
    )
    return (
        repo,
        [sys.executable, "-u", str(agent), "{prompt}"],
        f'"{sys.executable}" "{verify}"',
        git,
    )


def _plan_first_handler(title):
    def handler(messages):
        ctx = context_of(messages)
        replies = []
        actions = []
        for event in ctx["events"]:
            if event["type"] == "message":
                replies.append({"event": event["id"], "text": "先出方案。"})
                actions.append(
                    {
                        "type": "create_work",
                        "event": event["id"],
                        "title": title,
                        "plan_first": True,
                        "dispatch": True,
                    }
                )
        # Plans are left for a person to approve.
        return {"replies": replies, "actions": actions}

    return handler


def test_local_worktree_driver_runs_plan_then_implementation(tmp_path):
    import subprocess

    repo, agent_command, verify_command, git = _fake_agent_repo(tmp_path)
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo,
        worktree_root=tmp_path / "worktrees",
        agent_command=agent_command,
        verify_command=verify_command,
    )

    store = AgentStore.open(tmp_path / "driver.db")
    core = SuperAgent(
        store, model_client=FunctionModel(_plan_first_handler("Add greeting")), driver=driver
    )
    try:
        run(core, core.chat("add a greeting"))
        settle(core)
        report = core.store.list_open_reports(limit=5)[0]
        work = core.store.list_works(limit=5)[0]
        assert report["kind"] == "plan"

        approved = run(
            core, core.decide_report(report["id"], "approve", actor="client", note="go")
        )
        assert approved["resumed"] is True
        submission = core.store.pending_submission_for_work(work["id"])
        assert submission is not None
        assert submission["verification"]["state"] == "passed"
        assert submission["changed_files"] == ["src/app.txt"]
        content = subprocess.run(
            [*git, "show", f"{submission['branch']}:src/app.txt"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        assert content.strip() == "hello from agent"

        reviewed = asyncio.run(
            core.review(work["code"], "approve", actor="reviewer", note="ok")
        )
        assert reviewed["work_status"] == "done"
        assert not (tmp_path / "worktrees" / submission["session_id"]).exists()
        assert not (tmp_path / "worktrees" / f"{submission['session_id']}.home").exists()
        assert not (tmp_path / "worktrees" / f"{submission['session_id']}.json").exists()
    finally:
        core.close()


def test_local_worktree_driver_resumes_a_plan_approved_after_a_restart(tmp_path):
    repo, agent_command, verify_command, _ = _fake_agent_repo(tmp_path)
    db_path = tmp_path / "restart.db"
    worktrees = tmp_path / "worktrees"

    first = SuperAgent(
        AgentStore.open(db_path),
        model_client=FunctionModel(_plan_first_handler("Add greeting")),
        driver=LocalWorktreeWorkerDriver(
            repo_path=repo,
            worktree_root=worktrees,
            agent_command=agent_command,
            verify_command=verify_command,
        ),
    )
    run(first, first.chat("add a greeting"))
    settle(first)
    report_id = first.store.list_open_reports(limit=5)[0]["id"]
    work = first.store.list_works(limit=5)[0]
    # The process "crashes" while the plan waits: nothing is released.
    first.close()

    second = SuperAgent(
        AgentStore.open(db_path),
        model_client=ScriptedModel([]),
        driver=LocalWorktreeWorkerDriver(
            repo_path=repo,
            worktree_root=worktrees,
            agent_command=agent_command,
            verify_command=verify_command,
        ),
    )
    try:
        assert asyncio.run(second.recover()) == {"events": 0, "sessions": 0}
        approved = run(
            second, second.decide_report(report_id, "approve", actor="client", note="go")
        )
        assert approved["resumed"] is True
        submission = second.store.pending_submission_for_work(work["id"])
        assert submission is not None
        assert submission["verification"]["state"] == "passed"
        assert submission["changed_files"] == ["src/app.txt"]
    finally:
        second.close()


def test_verification_rerun_keeps_the_original_and_records_the_fresh_run(tmp_path):
    store = AgentStore.open(tmp_path / "verify.db")
    driver = PlanFirstWorker()
    core = SuperAgent(store, model_client=ScriptedModel([]), driver=driver)
    driver.core = core
    thread = store.ensure_thread("console", "main")
    work = store.create_work(thread_id=thread["id"], title="Verify again")
    try:
        run(core, core.dispatch_work(work["code"], actor="router"))
        pending = store.pending_submission_for_work(work["id"])
        assert pending is not None
        assert pending["verification"]["state"] == "passed"
        assert "rerun" not in pending["verification"]

        verified = asyncio.run(core.rerun_verification(work["code"], actor="reviewer"))
        assert verified["ok"] is True and verified["work_status"] == "review"
        rerun = verified["verification"]
        assert rerun["state"] == "passed" and rerun["command"] == "pytest -q"
        assert rerun["exit_code"] == 0 and rerun["by"] == "reviewer"
        assert rerun["at"] > 0 and "3 passed" in rerun["log_tail"]
        assert driver.verified == [(verified["submission"]["session_id"], work["code"])]

        stored = store.pending_submission_for_work(work["id"])
        assert stored["verification"]["state"] == "passed"  # node report stays intact
        assert stored["verification"]["rerun"] == rerun
        ledger = store.list_decisions(work_id=work["id"])
        assert ledger[-1]["action"] == "verify"
        assert ledger[-1]["result"]["state"] == "passed"
        assert ledger[-1]["result"]["exit_code"] == 0

        with pytest.raises(ValueError):
            asyncio.run(core.rerun_verification(work["code"], actor=""))
        with pytest.raises(ValueError):
            asyncio.run(core.rerun_verification("W-NONE", actor="reviewer"))
        asyncio.run(core.review(work["code"], "approve", actor="reviewer"))
        with pytest.raises(ConflictError):
            asyncio.run(core.rerun_verification(work["code"], actor="reviewer"))
    finally:
        core.close()


def test_verification_rerun_needs_a_driver_that_supports_it(tmp_path):
    store = AgentStore.open(tmp_path / "no-verify.db")
    driver = DirectWorker()
    core = SuperAgent(store, model_client=ScriptedModel([]), driver=driver)
    driver.core = core
    thread = store.ensure_thread("console", "main")
    work = store.create_work(thread_id=thread["id"], title="No rerun")
    try:
        run(core, core.dispatch_work(work["code"], actor="router"))
        with pytest.raises(WorkerUnavailable, match="worker_verify_not_supported"):
            asyncio.run(core.rerun_verification(work["code"], actor="reviewer"))
        pending = store.pending_submission_for_work(work["id"])
        assert pending is not None and "rerun" not in pending["verification"]

        core.driver = None
        with pytest.raises(WorkerUnavailable, match="worker_driver_not_configured"):
            asyncio.run(core.rerun_verification(work["code"], actor="reviewer"))
    finally:
        core.close()


def test_local_worktree_driver_reruns_verification_in_the_submitted_worktree(tmp_path):
    import sys

    repo, agent_command, verify_command, _ = _fake_agent_repo(tmp_path)
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo,
        worktree_root=tmp_path / "worktrees",
        agent_command=agent_command,
        verify_command=verify_command,
    )
    store = AgentStore.open(tmp_path / "verify-driver.db")
    core = SuperAgent(store, model_client=ScriptedModel([]), driver=driver)
    thread = store.ensure_thread("console", "main")
    work = store.create_work(thread_id=thread["id"], title="Verify twice")
    try:
        run(core, core.dispatch_work(work["code"], actor="router"))
        pending = store.pending_submission_for_work(work["id"])
        assert pending is not None and pending["verification"]["state"] == "passed"

        first = asyncio.run(core.rerun_verification(work["code"], actor="reviewer"))
        assert first["verification"]["state"] == "passed"
        assert first["verification"]["command"] == verify_command
        assert first["verification"]["exit_code"] == 0

        fail_script = tmp_path / "fail_verify.py"
        fail_script.write_text("import sys\nprint('boom')\nsys.exit(3)\n", encoding="utf-8")
        driver.verify_command = f'"{sys.executable}" "{fail_script}"'
        second = asyncio.run(core.rerun_verification(work["code"], actor="reviewer"))
        assert second["verification"]["state"] == "failed"
        assert second["verification"]["exit_code"] == 3
        assert "boom" in second["verification"]["log_tail"]
        stored = store.pending_submission_for_work(work["id"])
        assert stored["verification"]["rerun"]["state"] == "failed"
        assert stored["verification"]["rerun"]["by"] == "reviewer"
    finally:
        core.close()


def test_worker_runs_in_background_and_the_router_stays_responsive(tmp_path):
    store = AgentStore.open(tmp_path / "background.db")
    driver = GatedWorker()
    core = SuperAgent(store, driver=driver)
    driver.core = core

    def handler(messages):
        ctx = context_of(messages)
        replies = []
        actions = []
        for event in ctx["events"]:
            if event["type"] != "message":
                continue
            if "复杂功能" in event["text"]:
                replies.append({"event": event["id"], "text": "已安排员工先出方案。"})
                actions.append(
                    {
                        "type": "create_work",
                        "event": event["id"],
                        "title": "复杂功能",
                        "plan_first": True,
                        "dispatch": True,
                    }
                )
            else:
                replies.append({"event": event["id"], "text": "员工还在分析，稍等。"})
        return {"replies": replies, "actions": actions}

    core.model_client = FunctionModel(handler)

    async def scenario():
        loop = asyncio.create_task(core.run_forever(poll_interval=0.02))
        try:
            assert await asyncio.wait_for(core.chat("做一个复杂功能"), timeout=2) == (
                "已安排员工先出方案。"
            )
            await asyncio.wait_for(driver.entered.wait(), timeout=1)
            work = core.store.list_works(limit=1)[0]
            assert work["status"] == "active"
            assert core.state()["workers"] == 1

            # The manager keeps answering while the employee is still working.
            reply = await asyncio.wait_for(core.chat("进度如何？"), timeout=2)
            assert reply == "员工还在分析，稍等。"
            with pytest.raises(ConflictError) as busy:
                await core.steer_worker(work["code"], "插队指令")
            assert "worker_busy" in str(busy.value)

            driver.gate.set()
            for _ in range(300):
                if core.store.get_work(work["id"])["status"] == "waiting":
                    break
                await asyncio.sleep(0.01)
            assert core.store.get_work(work["id"])["status"] == "waiting"
            assert core.state()["workers"] == 0
        finally:
            core.stop()
            await asyncio.wait_for(loop, timeout=2)

    try:
        asyncio.run(scenario())
    finally:
        core.close()


def test_chat_waits_for_a_reply_the_background_loop_produces(tmp_path):
    store = AgentStore.open(tmp_path / "claimed.db")

    class FlakyModel:
        def __init__(self, delay):
            self.delay = delay
            self.calls = 0

        async def complete(self, model, messages):
            self.calls += 1
            await asyncio.sleep(self.delay)
            if self.calls == 1:
                raise ModelError("gateway blip")
            ctx = context_of(messages)
            replies = [
                {"event": event["id"], "text": "重试后的回复"}
                for event in ctx["events"]
                if event["type"] == "message"
            ]
            return ChatResult(json.dumps({"replies": replies, "actions": []}), 1, 1)

    model = FlakyModel(0.01)
    core = SuperAgent(store, model_client=model)

    async def unblock_after_backoff():
        for _ in range(500):
            retrying = store._conn.execute(
                "SELECT 1 FROM events WHERE status = 'pending' AND attempts > 0"
            ).fetchone()
            if retrying:
                # Make the retry claimable at once instead of waiting out the backoff.
                store._conn.execute(
                    "UPDATE events SET available_at = 0 WHERE status = 'pending'"
                )
                return
            await asyncio.sleep(0.01)

    async def scenario():
        loop = asyncio.create_task(core.run_forever(poll_interval=0.01))
        try:
            reply, _ = await asyncio.gather(
                core.chat("网关抖动一下"), unblock_after_backoff()
            )
            assert reply == "重试后的回复"
            assert model.calls == 2

            model.delay = 0.2
            model.calls = 10  # no further failures
            assert await core.chat("这条很慢", timeout=0.05) == ""
            for _ in range(100):
                if store.recent_messages(limit=1)[0]["role"] == "assistant":
                    break
                await asyncio.sleep(0.02)
            # A caller that stops waiting loses nothing: the reply still lands in the thread.
            assert store.recent_messages(limit=1)[0]["content"] == "重试后的回复"
        finally:
            core.stop()
            await asyncio.wait_for(loop, timeout=2)

    try:
        asyncio.run(scenario())
    finally:
        core.close()


def test_worker_failure_returns_work_to_open_and_reaches_the_router(tmp_path):
    store = AgentStore.open(tmp_path / "failure.db")
    driver = CrashingWorker()
    core = SuperAgent(store, driver=driver)
    driver.core = core

    def handler(messages):
        ctx = context_of(messages)
        replies = []
        actions = []
        for event in ctx["events"]:
            if event["type"] == "message":
                replies.append({"event": event["id"], "text": "马上安排。"})
                actions.append(
                    {
                        "type": "create_work",
                        "event": event["id"],
                        "title": "会失败的需求",
                        "plan_first": True,
                        "dispatch": True,
                    }
                )
            elif event["type"] == "worker_failed":
                if event["payload"]["failed"] < 2:
                    replies.append({"event": event["id"], "text": "员工出错了，我再派一次。"})
                    actions.append(
                        {"type": "dispatch_work", "work": ctx["works"][0]["code"]}
                    )
                else:
                    replies.append(
                        {"event": event["id"], "text": "两次都失败了，请你决定是否继续。"}
                    )
        return {"replies": replies, "actions": actions}

    core.model_client = FunctionModel(handler)
    try:
        run(core, core.chat("做一个会失败的需求"))

        work = core.store.list_works(limit=1)[0]
        assert core.store.get_work(work["id"])["status"] == "open"
        (session,) = core.store.list_sessions(work_id=work["id"])
        assert session["status"] == "failed"
        assert driver.released == [(session["id"], "worker failed")]
        assert core.store.pending_event_count() == 1

        turns = settle(core)
        assert len(turns) == 2 and all(turn["ok"] for turn in turns)
        assert len(driver.started) == 2
        sessions = core.store.list_sessions(work_id=work["id"])
        assert [item["status"] for item in sessions] == ["failed", "failed"]
        assert core.store.get_work(work["id"])["status"] == "open"
        assert core.store.consecutive_worker_failures(work["id"]) == 2
        last = core.store.get_event(turns[1]["events"][0])
        assert last["type"] == "worker_failed" and last["payload"]["failed"] == 2
        assert "agent exited 1" in last["text"]
        assert core.store.reply_for_event(last["id"]) == "两次都失败了，请你决定是否继续。"
    finally:
        core.close()


def test_cancel_work_stops_the_worker_and_closes_what_it_left_open(tmp_path):
    store = AgentStore.open(tmp_path / "cancel.db")
    driver = GatedWorker()
    core = SuperAgent(store, driver=driver)
    driver.core = core
    thread = store.ensure_thread("console", "main")
    running = store.create_work(thread_id=thread["id"], title="Stop me", plan_first=True)
    waiting = store.create_work(thread_id=thread["id"], title="Close my plan", plan_first=True)

    async def until(predicate):
        for _ in range(300):
            if predicate():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("condition not reached")

    async def scenario():
        first = await core.dispatch_work(running["code"], actor="router")
        await asyncio.wait_for(driver.entered.wait(), timeout=1)
        assert core.state()["workers"] == 1

        cancelled = await core.cancel_work(running["code"], actor="client", note="不做了")
        assert cancelled["work_status"] == "cancelled"
        assert core.state()["workers"] == 0
        assert store.get_session(first["session_id"])["status"] == "released"
        # A cancelled run is not a failure: nothing goes back to the Router.
        assert store.pending_event_count() == 0
        assert driver.released == [(first["session_id"], "work cancelled")]
        with pytest.raises(ConflictError):
            await core.cancel_work(running["code"], actor="client")

        second = await core.dispatch_work(waiting["code"], actor="router")
        driver.gate.set()
        await until(lambda: store.get_work(waiting["id"])["status"] == "waiting")
        report = store.list_open_reports(limit=5)[0]
        assert report["work_id"] == waiting["id"]

        closed = await core.cancel_work(waiting["id"], actor="client")
        assert closed["work_code"] == waiting["code"]
        assert store.get_work(waiting["id"])["status"] == "cancelled"
        assert store.get_session(second["session_id"])["status"] == "released"
        assert store.get_report(report["id"])["status"] == "rejected"
        assert store.list_open_reports(limit=5) == []
        assert store.list_decisions(work_id=waiting["id"])[-1]["action"] == "cancel_work"
        assert driver.released[-1] == (second["session_id"], "work cancelled")

    try:
        asyncio.run(scenario())
    finally:
        core.close()


def test_recover_requeues_an_interrupted_turn_and_lost_workers(tmp_path):
    db_path = tmp_path / "recover.db"
    store = AgentStore.open(db_path)
    thread = store.ensure_thread("console", "main")
    work = store.create_work(thread_id=thread["id"], title="Interrupted")
    session = store.start_session(work["id"])
    event = store.enqueue_event(
        source="console", external_id="m-1", event_type="message", thread_id=thread["id"], text="hello"
    )[0]
    turn_id, _ = store.claim_events()
    store.close()

    reopened = AgentStore.open(db_path)
    driver = PlanFirstWorker()
    core = SuperAgent(reopened, driver=driver)
    driver.core = core
    try:
        assert asyncio.run(core.recover()) == {"events": 1, "sessions": 1}
        assert reopened.get_event(event["id"])["status"] == "pending"
        assert reopened.get_turn(turn_id)["status"] == "failed"
        assert reopened.get_session(session["id"])["status"] == "failed"
        assert reopened.get_work(work["id"])["status"] == "open"
        failure = reopened.list_decisions(work_id=work["id"])[-1]
        assert failure["action"] == "worker_failed"
        lost = reopened.get_event(failure["event_id"])
        assert lost["type"] == "worker_failed" and lost["payload"]["failed"] == 1
        assert "control plane restarted" in lost["text"]
        assert driver.released == [(session["id"], "control plane restarted")]
        # A second recovery, like a second restart, finds nothing left.
        assert asyncio.run(core.recover()) == {"events": 0, "sessions": 0}
    finally:
        core.close()


def test_aclose_cancels_in_flight_workers_and_reports_them(tmp_path):
    db_path = tmp_path / "aclose.db"
    store = AgentStore.open(db_path)
    driver = GatedWorker()
    core = SuperAgent(store, driver=driver)
    driver.core = core
    thread = store.ensure_thread("console", "main")
    work = store.create_work(thread_id=thread["id"], title="In flight")

    async def scenario():
        dispatched = await core.dispatch_work(work["code"], actor="router")
        await asyncio.wait_for(driver.entered.wait(), timeout=1)
        await core.aclose()
        return dispatched

    dispatched = asyncio.run(scenario())
    assert driver.released == [(dispatched["session_id"], "control plane stopped")]

    reopened = AgentStore.open(db_path)
    try:
        assert reopened.get_session(dispatched["session_id"])["status"] == "failed"
        assert reopened.get_work(work["id"])["status"] == "open"
        (failure,) = [
            item for item in reopened.list_decisions(work_id=work["id"]) if item["action"] == "worker_failed"
        ]
        assert "cancelled" in reopened.get_event(failure["event_id"])["text"]
    finally:
        reopened.close()


def test_local_worker_gets_its_own_home_and_no_control_plane_credentials(tmp_path, monkeypatch):
    import sys

    probe = tmp_path / "probe_agent.py"
    probe.write_text(
        "import json, os, pathlib\n"
        "names = ('SKEIN_TOKEN', 'SKEIN_LLM_KEY', 'WORKER_MODEL_KEY', 'EXPLICIT', 'HOME', 'USERPROFILE')\n"
        "seen = {key: os.environ.get(key) for key in names}\n"
        "seen['PATH'] = bool(os.environ.get('PATH'))\n"
        "seen['HOST_SETTINGS_VISIBLE'] = (pathlib.Path.home() / '.claude' / 'settings.json').exists()\n"
        "print('SKEIN_ENV ' + json.dumps(seen))\n",
        encoding="utf-8",
    )
    host_home = tmp_path / "host-home"
    (host_home / ".claude").mkdir(parents=True)
    (host_home / ".claude" / "settings.json").write_text(
        '{"env": {"ANTHROPIC_BASE_URL": "http://127.0.0.1:9/other-gateway"}}', encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(host_home))
    monkeypatch.setenv("USERPROFILE", str(host_home))
    monkeypatch.setenv("SKEIN_TOKEN", "control-plane-secret")
    monkeypatch.setenv("SKEIN_LLM_KEY", "control-plane-secret")
    monkeypatch.setenv("WORKER_MODEL_KEY", "worker-key")
    driver = LocalWorktreeWorkerDriver(
        repo_path=tmp_path,
        worktree_root=tmp_path / "worktrees",
        agent_command=[sys.executable, "-u", str(probe), "{prompt}"],
        env={"EXPLICIT": "set-by-driver"},
        pass_through=("WORKER_MODEL_KEY", "NOT_SET_ANYWHERE"),
    )
    home = tmp_path / "worker-home"
    home.mkdir()

    run = asyncio.run(driver._run_agent(tmp_path, "probe", home))
    assert run.exit_code == 0, run.text
    seen = json.loads(run.stdout.split("SKEIN_ENV ", 1)[1])
    # The agent keeps a usable OS environment, only the variables named for it, and its own
    # home: the host user's agent-CLI settings (pointing at another gateway) are never read.
    assert seen == {
        "SKEIN_TOKEN": None,
        "SKEIN_LLM_KEY": None,
        "WORKER_MODEL_KEY": "worker-key",
        "EXPLICIT": "set-by-driver",
        "PATH": True,
        "HOME": str(home),
        "USERPROFILE": str(home) if sys.platform == "win32" else None,
        "HOST_SETTINGS_VISIBLE": False,
    }


def test_router_autonomy_budget_stops_a_revision_loop_and_asks_the_client(tmp_path):
    store = AgentStore.open(tmp_path / "budget.db")
    driver = PlanFirstWorker()
    core = SuperAgent(store, model_client=ScriptedModel([]), driver=driver)
    driver.core = core
    seen = {"notices": [], "revisions": 0}

    def handler(messages):
        ctx = context_of(messages)
        replies = []
        actions = []
        for event in ctx["events"]:
            if event["type"] == "message":
                replies.append({"event": event["id"], "text": "先出方案。"})
                if not ctx["works"]:
                    actions.append(
                        {
                            "type": "create_work",
                            "event": event["id"],
                            "title": "反复修订的功能",
                            "plan_first": True,
                            "dispatch": True,
                        }
                    )
            elif event["type"] == "report":
                plan = next(item for item in ctx["open_reports"] if item["kind"] == "plan")
                seen["revisions"] += 1
                actions.append(
                    {
                        "type": "decide_report",
                        "report": plan["id"],
                        "decision": "request_changes",
                        "note": f"第 {seen['revisions']} 次退回：请补充实现细节。",
                    }
                )
            elif event["type"] == "notice":
                seen["notices"].append(event["payload"])
                replies.append(
                    {
                        "event": event["id"],
                        "text": "自动修订次数已用完，请你决定：继续修订、直接实施还是取消。",
                    }
                )
        return {"replies": replies, "actions": actions}

    core.model_client = FunctionModel(handler)
    try:
        run(core, core.chat("做这个功能"))
        turns = settle(core)
        # Six report turns (five revisions accepted, the sixth refused) and the notice turn.
        assert len(turns) == 7 and all(turn["ok"] for turn in turns)

        work = core.store.list_works(limit=1)[0]
        thread_id = work["thread_id"]
        assert core.store.autonomous_launches(thread_id) == models.MAX_AUTONOMOUS_LAUNCHES
        # create-and-dispatch plus five accepted revisions used the budget; the sixth was refused.
        assert len(driver.started) == 1
        assert [item[2] for item in driver.resumed] == ["request_changes"] * 5
        assert work["status"] == "waiting"
        plan = core.store.list_open_reports(limit=5)[0]
        assert plan["kind"] == "plan" and plan["status"] == "open"

        refused = [
            item
            for item in core.store.list_decisions(work_id=work["id"])
            if item["action"] == "decide_report" and not item["result"].get("ok")
        ]
        assert len(refused) == 1
        assert refused[0]["result"]["error"] == "ConflictError: autonomy_budget_exhausted"

        (notice,) = [item for item in store.recent_events(limit=10) if item["type"] == "notice"]
        assert notice["payload"] == {
            "reason": "autonomy_budget_exhausted",
            "action": "decide_report",
            "work_code": work["code"],
            "used": models.MAX_AUTONOMOUS_LAUNCHES,
            "limit": models.MAX_AUTONOMOUS_LAUNCHES,
        }
        assert core.store.reply_for_event(notice["id"]) == (
            "自动修订次数已用完，请你决定：继续修订、直接实施还是取消。"
        )
        assert seen["notices"] == [notice["payload"]]

        # Retrying while the budget is spent is refused again without a second notice.
        retried = asyncio.run(
            core.apply_router_action(
                {
                    "type": "decide_report",
                    "report": plan["id"],
                    "decision": "request_changes",
                    "note": "再退一次",
                },
                [notice],
                turn_id="turn_manual",
            )
        )
        assert retried["ok"] is False and retried["error"] == "ConflictError: autonomy_budget_exhausted"
        assert len([item for item in store.recent_events(limit=10) if item["type"] == "notice"]) == 1

        # A new message from the client starts a fresh budget; a person is never capped.
        core.ingest(source="console", text="继续，按你的建议修订", external_id="client-2", thread_key="primary")
        assert store.autonomous_launches(thread_id) == 0
        settled = asyncio.run(core.decide_report(plan["id"], "request_changes", actor="client", note="补上测试"))
        assert settled["resumed"] is True
        assert core.store.get_work(work["id"])["status"] == "waiting"
        assert core.store.list_open_reports(limit=5)[0]["id"] != plan["id"]
    finally:
        core.close()


def test_review_request_changes_resumes_the_same_session_for_a_new_submission(tmp_path):
    store = AgentStore.open(tmp_path / "review-revise.db")
    driver = PlanFirstWorker(revise_on_steer=True)
    core = SuperAgent(store, model_client=ScriptedModel([]), driver=driver)
    driver.core = core
    thread = store.ensure_thread("console", "main")
    work = store.create_work(thread_id=thread["id"], title="修复登录超时")
    try:
        run(core, core.dispatch_work(work["code"], actor="router"))
        first = store.pending_submission_for_work(work["id"])
        assert first is not None and first["status"] == "pending"
        assert first["head_sha"] == "sha-initial"

        with pytest.raises(ValueError):
            asyncio.run(
                core.review(work["code"], "request_changes", actor="reviewer", note="   ")
            )
        assert store.pending_submission_for_work(work["id"])["id"] == first["id"]

        revised = run(
            core,
            core.review(
                work["code"], "request_changes", actor="reviewer", note="补一个失败路径的测试"
            ),
        )
        assert revised["work_status"] == "active"
        assert revised["session_status"] == "active"
        assert revised["resumed"] is True
        assert revised["submission"]["status"] == "revising"
        assert revised["submission"]["review_note"] == "补一个失败路径的测试"
        assert driver.steered == [(revised["session_id"], "补一个失败路径的测试")]

        # The same session stays active and submits a new pending revision.
        assert store.get_submission(first["id"])["status"] == "revising"
        second = store.pending_submission_for_work(work["id"])
        assert second is not None and second["id"] != first["id"]
        assert second["head_sha"] == "sha-revised"
        assert store.get_work(work["id"])["status"] == "review"
        assert store.get_session(revised["session_id"])["status"] == "submitted"
        assert driver.released == []

        reviewed = asyncio.run(
            core.review(work["code"], "approve", actor="reviewer", note="可以了")
        )
        assert reviewed["work_status"] == "done"
        review_rows = [
            item
            for item in store.list_decisions(work_id=work["id"])
            if item["action"] == "review"
        ]
        assert [item["args"]["decision"] for item in review_rows] == [
            "request_changes",
            "approve",
        ]
        assert review_rows[0]["result"]["submission_status"] == "revising"
        assert review_rows[0]["result"]["resumed"] is True
        assert driver.released == [(revised["session_id"], "review approve")]
    finally:
        core.close()


def test_review_request_changes_needs_a_worker_driver(tmp_path):
    store = AgentStore.open(tmp_path / "no-driver.db")
    core = SuperAgent(store, model_client=ScriptedModel([]))
    thread = store.ensure_thread("console", "main")
    work = store.create_work(thread_id=thread["id"], title="没有执行器")
    session = store.start_session(work["id"])
    asyncio.run(
        core.worker_submit(
            session["id"],
            branch="fix/x",
            head_sha="sha-1",
            changed_files=["src/a.py"],
            verification={"state": "passed"},
            summary="done",
        )
    )
    try:
        with pytest.raises(RuntimeError, match="worker_driver_not_configured"):
            asyncio.run(
                core.review(work["code"], "request_changes", actor="reviewer", note="再改")
            )
        # Nothing moved: the submission still waits for a person.
        pending = store.pending_submission_for_work(work["id"])
        assert pending is not None and pending["status"] == "pending"
        assert store.get_work(work["id"])["status"] == "review"
        assert store.list_decisions(work_id=work["id"])[-1]["action"] == "worker_submit"
    finally:
        core.close()


def test_agent_store_opens_in_wal_mode(tmp_path):
    store = AgentStore.open(tmp_path / "wal.db")
    try:
        mode = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
    finally:
        store.close()


def test_agent_store_refuses_a_database_from_another_release(tmp_path):
    import sqlite3

    path = tmp_path / "older.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE agent_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
        "INSERT INTO agent_meta (key, value) VALUES ('schema_version', '1');"
    )
    conn.commit()
    conn.close()
    with pytest.raises(RuntimeError, match="from another release"):
        AgentStore.open(path)
    fresh = AgentStore.open(tmp_path / "fresh.db")
    fresh.close()
    reopened = AgentStore.open(tmp_path / "fresh.db")
    reopened.close()
