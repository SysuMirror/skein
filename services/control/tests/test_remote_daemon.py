"""Remote daemon driver: end-to-end offline through the daemon ASGI app."""

from __future__ import annotations

import asyncio
import subprocess
import sys

import httpx
import pytest
from agent_helpers import FunctionModel, context_of, run, settle

from skein.agent import AgentStore, SuperAgent
from skein.agent.daemon import build_driver_factory, create_daemon_app
from skein.agent.remote_daemon_driver import RemoteDaemonWorkerDriver
from skein.agent.worker import WorkerUnavailable
from skein.config import Config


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
    pathlib.Path('src/app.txt').write_text('hello from daemon\\n', encoding='utf-8')
    print('implemented')
""",
        encoding="utf-8",
    )
    verify = tmp_path / "verify.py"
    verify.write_text(
        "from pathlib import Path\nassert Path('src/app.txt').read_text().strip() == 'hello from daemon'\n",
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
                replies.append({"event": event["id"], "text": "plan first"})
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


def test_remote_daemon_driver_end_to_end_with_node_token(tmp_path):
    repo, agent_command, verify_command, git = _fake_agent_repo(tmp_path)
    worktrees = tmp_path / "remote-worktrees"
    factory = build_driver_factory(
        repo=str(repo),
        worktrees=str(worktrees),
        agent_command=agent_command,
        verify_command=verify_command,
    )
    token = "node-token-for-tests"
    app = create_daemon_app(factory, token=token)
    driver = RemoteDaemonWorkerDriver(
        base_url="http://daemon.invalid",
        token=token,
        transport=httpx.ASGITransport(app=app),
        timeout_s=60,
    )
    store = AgentStore.open(tmp_path / "remote.db")
    core = SuperAgent(
        store,
        model_client=FunctionModel(_plan_first_handler("Add greeting")),
        driver=driver,
        pulse_interval_s=0,
    )
    try:
        run(core, core.chat("add a greeting"))
        settle(core)
        report = store.list_open_reports(limit=5)[0]
        assert report["kind"] == "plan"
        work = store.list_works(limit=5)[0]
        approved = run(core, core.decide_report(report["id"], "approve", actor="client", note="go"))
        assert approved["resumed"] is True
        submission = store.pending_submission_for_work(work["id"])
        assert submission is not None
        assert submission["verification"]["state"] == "passed"
        assert submission["changed_files"] == ["src/app.txt"]
        rerun = run(core, core.verify_submission(work["code"], actor="reviewer"))
        assert rerun["verification"]["rerun"]["state"] == "passed"
        content = subprocess.run(
            [*git, "show", f"{submission['branch']}:src/app.txt"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        assert content.strip() == "hello from daemon"
        reviewed = asyncio.run(core.review(work["code"], "approve", actor="reviewer", note="ok"))
        assert reviewed["work_status"] == "done"
        assert not (worktrees / submission["session_id"]).exists()
        assert not (worktrees / f"{submission['session_id']}.json").exists()
    finally:
        core.close()


def test_daemon_rejects_missing_or_wrong_token(tmp_path):
    repo, agent_command, verify_command, _ = _fake_agent_repo(tmp_path)
    factory = build_driver_factory(
        repo=str(repo),
        worktrees=str(tmp_path / "wt"),
        agent_command=agent_command,
        verify_command=verify_command,
    )
    app = create_daemon_app(factory, token="right-token")

    async def probes():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://daemon.invalid") as client:
            health = await client.get("/health")
            assert health.status_code == 200 and health.json()["ok"] is True
            missing = await client.post("/v1/start", json={"session": {}, "work": {}})
            assert missing.status_code == 401
            wrong = await client.post(
                "/v1/start",
                headers={"Authorization": "Bearer wrong"},
                json={"session": {}, "work": {}},
            )
            assert wrong.status_code == 401

    asyncio.run(probes())
    driver = RemoteDaemonWorkerDriver(
        base_url="http://daemon.invalid",
        token="wrong-token",
        transport=httpx.ASGITransport(app=app),
    )
    store = AgentStore.open(tmp_path / "auth.db")
    core = SuperAgent(store, model_client=None, driver=driver, pulse_interval_s=0)
    driver.bind(core)
    try:
        thread = store.ensure_thread("console", "primary")
        session = store.create_project_session(title="P")
        work = store.create_work(session_id=session["id"], thread_id=thread["id"], title="W")
        from skein.agent.models import SessionSnapshot, work_snapshot

        with pytest.raises(WorkerUnavailable, match="daemon_auth_failed"):
            asyncio.run(
                driver.start(
                    SessionSnapshot(id="ws_x", work_id=work["id"], status="active"),
                    work_snapshot(work),
                )
            )
    finally:
        core.close()


def test_daemon_config_validation():
    base = {
        "SKEIN_AGENT_WORKER": "daemon",
        "SKEIN_AGENT_DAEMON_URL": "http://127.0.0.1:7901",
        "SKEIN_AGENT_DAEMON_TOKEN": "node-token",
    }
    cfg = Config.from_env(base)
    assert cfg.agent_worker == "daemon"
    assert cfg.agent_daemon_timeout_s == 900.0
    with pytest.raises(ValueError, match="SKEIN_AGENT_DAEMON_TOKEN"):
        Config.from_env({k: v for k, v in base.items() if k != "SKEIN_AGENT_DAEMON_TOKEN"})
    with pytest.raises(ValueError, match="SKEIN_AGENT_DAEMON_URL"):
        Config.from_env({**base, "SKEIN_AGENT_DAEMON_URL": "ftp://example.invalid"})
