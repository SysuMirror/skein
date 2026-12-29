"""Per-project execution profiles: validation and isolation of project configuration."""

import pytest
from helpers import header_config

from skein.projects import project_profile


def _spec(repo):
    return {
        "agent": {
            "repo": str(repo),
            "worker": "local",
            "command": ["worker", "{prompt}"],
            "verify": "test",
            "acceptance": "repair",
            "delivery": ["deliver"],
        },
    }


def test_project_profile_builds_isolated_config(tmp_path):
    host = header_config(SKEIN_DB=str(tmp_path / "default.db"))
    (tmp_path / "one").mkdir()
    project = project_profile(host, "p-aaaa", "One", _spec(tmp_path / "one"))
    assert project.title == "One"
    assert project.config.db_path == str(tmp_path / "default.db")
    assert project.config.agent_worktrees == str(tmp_path / "projects" / "p-aaaa" / "workers")
    assert project.config.agent_verify == "test"
    assert project.config.agent_delivery == ["deliver"]


@pytest.mark.parametrize("invalid", ["key", "property", "agent", "unverified", "relative", "handler"])
def test_project_profile_rejects_invalid_spec(tmp_path, invalid):
    host = header_config(SKEIN_DB=str(tmp_path / "default.db"))
    key = "p-aaaa"
    spec = _spec(tmp_path / "one")
    if invalid == "key":
        key = "Bad Key!"
    if invalid == "property":
        spec["extra"] = True
    if invalid == "agent":
        spec["agent"]["unknown"] = 1
    if invalid == "unverified":
        spec["agent"]["verify"] = ""
    if invalid == "relative":
        spec["agent"]["repo"] = "relative/repo"
    if invalid == "handler":
        spec["preview_handler"] = "sys:version"
    with pytest.raises(ValueError):
        project_profile(host, key, "One", spec)


def test_one_conversation_dispatches_to_multiple_project_runtimes(tmp_path):
    import asyncio

    from agent_helpers import PlanFirstWorker, ScriptedModel

    from skein.agent import AgentStore, SuperAgent

    store = AgentStore.open(tmp_path / "core.db")
    first = PlanFirstWorker()
    second = PlanFirstWorker()
    model = ScriptedModel([
        {"replies": [], "actions": [
            {"type": "create_work", "project": "p-one", "title": "Frontend change",
             "plan_first": False, "dispatch": True},
            {"type": "create_work", "project": "p-two", "title": "Backend change",
             "plan_first": False, "dispatch": True},
        ]},
    ])
    core = SuperAgent(store, model_client=model, pulse_interval_s=0)
    core.register_project(
        "p-one", "Frontend", repository="team/frontend",
        driver=first, max_concurrent=2,
        architecture_provider=lambda _work: {
            "status": "ready", "text": "Frontend architecture",
        },
    )
    core.register_project(
        "p-two", "Backend", repository="team/backend",
        driver=second, max_concurrent=2,
    )
    try:
        assert [item["workers"] for item in core.project_summaries()] == [True, True]
        assert sorted(item["id"] for item in core.project_summaries()) == ["p-one", "p-two"]
        with pytest.raises(ValueError, match="project_required"):
            core.file_work(title="Ambiguous", actor="alice")
        thread = core.create_thread(title="Cross-project chat", actor="alice")
        core.post_message(str(thread["id"]), "Change both frontend and backend", actor="alice")

        async def scenario():
            await core.run_once()
            await core.wait_workers()

        asyncio.run(scenario())
        works = {work["title"]: work for work in store.list_works(limit=10)}
        assert works["Frontend change"]["project"] == "p-one"
        assert works["Backend change"]["project"] == "p-two"
        assert [item[1] for item in first.started] == [works["Frontend change"]["code"]]
        assert [item[1] for item in second.started] == [works["Backend change"]["code"]]
        assert first.work_briefs[0].project == "p-one"
        assert first.work_briefs[0].architecture["text"] == "Frontend architecture"
        assert second.work_briefs[0].project == "p-two"
        detail = core.get_thread_detail(str(thread["id"]))
        assert {work["code"] for work in detail["works"]} == {
            works["Frontend change"]["code"], works["Backend change"]["code"],
        }
        assert {work["project"] for work in detail["works"]} == {"p-one", "p-two"}
        assert core.list_projects()[0]["id"] == "p-one"
    finally:
        core.close()
