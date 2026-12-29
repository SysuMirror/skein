"""Count real database statements for a populated approval queue."""

from contextlib import contextmanager

import pytest

from skein.agent import AgentStore, SuperAgent, models


@pytest.fixture()
def core():
    agent = SuperAgent(AgentStore.open(":memory:"), pulse_interval_s=0)
    try:
        yield agent
    finally:
        agent.close()


@contextmanager
def selects(store):
    trace = []
    store._conn.set_trace_callback(lambda sql: trace.append(sql) if sql.startswith("SELECT") else None)
    try:
        yield trace
    finally:
        store._conn.set_trace_callback(None)


def file(core, index, *, review=False, repo="team/demo"):
    store = core.store
    thread = core.create_thread()["id"]
    session = core.create_project_session(title=f"Goal {index}", thread_id=thread)
    work = store.create_work(
        session_id=session["id"], thread_id=thread, title=f"Work {index}",
        project=f"site{index}", repository=repo, scope={"allow": [f"src/{index}"]},
        plan_first=not review, plan_approval="router" if review else "human",
    )
    run = store.start_session(work["id"])
    if review:
        sub = store.create_submission(
            work_id=work["id"], session_id=run["id"], head_sha=f"rev{index}",
            verification={"state": "failed", "rerun": {"state": "passed"}},
        )
        store.enqueue_inbox(run["id"], "follow up")
        return work, sub, None
    report, event = store.create_report(
        work_id=work["id"], session_id=run["id"], kind="plan", summary=f"Plan {index}",
    )
    return work, report, event


@pytest.mark.parametrize("legacy", [False, True])
def test_one_answer_loads_only_its_event_and_plan(core, legacy):
    store = core.store
    work, report, event = file(core, 0)
    question_id = models.plan_question_id(report["id"])
    alias = "earlier-card"
    store.record_decision(
        actor="router", action="ask_user", event_id=event["id"], report_id=report["id"],
        args={"options": models.plan_question(work["code"], "old")["options"]},
        result={"ok": True, "question_id": alias},
    )
    for i in range(1, 31):
        file(core, i)
    with selects(store) as trace:
        core.answer_question(alias if legacy else question_id, ["驳回"], thread_id=work["thread_id"])
    assert len(trace) <= 15
    assert all("compare_goals" not in sql for sql in trace)
    ledger, = [sql for sql in trace if "FROM decisions d JOIN events" in sql]
    assert event["id"] in ledger
    plan, = [sql for sql in trace if "JOIN work_plan_approval" in sql]
    assert report["id"] in plan
    with pytest.raises(ValueError, match="question_not_found"):
        core.answer_question(question_id if legacy else alias, ["批准"])
    assert len(store.list_questions()) == 30


def test_todos_use_one_projection_per_source_and_no_chat_plan_rebuild(core):
    store = core.store
    for i in range(201):
        file(core, i)
    for i in range(201, 215):
        file(core, i, review=True)
    with selects(store) as trace:
        result = core.todos()
    assert len(trace) <= 6
    assert all("compare_goals" not in sql and "r.proposal" not in sql for sql in trace)
    assert result["counts"]["reports"] == 201
    assert result["counts"]["submissions"] == 14
    assert result["counts"]["total"] == 215
    sub = next(item for item in result["todos"] if item["title"] == "Work 202")
    assert sub["pending_followups"] == 1 and sub["blocked"]
    assert sub["verification_state"] == "passed" and sub["project_session"]["title"] == "Goal 202"


def test_clarification_matches_only_the_decoded_id_and_its_thread(core):
    store = core.store
    decoy, _ = core.post_message(core.create_thread()["id"], "Other")
    store.record_decision(
        actor="router", action="ask_user", event_id=decoy["id"],
        result={"question_id": "q_123", "note": "q_12"},
    )
    thread = core.create_thread()["id"]
    target, _ = core.post_message(thread, "Clarify")
    store.record_decision(
        actor="router", action="ask_user", event_id=target["id"], result={"question_id": "q_12"},
    )
    with selects(store) as trace:
        core.answer_question("q_12", [], "Details", thread_id=thread)
    assert all("work_plan_approval" not in sql for sql in trace)
    assert [question["id"] for question in store.list_questions()] == ["q_123"]


def test_processing_votes_share_one_status_query_and_failed_vote_reopens(core):
    for index in range(20):
        _, report, _ = file(core, index)
        question_id = models.plan_question_id(report["id"])
        answer = core.answer_question(question_id, ["驳回"])
        if index % 2:
            core.store.mark_event_status(answer["event_id"], models.EVENT_PROCESSING)
    core.store.mark_event_status(answer["event_id"], models.EVENT_FAILED)
    with selects(core.store) as trace:
        cards = core.store.list_questions()
    assert [card["id"] for card in cards] == [question_id]
    assert len(trace) <= 5


def test_cards_batch_peer_evidence_and_keep_direction_and_repo_boundaries(core):
    first, _, _ = file(core, 0)
    second, _, _ = file(core, 1, repo="Team/Demo")
    for i in range(2, 32):
        file(core, i, repo=f"team/other{i}")
    core.store.record_decision(
        actor="system", action="compare_goals", work_id=second["id"],
        result={"checks": {first["id"]: {"kind": "intent", "current": "g0", "peer": "g0"}}},
    )
    with selects(core.store) as trace:
        cards = core.store.list_questions()
    assert len(trace) <= 5 and len(cards) == 32
    prompts = {card["work_code"]: card["question"] for card in cards}
    for subject, peer in ((first, second), (second, first)):
        prompt = prompts[subject["code"]]
        assert peer["code"] in prompt
        assert prompt.index(subject["title"]) < prompt.index(peer["title"])
        assert core.store.list_questions(subject["thread_id"])[0]["question"] == prompt
    assert all("目标可能冲突" not in c["question"] for c in cards if c["work_id"] not in {first["id"], second["id"]})
