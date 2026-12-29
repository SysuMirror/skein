"""The local worktree driver against a real temporary git repository and a fake agent CLI."""

from __future__ import annotations

import asyncio
import subprocess
import sys

import pytest
from agent_helpers import FunctionModel, ScriptedModel, context_of, run, settle

from skein.agent import AgentStore, SuperAgent, acceptance
from skein.agent.local_driver import LocalWorktreeWorkerDriver
from skein.agent.store import ConflictError


def _fake_agent_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "src").mkdir()
    (repo / "src" / "app.txt").write_text("before\n", encoding="utf-8")
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "config", "user.name", "Test"], check=True)
    subprocess.run([*git, "config", "user.email", "test@example.invalid"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)

    agent = tmp_path / "fake_agent.py"
    agent.write_text(
        """import pathlib, sys
prompt = sys.argv[1]
if 'PLAN_ONLY' in prompt:
    print('investigating')
    print('Project memory: ' in prompt)
    print('SKEIN_PLAN: {"summary":"Add greeting","steps":["edit app.txt"],"files":["src/app.txt"],"verification":"check"}')
else:
    pathlib.Path('src/app.txt').write_text('hello from agent\\n', encoding='utf-8')
    print('implemented')
""",
        encoding="utf-8",
    )
    verify = tmp_path / "verify.py"
    verify.write_text(
        "from pathlib import Path\nassert Path('src/app.txt').read_text().strip() == 'hello from agent'\n",
        encoding="utf-8",
    )
    return repo, [sys.executable, "-u", str(agent), "{prompt}"], f'"{sys.executable}" "{verify}"', git


def _plan_first_handler(title):
    def handler(messages):
        ctx = context_of(messages)
        replies = []
        actions = []
        for event in ctx["events"]:
            if event["type"] == "message":
                replies.append({"event": event["id"], "text": "先出方案。"})
                actions.append(
                    {
                        "type": "create_work",
                        "event": event["id"],
                        "title": title,
                        "plan_first": True,
                        "dispatch": True,
                    }
                )
        return {"replies": replies, "actions": actions}

    return handler


def test_local_worktree_driver_runs_plan_then_implementation(tmp_path):
    repo, agent_command, verify_command, git = _fake_agent_repo(tmp_path)
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo,
        worktree_root=tmp_path / "worktrees",
        agent_command=agent_command,
        verify_command=verify_command,
    )
    store = AgentStore.open(tmp_path / "driver.db")
    core = SuperAgent(
        store,
        model_client=FunctionModel(_plan_first_handler("Add greeting")),
        driver=driver,
        pulse_interval_s=0,
    )
    # A session memory for the project is injected into the worker brief.
    thread = store.ensure_thread("console", "primary")
    session = store.create_project_session(title="Greeting")
    store.attach_thread(str(session["id"]), str(thread["id"]))
    store.remember(scope="session", scope_id=str(session["id"]), content="always add tests")
    try:
        run(core, core.chat("add a greeting"))
        settle(core)
        report = store.list_open_reports(limit=5)[0]
        work = store.list_works(limit=5)[0]
        assert report["kind"] == "plan"
        assert work["session_id"] == session["id"]

        approved = run(core, core.decide_report(report["id"], "approve", actor="client", note="go"))
        assert approved["resumed"] is True
        submission = store.pending_submission_for_work(work["id"])
        assert submission is not None
        assert submission["verification"]["state"] == "passed"
        assert submission["changed_files"] == ["src/app.txt"]
        assert submission["base_sha"]
        assert submission["scope_check"]["state"] == "skipped"
        content = subprocess.run(
            [*git, "show", f"{submission['branch']}:src/app.txt"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        assert content.strip() == "hello from agent"

        reviewed = asyncio.run(core.review(work["code"], "approve", actor="reviewer", note="ok"))
        assert reviewed["work_status"] == "done"
        assert not (tmp_path / "worktrees" / submission["session_id"]).exists()
        assert not (tmp_path / "worktrees" / f"{submission['session_id']}.home").exists()
        assert not (tmp_path / "worktrees" / f"{submission['session_id']}.json").exists()
    finally:
        core.close()


def test_plan_revision_supplies_previous_proposal_and_new_feedback(tmp_path):
    repo, command, _, _ = _fake_agent_repo(tmp_path)
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo, worktree_root=tmp_path / "workers", agent_command=command,
    )
    store = AgentStore.open(tmp_path / "revision.db")
    core = SuperAgent(store, driver=driver, pulse_interval_s=0)
    try:
        work = core.file_work(title="Greeting", actor="client", plan_first=True, plan_approval="human")
        run(core, core.dispatch_work(work["code"], actor="client"))
        original, = store.list_open_reports()
        (tmp_path / "fake_agent.py").write_text(
            """import sys
prompt = sys.argv[1]
assert prompt.startswith("PLAN_ONLY")
assert "edit app.txt" in prompt
assert "Include a negative test" in prompt
print('SKEIN_PLAN: {"summary":"Updated proposal"}')
""",
            encoding="utf-8",
        )
        run(core, core.decide_report(
            original["id"], "request_changes", actor="client", note="Include a negative test",
        ))
        revised, = store.list_open_reports()
        assert revised["summary"] == "Updated proposal"
        assert revised["session_id"] == original["session_id"]
        assert revised["id"] != original["id"]
        assert store.pending_submission_for_work(work["id"]) is None
    finally:
        core.close()


def test_local_worktree_driver_resumes_a_plan_approved_after_a_restart(tmp_path):
    repo, agent_command, verify_command, _ = _fake_agent_repo(tmp_path)
    db_path = tmp_path / "restart.db"
    worktrees = tmp_path / "worktrees"
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo,
        worktree_root=worktrees,
        agent_command=agent_command,
        verify_command=verify_command,
    )
    first = SuperAgent(
        AgentStore.open(db_path),
        model_client=FunctionModel(_plan_first_handler("Add greeting")),
        driver=driver,
        pulse_interval_s=0,
    )
    run(first, first.chat("add a greeting"))
    settle(first)
    report_id = first.store.list_open_reports(limit=5)[0]["id"]
    work = first.store.list_works(limit=5)[0]
    first.close()

    second = SuperAgent(
        AgentStore.open(db_path),
        model_client=ScriptedModel([]),
        driver=LocalWorktreeWorkerDriver(
            repo_path=repo,
            worktree_root=worktrees,
            agent_command=agent_command,
            verify_command=verify_command,
        ),
        pulse_interval_s=0,
    )
    try:
        recovered = asyncio.run(second.recover())
        assert recovered["events"] == 0 and recovered["sessions"] == 0
        approved = run(second, second.decide_report(report_id, "approve", actor="client", note="go"))
        assert approved["resumed"] is True
        submission = second.store.pending_submission_for_work(work["id"])
        assert submission is not None
        assert submission["verification"]["state"] == "passed"
        assert submission["changed_files"] == ["src/app.txt"]
        # Rerun verification in the still-live worktree.
        rerun = run(second, second.verify_submission(work["code"], actor="reviewer"))
        assert rerun["verification"]["rerun"]["state"] == "passed"
        assert rerun["verification"]["state"] == "passed"
    finally:
        second.close()


def test_stall_preserves_worktree_and_reruns_all_checks(tmp_path):
    import pytest

    from skein.agent.store import ConflictError

    repo, argv, baseline, _ = _fake_agent_repo(tmp_path)
    script = tmp_path / "fake_agent.py"
    script.write_text(
        """import pathlib, sys, time
path = pathlib.Path("src/app.txt")
if "Approved plan:" in sys.argv[1]:
    assert path.read_text() == "partial"
    path.write_text("hello from agent")
else:
    path.write_text("partial")
    while True:
        print("repeating investigation", flush=True)
        time.sleep(0.05)
""",
        encoding="utf-8",
    )
    rules = {"flows": {"paths": ["src/**"], "command": "exit 7"}}
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo, worktree_root=tmp_path / "trees", agent_command=argv,
        verify_command=baseline, verify_rules=rules, stall_timeout_s=1, agent_timeout_s=20,
    )
    store = AgentStore.open(tmp_path / "pause.db")
    core = SuperAgent(store, model_client=ScriptedModel([]), driver=driver, pulse_interval_s=0)

    async def scenario():
        work = core.file_work(title="repair", actor="user", plan_first=False)
        started = await core.dispatch_work(work["code"])
        await core.wait_workers()
        report, = store.list_open_reports(limit=5)
        assert report["proposal"]["reason"] == "implementation_stalled"
        assert store.get_work(work["id"])["status"] == "waiting"
        assert not await core.wait_workers()
        assert not store.pending_submission_for_work(work["id"])
        await core.decide_report(report["id"], "approve", actor="user", note="Use the partial edit")
        await core.wait_workers()
        submission = store.pending_submission_for_work(work["id"])
        assert submission["session_id"] == started["session_id"]
        verification = submission["verification"]
        assert [check["state"] for check in verification["checks"]] == ["passed", "failed"]
        with pytest.raises(ConflictError, match="gate_blocked"):
            await core.review(work["code"], "approve", actor="user")
        driver.verify_rules = {}
        missing = await core.verify_submission(work["code"])
        assert missing["verification"]["rerun"]["state"] == "failed"
        driver.verify_rules = {"flows": {"paths": ["src/**"], "command": "exit 0"}}
        rerun = (await core.verify_submission(work["code"]))["verification"]["rerun"]
        assert rerun["state"] == "passed"
        assert [check["name"] for check in rerun["checks"]] == ["baseline", "flows"]
        await core.review(work["code"], "approve", actor="user")

    try:
        asyncio.run(scenario())
    finally:
        core.close()


def test_progress_includes_repeated_dirty_edits_but_ignores_ignored_files(tmp_path):
    repo, argv, _, _ = _fake_agent_repo(tmp_path)
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo, worktree_root=tmp_path / "trees", agent_command=argv,
    )
    (repo / ".gitignore").write_text("trace.log\n", encoding="utf-8")
    target = repo / "src/app.txt"
    target.write_text("partial", encoding="utf-8")
    before = asyncio.run(driver._progress(repo))
    (repo / "trace.log").write_text("noise", encoding="utf-8")
    assert asyncio.run(driver._progress(repo)) == before
    target.write_text("more progress", encoding="utf-8")
    assert asyncio.run(driver._progress(repo)) != before


def test_worker_without_changes_reports_blocker_instead_of_submitting(tmp_path):
    repo, _, verify_command, _ = _fake_agent_repo(tmp_path)
    agent = tmp_path / "noop_agent.py"
    agent.write_text(
        "print('Repository mismatch first: the request targets another repository; no files changed')\n",
        encoding="utf-8",
    )
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo,
        worktree_root=tmp_path / "worktrees",
        agent_command=[sys.executable, "-u", str(agent), "{prompt}"],
        verify_command=verify_command,
    )
    store = AgentStore.open(tmp_path / "driver.db")
    core = SuperAgent(store, model_client=ScriptedModel([]), driver=driver, pulse_interval_s=0)
    try:
        thread = store.ensure_thread("console", "primary")
        session = store.create_project_session(title="Mismatch")
        store.attach_thread(str(session["id"]), str(thread["id"]))
        work = store.create_work(
            session_id=str(session["id"]), thread_id=str(thread["id"]), title="Edit UniSSO",
            summary="Change another repository's login page", acceptance=["placeholder changed"],
            scope={}, plan_first=False,
        )
        run(core, core.dispatch_work(work["code"], actor="u1"))
        settle(core)
        reports = store.list_open_reports(limit=5)
        assert any(
            report["kind"] == "blocker" and "Repository mismatch" in report["summary"]
            for report in reports
        )
        assert store.pending_submission_for_work(work["id"]) is None
    finally:
        core.close()


def test_router_context_includes_workspace(tmp_path):
    from skein.agent import context

    store = AgentStore.open(tmp_path / "ctx.db")
    try:
        bundle = context.build_router_context(
            store, [], workspace={"project": "狼人杀", "repository": "werewolf-mvp"},
        )
        assert bundle["workspace"] == {"project": "狼人杀", "repository": "werewolf-mvp"}
        assert "workspace" not in context.build_router_context(store, [])
    finally:
        store.close()


@pytest.mark.parametrize("fixed", [True, False])
def test_reviewer_corrections_survive_planning_and_implementation(tmp_path, fixed):
    repo, command, verify, _ = _fake_agent_repo(tmp_path)
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo, worktree_root=tmp_path / "workers", agent_command=command, verify_command=verify,
    )
    store = AgentStore.open(tmp_path / "revision.db")
    model = ScriptedModel([
        {"addressed": False, "gap": "Old prefix is still present"},
        {"addressed": fixed, "gap": "" if fixed else "Still present"},
    ])
    core = SuperAgent(store, driver=driver, model_client=model, pulse_interval_s=0)
    try:
        work = core.file_work(title="Greeting", actor="client", plan_first=True, plan_approval="human")
        run(core, core.dispatch_work(work["code"], actor="client"))
        original, = store.list_open_reports()
        (tmp_path / "fake_agent.py").write_text(
            '''import sys
from pathlib import Path
prompt = sys.argv[1]
assert "No prefix in the new greeting" in prompt
if prompt.startswith("PLAN_ONLY"):
    if "Old prefix is still present" in prompt:
        print('SKEIN_PLAN: {"summary":"Use just a greeting"}')
    else:
        print('SKEIN_PLAN: {"summary":"Keep old prefix"}')
else:
    assert "Use just a greeting" in prompt
    Path("src/app.txt").write_text("hello from agent")
''', encoding="utf-8",
        )
        correction = "No prefix in the new greeting"
        run(core, core.decide_report(original["id"], "request_changes", actor="client", note=correction))
        revised, = store.list_open_reports()
        assert model.calls == 2 and len(store.list_reports_for_work(work["id"])) == 2
        assert revised["session_id"] == original["session_id"]
        assert correction in acceptance.requirements_for(store, core._brief(work), original["session_id"])
        if fixed:
            run(core, core.decide_report(revised["id"], "approve", actor="client"))
            assert store.pending_submission_for_work(work["id"])["verification"]["state"] == "passed"
        else:
            card, = store.list_questions(work["thread_id"])
            assert {o["decision"] for o in card["options"]} == {"request_changes", "reject"}
            with pytest.raises(ConflictError, match="plan_revision_unresolved"):
                run(core, core.decide_report(revised["id"], "approve", actor="client"))
            assert not store.pending_submission_for_work(work["id"])
    finally:
        core.close()
