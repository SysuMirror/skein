"""An interrupted dispatch belongs to the request that created it."""

import asyncio

import pytest
from agent_helpers import PlanFirstWorker, ScriptedModel, run

from skein.agent import AgentStore, SuperAgent


@pytest.fixture
def workspace():
    model = ScriptedModel([])
    core = SuperAgent(AgentStore.open(":memory:"), model_client=model, pulse_interval_s=0)
    try:
        for project in ("web", "api"):
            driver = PlanFirstWorker()
            driver.core = core
            core.register_project(project, project, repository=f"team/{project}", driver=driver)
        yield core, model, core.create_thread(actor="client")["id"]
    finally:
        core.close()


def create(project, **refs):
    return {"type": "create_work", "title": f"Change {project}", "project": project, **refs}


def test_two_client_messages_require_explicit_sources_before_writing(workspace):
    core, model, thread = workspace
    core.post_message(thread, "Change web", actor="client")
    core.post_message(thread, "Change api", actor="client")
    model.outputs.append({"actions": [create("web"), create("api")]})

    turn = run(core, core.run_once())

    assert len(turn["events"]) == len(turn["actions"]) == 2
    assert all(not result["ok"] and "event_required" in result["error"] for result in turn["actions"])
    assert not core.store.list_works()
    assert not core.store.list_project_sessions_for_thread(thread)


def test_two_explicit_sources_resume_once_each_after_both_writes(workspace, monkeypatch):
    core, model, thread = workspace
    sources = {
        project: core.post_message(thread, f"Change {project}", actor="client")[0]["id"]
        for project in ("web", "api")
    }
    model.outputs.append({"actions": [create(p, event=e) for p, e in sources.items()]})

    def interrupt(*args, **kwargs):
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(core.store, "finish_turn", interrupt)
        with pytest.raises(asyncio.CancelledError):
            run(core, core.run_once())

    assert run(core, core.recover())["events"] == 2
    for _ in sources:
        assert run(core, core.run_once())["recovered"]
    works = core.store.list_works()
    assert len(works) == 2 and {w["project"]: w["origin_event_id"] for w in works} == sources
    assert all(core.store.get_event(e)["status"] == "done" for e in sources.values())
    assert model.calls == 1


def test_correction_cannot_overwrite_the_other_project_in_an_interrupted_request(workspace):
    core, model, thread = workspace
    event, _ = core.post_message(thread, "Change web and api", actor="client")
    turn_id, events = core.store.claim_events()
    web = run(core, core.apply_router_action(create("web"), events, turn_id=turn_id, later=[create("api")]))
    # A client corrects the first work after it commits but before the Router files the second.
    correction = run(core, core.correct_work(web["work_id"], actor="client", title="Revised web"))

    assert run(core, core.recover())["events"] == 1
    assert run(core, core.run_once())["recovered"]

    works = core.store.list_works()
    assert sorted((w["project"], w["status"]) for w in works) == [
        ("api", "open"), ("web", "cancelled"), ("web", "open"),
    ]
    assert all(w["origin_event_id"] == event["id"] for w in works)
    assert core.store.get_work(correction["code"])["status"] == "open"
    assert core.store.get_event(event["id"])["status"] == "done" and model.calls == 0
