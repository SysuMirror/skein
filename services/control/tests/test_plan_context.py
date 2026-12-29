"""Exercise the actual planning prompts and recovery through a queued Router turn."""

import pytest
from agent_helpers import FunctionModel, run
from test_core_flow import make_core, make_thread_session, make_work


def _recorded_model(*answers):
    calls = []

    def respond(messages):
        calls.append(messages)
        return answers[len(calls) - 1]

    return FunctionModel(respond), calls


@pytest.mark.parametrize("later_count", [1, 14])
def test_plan_history_stops_before_the_request_even_with_a_backlog(tmp_path, later_count):
    model, calls = _recorded_model(
        {"reply": "The second option keeps drafts."},
        {"actions": [{"type": "create_work", "title": "Preserve drafts"}]},
    )
    with make_core(tmp_path, model=model) as (core, store, driver):
        for key in ("web", "app"):
            core.register_project(key, key, repository=f"team/{key}", driver=driver)
        thread, session = make_thread_session(core)
        other = make_work(
            core, session, thread, project="app", repository="team/app",
            title="Change the mobile toolbar", summary="Always discard offline edits",
        )
        core.post_message(thread["id"], "Compare two draft policies", target_project="web")
        assert run(core, core.run_once())["ok"]
        request = "Plan the second option"
        event, _ = core.post_message(thread["id"], request, target_project="web", mode="plan")
        for i in range(later_count):
            later, _ = core.post_message(
                thread["id"], f"Publish mobile update {i}", target_project="app",
            )

        turn = run(core, core.run_once())
        assert turn["ok"] and turn["events"] == [event["id"]]
        assert store.get_event(later["id"])["status"] == "pending"
        _, plan = calls
        prompt = "\n".join(msg["content"] for msg in plan)
        assert "The second option keeps drafts." in prompt
        assert prompt.count(request) == 1
        assert "Publish mobile update" not in prompt
        assert all(other[field] not in prompt for field in ("title", "summary", "code"))
        work, = [w for w in store.list_works() if w["id"] != other["id"]]
        assert work["project"] == "web" and work["plan_approval"] == "human"


def test_plan_without_selection_keeps_the_project_directory(tmp_path):
    model, calls = _recorded_model({"actions": [
        {"type": "create_work", "project": key, "title": f"Update {key} labels"}
        for key in ("web", "app")
    ]})
    with make_core(tmp_path, model=model) as (core, store, driver):
        for key in ("web", "app"):
            core.register_project(key, key, repository=f"team/{key}", driver=driver)
        thread = core.create_thread()
        core.post_message(thread["id"], "Plan label updates in both projects", mode="plan")
        assert run(core, core.run_once())["ok"]
        plan, = calls
        prompt = "\n".join(msg["content"] for msg in plan)
        assert all(repo in prompt for repo in ("team/web", "team/app"))
        works = store.list_works()
        assert sorted(w["project"] for w in works) == ["app", "web"]
        assert all(w["plan_first"] and w["plan_approval"] == "human" for w in works)


def test_non_json_plan_repairs_to_a_clarification_without_dispatch(tmp_path):
    model, calls = _recorded_model(
        "I need more information.", {"reply": "Which screen should change?"},
    )
    with make_core(tmp_path, model=model) as (core, store, driver):
        thread = core.create_thread()
        event, _ = core.post_message(thread["id"], "Plan a layout change", mode="plan")
        turn = run(core, core.run_once())
        assert turn["ok"] and turn["events"] == [event["id"]]
        original, retry = calls
        assert retry[:len(original)] == original
        repair = retry[-1]["content"].lower()
        assert "json" in repair and "replies" not in repair
        assert "Which screen should change?" in store.reply_for_event(event["id"])
        assert not store.list_works() and not driver.started and not store.pending_event_count()


def test_invalid_quoted_label_cannot_promote_a_nested_example_to_a_plan(tmp_path):
    malformed = (
        '{"summary":"Show "Help" first", "example":'
        '{"actions":[{"type":"create_work","title":"Unrequested example"}]}}'
    )
    model, calls = _recorded_model(malformed, {
        "actions": [{"type": "create_work", "title": 'Show "Help" first'}],
    })
    with make_core(tmp_path, model=model) as (core, store, driver):
        thread = core.create_thread()
        core.post_message(thread["id"], 'Plan showing "Help" first', mode="plan")
        assert run(core, core.run_once())["ok"]
        assert len(calls) == 2 and "escape" in calls[-1][-1]["content"].lower()
        work, = store.list_works()
        assert work["title"] == 'Show "Help" first' and work["plan_approval"] == "human"
        assert len(driver.started) == 1 and not driver.resumed
