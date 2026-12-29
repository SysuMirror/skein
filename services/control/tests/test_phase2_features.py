"""Phase 2/3 behaviour: routing prefixes, subscriptions, filters, rate limits, summaries."""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from agent_helpers import PlanFirstWorker, ScriptedModel, context_of, run

from skein.agent import AgentStore, SuperAgent, models
from skein.agent.service import RateLimitError, split_router_prefix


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
    session = core.create_project_session(
        title=title, goal="goal", actor="u1", thread_id=thread["id"]
    )
    return thread, session


def test_split_router_prefix_strips_only_an_explicit_marker():
    assert split_router_prefix("/router hello there") == ("hello there", True)
    assert split_router_prefix("  /router: hello") == ("hello", True)
    assert split_router_prefix("/router") == ("/router", False)
    assert split_router_prefix("hello /router") == ("hello /router", False)


def test_router_prefix_bypasses_direct_through_and_keeps_text_clean(tmp_path):
    with make_core(tmp_path) as (core, store, _driver):
        thread, session = make_thread_session(core)
        work = store.create_work(
            session_id=session["id"],
            thread_id=thread["id"],
            title="Fix",
            plan_first=False,
        )
        run(core, core._dispatch_work(work["code"]))
        assert store.active_subscriptions_for_thread(thread["id"])
        event, message = core.post_message(
            thread["id"], "/router please answer directly", actor="u1"
        )
        assert message["content"] == "please answer directly"
        assert event["status"] == models.EVENT_PENDING
        assert event["payload"]["to_router"] is True
        assert store.active_subscriptions_for_thread(thread["id"])
        assert not store.pending_inbox(store.list_sessions(work_id=work["id"])[0]["id"])

        trigger = core.ingest(
            source="im",
            text="/router check status",
            external_id="im:1",
            thread_key=thread["id"],
            event_type=models.EVENT_TRIGGER,
        )
        assert trigger["text"] == "check status"
        assert trigger["payload"]["to_router"] is True
        assert trigger["status"] == models.EVENT_PENDING


def test_router_ignore_action_marks_event_ignored_and_records_decision(tmp_path):
    model = ScriptedModel(
        [
            {
                "replies": [],
                "actions": [
                    {"type": "ignore", "reason": "noise"},
                ],
            }
        ]
    )
    with make_core(tmp_path, model=model) as (core, store, _driver):
        event = core.ingest(
            source="ci",
            text="unrelated chatter",
            external_id="ci:1",
            thread_key="ci",
            event_type=models.EVENT_TRIGGER,
        )
        turn = asyncio.run(core.run_once())
        assert turn["ok"] is True
        stored = store.get_event(event["id"])
        assert stored["status"] == models.EVENT_IGNORED
        actions = [(d["action"], d["args"].get("type"), d["result"].get("ok")) for d in store.list_decisions()]
        assert any(a[0] == "ignore" and a[2] is True for a in actions)


def test_router_subscribe_and_unsubscribe_actions_manage_fast_path(tmp_path):
    with make_core(tmp_path) as (core, store, _driver):
        thread, session = make_thread_session(core)
        work = store.create_work(
            session_id=session["id"],
            thread_id=thread["id"],
            title="Plan work",
            plan_first=True,
        )
        run(core, core._dispatch_work(work["code"]))
        assert store.active_subscriptions_for_thread(thread["id"])
        event = core.ingest(
            source="im",
            text="hello",
            external_id="im:1",
            thread_key=thread["id"],
            event_type=models.EVENT_TRIGGER,
        )
        wrong = asyncio.run(core.apply_router_action(
            {"type": "unsubscribe", "work": work["code"]}, [event], turn_id="t1",
        ))
        assert "work_thread_mismatch" in wrong["error"]
        event, _ = core.post_message(thread["id"], "Unsubscribe", actor="u1", to_router=True)
        out = asyncio.run(core.apply_router_action({"type": "unsubscribe", "work": work["code"]}, [event], turn_id="t1"))
        assert out["ok"] is True and out["released"] == 1
        assert not store.active_subscriptions_for_thread(thread["id"])
        out2 = asyncio.run(core.apply_router_action({"type": "subscribe", "work": work["code"]}, [event], turn_id="t1"))
        assert out2["ok"] is True and out2["subscribed"] is True
        subs = store.active_subscriptions_for_thread(thread["id"])
        assert len(subs) == 1 and subs[0]["work_code"] == work["code"]


def test_intake_rules_filter_sources_before_the_router(tmp_path):
    rules = {
        "sources": {"ci": "ignore", "forum": "record", "feedback": "process"},
        "default": "candidate",
    }
    with make_core(tmp_path, intake_rules=rules) as (core, store, _driver):
        ci = core.ingest(
            source="ci", text="build noise", external_id="1", thread_key="ci",
            event_type=models.EVENT_TRIGGER,
        )
        forum = core.ingest(
            source="forum", text="a post", external_id="1", thread_key="forum",
            event_type=models.EVENT_TRIGGER,
        )
        feedback = core.ingest(
            source="feedback", text="bug report", external_id="1", thread_key="fb",
            event_type=models.EVENT_TRIGGER,
        )
        unknown = core.ingest(
            source="email", text="hello", external_id="1", thread_key="mail",
            event_type=models.EVENT_TRIGGER,
        )
        assert ci["status"] == models.EVENT_IGNORED and ci["payload"]["intake"] == "ignore"
        assert forum["status"] == models.EVENT_IGNORED and forum["payload"]["intake"] == "record"
        assert feedback["status"] == models.EVENT_PENDING and feedback["payload"]["intake"] == "process"
        assert unknown["status"] == models.EVENT_PENDING
        assert store.pending_event_count() == 2


def test_empty_intake_rules_keep_every_external_event_pending(tmp_path):
    with make_core(tmp_path) as (core, _store, _driver):
        event = core.ingest(
            source="forum", text="anything", external_id="1", thread_key="f",
            event_type=models.EVENT_TRIGGER,
        )
        assert event["status"] == models.EVENT_PENDING


def test_intake_rate_limit_rejects_new_events_but_allows_duplicates(tmp_path):
    with make_core(tmp_path, intake_rate_limit=2) as (core, store, _driver):
        first = core.ingest(
            source="webhook", text="one", external_id="1", thread_key="w",
            event_type=models.EVENT_TRIGGER,
        )
        second = core.ingest(
            source="webhook", text="two", external_id="2", thread_key="w",
            event_type=models.EVENT_TRIGGER,
        )
        assert first["id"] != second["id"]
        duplicate = core.ingest(
            source="webhook", text="one", external_id="1", thread_key="w",
            event_type=models.EVENT_TRIGGER,
        )
        assert duplicate["duplicate"] is True
        with pytest.raises(RateLimitError):
            core.ingest(
                source="webhook", text="three", external_id="3", thread_key="w",
                event_type=models.EVENT_TRIGGER,
            )
        other = core.ingest(
            source="other", text="one", external_id="1", thread_key="o",
            event_type=models.EVENT_TRIGGER,
        )
        assert other["id"] != first["id"]
        assert any(d["action"] == "intake_rate_limited" for d in store.list_decisions())


def test_project_session_summary_is_generated_from_activity(tmp_path):
    model = ScriptedModel(["Session summary: W-A is underway and awaiting review."])
    with make_core(tmp_path, model=model, thread_summary_after=10) as (core, store, _driver):
        thread, session = make_thread_session(core, title="Big project")
        work = store.create_work(
            session_id=session["id"],
            thread_id=thread["id"],
            title="Feature",
            plan_first=False,
        )
        for i in range(9):
            store.record_decision(
                actor="router",
                action="steer_worker",
                args={"work": work["code"], "i": i},
                result={"ok": True},
                work_id=work["id"],
            )
        asyncio.run(core._maybe_summarize_sessions({session["id"]}))
        updated = store.get_project_session(session["id"])
        assert updated["summary"] == "Session summary: W-A is underway and awaiting review."
        assert updated["summary_upto_at"] > 0
        actions = [d["action"] for d in store.list_decisions()]
        assert "summarize_session" in actions


def test_merge_and_split_project_sessions_move_works_threads_and_memories(tmp_path):
    with make_core(tmp_path) as (core, store, _driver):
        thread, source = make_thread_session(core, title="Source")
        target = core.create_project_session(title="Target", goal="t", actor="u1")
        other_thread = core.create_thread(title="Other", actor="u1")
        store.attach_thread(str(target["id"]), str(other_thread["id"]))
        w1 = store.create_work(
            session_id=source["id"], thread_id=thread["id"], title="One", plan_first=False
        )
        w2 = store.create_work(
            session_id=source["id"], thread_id=thread["id"], title="Two", plan_first=False
        )
        core.remember_memory(content="shared rule", scope="session", scope_id=source["code"], tags=["a"])
        core.remember_memory(content="source only", scope="session", scope_id=source["code"], tags=["a"])
        core.remember_memory(content="shared rule", scope="session", scope_id=target["code"], tags=["b"])
        merged = core.merge_project_sessions(source["code"], target["code"], actor="u1")
        assert merged["status"] == "active"
        assert merged["works_moved"] == 2
        assert merged["memories_moved"] == 1
        assert merged["memories_deduped"] == 1
        assert store.get_work(w1["code"])["session_id"] == target["id"]
        assert store.get_work(w2["code"])["session_id"] == target["id"]
        assert store.get_project_session(source["code"])["status"] == "archived"
        linked = {s["id"] for s in store.list_project_sessions_for_thread(thread["id"])}
        assert target["id"] in linked
        memories = store.recall_memories("", scope="session", scope_id=target["id"], limit=20)
        contents = {m["content"]: m for m in memories}
        assert set(contents) == {"shared rule", "source only"}
        assert contents["shared rule"]["pinned"] is False
        assert set(contents["shared rule"]["tags"]) == {"a", "b"}
        assert any(d["action"] == "session_merged" for d in store.list_decisions())

        split = core.split_project_session(
            target["code"],
            title="Split off",
            goal="focus",
            work_refs=[w2["code"]],
            actor="u1",
        )
        assert split["works_moved"] == 1
        assert store.get_work(w1["code"])["session_id"] == target["id"]
        assert store.get_work(w2["code"])["session_id"] == split["id"]
        new_threads = {t["id"] for t in store.list_threads_for_session(split["id"])}
        assert thread["id"] in new_threads
        assert any(d["action"] == "session_split" for d in store.list_decisions())


def test_failed_router_action_queues_a_notice_and_can_be_corrected(tmp_path):
    calls = {"n": 0}

    def handler(messages):
        ctx = context_of(messages)
        calls["n"] += 1
        if calls["n"] == 1:
            event_id = ctx["events"][0]["id"]
            return {
                "replies": [{"event": event_id, "text": "已创建，马上开始"}],
                "actions": [
                    {
                        "type": "create_work",
                        "event": event_id,
                        "session": "S-NOPE00",
                        "title": "Broken reference",
                        "plan_first": False,
                    }
                ],
            }
        notice = next(e for e in ctx["events"] if e["type"] == "notice")
        return {
            "replies": [
                {
                    "event": notice["id"],
                    "text": "抱歉，刚才创建失败；我改为在当前项目会话下重新创建。",
                }
            ],
            "actions": [
                {
                    "type": "create_work",
                    "event": notice["id"],
                    "title": "Corrected work",
                    "plan_first": False,
                }
            ],
        }

    from agent_helpers import FunctionModel

    with make_core(tmp_path, model=FunctionModel(handler)) as (core, store, _driver):
        thread, session = make_thread_session(core, title="Overlap")
        core.post_message(thread["id"], "do the thing", actor="u1")
        first = asyncio.run(core.run_once())
        assert first["ok"] is True
        notice = next(e for e in store.recent_events(limit=10) if e["type"] == "notice")
        assert notice["status"] == models.EVENT_PENDING
        assert notice["payload"]["failures"][0]["action"] == "create_work"
        messages = store.thread_messages(thread["id"], limit=20)
        assert any(m["role"] == "system" and "部分操作未能执行" in m["content"] for m in messages)
        second = asyncio.run(core.run_once())
        assert second["ok"] is True
        works = store.list_works(limit=10)
        assert len(works) == 1 and works[0]["title"] == "Corrected work"
        assert works[0]["session_id"] == session["id"]
        replies = [m for m in store.thread_messages(thread["id"], limit=20) if m["role"] == "assistant"]
        assert any("创建失败" in m["content"] for m in replies)


def test_work_overlaps_lists_scope_overlapping_sibling_works(tmp_path):
    with make_core(tmp_path) as (core, store, _driver):
        thread, session = make_thread_session(core, title="Project")
        w1 = store.create_work(
            session_id=session["id"],
            thread_id=thread["id"],
            title="Backend A",
            scope={"allow": ["backend/**"]},
        )
        w2 = store.create_work(
            session_id=session["id"],
            thread_id=thread["id"],
            title="Backend B",
            scope={"allow": ["backend/app/**"]},
        )
        w3 = store.create_work(
            session_id=session["id"],
            thread_id=thread["id"],
            title="Frontend",
            scope={"allow": ["frontend/**"]},
        )
        w4 = store.create_work(
            session_id=session["id"],
            thread_id=thread["id"],
            title="Cancelled backend",
            scope={"allow": ["backend/**"]},
        )
        store.update_work_status(w4["id"], models.WORK_CANCELLED)
        w5 = store.create_work(
            session_id=session["id"],
            thread_id=thread["id"],
            title="Unscoped work",
        )
        overlaps = core.work_overlaps(w1["code"])
        codes = {item["code"] for item in overlaps}
        assert codes == {w2["code"]}
        assert w3["code"] not in codes and w4["code"] not in codes and w5["code"] not in codes
        assert set(overlaps[0]) == {"id", "code", "title", "status", "updated_at"}


def test_work_detail_lists_all_submissions_and_chronological_events(tmp_path):
    driver = PlanFirstWorker(revise_on_steer=True)
    with make_core(tmp_path, driver=driver) as (core, store, _driver):
        thread, session = make_thread_session(core)
        work = store.create_work(
            session_id=session["id"],
            thread_id=thread["id"],
            title="Trace work",
            plan_first=True,
            scope={"allow": ["backend/**"]},
        )
        run(core, core._dispatch_work(work["code"]))
        report = store.list_open_reports(limit=5)[0]
        asyncio.run(core.decide_report(report["id"], "approve", actor="u1", note="go"))
        asyncio.run(core.wait_workers())
        first = store.latest_submission_for_work(work["id"])
        asyncio.run(core.review(work["code"], "request_changes", actor="u1", note="more docs"))
        asyncio.run(core.wait_workers())
        submissions = store.list_submissions_for_work(work["id"])
        assert len(submissions) == 2
        assert submissions[0]["id"] == first["id"]
        assert submissions[0]["created_at"] <= submissions[1]["created_at"]
        events = store.events_for_work(work["id"])
        assert len(events) >= 3
        core.post_message(thread["id"], "Unrelated message", actor="u1", to_router=True)
        assert store.events_for_work(work["id"], limit=1) == events[-1:]
        types = [event["type"] for event in events]
        assert "report" in types and "submission" in types
        assert [event["created_at"] for event in events] == sorted(
            event["created_at"] for event in events
        )


def test_context_uses_thread_summary_and_recent_messages(tmp_path):
    seen = {}

    def handler(messages):
        ctx = context_of(messages)
        seen["ctx"] = ctx
        event_id = ctx["events"][0]["id"]
        return {"replies": [{"event": event_id, "text": "ok"}], "actions": []}

    from agent_helpers import FunctionModel

    with make_core(tmp_path, model=FunctionModel(handler)) as (core, store, _driver):
        thread = core.create_thread(title="Chat", actor="u1")
        store.set_thread_summary(thread["id"], "Earlier summary text", "")
        core.post_message(thread["id"], "new question", actor="u1")
        asyncio.run(core.run_once())
        messages = seen["ctx"]["messages"]
        assert messages and messages[0]["content"] == "new question"
