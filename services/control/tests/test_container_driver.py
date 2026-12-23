"""The container driver against a real temporary git repo and a fake container runtime."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest
from agent_helpers import FunctionModel, context_of, run, settle

from skein.agent import AgentStore, SuperAgent
from skein.agent.container_driver import ContainerWorkerDriver
from skein.config import Config

FAKE_RUNTIME = Path(__file__).with_name("fake_container_runtime.py")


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
    pathlib.Path('src/app.txt').write_text('hello from container\\n', encoding='utf-8')
    print('implemented')
""",
        encoding="utf-8",
    )
    verify = tmp_path / "verify.py"
    verify.write_text(
        "from pathlib import Path\nassert Path('src/app.txt').read_text().strip() == 'hello from container'\n",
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


def test_container_driver_runs_plan_and_implementation_with_mounts(tmp_path, monkeypatch):
    log_path = tmp_path / "runtime.jsonl"
    monkeypatch.setenv("FAKE_RUNTIME_LOG", str(log_path))
    monkeypatch.setenv("SKEIN_TOKEN", "must-not-enter-container")
    repo, agent_command, verify_command, git = _fake_agent_repo(tmp_path)
    driver = ContainerWorkerDriver(
        image="example/worker:latest",
        repo_path=repo,
        worktree_root=tmp_path / "worktrees",
        agent_command=agent_command,
        verify_command=verify_command,
        pass_through=(),
        runtime=[sys.executable, str(FAKE_RUNTIME)],
        network="none",
        container_options=["--memory", "512m"],
    )
    store = AgentStore.open(tmp_path / "container.db")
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
        approved = run(core, core.decide_report(report["id"], "approve", actor="client", note="go"))
        assert approved["resumed"] is True
        work = store.list_works(limit=5)[0]
        submission = store.pending_submission_for_work(work["id"])
        assert submission is not None
        assert submission["verification"]["state"] == "passed"
        assert submission["changed_files"] == ["src/app.txt"]
        content = subprocess.run(
            [*git, "show", f"{submission['branch']}:src/app.txt"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        assert content.strip() == "hello from container"

        invocations = [
            json.loads(line)
            for line in log_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        runs = [item for item in invocations if item["kind"] == "run"]
        assert len(runs) == 3  # plan, implement, verify
        for entry in runs:
            assert entry["image"] == "example/worker:latest"
            assert entry["network"] == "none"
            assert "/workspace" in entry["mounts"]
            assert entry["mounts"]["/home/worker"].endswith(".home")
            assert "--memory" in entry["options"]
            env_keys = set(entry["env"])
            assert "HOME" in env_keys and entry["env"]["HOME"] == "/home/worker"
            assert "SKEIN_TOKEN" not in env_keys
        verify_call = runs[-1]
        assert verify_call["entrypoint"] == "/bin/sh"
        assert verify_call["command"][0] == "-lc"
    finally:
        core.close()


def test_container_config_validation_and_defaults():
    cfg = Config.from_env({})
    assert cfg.agent_worker == "off"
    assert cfg.agent_container_network == "none"
    assert cfg.agent_container_workdir == "/workspace"
    assert cfg.agent_container_runtime == "docker"
    assert cfg.agent_container_options == []

    base = {
        "SKEIN_AGENT_WORKER": "container",
        "SKEIN_AGENT_REPO": "/tmp/repo",
        "SKEIN_AGENT_COMMAND": '["agent","{prompt}"]',
    }
    with pytest.raises(ValueError, match="SKEIN_AGENT_CONTAINER_IMAGE"):
        Config.from_env(base)

    cfg = Config.from_env(
        {
            **base,
            "SKEIN_AGENT_CONTAINER_IMAGE": "example/worker:1",
            "SKEIN_AGENT_CONTAINER_NETWORK": "bridge",
            "SKEIN_AGENT_CONTAINER_OPTIONS": '["--memory","1g"]',
        }
    )
    assert cfg.agent_worker == "container"
    assert cfg.agent_container_image == "example/worker:1"
    assert cfg.agent_container_network == "bridge"
    assert cfg.agent_container_options == ["--memory", "1g"]


def test_container_verify_failure_is_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_RUNTIME_LOG", str(tmp_path / "runtime.jsonl"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.txt").write_text("x\n", encoding="utf-8")
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "config", "user.name", "Test"], check=True)
    subprocess.run([*git, "config", "user.email", "test@example.invalid"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)
    driver = ContainerWorkerDriver(
        image="img",
        repo_path=repo,
        worktree_root=tmp_path / "wt",
        agent_command=["true"],
        verify_command="exit 7",
        runtime=[sys.executable, str(FAKE_RUNTIME)],
    )
    worktree = tmp_path / "wt" / "ws-1"
    home = tmp_path / "wt" / "ws-1.home"
    worktree.mkdir(parents=True)
    home.mkdir(parents=True)
    result = asyncio.run(driver._run_verify(worktree, home))
    assert result["state"] == "failed"
    assert result["exit_code"] == 7
