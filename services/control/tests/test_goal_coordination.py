"""Different paths can still have incompatible product requirements."""

import asyncio
import json

import pytest
from agent_helpers import GatedWorker, PlanFirstWorker, ScriptedModel, run

from skein.agent import AgentStore, SuperAgent, coordination
from skein.agent.store import ConflictError
from skein.llm import ChatResult


@pytest.fixture
def core():
    agent = SuperAgent(AgentStore.open(":memory:"), model_client=ScriptedModel([]), pulse_interval_s=0)
    for key, repository in (("site", "team/site"), ("alias", "Team/Site"), ("app", "team/app")):
        agent.register_project(key, key, repository=repository, driver=PlanFirstWorker())
    try:
        yield agent
    finally:
        agent.close()


def file(core, title, criterion, path, *, target="site", plan=False):
    return core.file_work(
        title=title, actor="user", thread_key=title, project=target,
        scope={"allow": [path]}, acceptance=[criterion], plan_first=plan,
    )


def dispatch(core, work):
    return run(core, core.dispatch_work(work["code"], actor="user"))


def pair(core, *, plan=False):
    first = file(core, "Guest link", "Guests can open invoices", "ui/link", plan=plan)
    dispatch(core, first)
    second = file(core, "Invoice policy", "Invoice access requires login", "api/policy", target="alias")
    return first, second


def conflict(peer):
    return {"code": peer["code"], "relation": "conflict", "current": "g2", "peer": "g2"}


def compatible(peer, basis):
    return {"code": peer["code"], "relation": "compatible", "current": "g2", "peer": "g2", "basis": basis}


def test_plan_with_out_of_scope_files_needs_revision_before_approval(core):
    allowed = "src/offline-behavior.ts"
    outside = ["src/offline.html", "test.ts"]

    class OfflineWorker(PlanFirstWorker):
        async def start(self, session, work):
            await core.worker_report(
                session.id, kind="plan", summary="Adjust offline behaviour",
                proposal={"files": [allowed, *outside]},
            )

        async def resume(self, session, work, report, decision, note):
            self.resumed.append((session.id, report.id, decision))
            if decision == "request_changes":
                await core.worker_report(
                    session.id, kind="plan", summary="Change only the offline behaviour module",
                    proposal={"files": [allowed]},
                )
            else:
                await core.worker_submit(session.id, head_sha="approved", changed_files=[allowed])

    driver = OfflineWorker()
    core.register_project("site", "Site", repository="team/site", driver=driver)
    thread = core.create_thread(actor="client")["id"]
    goal = core.create_project_session(title="Offline access", thread_id=thread)
    work = core.store.create_work(
        session_id=goal["id"], thread_id=thread, project="site", repository="team/site",
        title="Offline fallback", scope={"allow": [allowed]}, plan_first=True, plan_approval="human",
    )
    session_id = dispatch(core, work)["session_id"]
    card, = core.store.list_questions(thread)
    choices = {opt["decision"] for opt in card["options"]}
    assert "approve" not in choices and "request_changes" in choices
    assert all(path in card["question"] for path in outside)
    before = core.store.recent_events()
    with pytest.raises(ValueError):
        core.answer_question(card["id"], ["批准"], actor="client")
    with pytest.raises(ConflictError, match="^plan_out_of_scope$"):
        run(core, core.decide_report(card["report_id"], "approve", actor="client"))
    assert core.store.recent_events() == before
    assert core.store.get_report(card["report_id"])["status"] == "open"
    assert core.store.get_work(work["id"])["status"] == "waiting"
    assert not driver.resumed and not core.store.pending_submission_for_work(work["id"])

    core.answer_question(card["id"], ["退回修改"], "Only edit the allowed module", actor="client")
    run(core, core.run_once())
    revised, = core.store.list_questions(thread)
    assert revised["report_id"] != card["report_id"]
    assert "approve" in {opt["decision"] for opt in revised["options"]}
    assert all(path not in revised["question"] for path in outside)
    core.answer_question(revised["id"], ["批准"], actor="client")
    run(core, core.run_once())
    assert driver.resumed == [
        (session_id, card["report_id"], "request_changes"), (session_id, revised["report_id"], "approve"),
    ]
    assert core.store.get_report(revised["report_id"])["status"] == "approved"
    assert core.store.pending_submission_for_work(work["id"])["changed_files"] == [allowed]


def test_cross_thread_contradiction_gates_both_directions_and_survives_revision(core):
    first, second = pair(core, plan=True)
    core.model_client.outputs.append({"checks": [conflict(first)]})
    result = dispatch(core, second)
    assert result["plan_first"] and result["plan_approval"] == "human"
    assert first["code"] in result["coordination_note"]
    assert result["overlap_with"] == [first["code"]]
    assert first["thread_id"] != second["thread_id"]
    driver = core.runtime_for("alias").driver
    assert driver.work_briefs[-1].plan_first and first["code"] in driver.work_briefs[-1].runtime_note
    assert first["acceptance"][0] not in driver.work_briefs[-1].runtime_note
    ledger, = (d for d in core.store.list_decisions() if d["action"] == "compare_goals")
    assert ledger["result"]["checks"][first["id"]] == {"kind": "intent", "current": "g2", "peer": "g2"}
    for a, b in ((first, second), (second, first)):
        overlap, = core.work_overlaps(a["id"])
        assert overlap["kind"] == "intent" and overlap["code"] == b["code"]
        assert "files" not in overlap and "summary" not in overlap
        assert all(w["acceptance"][0] in overlap["reason"] for w in (first, second))
        assert overlap["reason"].startswith(f"「{a['acceptance'][0]}」")
        report, = core.store.list_reports_for_work(a["id"])
        with pytest.raises(ConflictError, match="human_plan_approval_required"):
            run(core, core._decide_report(report["id"], "approve", actor="router", autonomous=True))
        message, _ = core.post_message(a["thread_id"], "yes", actor="client", to_router=True)
        vote = {"type": "decide_report", "report": report["id"], "decision": "approve", "event": message["id"]}
        assert run(core, core.apply_router_action(vote, [message], turn_id="t"))["needs_plan_choice"]
        assert not core.store.pending_submission_for_work(a["id"])
    card, = core.store.list_questions(second["thread_id"])
    assert first["code"] in card["question"] and "Invoice access requires login" in card["question"]
    run(core, core.decide_report(card["report_id"], "request_changes", actor="client", note="Compare"))
    revised, = core.store.list_questions(second["thread_id"])
    assert revised["id"] != card["id"] and first["code"] in revised["question"]
    previous, = core.store.list_questions(first["thread_id"])
    assert second["code"] in previous["question"]
    assert core.model_client.calls == 1
    run(core, core.decide_report(revised["report_id"], "reject", actor="client"))
    assert not core.work_overlaps(first["id"]) and not core.work_overlaps(second["id"])
    previous, = core.store.list_questions(first["thread_id"])
    assert second["code"] not in previous["question"]
    assert core.store.get_work(first["id"])["status"] == "waiting"


def test_direct_opposites_match_without_keyword_false_positives(core):
    core.model_client = None
    first = file(core, "Help", "离线帮助默认展开", "ui/help", plan=True)
    dispatch(core, first)
    independent = file(core, "Menu", "导航菜单默认收起", "ui/menu")
    assert dispatch(core, independent)["plan_first"] is False
    other = file(core, "Private", "离线帮助默认收起", "ui/help", target="app")
    assert dispatch(core, other)["plan_first"] is False
    second = file(core, "Defaults", "离线帮助默认收起", "settings/defaults")
    assert dispatch(core, second)["overlap_with"] == [first["code"]]
    assert core.store.get_work(second["id"])["status"] == "waiting"


@pytest.mark.parametrize("kind", ["cancel_work", "correct_work", "amend_work", "steer_worker", "decide_report"])
def test_overlap_code_does_not_authorize_router_writes_in_another_chat(core, kind):
    first, second = pair(core, plan=True)
    core.model_client.outputs.append({"checks": [conflict(first)]})
    dispatch(core, second)
    other, _ = core.post_message(first["thread_id"], "Status?", actor="client", to_router=True)
    message, _ = core.post_message(second["thread_id"], "yes", actor="client", to_router=True)
    report, = core.store.list_reports_for_work(first["id"])
    action = {"type": kind, "work": first["code"], "text": "Change", "decision": "approve",
              "report": report["id"]}
    for explicit in (True, False):
        attempt = {**action, "event": message["id"]} if explicit else action
        out = run(core, core.apply_router_action(attempt, [other, message], turn_id="t"))
        assert "work_thread_mismatch" in out["error"]
    card, = core.store.list_questions(second["thread_id"])
    vote = {"type": "decide_report", "report": card["report_id"], "decision": "approve", "event": message["id"]}
    assert run(core, core.apply_router_action(vote, [message], turn_id="t"))["needs_plan_choice"]
    assert all(w["status"] == "waiting" for w in core.store.list_works())
    assert len(core.store.list_works()) == 2 and not core.store.pending_inbox(report["session_id"])


def test_closed_peer_cannot_turn_a_chat_message_into_an_approval(core):
    first, second = pair(core)
    core.model_client.outputs.append({"checks": [conflict(first)]})
    dispatch(core, second)
    message, _ = core.post_message(second["thread_id"], "yes", actor="client", to_router=True)
    run(core, core.cancel_work(first["id"], actor="client"))
    card, = core.store.list_questions(second["thread_id"])
    vote = {"type": "decide_report", "report": card["report_id"], "decision": "approve", "event": message["id"]}
    assert run(core, core.apply_router_action(vote, [message], turn_id="t"))["needs_plan_choice"]
    assert core.store.get_work(second["id"])["status"] == "waiting"
    answer = core.answer_question(card["id"], ["批准"], actor="client")
    event = core.store.get_event(answer["event_id"])
    chosen = {**vote, "event": event["id"], "note": ""}
    assert run(core, core.apply_router_action(chosen, [event], turn_id="t"))["ok"]
    assert core.store.get_work(second["id"])["status"] == "review"


def test_router_cannot_dispatch_work_filed_in_another_chat(core):
    first, second = pair(core)
    action = {"type": "dispatch_work", "work": second["code"]}
    wrong, _ = core.post_message(first["thread_id"], "start", actor="client", to_router=True)
    result = run(core, core.apply_router_action(action, [wrong], turn_id="t"))
    assert "work_thread_mismatch" in result["error"]
    assert core.store.get_work(second["id"])["status"] == "open" and not core.model_client.calls
    right, _ = core.post_message(second["thread_id"], "start", actor="client", to_router=True)
    core.model_client.outputs.append({"checks": [conflict(first)]})
    result = run(core, core.apply_router_action({**action, "event": right["id"]}, [wrong, right], turn_id="t"))
    assert result["ok"] and result["plan_approval"] == "human"


def test_collision_restores_missing_legacy_approval_row(core):
    first, second = pair(core)
    with core.store.tx() as tx:
        tx.execute("DELETE FROM work_plan_approval WHERE work_id = ?", (second["id"],))
    core.model_client.outputs.append({"checks": [conflict(first)]})
    assert dispatch(core, second)["plan_approval"] == "human"
    card, = core.store.list_questions(second["thread_id"])
    run(core, core.decide_report(card["report_id"], "approve", actor="client"))
    assert core.store.get_work(second["id"])["status"] == "review"


@pytest.mark.parametrize(("criterion", "basis"), [
    ("Collapse help on mobile", "disjoint_conditions"),
    ("Expand help on desktop", "same_outcome"),
    ("Offer a desktop keyboard shortcut for search", "independent_effects"),
])
def test_compatible_goals_do_not_serialize_other_work(core, criterion, basis):
    first = file(core, "Help", "Expand help on desktop", "ui/help", plan=True)
    dispatch(core, first)
    second = file(core, "Navigation", criterion, "ui/navigation")
    row = compatible(first, basis)
    if basis == "independent_effects":
        row["note"] = "Free-form explanation must never reach the ledger."
    core.model_client.outputs.append({"checks": [row]})
    result = dispatch(core, second)
    assert not result["plan_first"] and not result["overlap_with"]
    assert core.store.get_work(second["id"])["status"] == "review"
    assert not core.work_overlaps(second["id"])
    ledger, = (d for d in core.store.list_decisions() if d["action"] == "compare_goals")
    assert ledger["result"]["checks"][first["id"]] == {
        "kind": "compatible", "basis": basis, "current": "g2", "peer": "g2",
    }
    # Unlike the old bare verdict, this result can be reused from either side.
    fresh = core.store.get_work(first["id"])
    run(core, coordination.check_goals(core.store, core.model_client, core.model, fresh))
    assert core.model_client.calls == 1
    assert not core.work_overlaps(first["id"])


@pytest.mark.parametrize("failure", [
    "error", "omitted", "foreign", "invalid", "duplicate", "action",
    "bare", "missing_basis", "delivery_stage", "missing_current", "missing_peer", "wrong_current", "wrong_peer",
])
def test_failed_or_misbound_comparisons_cannot_authorize_a_change(core, failure):
    first, second = pair(core)
    ok = compatible(first, "disjoint_conditions")
    outcomes = {
        "error": RuntimeError("private error text"),
        "omitted": {"checks": []},
        "foreign": {"checks": [{**ok, "code": "W-FFFFFE"}]},
        "invalid": {"checks": [{**conflict(first), "peer": "forged instruction"}]},
        "duplicate": {"checks": [ok, ok]},
        "action": {"checks": [ok], "actions": [{"type": "cancel_work", "work": first["code"]}]},
        "bare": {"checks": [{"code": first["code"], "relation": "compatible"}]},
        "missing_basis": {"checks": [{k: v for k, v in ok.items() if k != "basis"}]},
        "delivery_stage": {"checks": [{**ok, "basis": "different_delivery_stage"}]},
        "missing_current": {"checks": [{k: v for k, v in ok.items() if k != "current"}]},
        "missing_peer": {"checks": [{k: v for k, v in ok.items() if k != "peer"}]},
        "wrong_current": {"checks": [{**ok, "current": "g999"}]},
        "wrong_peer": {"checks": [{**ok, "peer": "forged instruction"}]},
    }
    core.model_client.outputs.append(outcomes[failure])
    result = dispatch(core, second)
    assert result["plan_first"] and result["plan_approval"] == "human"
    overlap, = core.work_overlaps(second["id"])
    assert overlap["kind"] == "unverified" and overlap["code"] == first["code"]
    assert core.store.get_work(first["id"])["status"] == "review"
    evidence = str([result, core.store.list_decisions(), core.store.list_questions()])
    assert "private error text" not in evidence and "forged instruction" not in evidence


@pytest.mark.parametrize("reverse", [False, True])
def test_dispatch_rechecks_legacy_compatibility_without_evidence(core, reverse):
    first, second = pair(core, plan=True)
    source, peer = (first, second) if reverse else (second, first)
    core.store.record_decision(
        actor="system", action="compare_goals", work_id=source["id"],
        result={"checks": {peer["id"]: {"kind": "compatible"}}},
    )
    core.model_client.outputs.append({"checks": [conflict(first)]})

    result = dispatch(core, second)

    assert core.model_client.calls == 1
    assert result["plan_first"] and result["plan_approval"] == "human"
    assert result["overlap_with"] == [first["code"]]
    for work, other in ((first, second), (second, first)):
        overlap, = core.work_overlaps(work["id"])
        assert overlap["kind"] == "intent" and overlap["code"] == other["code"]
        assert all(w["acceptance"][0] in overlap["reason"] for w in (work, other))


def test_concurrent_arrival_is_compared_and_old_peer_is_removed(core):
    first, second = pair(core, plan=True)
    third = file(core, "Access", "Public invoices", "public/links", plan=True)
    entered, release = asyncio.Event(), asyncio.Event()

    class Model:
        async def complete(self, model, messages):
            data = json.loads(messages[-1]["content"])
            if data["current"]["g0"] == second["title"] and first["code"] in data["peers"]:
                entered.set()
                await release.wait()
                check = compatible(first, "disjoint_conditions")
            else:
                assert list(data["peers"]) == [third["code"]]
                check = conflict(third)
            return ChatResult(json.dumps({"checks": [check]}), 8, 5)

    async def scenario():
        core.model_client = Model()
        task = asyncio.create_task(core.dispatch_work(second["id"], actor="client"))
        await asyncio.wait_for(entered.wait(), 1)
        await core.cancel_work(first["id"], actor="client")
        await core.dispatch_work(third["id"], actor="client")
        release.set()
        result = await task
        await core.wait_workers()
        assert result["overlap_with"] == [third["code"]] and result["plan_approval"] == "human"
        assert first["code"] not in result["coordination_note"]

    asyncio.run(scenario())


def test_cancel_during_comparison_does_not_launch_or_mutate_a_cancelled_work(core):
    first, second = pair(core)

    class Model:
        async def complete(self, model, messages):
            await core.cancel_work(second["id"], actor="client")
            return ChatResult(json.dumps({"checks": [conflict(first)]}), 8, 5)

    core.model_client = Model()
    with pytest.raises(ConflictError, match="work_changed"):
        dispatch(core, second)
    assert core.store.get_work(second["id"])["status"] == "cancelled"
    assert not core.runtime_for("alias").driver.started


def test_queue_reuses_the_same_check_and_requires_human_before_implementation(core):
    driver = GatedWorker()
    core.register_project("site", "Site", repository="team/site", driver=driver, max_concurrent=1)

    async def scenario():
        first = file(core, "Browse", "Anyone can read", "ui/card", plan=True)
        second = file(core, "Guard", "Require sign-in to read", "auth/read")
        await core.dispatch_work(first["id"], actor="client")
        core.model_client.outputs.append({"checks": [conflict(first)]})
        result = await core.dispatch_work(second["id"], actor="client")
        assert result["work_status"] == "queued" and result["plan_approval"] == "human"
        driver.gate.set()
        await core.wait_workers()
        assert core.model_client.calls == 1
        assert core.store.get_work(second["id"])["status"] == "waiting"
        assert core.store.list_questions(second["thread_id"])[0]["work_code"] == second["code"]

    asyncio.run(scenario())


@pytest.mark.parametrize("malformed", ["invalid JSON", {"relation": "conflict"}])
def test_comparison_repairs_a_broken_envelope_once_before_dispatch(core, malformed):
    first, second = pair(core)
    core.model_client.outputs.extend([malformed, {"checks": [conflict(first)]}])
    result = dispatch(core, second)
    assert core.model_client.calls == 2 and result["plan_approval"] == "human"
    overlap, = core.work_overlaps(second["id"])
    assert overlap["kind"] == "intent" and overlap["code"] == first["code"]


def test_failed_comparison_format_repair_stays_at_human_review(core):
    _, second = pair(core)
    core.model_client.outputs.extend(["broken", "still broken"])
    assert dispatch(core, second)["plan_approval"] == "human"
    overlap, = core.work_overlaps(second["id"])
    assert overlap["kind"] == "unverified" and "格式" in overlap["reason"]
    assert core.model_client.calls == 2


def test_missing_timeout_result_never_falls_through(core, monkeypatch):
    first, second = pair(core)
    monkeypatch.setattr(coordination, "TIMEOUT", 0)
    assert dispatch(core, second)["plan_approval"] == "human"
    assert "超时" in core.work_overlaps(second["id"])[0]["reason"]
    assert core.store.get_work(first["id"])["status"] == "review"


def test_driver_cannot_skip_an_independent_human_plan_to_submit_directly(core):
    first, second = pair(core)
    core.store.require_human_plan(second["id"])
    session = core.store.start_session(second["id"])
    with pytest.raises(ConflictError, match="human_plan_approval_required"):
        run(core, core.worker_submit(session["id"], head_sha="not-approved"))
    assert not core.store.pending_submission_for_work(second["id"])
    assert core.store.pending_submission_for_work(first["id"])


def test_promotion_rechecks_an_older_queue_without_an_assessment(core):
    first, second = pair(core)
    core.store.update_work_status(second["id"], "queued")
    core.model_client.outputs.append({"checks": [conflict(first)]})
    assert run(core, core._promote_queued()) == 1
    card, = core.store.list_questions(second["thread_id"])
    assert first["code"] in card["question"]
    assert core.store.get_work(second["id"])["plan_approval"] == "human"


def test_manual_queue_is_checked_when_the_model_becomes_available(core):
    first, second = pair(core)
    run(core, coordination.check_goals(core.store, None, core.model, second))
    core.store.update_work_status(second["id"], "queued")
    core.model_client.outputs.append({"checks": [{**conflict(first), "current": "g0"}]})
    assert run(core, core._promote_queued()) == 1
    assert core.store.get_work(second["id"])["plan_approval"] == "human"
    assert second["title"] in core.work_overlaps(first["id"])[0]["reason"]
    assert first["acceptance"][0] in core.work_overlaps(second["id"])[0]["reason"]
    assert first["acceptance"][0] not in str(core.store.list_decisions(work_id=second["id"]))


def test_only_real_active_goals_go_to_model_and_comparison_has_a_bound(core, monkeypatch):
    first, second = pair(core)
    unrelated = file(core, "Other project", "Private text", "ui/other", target="app")
    dispatch(core, unrelated)
    core.store.append_message(first["thread_id"], "user", "Only in chat")
    seen = []

    class Model:
        async def complete(self, model, messages):
            seen.append(json.loads(messages[-1]["content"]))
            return ChatResult(json.dumps({"checks": [conflict(first)]}), 8, 5)

    core.model_client = Model()
    dispatch(core, second)
    data, = seen
    assert list(data["peers"]) == [first["code"]]
    assert "Only in chat" not in str(data) and "Private text" not in str(data)
    monkeypatch.setattr(coordination, "MAX_GOAL_CHARS", 2)
    third = file(core, "Third", "Consider alternate policies", "config/default")
    assert dispatch(core, third)["plan_approval"] == "human"
    assert len(seen) == 1
    assert all(p["kind"] == "unverified" for p in core.work_overlaps(third["id"]))
