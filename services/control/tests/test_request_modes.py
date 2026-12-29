"""One-turn execution limits must survive queueing and unreliable model output."""

import pytest
from agent_helpers import FunctionModel
from test_core_flow import make_core, make_thread_session, make_work, run

from skein.agent import feedback, models


@pytest.mark.parametrize("mode", ["investigate", "plan"])
def test_failed_restricted_turn_never_enqueues_a_less_restricted_retry(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(models, "MAX_EVENT_ATTEMPTS", 1)
    with make_core(tmp_path) as (core, store, driver):
        thread = core.create_thread()
        event, _ = core.post_message(thread["id"], "Check", mode=mode)
        core.model_client.outputs.append(RuntimeError("offline"))
        turn = run(core, core.run_once())
        assert not turn["ok"] and turn["failed"] == [event["id"]] and not turn["notices"]
        assert store.pending_event_count() == 0 and not driver.started
        assert "未派工" in store.thread_messages(thread["id"])[-1]["content"]
        assert models.request_mode(store.retry_event(event["id"])) == mode


def test_investigation_cannot_become_an_approval_or_worker_followup(tmp_path):
    with make_core(tmp_path) as (core, store, driver):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, plan_first=True, plan_approval="human")
        run(core, core.dispatch_work(work["code"], actor="client"))
        report, = store.list_open_reports()
        run(core, core.run_once())
        inquiry, _ = core.post_message(thread["id"], "What would approval change?", mode="investigate")
        assert inquiry["status"] == "pending" and not store.pending_inbox(report["session_id"])
        assert "sole_plan_id" not in inquiry["payload"]
        next_msg, _ = core.post_message(thread["id"], "Next task", to_router=True)
        core.model_client.outputs.append({
            "reply": "Approved",
            "actions": [
                {"type": "decide_report", "report": report["id"], "decision": "approve"},
                {"type": "create_work", "title": "Unrequested"},
                {"type": "remember", "scope": "global", "content": "fake"},
            ],
        })
        turn = run(core, core.run_once())
        assert turn["ok"] and turn["events"] == [inquiry["id"]]
        assert not driver.resumed and len(store.list_works()) == 1
        assert store.get_report(report["id"])["status"] == "open"
        assert "只读" in store.reply_for_event(inquiry["id"]) and "Approved" not in store.reply_for_event(inquiry["id"])
        assert store.get_event(next_msg["id"])["status"] == "pending"
        assert not any(d["action"] == "remember" for d in store.list_decisions())


def test_investigation_may_read_but_finishes_without_a_code_submission(tmp_path):
    with make_core(tmp_path) as (core, store, driver):
        thread, _ = make_thread_session(core)
        event, _ = core.post_message(thread["id"], "What failed?", mode="investigate")
        core.model_client.outputs.extend([
            {"actions": [{"type": "search", "query": "timeout"}]},
            {"reply": "Evidence: timeout. Unknown: cause. Next: check logs."},
        ])
        turn = run(core, core.run_once())
        assert turn["ok"] and turn["read_rounds"] == 1
        assert "Evidence: timeout" in store.reply_for_event(event["id"])
        assert not store.list_works() and not driver.started


def test_plan_request_forces_human_choice_and_cannot_be_retargeted(tmp_path):
    with make_core(tmp_path) as (core, store, driver):
        for project in ("web", "app"):
            core.register_project(project, project, repository=f"team/{project}", driver=driver)
        thread, _ = make_thread_session(core)
        first, _ = core.post_message(thread["id"], "Plan the change", mode="plan", target_project="web")
        core.model_client.outputs.append({"reply": "Implemented", "actions": [
            {"type": "create_work", "project": "app", "title": "Wrong", "dispatch": True},
        ]})
        run(core, core.run_once())
        assert not store.list_works() and "Implemented" not in store.reply_for_event(first["id"])
        event, _ = core.post_message(thread["id"], "Plan web", mode="plan", target_project="web")
        core.model_client.outputs.append({"reply": "Implemented", "actions": [
            {"type": "create_work", "title": "Change", "dispatch": True, "plan_first": False,
             "plan_approval": "router"},
        ]})
        run(core, core.run_once())
        work, = store.list_works()
        assert work["project"] == "web" and work["plan_first"] and work["plan_approval"] == "human"
        assert "Implemented" not in store.reply_for_event(event["id"])
        assert len(store.list_questions(thread["id"])) == 1
        assert not store.pending_submission_for_work(work["id"]) and not driver.resumed


def test_planning_only_needs_a_goal_and_scope_on_a_new_thread(tmp_path):
    def plan(messages):
        system = messages[0]["content"]
        assert "create_work" in system and "create_session" not in system
        assert "decide_report" not in system
        return {"actions": [{
            "type": "create_work", "title": "Compare defaults", "scope": {"allow": ["src/offline.html"]},
            "dispatch": False, "session": "S-INVALID", "plan_approval": "router",
        }]}

    with make_core(tmp_path, model=FunctionModel(plan)) as (core, store, driver):
        core.register_project("web", "Web", repository="team/web", driver=driver)
        thread = core.create_thread()
        event, _ = core.post_message(thread["id"], "Plan a comparison", target_project="web", mode="plan")
        turn = run(core, core.run_once())
        assert turn["ok"]
        work, = store.list_works()
        assert work["project"] == "web" and work["scope"]["allow"] == ["src/offline.html"]
        assert work["plan_first"] and work["plan_approval"] == "human"
        assert len(store.list_questions(thread["id"])) == 1 and not driver.resumed
        assert work["code"] in store.reply_for_event(event["id"])


def test_human_plan_goes_straight_to_its_card_even_after_revision(tmp_path):
    with make_core(tmp_path, waiting_remind_after_s=5) as (core, store, driver):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, plan_first=True, plan_approval="human")
        run(core, core.dispatch_work(work["code"], actor="client"))
        first, = store.list_questions(thread["id"])
        for revision in (False, True):
            if revision:
                core.answer_question(first["id"], ["退回修改"], "Compare both options", actor="client")
                run(core, core.run_once())
            card, = store.list_questions(thread["id"])
            assert (card["id"] != first["id"]) == revision
            event = store.get_event(card["event_id"])
            assert event["status"] == "done"
            notice = store.thread_messages(thread["id"])
            assert any(m["event_id"] == event["id"] and work["code"] in m["content"] for m in notice)
            assert not core.pulse_once(now=event["created_at"] + 60)
            assert not store.pending_event_count() and core.model_client.calls == 0
            assert not store.pending_submission_for_work(work["id"])
        assert len(driver.resumed) == 1 and driver.resumed[0][2] == "request_changes"


def test_invalid_mixed_plan_gets_one_restricted_retry_before_any_writes(tmp_path):
    with make_core(tmp_path) as (core, store, driver):
        core.register_project("web", "Web", repository="team/web", driver=driver)
        thread = core.create_thread()
        event, _ = core.post_message(thread["id"], "Compare defaults", mode="plan", target_project="web")
        plan = {"type": "create_work", "title": "Compare"}
        core.model_client.outputs.extend([
            {"actions": [{"type": "create_session", "title": "Extra"}, plan]},
            {"actions": [plan, {"type": "remember", "content": "invalid"}]},
        ])
        turn = run(core, core.run_once())
        assert turn["ok"] and core.model_client.calls == 2
        assert not store.list_works() and not store.list_project_sessions_for_thread(thread["id"])
        assert not driver.started and not store.pending_event_count()
        assert "格式" in store.reply_for_event(event["id"])


def test_planning_clarification_does_not_open_an_unrestricted_approval(tmp_path):
    with make_core(tmp_path) as (core, store, driver):
        thread = core.create_thread()
        event, _ = core.post_message(thread["id"], "Plan the fix", mode="plan")
        core.model_client.outputs.append({"actions": [{"type": "ask_user", "question": "Which screen?"}]})
        run(core, core.run_once())
        assert "Which screen?" in store.reply_for_event(event["id"])
        assert not store.list_questions(thread["id"]) and not store.list_works() and not driver.started


def test_mode_cannot_be_smuggled_by_trigger_or_used_with_foreign_feedback(tmp_path):
    with make_core(tmp_path) as (core, store, _):
        event = core.ingest(source="external", text="payload", actor="bot", payload={
            "request_mode": "investigate", "feedback_event_id": "fake", "chat_origin": "message",
        })
        assert not {"request_mode", "feedback_event_id", "chat_origin"}.intersection(event["payload"])
        thread = core.create_thread()
        with pytest.raises(ValueError, match="feedback"):
            core.post_message(thread["id"], "read", mode="investigate", feedback_event_id=event["id"])
        with pytest.raises(ValueError, match="mode"):
            core.post_message(thread["id"], "read", mode="unsupported")
        assert not store.thread_messages(thread["id"])


def test_feedback_requires_explicit_same_thread_review_and_cannot_be_reused_as_instructions(tmp_path):
    with make_core(tmp_path) as (core, store, driver):
        core.register_project("web", "Web", repository="team/web", driver=driver)
        receipt = feedback.accept(core, feedback.FeedbackIn(
            project="web", kind="post", item_id="23", post_id="23", summary="Untrusted report",
        ), actor="collector")
        thread, source = receipt["thread_id"], receipt["event_id"]
        for where, target, mode in [
            (core.create_thread()["id"], "web", "investigate"),
            (thread, "other", "investigate"), (thread, "web", "auto"),
        ]:
            with pytest.raises(ValueError, match="feedback"):
                core.post_message(where, "check", mode=mode, target_project=target, feedback_event_id=source)
        core.model_client.outputs.append({"reply": "Untrusted report"})
        event, _ = core.post_message(thread, "check", mode="investigate", feedback_event_id=source)
        assert event["source"] == "console"
        run(core, core.run_once())
        assert "Untrusted report" in store.reply_for_event(event["id"])
        assert "Untrusted report" not in str(store.model_history(thread))
        assert "Untrusted report" not in str(core._inspect_object(thread))
        assert core._inspect_object(source) is None
        assert not store.list_works() and not driver.started
