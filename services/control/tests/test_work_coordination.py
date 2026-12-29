"""Coordination follows a repository across goals, conversations and runtime keys."""

import asyncio

import pytest
from agent_helpers import PlanFirstWorker, run

from skein.agent import AgentStore, SuperAgent, models
from skein.agent.store import ConflictError


@pytest.fixture
def core():
    agent = SuperAgent(AgentStore.open(":memory:"), pulse_interval_s=0)
    for name, repository in (("site", "team/site"), ("alias", "Team/Site"), ("other", "team/other")):
        agent.register_project(name, name, repository=repository, driver=PlanFirstWorker())
    try:
        yield agent
    finally:
        agent.close()


def file(core, name, files, project="site", *, plan=False):
    return core.file_work(
        title=name, actor="user", thread_key=name, project=project,
        scope={"allow": files}, plan_first=plan,
    )


def dispatch(core, work):
    return run(core, core.dispatch_work(work["code"], actor="user"))


@pytest.mark.parametrize(("first", "second", "expected"), [
    ("**", "src/a", True), ("*.js", "src/app.js", True), ("src/[ab]", "src/b", True),
    ("src/?", "src/a", True), ("src/?.js", "src/abc.js", False),
    ("src/a", "src/abcd", False), ("./src/a", "src\\a", True),
    ("backend/**", "frontend/**", False), ("**/*.js", "src/**", True),
])
def test_scope_warning_uses_the_same_globs_as_verification(first, second, expected):
    left, right = {"allow": [first]}, {"allow": [second]}
    assert models.scopes_overlap(left, right) == models.scopes_overlap(right, left) == expected


def test_deny_rules_remove_matches():
    assert not models.scopes_overlap({"allow": ["**"], "deny": ["src/**"]}, {"allow": ["src/a"]})
    assert not models.scopes_overlap({"deny": ["src/**"]}, {"allow": ["src/a"]})


@pytest.mark.parametrize("project", ["site", "alias"])
def test_overlapping_files_in_different_goals_need_a_bound_choice(core, project):
    other = file(core, "Remove entry", ["./src/api.py", ".arch/**"], plan=True)
    dispatch(core, other)
    work = file(core, "Rename entry", ["src/api.py", "src/ui.py", ".arch/**"], project)
    result = dispatch(core, work)
    assert result["overlap_with"] == [other["code"]]
    assert result["plan_approval"] == "human" and result["plan_first"] is True
    assert core.store.get_work(work["code"])["status"] == "waiting"
    overlap, = core.work_overlaps(work["code"])
    assert overlap["files"] == ["src/api.py"] and overlap["code"] == other["code"]
    assert core._inspect_object(work["code"])["overlaps"] == [
        {"code": other["code"], "status": "waiting", "files": ["src/api.py"]},
    ]
    card, = core.store.list_questions(work["thread_id"])
    assert other["code"] in card["question"] and "src/api.py" in card["question"]
    assert other["code"] in core.runtime_for(project).driver.work_briefs[-1].runtime_note
    report = card["report_id"]
    with pytest.raises(ConflictError, match="human_plan_approval_required"):
        run(core, core._decide_report(report, "approve", actor="router", autonomous=True))
    message, _ = core.post_message(work["thread_id"], "yes", actor="client", to_router=True)
    vote = {"type": "decide_report", "report": report, "decision": "approve", "event": message["id"]}
    assert run(core, core.apply_router_action(vote, [message], turn_id="t"))["needs_plan_choice"]
    assert core.store.get_report(report)["status"] == "open"
    run(core, core.decide_report(report, "approve", actor="client"))
    assert core.store.pending_submission_for_work(work["id"])
    assert core.store.get_work(other["code"])["status"] == "waiting"


@pytest.mark.parametrize(("project", "files", "warn"), [
    ("other", ["src/api.py"], False), ("site", ["src/api.pyx"], False),
    ("site", ["**"], True), ("site", [], True), ("alias", ["src/*"], True),
])
def test_disjoint_and_unconfirmed_overlaps_keep_independent_execution(core, project, files, warn):
    original = file(core, "Existing", ["src/api.py"], plan=True)
    dispatch(core, original)
    work = file(core, "Another", files, project)
    result = dispatch(core, work)
    assert result["overlap_with"] == ([original["code"]] if warn else [])
    assert core.store.get_work(work["id"])["status"] == "review"


def test_pending_changed_files_count_even_when_the_original_scope_was_broad(core):
    original = file(core, "Waiting review", ["src/**"])
    dispatch(core, original)
    another = file(core, "New request", ["src/api.py"])
    assert dispatch(core, another)["plan_approval"] == "human"
    assert core.work_overlaps(original["code"])[0]["files"] == ["src/api.py"]
    run(core, core.review(original["code"], "approve", actor="client"))
    assert core.work_overlaps(another["code"]) == []


def test_later_assignment_protects_an_earlier_plan_from_automatic_approval(core):
    earlier = file(core, "First", ["src/api.py"], plan=True)
    assert dispatch(core, earlier)["plan_approval"] == "router"
    report, = core.store.list_open_reports()
    dispatch(core, file(core, "Second", ["src/api.py"], project="alias"))
    with pytest.raises(ConflictError, match="human_plan_approval_required"):
        run(core, core._decide_report(report["id"], "approve", actor="router", autonomous=True))
    card, = core.store.list_questions(earlier["thread_id"])
    assert card["report_id"] == report["id"] and not core.runtime_for("site").driver.resumed


def test_two_broad_requests_warn_about_real_overlap_when_both_submissions_arrive(core):
    first = file(core, "First", ["**"])
    second = file(core, "Second", [])
    dispatch(core, first)
    dispatch(core, second)
    peer, = core.work_overlaps(second["code"])
    assert peer["files"] == ["src/api.py"] and peer["status"] == "review"
    run(core, core.review(first["code"], "reject", actor="client"))
    assert core.work_overlaps(second["code"]) == []


def test_queue_promotion_rechecks_after_the_other_work_submits(core):
    async def scenario():
        core.runtime_for("site").max_concurrent = 1
        first = file(core, "First", ["src/**"])
        second = file(core, "Second", ["src/api.py"])
        await core.dispatch_work(first["code"], actor="user")
        result = await core.dispatch_work(second["code"], actor="user")
        assert result["work_status"] == "queued"
        await core.wait_workers()
        assert core.store.get_work(first["code"])["status"] == "review"
        assert core.store.get_work(second["code"])["status"] == "waiting"
        assert core.store.get_work(second["code"])["plan_approval"] == "human"
    asyncio.run(scenario())


def test_repository_aliases_serialize_integration_and_release(core):
    deliveries = [
        core.register_project(rt.key, rt.title, repository=rt.repository, delivery_command=["unused"]).delivery
        for rt in (core.runtime_for("site"), core.runtime_for("alias"), core.runtime_for("other"))
    ]
    assert deliveries[0].queue is deliveries[1].queue
    assert deliveries[0].queue is not deliveries[2].queue
