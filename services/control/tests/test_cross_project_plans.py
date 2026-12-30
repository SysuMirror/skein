"""One conversation, two repositories, independent human plan gates."""

import pytest
from agent_helpers import PlanFirstWorker, ScriptedModel, run

from skein.agent import AgentStore, SuperAgent


@pytest.fixture
def pair():
    store = AgentStore.open(":memory:")
    model = ScriptedModel([])
    core = SuperAgent(store, model_client=model, pulse_interval_s=0)
    thread = core.create_thread(actor="client")["id"]
    drivers = {name: PlanFirstWorker() for name in ("web", "api")}
    try:
        for project, driver in drivers.items():
            driver.core = core
            core.register_project(project, project, repository=f"team/{project}", driver=driver)
        event, _ = core.post_message(thread, "Plan both changes separately.", actor="client")
        model.outputs.append({"actions": [
            {"type": "create_work", "event": event["id"], "title": "Login",
             "project": project, "plan_first": True, "plan_approval": "human", "dispatch": True}
            for project in drivers
        ]})
        run(core, core.run_once())
        works = {w["project"]: w for w in store.list_works()}
        assert len(works) == 2 and len({w["session_id"] for w in works.values()}) == 1
        plans = {k: store.list_reports_for_work(w["id"])[0] for k, w in works.items()}
        yield core, thread, drivers, works, plans
    finally:
        core.close()


def _cards(core, thread):
    return core.get_thread_detail(thread)["questions"]


def _restore_legacy_batch(core, cards):
    """Before direct delivery a restart could find these reports still queued."""
    with core.store.tx() as tx:
        for card in cards:
            tx.execute("UPDATE events SET status = 'pending' WHERE id = ?", (card["event_id"],))


@pytest.mark.parametrize("target", ["api", "web", "missing", ""])
def test_direct_feedback_respects_selected_project_and_records_actual_recipient(pair, target):
    core, thread, _, works, plans = pair
    event, _ = core.post_message(thread, "Keep the original scope", target_project=target)
    recipients = {
        project for project, plan in plans.items()
        if core.store.pending_inbox(plan["session_id"])
    }
    expected = {p for p in works if not target or target == p}
    assert recipients == expected
    assert event["status"] == ("done" if expected else "pending")
    decisions = [d for d in core.store.list_decisions() if d["action"] == "direct_through"]
    if expected:
        decision, = decisions
        assert decision["work_id"] in {works[p]["id"] for p in expected}
        assert decision["result"]["work_code"] in {works[p]["code"] for p in expected}
        assert set(decision["result"]["sessions"]) == {plans[p]["session_id"] for p in expected}
    else:
        assert not decisions


def test_pending_plan_is_its_own_card_without_model_output(pair):
    core, thread, drivers, works, plans = pair
    original = _cards(core, thread)
    assert len(original) == 2
    for card in original:
        key = card["project"]
        assert card["work_code"] == works[key]["code"]
        assert card["work_id"] == works[key]["id"]
        assert card["work_title"] == works[key]["title"]
        assert card["repository"] == f"team/{key}"
        assert card["report_id"] == plans[key]["id"]
        assert [o["decision"] for o in card["options"]] == ["approve", "request_changes", "reject"]
    assert not core.store.pending_event_count()
    assert run(core, core.run_once()) is None and core.model_client.calls == 1
    # A recovered legacy turn may omit one card and duplicate the other.
    _restore_legacy_batch(core, original)
    duplicate = {"type": "ask_user", "report": original[0]["report_id"], "event": original[0]["event_id"]}
    core.model_client.outputs.append({"actions": [duplicate, duplicate]})
    turn = run(core, core.run_once())
    assert len(turn["actions"]) == 2 and all(a["ok"] for a in turn["actions"])
    assert _cards(core, thread) == original
    assert all(not driver.resumed for driver in drivers.values())
    assert core.todos()["counts"]["total"] == 2


def test_model_omitting_event_can_only_use_corresponding_worker_report(pair):
    core, thread, _, _, plans = pair
    cards = _cards(core, thread)
    _restore_legacy_batch(core, cards)
    core.model_client.outputs.append({"actions": [
        {"type": "ask_user", "report": plans[project]["id"]} for project in ("api", "web")
    ]})
    turn = run(core, core.run_once())
    assert all(a["ok"] for a in turn["actions"])
    assert _cards(core, thread) == cards
    assert {a["question_id"] for a in turn["actions"]} == {q["id"] for q in cards}


def test_legacy_card_and_generated_card_cannot_both_submit_a_vote(pair):
    core, thread, drivers, _, _ = pair
    old, other = _cards(core, thread)
    core.store.record_decision(
        actor="router", action="ask_user", event_id=old["event_id"], report_id=old["report_id"],
        args={"options": old["options"]}, result={"ok": True, "question_id": "old_card"},
    )
    assert _cards(core, thread) == [old, other]
    core.answer_question("old_card", ["批准"], actor="client")
    with pytest.raises(ValueError, match="question_not_found"):
        core.answer_question(old["id"], ["驳回"], actor="client")
    run(core, core.run_once())
    assert _cards(core, thread) == [other]
    assert len(drivers[old["project"]].resumed) == 1
    assert not drivers[other["project"]].resumed


@pytest.mark.parametrize("ask", [True, False])
def test_mixed_turn_preserves_status_reply_and_never_claims_suppressed_vote(pair, ask):
    core, thread, drivers, _, plans = pair
    status, _ = core.post_message(thread, "Status?", actor="client", to_router=True)
    vote, _ = core.post_message(thread, "Approve it.", actor="client", to_router=True)
    actions = [{"type": "decide_report", "event": vote["id"], "decision": "approve",
                "report": plans["web"]["id"]}]
    if ask:
        actions.append({"type": "ask_user", "question": "What color?", "event": status["id"]})
    core.model_client.outputs.append({
        "replies": [
            {"event": status["id"], "text": "Waiting for input."},
            {"event": vote["id"], "text": "Approved."},
        ],
        "actions": actions,
    })
    run(core, core.run_once())
    assert core.store.reply_for_event(status["id"]) == "Waiting for input."
    assert "方案" in core.store.reply_for_event(vote["id"])
    assert not any(d.resumed for d in drivers.values())
    assert len(_cards(core, thread)) == (3 if ask else 2)
    assert core.todos()["counts"]["total"] == (3 if ask else 2)


def test_repeated_revision_and_approval_keep_their_own_worker(pair):
    core, thread, drivers, works, plans = pair
    core.model_client = None
    cards = {q["project"]: q for q in _cards(core, thread)}
    web, api = cards["web"], cards["api"]
    reply = core.answer_question(api["id"], ["退回修改"], "API only", actor="client")
    assert works["api"]["code"] in reply["answer"] and "api" in reply["answer"]
    core.answer_question(web["id"], ["批准"], actor="client")
    assert not _cards(core, thread)
    for _ in range(2):
        run(core, core.run_once())
    assert core.store.get_work(works["web"]["id"])["status"] == "review"
    assert drivers["web"].resumed[0][1:4] == (plans["web"]["id"], "approve", "")
    for i in range(2):
        with pytest.raises(ValueError, match="question_not_found"):
            core.answer_question(api["id"], ["批准"], actor="client")
        fresh, = _cards(core, thread)
        assert fresh["report_id"] != api["report_id"] and fresh["id"] != api["id"]
        assert fresh["project"] == "api" and fresh["work_id"] == works["api"]["id"]
        api = fresh
        core.answer_question(api["id"], ["退回修改"], f"More API checks {i}", actor="client")
        run(core, core.run_once())
    assert len(drivers["web"].resumed) == 1 and len(drivers["api"].resumed) == 3
    assert {r[0] for r in drivers["api"].resumed} == {plans["api"]["session_id"]}
    assert {r[2] for r in drivers["api"].resumed} == {"request_changes"}


@pytest.mark.parametrize("choice", ["approve", "reject", "request_changes"])
def test_model_cannot_attribute_multiple_or_wrong_plan_decisions_to_one_message(pair, choice):
    core, thread, drivers, works, plans = pair
    msg, _ = core.post_message(thread, f"Approve {works['web']['code']} only.", actor="client", to_router=True)
    core.model_client.outputs.append({"reply": "Approved both.", "actions": [
        {"type": "decide_report", "event": msg["id"], "decision": choice,
         "note": "both", "report": plans[k]["id"]}
        for k in ("api", "web")
    ]})
    turn = run(core, core.run_once())
    assert all("plan_choice_required" in a["error"] for a in turn["actions"])
    assert "方案" in core.store.reply_for_event(msg["id"])
    assert len(_cards(core, thread)) == 2 and len(core.store.list_open_reports()) == 2
    assert not any(d.resumed or d.released for d in drivers.values())


def test_queued_message_does_not_inherit_authority_after_other_plan_decided(pair):
    core, thread, drivers, works, plans = pair
    msg, _ = core.post_message(thread, "Approve it.", actor="client", to_router=True)
    run(core, core.decide_report(plans["web"]["id"], "reject", actor="client"))
    core.model_client.outputs.append({"actions": [
        {"type": "decide_report", "event": msg["id"], "decision": "approve", "report": plans["api"]["id"]},
    ]})
    turn = run(core, core.run_once())
    assert "plan_choice_required" in turn["actions"][0]["error"]
    assert core.store.get_work(works["api"]["id"])["status"] == "waiting"
    assert not drivers["api"].resumed
    remaining, = _cards(core, thread)
    assert remaining["report_id"] == plans["api"]["id"]


def test_message_before_a_revision_cannot_approve_newer_plan(pair):
    core, thread, drivers, _, plans = pair
    run(core, core.decide_report(plans["web"]["id"], "reject", actor="client"))
    msg, _ = core.post_message(thread, "Approve the plan.", actor="client", to_router=True)
    run(core, core.decide_report(plans["api"]["id"], "request_changes", note="more tests", actor="other"))
    new, = core.store.list_open_reports()
    core.model_client.outputs.append({"actions": [
        {"type": "decide_report", "event": msg["id"], "decision": "approve", "report": new["id"]},
    ]})
    turn = run(core, core.run_once())
    assert "plan_choice_required" in turn["actions"][0]["error"]
    assert len(drivers["api"].resumed) == 1 and core.store.get_report(new["id"])["status"] == "open"


def test_ordinary_question_still_reaches_the_model_when_two_plans_wait(pair):
    core, thread, _, _, _ = pair
    msg, _ = core.post_message(thread, "What's waiting?", actor="client", to_router=True)
    core.model_client.outputs.append({"replies": [{"event": msg["id"], "text": "Two plans."}]})
    run(core, core.run_once())
    assert core.store.reply_for_event(msg["id"]) == "Two plans."
    assert len(_cards(core, thread)) == 2


@pytest.mark.parametrize("kind", [
    "dispatch_work", "cancel_work", "correct_work", "amend_work", "steer_worker", "decide_report",
    "subscribe", "unsubscribe", "remember",
])
def test_selected_project_binds_every_work_action_in_the_same_thread(pair, kind):
    core, thread, drivers, works, plans = pair
    event, _ = core.post_message(thread, "Web only", actor="client", to_router=True, target_project="web")
    action = {
        "type": kind, "work": works["api"]["code"], "report": plans["api"]["id"],
        "decision": "approve", "scope": "work", "text": "change", "content": "preference",
    }
    result = run(core, core.apply_router_action(action, [event], turn_id="t"))
    assert result["request_mismatch"] and "target_project_mismatch" in result["error"]
    assert not drivers["api"].resumed and not core.store.pending_inbox(plans["api"]["session_id"])
    assert len(_cards(core, thread)) == 2 and len(core.store.list_works()) == 2


def test_subscriptions_cannot_move_followups_between_unrelated_conversations(pair):
    core, thread, _, works, plans = pair
    foreign = core.create_thread()["id"]
    other, _ = core.post_message(foreign, "Other thread", to_router=True)
    local, _ = core.post_message(thread, "Change subscription", to_router=True)
    for kind in ("subscribe", "unsubscribe"):
        for event, override in ((other, {}), (local, {"thread_id": foreign}), (local, {"thread": foreign})):
            action = {"type": kind, "work_code": works["api"]["code"], **override}
            refused = run(core, core.apply_router_action(action, [event], turn_id="t"))
            assert "work_thread_mismatch" in refused["error"]
    # A legacy subscription must not become a delivery route after upgrading.
    core.store.subscribe(foreign, plans["api"]["session_id"])
    message, _ = core.post_message(foreign, "New request")
    assert message["status"] == "pending"
    assert not core.store.pending_inbox(plans["api"]["session_id"])
    action = {"type": "unsubscribe", "work_id": works["api"]["id"]}
    result = run(core, core.apply_router_action(action, [local], turn_id="t"))
    assert result["released"] == 1
    assert [s["work_code"] for s in core.store.active_subscriptions_for_thread(thread)] == [works["web"]["code"]]


def test_batches_with_different_targets_need_explicit_source_events(pair):
    core, thread, _, _, _ = pair
    events = [
        core.post_message(thread, project, to_router=True, target_project=project)[0]
        for project in ("web", "api")
    ]
    create = {"type": "create_work", "title": "Another task"}
    core.model_client.outputs.append({"actions": [
        create, {**create, "event": events[0]["id"], "repository": "team/api"},
        {**create, "event": events[1]["id"]},
        {**create, "event": events[0]["id"], "repository": "team/web"},
    ]})
    implicit, wrong, api, web = run(core, core.run_once())["actions"]
    assert "event_required" in implicit["error"] and "target_project_mismatch" in wrong["error"]
    assert api["project"] == "api" and web["project"] == "web"
    assert len(core.store.list_works()) == 4 and not core.store.pending_event_count()


def test_clarification_preserves_target_and_malformed_target_cannot_fall_back(pair):
    core, thread, _, _, _ = pair
    core.post_message(thread, "Change something", to_router=True, target_project="web")
    core.model_client.outputs.append({"actions": [
        {"type": "ask_user", "question": "Which setting?", "allow_text": True},
    ]})
    run(core, core.run_once())
    card, = [q for q in _cards(core, thread) if not q["report_id"]]
    answer = core.answer_question(card["id"], [], "Theme")
    assert core.store.get_event(answer["event_id"])["payload"]["target_project"] == "web"
    for project in ("web", "missing"):
        if project == "missing":
            core.post_message(thread, "Next change", to_router=True, target_project=project)
        core.model_client.outputs.append({"actions": [
            {"type": "create_work", "title": "Wrong", "project": "api", "dispatch": True},
        ]})
        refused, = run(core, core.run_once())["actions"]
        assert refused["request_mismatch"] and not core.store.pending_event_count()
    assert len(core.store.list_works()) == 2
