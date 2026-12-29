"""Core loop, work lifecycle, human gates, memory, sessions and proactive feedback (offline)."""

from __future__ import annotations

import asyncio
import contextlib
import time

import pytest
from agent_helpers import (
    CrashingWorker,
    FunctionModel,
    GatedWorker,
    PlanFirstWorker,
    ScriptedModel,
    SteeringWorker,
    context_of,
    run,
)

from skein.agent import AgentStore, SuperAgent, models
from skein.agent.store import ConflictError


@contextlib.contextmanager
def make_core(tmp_path, *, model=None, driver=None, **kwargs):
    store = AgentStore.open(tmp_path / "core.db")
    driver = driver if driver is not None else PlanFirstWorker()
    core = SuperAgent(
        store,
        model_client=model or ScriptedModel([]),
        driver=driver,
        pulse_interval_s=0,
        **kwargs,
    )
    driver.core = core
    try:
        yield core, store, driver
    finally:
        with contextlib.suppress(Exception):
            core.close()


def make_thread_session(core, title="Work"):
    thread = core.create_thread(title="Console", actor="u1")
    session = core.create_project_session(title=title, goal="goal", actor="u1", thread_id=thread["id"])
    return thread, session


def make_work(core, session, thread, **kwargs):
    defaults = {
        "session_id": session["id"],
        "thread_id": thread["id"],
        "title": "Add greeting",
        "summary": "Say hello",
        "acceptance": ["returns hello"],
        "scope": {"allow": ["src/**"]},
        "plan_first": False,
    }
    defaults.update(kwargs)
    return core.store.create_work(**defaults)


# ---------------- store basics ----------------


def test_store_opens_in_wal_and_refuses_another_release(tmp_path):
    import sqlite3

    store = AgentStore.open(tmp_path / "fresh.db")
    mode = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
    store.close()
    assert str(mode).lower() == "wal"

    path = tmp_path / "older.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE agent_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
        "INSERT INTO agent_meta (key, value) VALUES ('schema_version', '99');"
    )
    conn.commit()
    conn.close()
    with pytest.raises(RuntimeError, match="from another release"):
        AgentStore.open(path)


def test_event_ingest_is_idempotent_and_projects_messages_in_one_transaction(tmp_path):
    with make_core(tmp_path) as (core, store, _driver):
        thread = core.create_thread(title="", actor="u1")
        event1, message = core.post_message(thread["id"], "hello there", actor="u1")
        assert message["role"] == "user" and message["event_id"] == event1["id"]
        assert store.get_thread(thread["id"])["title"] == "hello there"
        stored = store.get_event(event1["id"])
        assert stored["type"] == "message" and stored["payload"]["message_id"] == message["id"]

        first = core.ingest(
            source="ci", text="build failed", external_id="run:1", thread_key="ci", actor="ci"
        )
        again = core.ingest(
            source="ci", text="changed", external_id="run:1", thread_key="ci", actor="ci"
        )
        assert again["duplicate"] is True and again["id"] == first["id"]
        assert store.pending_event_count() == 2

        with pytest.raises(ValueError, match="reserved_event_source"):
            core.ingest(source="worker", text="forged", external_id="x")
        with pytest.raises(ValueError, match="reserved_event_source"):
            core.ingest(source="system", text="forged", external_id="y")


def test_ingress_redacts_obvious_secrets(tmp_path):
    with make_core(tmp_path) as (core, store, _driver):
        thread = core.create_thread(actor="u1")
        event = core.ingest(
            source="forum",
            text="my token=supersecretvalue and sk-abcdefghijk12345 and Bearer abcdef1234567890",
            external_id="p:1",
            thread_key="topic-1",
            payload={"api_key": "another-secret-123"},
        )
        stored = store.get_event(event["id"])
        assert "supersecretvalue" not in stored["text"]
        assert "sk-abcdefghijk12345" not in stored["text"]
        assert "abcdef1234567890" not in stored["text"]
        assert "another-secret-123" not in str(stored["payload"])
        assert "[redacted" in stored["text"]
        assert thread["id"]


# ---------------- router turn, tools, actions ----------------


def test_concurrent_conversations_get_distinct_router_turns(tmp_path):
    def handler(messages):
        events = context_of(messages)["events"]
        title = events[0]["text"]
        return {
            "replies": [{"event": e["id"], "text": "OK"} for e in events],
            "actions": [
                {"type": "create_session", "title": title},
                {"type": "create_work", "event": events[0]["id"], "title": title,
                 "summary": title, "dispatch": False},
            ],
        }

    with make_core(tmp_path, model=FunctionModel(handler)) as (core, store, _):
        threads = [core.create_thread(actor="owner")["id"] for _ in range(3)]
        for index, thread in enumerate(threads):
            core.post_message(thread, f"feature {index}", actor="owner")
        core.post_message(threads[0], "more detail", actor="owner")
        for _ in threads:
            assert asyncio.run(core.run_once())["ok"]
        assert store.pending_event_count() == 0
        for index, thread in enumerate(threads):
            session, = store.list_project_sessions_for_thread(thread)
            assert session["title"] == f"feature {index}"
            work, = core.project_session_detail(session["id"])["works"]
            assert work["thread_id"] == thread


def test_router_replies_and_tool_round_create_session_and_work(tmp_path):
    calls = {"n": 0}

    def handler(messages):
        calls["n"] += 1
        ctx = context_of(messages)
        if calls["n"] == 1:
            return {"replies": [], "actions": [{"type": "search", "query": "login"}]}
        event_id = ctx["events"][0]["id"]
        return {
            "replies": [{"event": event_id, "text": "已创建项目会话并安排员工。"}],
            "actions": [
                {"type": "create_session", "title": "Project X", "goal": "fix login"},
                {
                    "type": "create_work",
                    "event": event_id,
                    "title": "Fix login bug",
                    "summary": "button off screen",
                    "acceptance": ["visible"],
                    "scope": {"allow": ["src/**"]},
                    "plan_first": True,
                    "dispatch": True,
                },
            ],
        }

    model = FunctionModel(handler)
    with make_core(tmp_path, model=model) as (core, store, driver):
        thread = core.create_thread(actor="u1")
        core.post_message(thread["id"], "帮我改一下项目 X 的登录 bug", actor="u1")
        turn = asyncio.run(core.run_once())
        asyncio.run(core.wait_workers())
        assert turn["ok"] is True and turn["read_rounds"] == 1
        session = store.list_project_sessions()[0]
        assert session["code"].startswith("S-")
        assert store.list_project_sessions_for_thread(thread["id"])[0]["id"] == session["id"]
        works = store.list_works()
        assert len(works) == 1 and works[0]["plan_first"] is True
        assert works[0]["session_id"] == session["id"]
        assert driver.started and driver.started[0][1] == works[0]["code"]
        # Worker reported a plan -> waiting; Router reply landed in the thread.
        assert store.get_work(works[0]["id"])["status"] == "waiting"
        messages = store.thread_messages(thread["id"])
        assert [m["role"] for m in messages] == ["user", "assistant"]
        actions = [d["action"] for d in store.list_decisions()]
        assert "create_session" in actions and "create_work" in actions and "reply" in actions
        assert "search" in actions


def test_router_repairs_prose_and_retries_empty_reply(tmp_path):
    outputs = [
        "",  # empty reply -> retried once
        "Here you go: {\"replies\": [], \"actions\": []} trailing",  # prose -> repair call
        {"replies": [], "actions": []},
        {"replies": [], "actions": []},
    ]

    class Model:
        def __init__(self):
            self.calls = 0

        async def complete(self, model, messages):
            from skein.llm import ChatResult

            self.calls += 1
            item = outputs.pop(0)
            import json

            return ChatResult(item if isinstance(item, str) else json.dumps(item), 10, 5)

    with make_core(tmp_path, model=Model()) as (core, _store, _driver):
        thread = core.create_thread(actor="u1")
        core.post_message(thread["id"], "hi", actor="u1")
        turn = asyncio.run(core.run_once())
        assert turn["ok"] is False and "unanswered_client_message" in turn["error"]


def test_router_failure_backoff_fails_permanently_then_retry(tmp_path):
    ScriptedModel([RuntimeError("gateway down")] * 5)

    class FailingModel:
        def __init__(self):
            self.calls = 0

        async def complete(self, model, messages):
            self.calls += 1
            raise RuntimeError("gateway down")

    with make_core(tmp_path, model=FailingModel()) as (core, store, _driver):
        thread = core.create_thread(actor="u1")
        event, _ = core.post_message(thread["id"], "please help", actor="u1")
        for _ in range(5):
            store._conn.execute("UPDATE events SET available_at = 0")
            turn = asyncio.run(core.run_once())
            assert turn["ok"] is False
        failed = store.get_event(event["id"])
        assert failed["status"] == "failed" and failed["attempts"] == 5
        decisions = [d["action"] for d in store.list_decisions()]
        assert "event_failed" in decisions
        notices = [e for e in store.recent_events(limit=10) if e["type"] == "notice"]
        assert len(notices) == 1 and notices[0]["status"] == "pending"
        # The notice event itself is in the thread as a system message.
        roles = [m["role"] for m in store.thread_messages(thread["id"])]
        assert "system" in roles
        # Retry resets attempts and supersedes the pending failure notice.
        retried = store.retry_event(event["id"], actor="op")
        assert retried["status"] == "pending" and retried["attempts"] == 0
        assert store.get_event(notices[0]["id"])["status"] == "ignored"
        assert "event_retried" in [d["action"] for d in store.list_decisions()]


# ---------------- plan-first and review gates ----------------


def test_plan_first_lifecycle_approve_implement_review_approve(tmp_path):
    with make_core(tmp_path) as (core, store, driver):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, plan_first=True)
        dispatched = run(core, core.dispatch_work(work["code"], actor="u1"))
        assert dispatched["work_status"] == "active" and dispatched["session_id"]
        assert store.get_work(work["id"])["status"] == "waiting"
        report = store.list_open_reports()[0]
        assert report["kind"] == "plan"
        decided = run(core, core.decide_report(report["id"], "approve", actor="u1", note="go"))
        assert decided["resumed"] is True
        assert store.get_work(work["id"])["status"] == "review"
        submission = store.latest_submission_for_work(work["id"])
        assert submission["status"] == "pending"
        assert submission["scope_check"]["state"] == "passed"
        assert submission["base_sha"] == "base-sha"
        reviewed = run(core, core.review(work["code"], "approve", actor="u1", note="lgtm"))
        assert reviewed["work_status"] == "done"
        assert store.get_work(work["id"])["status"] == "done"
        assert store.live_session_for_work(work["id"]) is None
        assert driver.released and driver.released[-1][1] == "review approve"
        assert store.list_subscriptions(dispatched["session_id"])[0]["status"] == "released"


def test_plan_request_changes_and_plan_reject(tmp_path):
    with make_core(tmp_path) as (core, store, driver):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, plan_first=True)
        run(core, core.dispatch_work(work["code"], actor="u1"))
        plan = store.list_open_reports()[0]
        revised = run(
            core, core.decide_report(plan["id"], "request_changes", actor="u1", note="add tests")
        )
        assert revised["resumed"] is True
        assert store.get_work(work["id"])["status"] == "waiting"
        reports = store.list_reports_for_work(work["id"])
        assert len(reports) == 2 and any(r["summary"].startswith("Revised") for r in reports)
        assert driver.resumed[-1][2] == "request_changes"
        # Rejecting the revised plan cancels the work and releases the session.
        plan2 = store.list_open_reports()[0]
        rejected = run(core, core.decide_report(plan2["id"], "reject", actor="u1", note="no"))
        assert rejected["work_status"] == "cancelled"
        assert store.get_work(work["id"])["status"] == "cancelled"


def test_submission_request_changes_steers_same_worker_then_approve(tmp_path):
    driver = SteeringWorker()
    with make_core(tmp_path, driver=driver) as (core, store, _driver):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, plan_first=False)
        run(core, core.dispatch_work(work["code"], actor="u1"))
        first = store.latest_submission_for_work(work["id"])
        assert first["status"] == "pending"
        revised = run(
            core,
            core.review(work["code"], "request_changes", actor="u1", note="please add tests"),
        )
        assert revised["resumed"] is True and revised["work_status"] == "active"
        assert store.get_work(work["id"])["status"] == "review"
        latest = store.latest_submission_for_work(work["id"])
        assert latest["id"] != first["id"] and latest["status"] == "pending"
        assert store.get_submission(first["id"])["status"] == "revising"
        assert driver.steered and driver.steered[0][1] == "please add tests"
        # The same correction is visible in the originating chat and in the
        # Router's history when it announces the revised delivery.
        notices = [
            m for m in store.model_history(thread["id"])
            if m["role"] == "system" and "please add tests" in m["content"]
        ]
        assert len(notices) == 1
        assert work["code"] in notices[0]["content"]
        assert first["head_sha"][:8] in notices[0]["content"]
        versions = [
            e["payload"] for e in store.events_for_work(work["id"])
            if e["type"] == models.EVENT_SUBMISSION
        ]
        assert "latest_update" not in versions[0]
        assert versions[-1]["latest_update"] == "please add tests"
        assert store.resolve_submission(
            first["id"], status="revising", actor="u1", note="stale review",
        ) is None
        assert all("stale review" not in m["content"] for m in store.thread_messages(thread["id"]))
        # Only one live session: the same worker session continued on the same branch.
        sessions = store.list_sessions(work_id=work["id"])
        assert len(sessions) == 1
        assert latest["session_id"] == first["session_id"]


@pytest.mark.parametrize("decision", ["approve", "reject", "request_changes"])
def test_review_without_delivery_respects_the_selected_submission(tmp_path, decision):
    with make_core(tmp_path, driver=SteeringWorker()) as (core, store, driver):
        thread, session = make_thread_session(core)
        left = make_work(core, session, thread, title="First")
        right = make_work(core, session, thread, title="Second")
        for work in (left, right):
            run(core, core.dispatch_work(work["code"], actor="u1"))
        first, second = (store.pending_submission_for_work(w["id"]) for w in (left, right))
        # Different work items can share a commit. A stale browser draft must
        # never become a verdict on the newly selected item, even without a sandbox.
        assert first["head_sha"] == second["head_sha"]
        for version in (
            {"submission_id": first["id"], "head_sha": first["head_sha"]},
            {"submission_id": second["id"], "head_sha": "previous"},
        ):
            with pytest.raises(ConflictError, match="delivery_stale"):
                run(core, core.review(right["code"], decision, actor="u1", note="old draft", **version))
        assert not driver.steered
        assert store.pending_submission_for_work(left["id"])["id"] == first["id"]
        assert store.pending_submission_for_work(right["id"])["id"] == second["id"]
        run(core, core.review(
            right["code"], decision, actor="u1", note="current draft",
            submission_id=second["id"], head_sha=second["head_sha"],
        ))
        assert store.get_submission(second["id"])["status"] != "pending"
        assert store.pending_submission_for_work(left["id"])["id"] == first["id"]


def test_review_gate_blocks_failed_verification_and_scope_violation_unless_overridden(tmp_path):
    driver = PlanFirstWorker()
    with make_core(tmp_path, driver=driver) as (core, store, _driver):
        thread, session = make_thread_session(core)
        work = make_work(
            core, session, thread, plan_first=False, scope={"allow": ["src/**"]}
        )
        run(core, core.dispatch_work(work["code"], actor="u1"))
        driver.revise_on_steer = False
        # Force a pending submission with a failed verification and an out-of-scope file.
        sub = store.pending_submission_for_work(work["id"])
        store._conn.execute(
            "UPDATE submissions SET verification = ?, scope_check = ?, changed_files = ? WHERE id = ?",
            (
                '{"state":"failed","command":"pytest","exit_code":1,"log_tail":"boom"}',
                '{"state":"violated","violations":["README.md"]}',
                '["README.md"]',
                sub["id"],
            ),
        )
        with pytest.raises(ConflictError, match="gate_blocked"):
            run(core, core.review(work["code"], "approve", actor="u1"))
        with pytest.raises(ValueError, match="note is required for override"):
            run(core, core.review(work["code"], "approve", actor="u1", override=True))
        approved = run(
            core, core.review(work["code"], "approve", actor="u1", note="known risk", override=True)
        )
        assert approved["work_status"] == "done"
        assert approved["submission"]["review_override"] is True
        actions = [d["action"] for d in store.list_decisions(work_id=work["id"])]
        assert "gate_overrides" in actions


def test_verification_rerun_is_stored_and_used_by_the_gate(tmp_path):
    driver = PlanFirstWorker(verify_result={"state": "failed", "command": "pytest", "exit_code": 2, "log_tail": "x"})
    with make_core(tmp_path, driver=driver) as (core, store, _driver):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, plan_first=False)
        run(core, core.dispatch_work(work["code"], actor="u1"))
        # Original verification passed in the fixture submission; rerun now fails -> gate blocks.
        rerun = run(core, core.verify_submission(work["code"], actor="reviewer"))
        assert rerun["verification"]["rerun"]["state"] == "failed"
        assert rerun["verification"]["rerun"]["actor"] == "reviewer"
        assert rerun["verification"]["state"] == "passed"  # original kept
        with pytest.raises(ConflictError, match="gate_blocked"):
            run(core, core.review(work["code"], "approve", actor="u1"))
        assert "verify" in [d["action"] for d in store.list_decisions(work_id=work["id"])]


def test_verify_without_driver_method_is_refused(tmp_path):
    class NoVerifyDriver(PlanFirstWorker):
        verify = None  # type: ignore[assignment]

    driver = NoVerifyDriver()
    with make_core(tmp_path, driver=driver) as (core, _store, _driver):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, plan_first=False)
        run(core, core.dispatch_work(work["code"], actor="u1"))
        with pytest.raises(Exception) as info:
            run(core, core.verify_submission(work["code"], actor="u1"))
        assert "worker_verify_not_supported" in str(info.value)


# ---------------- queue, inbox, concurrency, direct-through ----------------


def test_concurrency_limit_queues_and_promotes_fifo(tmp_path):
    class SlowStarter(PlanFirstWorker):
        def __init__(self):
            super().__init__()
            self.gate = asyncio.Event()
            self.entered = asyncio.Event()

        async def start(self, session, work):
            self.entered.set()
            await self.gate.wait()
            await super().start(session, work)

    driver = SlowStarter()
    with make_core(tmp_path, driver=driver, max_concurrent=1) as (core, store, _driver):
        thread, session = make_thread_session(core)
        w1 = make_work(core, session, thread, title="one", plan_first=True)
        w2 = make_work(core, session, thread, title="two", plan_first=True)

        async def scenario():
            first = await core.dispatch_work(w1["code"], actor="u1")
            await asyncio.wait_for(driver.entered.wait(), timeout=1)
            second = await core.dispatch_work(w2["code"], actor="u1")
            state = core.state()
            driver.gate.set()
            await core.wait_workers()
            return first, second, state

        first, second, state = asyncio.run(scenario())
        assert first["work_status"] == "active"
        assert second["work_status"] == "queued" and second["session_id"] == ""
        assert state["queued_works"] == 1
        # After the first run finished (plan waiting), the queued work was promoted and started.
        assert store.get_work(w2["id"])["status"] == "waiting"
        assert store.count_queued_works() == 0
        assert any(d["action"] == "work_promoted" for d in store.list_decisions())


def test_mid_run_corrections_defer_review_and_reach_same_worker_in_order(tmp_path):
    driver = GatedWorker()
    driver.revise_on_steer = True
    driver.stall_timeout_s = 180

    async def scenario(core, store):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread)
        await core.dispatch_work(work["code"], actor="u1")
        await asyncio.wait_for(driver.entered.wait(), timeout=1)
        assert core.pulse_once(now=time.time() + 25) == []
        await core.steer_worker(work["code"], "sort by votes", actor="u1")
        core.post_message(thread["id"], "show abstentions", actor="u1")
        inspect = {"type": "inspect", "id": work["code"]}
        receipt = core.read_tool(inspect)["followups"]
        assert receipt["pending"] == 2 and receipt["latest"] == "show abstentions"
        driver.gate.set()
        await core.wait_workers()
        submission, = store.list_submissions_for_work(work["id"])
        assert submission["head_sha"] == "sha-revised"
        (sid, updates), = driver.steered
        assert sid == submission["session_id"] == driver.started[0][0]
        assert updates.index("sort by votes") < updates.index("show abstentions")
        receipt = core.read_tool(inspect)["followups"]
        assert receipt["pending"] == 0 and receipt["total"] == 2 and receipt["delivered_at"]
        actions = [d["action"] for d in store.list_decisions(work_id=work["id"])]
        assert "submission_deferred" in actions and "followups_dispatched" in actions
        assert actions.count("worker_submit") == 1

    with make_core(tmp_path, driver=driver, waiting_remind_after_s=15) as (core, store, _):
        asyncio.run(scenario(core, store))


def test_correction_during_review_blocks_approval_until_revision(tmp_path):
    driver = SteeringWorker()
    with make_core(tmp_path, driver=driver) as (core, store, _):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread)
        run(core, core.dispatch_work(work["code"], actor="u1"))
        run(core, core.steer_worker(work["code"], "keep details", actor="u1"))
        todo, = core.todos()["todos"]
        assert todo["blocked"] and todo["pending_followups"] == 1
        with pytest.raises(ConflictError, match="gate_blocked"):
            run(core, core.review(work["code"], "approve", actor="u1"))
        run(core, core.review(work["code"], "request_changes", actor="u1", note="revise"))
        assert "keep details" in driver.steered[0][1]
        assert store.followups_for_work(work["id"])["pending"] == 0
        run(core, core.review(work["code"], "approve", actor="u1"))


def test_router_prevents_duplicate_assignment_to_exact_files(tmp_path):
    with make_core(tmp_path) as (core, store, _):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, plan_first=True, scope={"allow": ["a", "b"]})
        run(core, core.dispatch_work(work["code"], actor="u1"))
        event, _ = core.post_message(thread["id"], "amend task", actor="u1", to_router=True)
        action = {"type": "create_work", "title": "Duplicate", "scope": {"allow": ["b", "a"]}}
        result = run(core, core.apply_router_action(action, [event], turn_id="turn"))
        assert "same_files_in_progress" in result["error"] and work["code"] in result["error"]
        assert len(store.list_works()) == 1
        action["parallel"] = True
        assert run(core, core.apply_router_action(action, [event], turn_id="turn"))["ok"]


def test_steer_queues_in_inbox_and_is_delivered_at_next_run(tmp_path):
    driver = GatedWorker()

    async def scenario(core, store, thread, session):
        work = make_work(core, session, thread, plan_first=True)
        await core.dispatch_work(work["code"], actor="u1")
        await asyncio.wait_for(driver.entered.wait(), timeout=1)
        steer = await core.steer_worker(work["code"], "also update the docs", actor="u1")
        assert steer["queued"] is True and steer["session_id"]
        inbox = store.pending_inbox(steer["session_id"])
        assert len(inbox) == 1 and inbox[0]["text"] == "also update the docs"
        driver.gate.set()
        await core.wait_workers()
        report = store.list_open_reports()[0]
        decided = await core.decide_report(report["id"], "approve", actor="u1", note="ok")
        await core.wait_workers()
        return decided, steer

    with make_core(tmp_path, driver=driver) as (core, store, _driver):
        thread, session = make_thread_session(core)
        decided, steer = asyncio.run(scenario(core, store, thread, session))
        assert decided["resumed"] is True
        assert driver.resumed and "also update the docs" in driver.resumed[-1][3]
        assert store.pending_inbox(steer["session_id"]) == []


def test_direct_through_requires_subscription_and_to_router_bypasses(tmp_path):
    driver = PlanFirstWorker()
    with make_core(tmp_path, driver=driver) as (core, store, _driver):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, plan_first=True)
        run(core, core.dispatch_work(work["code"], actor="u1"))
        worker_session = store.live_session_for_work(work["id"])
        # Subscribed thread (dispatch subscribes the origin thread).
        detail = core.get_thread_detail(thread["id"])
        assert [item["id"] for item in detail["works"]] == [work["id"]]
        assert detail["works"][0]["runs"][0]["id"] == worker_session["id"]
        other = core.create_thread(title="Other", actor="u1")
        store.attach_thread(session["id"], other["id"])
        assert not core.get_thread_detail(other["id"])["works"]
        store.subscribe(other["id"], worker_session["id"])
        assert core.get_thread_detail(other["id"])["works"] == detail["works"]
        store.release_subscription(worker_session["id"], other["id"])
        assert not core.get_thread_detail(other["id"])["works"]
        assert detail["subscriptions"] == [
            {
                "id": detail["subscriptions"][0]["id"],
                "session_id": worker_session["id"],
                "work_id": work["id"],
                "work_code": work["code"],
                "session_status": worker_session["status"],
            }
        ]
        event, _ = core.post_message(thread["id"], "change direction please", actor="u1")
        stored = store.get_event(event["id"])
        assert stored["status"] == "done"
        inbox = store.pending_inbox(worker_session["id"])
        assert len(inbox) == 1 and inbox[0]["kind"] == "direct"
        assert "direct_through" in [d["action"] for d in store.list_decisions()]
        # Explicit to_router message always goes to the Router instead.
        routed, _ = core.post_message(thread["id"], "router, what is the status?", actor="u1", to_router=True)
        assert store.get_event(routed["id"])["status"] == "pending"
        assert len(store.pending_inbox(worker_session["id"])) == 1


# ---------------- failure, cancel, recovery ----------------


def test_worker_failure_returns_work_to_open_and_reports_event(tmp_path):
    driver = CrashingWorker()
    with make_core(tmp_path, driver=driver) as (core, store, _driver):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, plan_first=False)
        run(core, core.dispatch_work(work["code"], actor="u1"))
        assert store.get_work(work["id"])["status"] == "open"
        failed_events = [e for e in store.recent_events(limit=10) if e["type"] == "worker_failed"]
        assert len(failed_events) == 1 and failed_events[0]["payload"]["failed"] == 1
        assert "worker_failed" in [d["action"] for d in store.list_decisions(work_id=work["id"])]


def test_cancel_work_stops_run_clears_inbox_and_does_not_count_failure(tmp_path):
    driver = GatedWorker()

    async def scenario(core, store, thread, session):
        work = make_work(core, session, thread, plan_first=True)
        await core.dispatch_work(work["code"], actor="u1")
        await asyncio.wait_for(driver.entered.wait(), timeout=1)
        await core.steer_worker(work["code"], "queued text", actor="u1")
        cancelled = await core.cancel_work(work["code"], actor="u1", note="stop")
        return cancelled, store.list_sessions(work_id=work["id"])

    with make_core(tmp_path, driver=driver) as (core, store, _driver):
        thread, session = make_thread_session(core)
        cancelled, sessions = asyncio.run(scenario(core, store, thread, session))
        assert cancelled["work_status"] == "cancelled"
        assert store.get_work(cancelled["work_id"])["status"] == "cancelled"
        assert sessions[0]["status"] == "released"
        assert not [e for e in store.recent_events(limit=10) if e["type"] == "worker_failed"]
        assert "inbox_dropped" in [d["action"] for d in store.list_decisions()]


def test_recover_requeues_events_and_reports_lost_sessions(tmp_path):
    with make_core(tmp_path) as (core, store, driver):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, plan_first=False)
        started = store.start_session(work["id"])
        # Simulate a crash mid-turn and a session that was running.
        core.post_message(thread["id"], "hi", actor="u1")
        claimed = store.claim_events(limit=8, model="m")
        assert claimed is not None
        recovered = asyncio.run(core.recover())
        assert recovered["events"] == 1 and recovered["sessions"] == 1
        assert store.get_work(work["id"])["status"] == "open"
        assert store.get_session(started["id"])["status"] == "failed"
        assert "control plane restarted" in driver.released[-1][1]


# ---------------- project sessions and memory ----------------


def test_conversation_project_session_many_to_many(tmp_path):
    with make_core(tmp_path) as (core, store, _driver):
        thread_a = core.create_thread(title="A", actor="u1")
        thread_b = core.create_thread(title="B", actor="u1")
        s1 = core.create_project_session(title="Project 1", goal="one", actor="u1", thread_id=thread_a["id"])
        s2 = core.create_project_session(title="Project 2", goal="two", actor="u1", thread_id=thread_a["id"])
        core.attach_thread(s1["code"], thread_b["id"], actor="u1")
        assert {s["code"] for s in store.list_project_sessions_for_thread(thread_a["id"])} == {
            s1["code"],
            s2["code"],
        }
        assert {s["code"] for s in store.list_project_sessions_for_thread(thread_b["id"])} == {s1["code"]}
        detail = core.get_thread_detail(thread_a["id"])
        assert len(detail["sessions"]) == 2
        session_detail = core.project_session_detail(s1["code"])
        assert len(session_detail["threads"]) == 2
        core.detach_thread(s2["code"], thread_a["id"], actor="u1")
        assert [s["code"] for s in store.list_project_sessions_for_thread(thread_a["id"])] == [s1["code"]]
        assert core.list_project_sessions(thread_id=thread_b["id"])[0]["id"] == s1["id"]


def test_work_filing_auto_creates_or_uses_project_session(tmp_path):
    with make_core(tmp_path) as (core, store, _driver):
        first = core.file_work(title="First task", actor="u1", thread_key="solo")
        assert first["session_code"].startswith("S-")
        second = core.file_work(title="Second task", actor="u1", thread_key="solo")
        assert second["session_code"] == first["session_code"]
        assert store.list_works()[0]["session_id"] == first["session_id"]


def test_memory_visibility_dedupe_pinned_update_and_forget(tmp_path):
    with make_core(tmp_path) as (core, store, _driver):
        _thread_a, session_a = make_thread_session(core, title="A")
        _thread_b, session_b = make_thread_session(core, title="B")
        core.remember_memory(content="prefer small diffs", scope="global", actor="u1")
        core.remember_memory(
            content="project A uses pytest", scope="session", scope_id=session_a["code"], actor="u1", pinned=True
        )
        core.remember_memory(
            content="project B uses unittest", scope="session", scope_id=session_b["code"], actor="u1"
        )
        dup = core.remember_memory(
            content="prefer small diffs", scope="global", actor="u1", tags=["style"]
        )
        assert dup["deduplicated"] is True
        assert len(core.list_memories(scope="global")) == 1
        # Visible recall in A: global + A session only.
        mem_a = core.list_memories(scope="session", scope_id=session_a["id"])
        assert [m["content"] for m in mem_a] == ["project A uses pytest"]
        visible_a = store.recall_memories("", visible=[("global", ""), ("session", session_a["id"])])
        assert {m["content"] for m in visible_a} == {"prefer small diffs", "project A uses pytest"}
        assert all(m["content"] != "project B uses unittest" for m in visible_a)
        # Pinned memory sorts first in inline injection.
        first = store.recall_memories("", visible=[("global", ""), ("session", session_a["id"])], limit=2)
        assert first[0]["pinned"] is True
        updated = core.update_memory(mem_a[0]["id"], pinned=False, actor="u1")
        assert updated["pinned"] is False
        core.forget_memory(mem_a[0]["id"], actor="u1")
        assert core.list_memories(scope="session", scope_id=session_a["id"]) == []
        assert "forget" in [d["action"] for d in store.list_decisions()]


def test_router_context_focuses_mentioned_session_and_isolates_memory(tmp_path):
    seen = {}

    def handler(messages):
        ctx = context_of(messages)
        seen["ctx"] = ctx
        event_id = ctx["events"][0]["id"]
        return {"replies": [{"event": event_id, "text": "ok"}], "actions": []}

    with make_core(tmp_path, model=FunctionModel(handler)) as (core, _store, _driver):
        thread_a, session_a = make_thread_session(core, title="Project A")
        thread_b, session_b = make_thread_session(core, title="Project B")
        core.remember_memory(content="A secret rule", scope="session", scope_id=session_a["id"], actor="u1")
        core.remember_memory(content="B secret rule", scope="session", scope_id=session_b["id"], actor="u1")
        core.post_message(thread_a["id"], f"please continue {session_a['code']}", actor="u1")
        asyncio.run(core.run_once())
        ctx = seen["ctx"]
        focus = [s for s in ctx["sessions"] if s["focus"]]
        assert [s["code"] for s in focus] == [session_a["code"]]
        mem_texts = " ".join(m["content"] for m in ctx["memories"])
        assert "A secret rule" in mem_texts and "B secret rule" not in mem_texts
        # A message in B without mentioning A must not see A's session memory.
        core.post_message(thread_b["id"], "hello B", actor="u1")
        asyncio.run(core.run_once())
        mem_texts_b = " ".join(m["content"] for m in seen["ctx"]["memories"])
        assert "B secret rule" in mem_texts_b and "A secret rule" not in mem_texts_b


def test_router_remember_action_supports_session_scope(tmp_path):
    def handler(messages):
        ctx = context_of(messages)
        event_id = ctx["events"][0]["id"]
        return {
            "replies": [{"event": event_id, "text": "记住了"}],
            "actions": [
                {"type": "remember", "content": "ship on fridays", "scope": "session", "session": "S-AAAAAA"}
            ],
        }

    with make_core(tmp_path, model=FunctionModel(handler)) as (core, store, _driver):
        thread, session = make_thread_session(core)
        # rewrite code of the created session to S-AAAAAA for the action
        store._conn.execute("UPDATE project_sessions SET code = 'S-AAAAAA' WHERE id = ?", (session["id"],))
        core.post_message(thread["id"], "remember this", actor="u1")
        turn = asyncio.run(core.run_once())
        assert turn["ok"] is True and turn["actions"][0]["ok"] is True
        memories = core.list_memories(scope="session", scope_id=session["id"])
        assert [m["content"] for m in memories] == ["ship on fridays"]


# ---------------- proactive feedback, todos, budget ----------------


def test_pulse_creates_single_tick_and_todos_track_pending_items(tmp_path):
    model = ScriptedModel(
        [
            {"replies": [], "actions": []},  # processing the tick produces no customer reply
        ]
    )
    with make_core(tmp_path, model=model, waiting_remind_after_s=5, feedback_cooldown_s=60) as (
        core,
        store,
        _driver,
    ):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, plan_first=True)
        run(core, core.dispatch_work(work["code"], actor="u1"))
        # Plan report exists; not due yet.
        assert core.pulse_once() == []
        future = time.time() + 10
        created = core.pulse_once(now=future)
        assert len(created) == 1 and created[0]["type"] == "tick"
        tick = created[0]
        assert tick["thread_id"] == thread["id"]
        assert tick["payload"]["items"][0]["key"].startswith("report:")
        # A second pulse before cooldown does not create another tick.
        assert core.pulse_once(now=future + 1) == []
        todos = core.todos()
        assert todos["counts"]["reports"] == 1 and todos["counts"]["total"] == 1
        assert todos["todos"][0]["work_code"] == work["code"]
        # Processing the tick uses the Router model; reminder decision recorded.
        turn = asyncio.run(core.run_once())
        assert turn["ok"] is True
        assert "reminder" in [d["action"] for d in store.list_decisions()]


def test_submission_uses_only_the_versioned_review_even_with_legacy_questions(tmp_path):
    with make_core(tmp_path) as (core, store, _):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread)
        run(core, core.dispatch_work(work["code"], actor="u1"))
        event = next(e for e in store.recent_events() if e["type"] == "submission")
        action = {
            "type": "ask_user", "event": event["id"], "question": "Ready?",
            "options": [{"label": "Accept", "recommended": True}, {"label": "Revise"}],
        }
        store.record_decision(
            actor="router", action="ask_user", event_id=event["id"], args=action,
            result={"ok": True, "question_id": "old_review"},
        )
        message, _ = core.post_message(thread["id"], "Another task", actor="u1", to_router=True)
        batch = [message, event]
        result = run(core, core.apply_router_action(action, batch, turn_id="turn"))
        assert result["ok"] and "question_id" not in result
        assert result["submission_id"] == event["payload"]["submission_id"]
        other = run(core, core.apply_router_action(
            {**action, "event": message["id"]}, batch, turn_id="turn",
        ))
        question, = store.list_questions(thread["id"])
        assert question["id"] == other["question_id"]
        with pytest.raises(ValueError, match="question_not_found"):
            core.answer_question("old_review", ["Accept"], actor="u1")
        assert store.pending_submission_for_work(work["id"])["id"] == result["submission_id"]
        assert core.todos()["counts"]["total"] == 2


@pytest.mark.parametrize("clarify", [False, True])
def test_submission_prompt_cannot_swallow_another_project_message(tmp_path, clarify):
    with make_core(tmp_path) as (core, store, driver):
        for project in ("web", "docs"):
            core.register_project(project, project, repository=f"team/{project}", driver=driver)
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, project="web")
        run(core, core.dispatch_work(work["code"], actor="u1"))
        event = next(e for e in store.recent_events() if e["type"] == "submission")
        msg, _ = core.post_message(thread["id"], "File a docs task", actor="u1", to_router=True)
        actions = [
            {"type": "create_work", "event": msg["id"], "project": "docs",
             "title": "Update docs", "dispatch": False},
            {"type": "ask_user", "event": event["id"], "question": "Accept?"},
            {"type": "cancel_work", "event": event["id"], "work": work["code"]},
        ]
        if clarify:
            actions.append({"type": "ask_user", "event": msg["id"], "question": "Which docs?"})
        core.model_client.outputs.append({
            "actions": actions,
            "replies": {msg["id"]: "Created docs task", event["id"]: "Cancelled web"},
        })
        turn = run(core, core.run_once())
        assert turn["ok"] and set(turn["events"]) == {event["id"], msg["id"]}
        assert store.pending_submission_for_work(work["id"]) is not None
        assert {w["project"] for w in store.list_works()} == ({"web"} if clarify else {"web", "docs"})
        assert len(store.list_questions(thread["id"])) == int(clarify)
        assert store.reply_for_event(event["id"]) != "Cancelled web"
        assert (store.reply_for_event(msg["id"]) == "Created docs task") is not clarify


def test_pulse_skips_last_visible_review_notice_but_keeps_new_submissions(tmp_path):
    with make_core(tmp_path, waiting_remind_after_s=5) as (core, store, _):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread)
        run(core, core.dispatch_work(work["code"], actor="u1"))
        event = next(e for e in store.recent_events() if e["type"] == "submission")
        store.append_message(thread["id"], "assistant", "Review ready", event_id=event["id"])
        future = time.time() + 600
        assert core.pulse_once(now=future) == []
        assert core.todos()["counts"]["submissions"] == 1
        other = make_work(core, session, thread, title="Second change")
        run(core, core.dispatch_work(other["code"], actor="u1"))
        # A response about the first submission must not hide the second one.
        store.append_message(thread["id"], "assistant", "Review ready", event_id=event["id"])
        tick, = core.pulse_once(now=future)
        item, = tick["payload"]["items"]
        assert item["work_code"] == other["code"]
        store.append_message(thread["id"], "assistant", "Next review", event_id=tick["id"])
        assert item["submission_id"] in core._announced_submissions(thread["id"])
        store.append_message(thread["id"], "user", "Another issue")
        assert not core._announced_submissions(thread["id"])


def test_todos_include_submission_failed_event_and_finding(tmp_path):
    with make_core(tmp_path) as (core, store, _driver):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, plan_first=False)
        run(core, core.dispatch_work(work["code"], actor="u1"))
        # A second work with a failed pending submission.
        work2 = make_work(core, session, thread, title="Two", plan_first=False)
        sub2 = store.create_submission(
            work_id=work2["id"],
            session_id=store.start_session(work2["id"])["id"],
            branch="b",
            head_sha="h",
            changed_files=["docs/x"],
            verification={"state": "failed", "exit_code": 1},
            scope_check=models.check_scope(["docs/x"], {"allow": ["src/**"]}),
            summary="bad",
        )
        core.post_message(thread["id"], "hi", actor="u1")
        event = next(e for e in store.recent_events(limit=10) if e["type"] == "message")
        store._conn.execute("UPDATE events SET status = 'failed' WHERE id = ?", (event["id"],))
        store.upsert_finding(key="k1", severity="warning", summary="something")
        todos = core.todos()
        kinds = {item["kind"] for item in todos["todos"]}
        assert {"submission", "failed_event", "finding"} <= kinds
        sub_item = next(i for i in todos["todos"] if i["kind"] == "submission" and i["id"] == sub2["id"])
        assert sub_item["blocked"] is True
        assert todos["counts"]["failed_events"] == 1 and todos["counts"]["findings"] == 1


def test_autonomy_budget_stops_router_launches_and_posts_notice(tmp_path):
    class NoopWorker(PlanFirstWorker):
        async def start(self, session, work):
            self.started.append((session.id, work.code, work.plan_first))

    driver = NoopWorker()
    with make_core(tmp_path, driver=driver, max_concurrent=10) as (core, store, _driver):
        thread, session = make_thread_session(core)
        works = [make_work(core, session, thread, title=f"w{i}", plan_first=True) for i in range(7)]
        core.post_message(thread["id"], "start seven things", actor="u1")
        event = next(e for e in store.recent_events(limit=5) if e["type"] == "message")

        async def scenario():
            results = []
            for work in works:
                results.append(
                    await core.apply_router_action(
                        {"type": "dispatch_work", "work": work["code"]}, [event], turn_id="t1"
                    )
                )
            return results

        results = asyncio.run(scenario())
        ok_results = [r for r in results if r.get("ok")]
        refused = [r for r in results if not r.get("ok")]
        assert len(ok_results) == 6
        assert len(refused) == 1 and "autonomy_budget_exhausted" in refused[0]["error"]
        notices = [e for e in store.recent_events(limit=10) if e["type"] == "notice"]
        assert len(notices) == 1 and notices[0]["payload"]["reason"] == "autonomy_budget_exhausted"


def test_thread_summary_is_generated_after_threshold(tmp_path):
    model = ScriptedModel(
        [
            {"reply": "ok", "actions": []},  # router turn
            "Summary: discussed bugs and agreed on a plan",  # summary maintenance call
        ]
    )
    with make_core(tmp_path, model=model, thread_summary_after=10) as (core, store, _driver):
        thread = core.create_thread(title="Long chat", actor="u1")
        for i in range(12):
            store.append_message(thread["id"], "user", f"message {i}")
        core.post_message(thread["id"], "latest question", actor="u1")
        turn = asyncio.run(core.run_once())
        assert turn["ok"] is True
        updated = store.get_thread(thread["id"])
        assert updated["summary"] == "Summary: discussed bugs and agreed on a plan"
        assert updated["summary_upto_message_id"]
        actions = [d["action"] for d in store.list_decisions()]
        assert "summarize_thread" in actions
        remaining = store.messages_after(thread["id"], updated["summary_upto_message_id"], limit=50)
        assert len(remaining) <= 6


def test_read_tool_search_inspect_recall_and_visibility(tmp_path):
    seen = {}

    def handler(messages):
        ctx = context_of(messages)
        seen["ctx"] = ctx
        event_id = ctx["events"][0]["id"]
        if "actions" not in seen:
            seen["actions"] = True
            return {
                "replies": [],
                "actions": [
                    {"type": "search", "query": "greeting"},
                    {"type": "inspect", "id": seen.get("work_code", "W-NONE")},
                    {"type": "recall", "query": "secret"},
                ],
            }
        return {"replies": [{"event": event_id, "text": "done"}], "actions": []}

    with make_core(tmp_path, model=FunctionModel(handler)) as (core, store, _driver):
        thread_a, session_a = make_thread_session(core, title="A")
        _thread_b, session_b = make_thread_session(core, title="B")
        work = make_work(core, session_a, thread_a, title="Greeting fix")
        seen["work_code"] = work["code"]
        core.remember_memory(content="A session secret", scope="session", scope_id=session_a["id"], actor="u1")
        core.remember_memory(content="B session secret", scope="session", scope_id=session_b["id"], actor="u1")
        core.post_message(thread_a["id"], "search your memory", actor="u1")
        turn = asyncio.run(core.run_once())
        assert turn["ok"] is True and turn["read_rounds"] == 1
        tool_decisions = [d for d in store.list_decisions() if d["action"] in ("search", "inspect", "recall")]
        assert len(tool_decisions) == 3
        by_action = {d["action"]: d["result"] for d in tool_decisions}
        assert by_action["search"]["results"][0]["code"] == work["code"]
        assert by_action["inspect"]["kind"] == "work"
        recalled = [m["content"] for m in by_action["recall"]["memories"]]
        assert "A session secret" in recalled and "B session secret" not in recalled
