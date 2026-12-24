"""Offline independent review, automatic correction, and approval gates."""

import asyncio
import json

import pytest
from agent_helpers import FunctionModel, ScriptedModel, run
from test_core_flow import make_core, make_thread_session, make_work
from test_local_driver import _fake_agent_repo

from skein.agent import acceptance
from skein.agent.local_driver import LocalWorktreeWorkerDriver
from skein.agent.store import ConflictError
from skein.config import Config


def item(index, state="met", line=1):
    return {"id": index, "state": state, "line": line, "evidence": "check edge case"}


def test_opt_in_only_with_worktree_drivers():
    assert Config.from_env({}).agent_acceptance == "off"
    for value in ("invalid", "repair"):
        with pytest.raises(ValueError, match="SKEIN_AGENT_ACCEPTANCE"):
            Config.from_env({"SKEIN_AGENT_ACCEPTANCE": value})
    cfg = Config.from_env({
        "SKEIN_AGENT_WORKER": "local", "SKEIN_AGENT_REPO": "/repo",
        "SKEIN_AGENT_COMMAND": '["worker"]', "SKEIN_AGENT_ACCEPTANCE": "review",
    })
    assert cfg.agent_acceptance == "review"


def test_green_suites_missing_user_requirement_repair_once_same_branch(tmp_path):
    repo, cmd, verify, _ = _fake_agent_repo(tmp_path)
    agent = tmp_path / "fake_agent.py"
    agent.write_text(
        "import sys, pathlib\n"
        "pathlib.Path('src/app.txt').write_text('hello from agent\\n')\n"
        "if 'Independent review' in sys.argv[1]:\n"
        "    pathlib.Path('src/edge.txt').write_text('handled')\n",
        encoding="utf8",
    )
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo, worktree_root=tmp_path / "trees", agent_command=cmd, verify_command=verify,
    )

    def answer(messages):
        data = json.loads(messages[1]["content"])
        assert data["requirements"][0]["text"] == "greeting plus edge case"
        assert "TEST overall passed" in data["evidence"]
        lines = data["evidence"].splitlines()
        test_line = next(i for i, line in enumerate(lines, 1) if "TEST overall" in line)
        edge = next((i for i, line in enumerate(lines, 1) if "+handled" in line), 0)
        return {"items": [item(1, "met" if edge else "missing", edge), item(2, line=test_line)]}

    model = FunctionModel(answer)
    with make_core(tmp_path, model=model, driver=driver, acceptance_mode="repair") as (core, store, _):
        thread, session = make_thread_session(core)
        event, _ = core.post_message(thread["id"], "greeting plus edge case", actor="user")
        work = make_work(core, session, thread, acceptance=["tests pass"], origin_event_id=event["id"])
        run(core, core.dispatch_work(work["code"], actor="user"))
        submission, = store.list_submissions_for_work(work["id"])
        assert submission["status"] == "pending" and submission["verification"]["state"] == "passed"
        assert submission["verification"]["acceptance"]["repairs"] == 1
        assert "src/edge.txt" in submission["changed_files"]
        assert len(store.list_sessions(work_id=work["id"])) == 1
        assert store.autonomous_launches(thread["id"]) == 1
        assert model.calls == 2
        assert [d["action"] for d in store.list_decisions()].count("worker_submit") == 1


class Evidence:
    async def acceptance_diff(self, session_id, head):
        return "+code token=verysecret"


@pytest.mark.parametrize("bad", [
    {}, {"items": [item(1)]}, {"items": [item(1), item(1)]},
    {"items": [item(1, line=999), item(2)]}, {"items": [item(1, line=0), item(2)]},
    {"items": [item(1, "uncertain"), item(2)]}, RuntimeError("model unavailable"),
])
def test_untrusted_or_incomplete_verdict_never_passes_or_relaunches(tmp_path, bad):
    with make_core(tmp_path, model=ScriptedModel([bad, bad]), acceptance_mode="repair") as (core, store, _):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread)
        verification = {"state": "passed"}
        feedback = asyncio.run(acceptance.assess(
            core, Evidence(), core._brief(work), "sid", "head", ["src/a"], verification,
        ))
        assert not feedback and verification["state"] == "failed"
        assert not store.repair_heads("sid")


def test_repair_limit_and_same_head_do_not_loop(tmp_path):
    response = {"items": [item(1, "missing"), item(2)]}
    with make_core(tmp_path, model=ScriptedModel([response] * 4), acceptance_mode="repair") as (core, store, _):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread)
        for head, repair in [("a", True), ("a", False), ("b", True), ("c", False)]:
            check = {"state": "passed"}
            note = asyncio.run(acceptance.assess(
                core, Evidence(), core._brief(work), "sid", head, ["src/a"], check,
            ))
            assert bool(note) == repair and check["state"] == "failed"
            assert "verysecret" not in str(check)
        assert store.repair_heads("sid") == ["a", "b"]


def test_review_only_blocks_approval_even_after_passing_test_rerun(tmp_path):
    repo, cmd, verify, _ = _fake_agent_repo(tmp_path)
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo, worktree_root=tmp_path / "trees", agent_command=cmd, verify_command=verify,
    )
    model = ScriptedModel([{"items": [item(1, "missing"), item(2)]}])
    with make_core(tmp_path, driver=driver, model=model, acceptance_mode="review") as (core, store, _):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread)
        run(core, core.dispatch_work(work["code"], actor="u1"))
        sub = run(core, core.verify_submission(work["code"]))
        assert sub["verification"]["rerun"]["state"] == "failed"
        assert not store.repair_heads(sub["session_id"])
        with pytest.raises(ConflictError, match="gate_blocked"):
            run(core, core.review(work["code"], "approve", actor="u1"))


def test_silent_router_retries_once_and_retains_original_update(tmp_path):
    model = ScriptedModel([{}, {}])
    with make_core(tmp_path, model=model, acceptance_mode="review") as (core, store, _):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread, plan_first=True)
        run(core, core.dispatch_work(work["code"], actor="u1"))
        store._conn.execute("UPDATE events SET status = 'done'")
        event, _ = core.post_message(thread["id"], "sort, break ties by seat", actor="u1", to_router=True)
        model.outputs[-1] = {"actions": [{"type": "steer_worker", "work": work["code"], "text": "sort"}]}
        run(core, core.run_once())
        assert model.calls == 2
        sid = store.live_session_for_work(work["id"])["id"]
        assert store.consume_inbox(sid)[0]["source_event_id"] == event["id"]
        assert store.acceptance_updates(sid) == ["sort, break ties by seat"]


def test_only_test_log_citations_cannot_prove_implementation(tmp_path):
    response = {"items": [item(1, line=2), item(2, line=2)]}
    with make_core(tmp_path, model=ScriptedModel([response] * 2), acceptance_mode="repair") as (core, _, _d):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread)
        check = {"state": "passed"}
        assert not asyncio.run(acceptance.assess(
            core, Evidence(), core._brief(work), "sid", "a", ["src/a"], check,
        ))
        assert check["state"] == "failed"


def test_scope_uncovered_and_budget_do_not_launch_repairs(tmp_path):
    from skein.agent.models import MAX_AUTONOMOUS_LAUNCHES

    model = ScriptedModel([{"items": [item(1, "missing"), item(2)]}])
    with make_core(tmp_path, model=model, acceptance_mode="repair") as (core, store, _):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread)
        for _ in range(MAX_AUTONOMOUS_LAUNCHES):
            store.record_decision(actor="router", action="dispatch_work", result={"ok": True}, work_id=work["id"])
        for files, data in [(["other"], {}), (["src/x"], {"uncovered": ["src/x"]}), (["src/x"], {})]:
            check = {"state": "passed", **data}
            assert not asyncio.run(acceptance.assess(
                core, Evidence(), core._brief(work), "sid", "a", files, check,
            ))
            assert check["acceptance"]["reason"] and check["state"] == "failed"
        assert model.calls == 1


def test_retry_inconclusive_review_without_launching_worker(tmp_path):
    repo, cmd, verify, _ = _fake_agent_repo(tmp_path)
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo, worktree_root=tmp_path / "trees", agent_command=cmd, verify_command=verify,
    )

    def answer(messages):
        if model.calls == 1:
            return RuntimeError("temporary failure")
        lines = json.loads(messages[1]["content"])["evidence"].splitlines()
        code = next(i for i, line in enumerate(lines, 1) if "+hello from agent" in line)
        return {"items": [item(1, line=code), item(2, line=code)]}

    model = FunctionModel(answer)
    with make_core(tmp_path, model=model, driver=driver, acceptance_mode="repair") as (core, store, _):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread)
        run(core, core.dispatch_work(work["code"], actor="u1"))
        sub = run(core, core.verify_submission(work["code"]))
        assert sub["verification"]["state"] == "failed"
        assert sub["verification"]["rerun"]["state"] == "passed"
        assert len(store.list_submissions_for_work(work["id"])) == 1
        assert not store.repair_heads(sub["session_id"])
