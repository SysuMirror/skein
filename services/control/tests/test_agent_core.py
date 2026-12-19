"""Offline end-to-end tests for the new Super Agent core vertical slice."""

from __future__ import annotations

import asyncio
import json

import pytest

from skein.agent import AgentStore, SuperAgent
from skein.agent import context as core_context
from skein.agent.local_driver import LocalWorktreeWorkerDriver
from skein.agent.store import ConflictError
from skein.agent.worker import WorkerDriver
from skein.llm import ChatResult, ModelError


class ScriptedModel:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = 0
        self.requests = []

    async def complete(self, model, messages):
        self.calls += 1
        self.requests.append(messages)
        item = self.outputs.pop(0) if self.outputs else {"replies": [], "actions": []}
        if isinstance(item, Exception):
            raise item
        if isinstance(item, str):
            return ChatResult(item, 10, 5)
        return ChatResult(json.dumps(item, ensure_ascii=False), 10, 5)


class FunctionModel:
    def __init__(self, handler):
        self.handler = handler
        self.requests = []

    async def complete(self, model, messages):
        self.requests.append(messages)
        payload = self.handler(messages)
        if isinstance(payload, Exception):
            raise payload
        return ChatResult(json.dumps(payload, ensure_ascii=False), 12, 6)


def _context(messages):
    text = messages[-1]["content"]
    return json.loads(text.split("\n", 1)[1])


class PlanFirstWorker(WorkerDriver):
    """Offline worker: plans first when asked, otherwise submits immediately."""

    def __init__(self):
        self.core: SuperAgent | None = None
        self.started = []
        self.resumed = []
        self.steered = []
        self.released = []
        self.submitted = []

    async def start(self, session, work):
        self.started.append((session.id, work.code, work.plan_first))
        if work.plan_first:
            await self.core.worker_report(  # type: ignore[union-attr]
                session.id,
                kind="plan",
                summary="Implementation plan ready",
                proposal={
                    "analysis": "The feature spans two modules.",
                    "steps": ["Add API", "Add UI"],
                    "files": ["src/api.py", "src/ui.py"],
                    "verification": "pytest -q",
                },
            )
        else:
            submission = await self.core.worker_submit(  # type: ignore[union-attr]
                session.id,
                branch=f"fix/{work.code}",
                head_sha="sha-initial",
                changed_files=["src/api.py"],
                verification={"state": "passed", "command": "pytest -q", "exit_code": 0},
                summary="Implemented without a plan gate",
            )
            self.submitted.append(submission["id"])

    async def resume(self, session, work, report, decision, note):
        self.resumed.append((session.id, report.id, decision, note, work.code))
        if decision == "request_changes":
            await self.core.worker_report(  # type: ignore[union-attr]
                session.id,
                kind="plan",
                summary="Revised implementation plan",
                proposal={
                    "analysis": "Added the missing test and rollback steps.",
                    "steps": ["Add API", "Add tests", "Add rollback"],
                    "verification": "pytest -q",
                },
            )
            return
        submission = await self.core.worker_submit(  # type: ignore[union-attr]
            session.id,
            branch=f"fix/{work.code}",
            head_sha="sha-approved",
            changed_files=["src/api.py", "src/ui.py"],
            verification={"state": "passed", "command": "pytest -q", "exit_code": 0},
            summary="Implemented the approved plan",
        )
        self.submitted.append(submission["id"])

    async def steer(self, session, work, text):
        self.steered.append((session.id, text))

    async def release(self, session, work, reason):
        self.released.append((session.id, reason))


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
    ctx = _context(messages)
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
        ctx = _context(messages)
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

    reply = asyncio.run(core.chat("帮我做一个需要先分析再实施的复杂功能"))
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

    turns = asyncio.run(core.run_until_idle())
    assert len(turns) == 1 and turns[0]["ok"] is True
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
        ctx = _context(messages)
        replies = [
            {"event": event["id"], "text": "已建工单等待方案。"}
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
    asyncio.run(core.chat("先做个方案"))
    # The plan event is processed with no Router action, leaving it for a person.
    asyncio.run(core.run_until_idle())
    work = core.store.list_works(limit=5)[0]
    report = core.store.list_open_reports(limit=5)[0]
    assert work["status"] == "waiting" and report["status"] == "open"

    decided = asyncio.run(
        core.decide_report(report["id"], "approve", actor="client", note="按此执行")
    )
    assert decided["report"]["status"] == "approved"
    assert decided["work_status"] == "review"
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
        ctx = _context(messages)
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
    asyncio.run(core.chat("这个方案先看看"))
    asyncio.run(core.run_until_idle())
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
            ctx = _context(messages)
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
        asyncio.run(core.chat("升级 API"))
        turns = asyncio.run(core.run_until_idle())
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
            ctx = _context(messages)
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
            text="找一下 API 工单和之前约定",
            external_id="tools-1",
            thread_key="main",
        )
        seen = {"calls": 0, "tool_text": ""}

        def handler(messages):
            seen["calls"] += 1
            if seen["calls"] == 1:
                ctx = _context(messages)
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
                        "text": "找到 API 升级工单，并记起 v2 偏好。",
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
        assert core.store.reply_for_event(event["id"]) == "找到 API 升级工单，并记起 v2 偏好。"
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
        ctx = _context(messages)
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
        ctx = _context(messages)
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
        asyncio.run(core.chat("做这个复杂功能"))
        asyncio.run(core.run_until_idle())
        first = core.store.list_open_reports(limit=5)[0]
        work = core.store.list_works(limit=5)[0]
        session = core.store.live_session_for_work(work["id"])

        revised = asyncio.run(
            core.decide_report(
                first["id"], "request_changes", actor="client", note="补上测试和回滚步骤"
            )
        )
        assert revised["report"]["status"] == "revising"
        # The fake worker reports the revised plan immediately, so it is already waiting.
        assert revised["work_status"] == "waiting"
        assert revised["session_status"] == "waiting"
        assert driver.resumed[-1][2] == "request_changes"
        assert core.store.pending_event_count() == 1

        # The revised plan arrives as a new open report and waits again.
        asyncio.run(core.run_until_idle())
        open_reports = core.store.list_open_reports(limit=5)
        assert len(open_reports) == 1
        second = open_reports[0]
        assert second["id"] != first["id"]
        assert second["kind"] == "plan"
        assert core.store.get_work(work["id"])["status"] == "waiting"
        assert core.store.get_session(session["id"])["status"] == "waiting"

        approved = asyncio.run(
            core.decide_report(second["id"], "approve", actor="client", note="可以实施")
        )
        assert approved["work_status"] == "review"
        assert driver.resumed[-1][2] == "approve"
        reviewed = asyncio.run(
            core.review(work["code"], "approve", actor="reviewer", note="通过")
        )
        assert reviewed["work_status"] == "done"
    finally:
        core.close()


def test_local_worktree_driver_runs_plan_then_implementation(tmp_path):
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
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo,
        worktree_root=tmp_path / "worktrees",
        agent_command=[sys.executable, "-u", str(agent), "{prompt}"],
        verify_command=f'"{sys.executable}" "{verify}"',
    )

    def handler(messages):
        ctx = _context(messages)
        replies = []
        actions = []
        for event in ctx["events"]:
            if event["type"] == "message":
                replies.append({"event": event["id"], "text": "先出方案。"})
                actions.append(
                    {
                        "type": "create_work",
                        "event": event["id"],
                        "title": "Add greeting",
                        "plan_first": True,
                        "dispatch": True,
                    }
                )
        return {"replies": replies, "actions": actions}

    store = AgentStore.open(tmp_path / "driver.db")
    core = SuperAgent(store, model_client=FunctionModel(handler), driver=driver)
    try:
        asyncio.run(core.chat("add a greeting"))
        asyncio.run(core.run_until_idle())
        report = core.store.list_open_reports(limit=5)[0]
        work = core.store.list_works(limit=5)[0]
        assert report["kind"] == "plan"

        approved = asyncio.run(
            core.decide_report(report["id"], "approve", actor="client", note="go")
        )
        assert approved["work_status"] == "review"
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
    finally:
        core.close()
