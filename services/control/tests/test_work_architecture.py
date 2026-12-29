"""Per-work architecture evidence: brief injection, submission storage and HTTP reads."""

from __future__ import annotations

import asyncio

from agent_helpers import ScriptedModel
from fastapi.testclient import TestClient
from helpers import TOKEN, default_authenticator, machine, signed_in

from skein.agent import AgentStore, SuperAgent
from skein.agent.local_driver import LocalWorktreeWorkerDriver
from skein.agent.models import WorkSnapshot
from skein.api import create_app

READY = {
    "status": "ready", "source": "modeling", "revision": "rev1",
    "summary": {"total": 1}, "text": "Architecture model is complete ...",
}

EVIDENCE = {
    "modeled": True,
    "base": "a" * 40,
    "head": "b" * 40,
    "base_revision": "revbase000000001",
    "after_revision": "revafter00000001",
    "changed": 1,
    "added_lines": 3,
    "removed_lines": 1,
    "annotations": {"added": 1, "resolved": 0, "removed": 0},
    "diagrams": [{
        "path": "context.mmd",
        "kind": "OVERVIEW",
        "layer": "architecture",
        "file_status": "modified",
        "base_ref": "a" * 12,
        "nodes": [{"id": "Api", "status": "modified", "before_label": "接口", "after_label": "新接口"}],
        "removed_nodes": [],
        "lines": [
            {"type": "del", "text": "  A --> Api", "old_line": 1},
            {"type": "add", "text": "  A --> NewApi", "new_line": 1},
        ],
        "annotation_changes": {
            "added": [{"id": "r1", "author": "ai", "kind": "impl", "status": "open",
                       "targets": ["NewApi"], "message": "待落码"}],
            "resolved": [],
            "removed": [],
        },
    }],
}


def _core(tmp_path, **kwargs):
    store = AgentStore.open(tmp_path / "agent.db")
    return SuperAgent(
        store, model_client=ScriptedModel([]), pulse_interval_s=0, **kwargs
    )


def _work(core):
    work = core.file_work(title="收敛接口", actor="u1", plan_first=False)
    session = core.store.start_session(work["id"])
    return work, session


def test_worker_brief_carries_ready_architecture_and_falls_back(tmp_path):
    work = {
        "id": "w1", "code": "W-1", "session_id": "s1", "thread_id": "t1",
        "title": "title", "summary": "sum", "status": "open", "plan_first": False,
    }
    ready = _core(tmp_path, architecture_provider=lambda _work: dict(READY))
    brief = ready._brief(work)
    assert brief.architecture["text"] == READY["text"]
    assert brief.architecture["source"] == "modeling"

    def failing(_work):
        raise RuntimeError("registry offline")

    for provider in (
        None,
        failing,
        lambda _work: None,
        lambda _work: {"status": "modeling", "text": "partial"},
        lambda _work: {"status": "ready", "text": ""},
    ):
        fallback = _core(tmp_path, architecture_provider=provider)
        assert fallback._brief(work).architecture == {}


def test_worker_brief_carries_runtime_log_note(tmp_path):
    work = {
        "id": "w1", "code": "W-1", "session_id": "s1", "thread_id": "t1",
        "title": "title", "summary": "sum", "status": "open", "plan_first": False,
    }
    core = _core(tmp_path, worker_note_provider=lambda _work: "Run pod logs for team/app")
    brief = core._brief(work)
    assert brief.runtime_note == "Run pod logs for team/app"

    def failing(_work):
        raise RuntimeError("hint offline")

    assert _core(tmp_path, worker_note_provider=failing)._brief(work).runtime_note == ""


def test_driver_brief_includes_runtime_access_note():
    work = WorkSnapshot(
        id="w1", code="W-1", session_id="s1", thread_id="", title="标题",
        summary="概要", status="active", runtime_note="Run pod logs --repo a/b",
    )
    brief = LocalWorktreeWorkerDriver._work_brief(work)
    assert "Runtime access" in brief and "Run pod logs --repo a/b" in brief
    plain = WorkSnapshot(
        id="w1", code="W-1", session_id="s1", thread_id="", title="标题",
        summary="概要", status="active",
    )
    assert "Runtime access" not in LocalWorktreeWorkerDriver._work_brief(plain)


def test_driver_brief_includes_architecture_only_when_present():
    base = {
        "id": "w1", "code": "W-1", "session_id": "s1", "thread_id": "", "title": "标题",
        "summary": "概要", "status": "active",
    }
    with_model = WorkSnapshot(**base, architecture={"status": "ready", "text": "ARCH_TEXT"})
    brief = LocalWorktreeWorkerDriver._work_brief(with_model)
    assert "Architecture model:" in brief and "ARCH_TEXT" in brief
    without = LocalWorktreeWorkerDriver._work_brief(WorkSnapshot(**base))
    assert "Architecture model:" not in without
    assert "Workspace rule:" in without and "repository mismatch" in without


def test_submission_records_architecture_and_http_reads_it(tmp_path):
    core = _core(tmp_path)
    work, session = _work(core)
    asyncio.run(core.worker_submit(
        session["id"], branch="agent/W-1", head_sha="b" * 40, base_sha="a" * 40,
        changed_files=[".arch/context.mmd"], verification={"state": "passed"},
        architecture=EVIDENCE, summary="done",
    ))

    detail = core.work_architecture(work["code"])
    assert detail["modeled"] is True
    assert detail["architecture_status"] == "ready"
    assert detail["base_revision"] == "revbase000000001"
    assert detail["after_revision"] == "revafter00000001"
    assert detail["summary"]["diagrams"] == 1
    assert detail["summary"]["added_lines"] == 3
    assert detail["summary"]["annotations_added"] == 1
    assert detail["diagrams"][0]["path"] == "context.mmd"
    assert detail["diagrams"][0]["annotation_changes"]["added"][0]["kind"] == "impl"
    assert detail["history"][0]["submission_id"] == detail["history"][0]["submission_id"]
    listed = core.list_architecture_works()
    assert [item["work"]["code"] for item in listed] == [work["code"]]
    assert listed[0]["diagrams"] == 1 and listed[0]["modeled"] is True
    assert listed[0]["paths"] == [{
        "path": "context.mmd", "kind": "OVERVIEW", "layer": "architecture",
        "file_status": "modified",
    }]
    assert listed[0]["base_revision"] == "revbase000000001"
    assert listed[0]["after_revision"] == "revafter00000001"

    # A work without architecture evidence stays absent and out of the list.
    other, _ = _work(core)
    assert core.work_architecture(other["code"])["diagrams"] == []
    assert len(core.list_architecture_works()) == 1

    app = create_app(core, token=TOKEN, authenticator=default_authenticator())
    with TestClient(app, headers=signed_in("u2", "member")) as client:
        payload = client.get(f"/internal/agent/works/{work['code']}/architecture").json()
        assert payload["modeled"] is True
        assert payload["diagrams"][0]["nodes"][0]["after_label"] == "新接口"
        listing = client.get("/internal/agent/architecture/works").json()
        assert listing["works"][0]["work"]["code"] == work["code"]
        assert client.get("/internal/agent/works/W-404/architecture").status_code == 404
        assert client.get(
            "/internal/agent/architecture/works", headers=machine()
        ).status_code == 200


def test_local_driver_uses_architecture_model_and_records_changes(tmp_path):
    import subprocess
    import sys

    from agent_helpers import FunctionModel, context_of, run, settle

    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / ".arch").mkdir()
    (repo / "src" / "app.txt").write_text("before\n", encoding="utf-8")
    (repo / ".arch" / "context.mmd").write_text(
        "flowchart LR\n  Web[前端] --> Api[接口]\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    agent = tmp_path / "fake_agent.py"
    agent.write_text(
        """import pathlib, sys
prompt = sys.argv[1]
print('ARCH_MODEL_SEEN' if 'Architecture model:' in prompt else 'ARCH_MODEL_MISSING')
pathlib.Path('src/app.txt').write_text('hello\\n', encoding='utf-8')
arch = pathlib.Path('.arch/context.mmd')
text = arch.read_text(encoding='utf-8').replace('Api[接口]', 'Api[新接口]')
text += '\\n%% @review id=r9 author=ai kind=proposal status=open targets=Api | 新接口说明\\n'
arch.write_text(text, encoding='utf-8')
""",
        encoding="utf-8",
    )
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo,
        worktree_root=tmp_path / "worktrees",
        agent_command=[sys.executable, "-u", str(agent), "{prompt}"],
    )

    def handler(messages):
        ctx = context_of(messages)
        replies, actions = [], []
        for event in ctx["events"]:
            if event["type"] == "message":
                replies.append({"event": event["id"], "text": "开始。"})
                actions.append({
                    "type": "create_work", "event": event["id"], "title": "更新接口",
                    "plan_first": False, "dispatch": True,
                })
        return {"replies": replies, "actions": actions}

    server = _core(tmp_path, architecture_provider=lambda _work: {
        "status": "ready", "text": "Architecture model: .arch/context.mmd",
    })
    server.driver = driver
    driver.bind(server)
    server.model_client = FunctionModel(handler)
    try:
        run(server, server.chat("改一下接口"))
        settle(server)
        work = server.store.list_works(limit=5)[0]
        submission = server.store.pending_submission_for_work(work["id"])
        assert submission is not None
        evidence = submission["architecture"]
        assert evidence["modeled"] is True
        by_path = {item["path"]: item for item in evidence["diagrams"]}
        assert "context.mmd" in by_path
        diagram = by_path["context.mmd"]
        assert diagram["file_status"] == "modified"
        assert any(node["id"] == "Api" and node["status"] == "modified" for node in diagram["nodes"])
        assert diagram["annotation_changes"]["added"][0]["id"] == "r9"
        detail = server.work_architecture(work["code"])
        assert detail["modeled"] is True
        assert detail["diagrams"][0]["path"] == "context.mmd"
        assert server.list_architecture_works()[0]["work"]["code"] == work["code"]
    finally:
        asyncio.run(server.aclose())


def test_snapshot_round_trip_preserves_architecture_for_remote_daemon():
    from skein.agent.models import work_snapshot
    from skein.agent.remote_daemon_driver import snapshot_from_dict, snapshot_to_dict

    work = work_snapshot(
        {"id": "w1", "code": "W-1", "session_id": "s1", "title": "t", "status": "open"},
        architecture={"status": "ready", "text": "Architecture model is complete"},
    )
    restored = snapshot_from_dict("work", snapshot_to_dict(work))
    assert restored.architecture["text"] == "Architecture model is complete"


def test_router_context_and_prompt_receive_architecture_summary(tmp_path):
    from skein.agent import context, prompts

    ready = _core(
        tmp_path,
        architecture_provider=lambda _work: {
            **READY, "diagrams": [{"path": "context.mmd", "kind": "OVERVIEW", "layer": "architecture"}],
        },
    )
    summary = ready.architecture_summary()
    assert summary["status"] == "ready" and summary["revision"] == "rev1"
    assert summary["diagrams"][0]["path"] == "context.mmd"
    assert "text" not in summary
    bundle = context.build_router_context(ready.store, [], architecture=summary)
    assert bundle["architecture"]["status"] == "ready"
    assert "architecture" not in context.build_router_context(ready.store, [], architecture={})
    fallback = _core(tmp_path, architecture_provider=lambda _work: None)
    assert fallback.architecture_summary() == {}
    assert "Architecture model: when context.architecture is present" in prompts.ROUTER_SYSTEM
    assert "`.arch/**` in scope.allow" in prompts.ROUTER_SYSTEM


def test_driver_prompts_require_architecture_alignment(tmp_path):
    base = {
        "id": "w1", "code": "W-1", "session_id": "s1", "thread_id": "", "title": "t",
        "summary": "s", "status": "active",
    }
    with_model = WorkSnapshot(**base, architecture={"status": "ready", "text": "ARCH"})
    without = WorkSnapshot(**base)
    plan_note = LocalWorktreeWorkerDriver._arch_note(with_model, "plan")
    assert "kind=impl" in plan_note and ".arch/*.mmd" in plan_note
    implement_note = LocalWorktreeWorkerDriver._arch_note(with_model, "implement")
    assert "same commit" in implement_note
    assert LocalWorktreeWorkerDriver._arch_note(without, "plan") == ""
    assert LocalWorktreeWorkerDriver._arch_note(without, "implement") == ""
