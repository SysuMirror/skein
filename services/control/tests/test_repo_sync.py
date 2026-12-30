"""Repository sync before use and architecture refreshes after remote changes."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import subprocess
import sys
import time

import pytest
from agent_helpers import PlanFirstWorker, ScriptedModel
from helpers import TOKEN, header_config, signed_in

from skein import architecture
from skein import project_hub as mod
from skein.agent import AgentStore, SuperAgent

AGENT = {"worker": "local", "command": ["worker", "{prompt}"], "verify": "test",
         "acceptance": "repair", "delivery": ["deliver"]}
DIAGRAMS = {"context.mmd": "flowchart LR\n  Web[前端] --> Api[接口]"}


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def commit(repo, name, text):
    (repo / name).write_text(text, encoding="utf8")
    subprocess.run(["git", "-C", str(repo), "add", name], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.com",
         "commit", "-qm", f"edit {name}"],
        check=True,
    )
    return git(repo, "rev-parse", "HEAD")


def wait_until(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


@pytest.fixture
def remote(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=origin, check=True)
    commit(origin, "app.py", "print('v1')\n")
    return origin


def hub_config(tmp_path, monkeypatch, origin):
    state = {
        "sha": git(origin, "rev-parse", "HEAD"), "calls": [],
        "webhook_secret": "hook-secret", "shas": {},
    }
    secret = tmp_path / "webhook-secret"
    secret.write_text(state["webhook_secret"] + "\n", encoding="utf8")
    resource = {
        "title": "CI", "command": ["private-runner"], "repositories": ["team/app"],
        "branches": ["main"], "modes": ["frontend"], "checkout_root": str(tmp_path),
        "profile": {"agent": AGENT},
    }
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({
        "api_base": "https://example.com",
        "connections": {"ci": resource},
        "modeling": {"command": ["private-modeler"], "repositories": ["team/app"]},
        "webhook": {"secret_file": str(secret)},
    }))

    async def discover(repo, branch, policy):
        return {
            "sha": state["shas"].get(branch, state["sha"]),
            "services": mod.detect({"api/app/main.py"}),
        }

    async def invoke(res, data, credential=""):
        state["calls"].append(data)
        if data["operation"] == "provision":
            await asyncio.to_thread(
                subprocess.run,
                ["git", "clone", "-q", str(origin), str(tmp_path / data["project"])],
                check=True,
            )
            return {"sha": state["sha"]}
        if data["operation"] == "model":
            return {"sha": data["sha"], "files": dict(state.get("files", DIAGRAMS))}
        raise AssertionError(data["operation"])

    monkeypatch.setattr(mod, "discover", discover)
    monkeypatch.setattr(mod, "invoke", invoke)
    cfg = header_config(
        SKEIN_PROJECT_HUB=str(policy), SKEIN_DB=str(tmp_path / "app.db"), SKEIN_TOKEN=TOKEN,
    )
    return state, cfg


async def make_project(hub, state, origin):
    project = {
        "id": "p-demo", "repository": "team/app", "title": "Demo", "branch": "main",
        "owner": "alice", "execution": {}, "history": [], "sha": state["sha"],
        "services": [], "architecture": hub._empty_architecture(), "links": [],
    }
    hub.save(project, "alice", "import")

    async def activate(key, profile, owner):
        pass

    await hub.enable_execution("p-demo", "ci", "alice", activate)
    return hub.project_by_id("p-demo")


async def drain(hub, key):
    task = hub.tasks.get(f"{key}:main")
    if task is not None:
        await task


def test_sync_branch_advances_checkout_sha_and_remodels(tmp_path, monkeypatch, remote):
    state, cfg = hub_config(tmp_path, monkeypatch, remote)
    first = state["sha"]
    hub = mod.Hub(cfg)

    async def scenario():
        await make_project(hub, state, remote)
        checkout = tmp_path / "p-demo"
        assert git(checkout, "rev-parse", "HEAD") == first

        second = commit(remote, "app.py", "print('v2')\n")
        state["sha"] = second
        receipt = await hub.sync_branch("p-demo", actor="alice", trigger="dispatch")
        assert receipt["synced"] and receipt["changed"] and receipt["modeling"] is True
        assert receipt["previous"] == first and receipt["sha"] == second
        assert git(checkout, "rev-parse", "HEAD") == second
        project = hub.project_by_id("p-demo")
        assert project["sha"] == second and project["execution"]["sha"] == second
        assert project["execution"]["synced_at"] > 0
        assert project["execution"].get("sync_error", "") == ""
        await drain(hub, "p-demo")
        arch = hub.project_by_id("p-demo")["architecture"]
        assert arch["status"] == "ready" and arch["sha"] == second
        assert arch["history"][-1]["trigger"] == "dispatch"
        model = next(call for call in state["calls"] if call["operation"] == "model")
        assert model["sha"] == second and model["checkout"] == str(checkout)

        # An unchanged remote is a no-op: no fetch, no new model run.
        calls = len(state["calls"])
        again = await hub.sync_branch("p-demo", actor="alice", trigger="dispatch")
        assert again["synced"] and not again["changed"] and again["modeling"] is False
        assert len(state["calls"]) == calls
        await hub.aclose()

    asyncio.run(scenario())


def test_sync_branch_refuses_a_dirty_checkout_and_recovers(tmp_path, monkeypatch, remote):
    state, cfg = hub_config(tmp_path, monkeypatch, remote)
    first = state["sha"]
    hub = mod.Hub(cfg)

    async def scenario():
        await make_project(hub, state, remote)
        checkout = tmp_path / "p-demo"
        (checkout / "app.py").write_text("local edit\n", encoding="utf8")
        second = commit(remote, "app.py", "print('v2')\n")
        state["sha"] = second
        receipt = await hub.sync_branch("p-demo", actor="alice", trigger="dispatch")
        assert not receipt["synced"] and receipt["error"] == "checkout_dirty"
        assert git(checkout, "rev-parse", "HEAD") == first
        project = hub.project_by_id("p-demo")
        assert project["sha"] == first
        assert project["execution"]["sync_error"]
        assert "p-demo:main" not in hub.tasks

        (checkout / "app.py").write_text("print('v1')\n", encoding="utf8")
        receipt = await hub.sync_branch("p-demo", actor="alice", trigger="dispatch")
        assert receipt["synced"] and receipt["changed"] and receipt["sha"] == second
        project = hub.project_by_id("p-demo")
        assert project["sha"] == second and project["execution"].get("sync_error", "") == ""
        await drain(hub, "p-demo")
        await hub.aclose()

    asyncio.run(scenario())


def test_refresh_route_synchronizes_the_branch_before_modeling(tmp_path, monkeypatch, remote):
    from fastapi.testclient import TestClient

    from skein.__main__ import build

    state, cfg = hub_config(tmp_path, monkeypatch, remote)
    with TestClient(build(cfg)[0], headers=signed_in("alice", "admin")) as client:
        created = client.post("/internal/hub/import", json={
            "title": "Demo", "repository": "team/app", "branch": "main",
        })
        assert created.status_code == 201, created.text
        key = created.json()["id"]
        path = f"/internal/hub/{key}"
        wait_until(
            lambda: client.get(path + "/architecture").json()["architecture"]["status"] == "ready"
        )
        second = commit(remote, "app.py", "print('v3')\n")
        state["sha"] = second
        state["files"] = {"context.mmd": "flowchart LR\n  A[单域] --> B[收敛]"}
        refreshed = client.post(path + "/architecture/refresh")
        assert refreshed.status_code == 200, refreshed.text
        wait_until(
            lambda: client.get(path + "/architecture").json()["architecture"]["sha"] == second
            and client.get(path + "/architecture").json()["architecture"]["status"] == "ready"
        )
        detail = client.get(path + "/architecture").json()
        assert detail["project"]["sha"] == second
        assert detail["project"]["execution"]["sha"] == second
        assert detail["architecture"]["stale"] is False
        assert git(tmp_path / key, "rev-parse", "HEAD") == second
        assert detail["architecture"]["history"][-1]["trigger"] == "manual"
        assert not detail["architecture"]["error"]


def test_stale_snapshot_is_flagged_and_checkout_diagrams_win(tmp_path, monkeypatch, remote):
    state, cfg = hub_config(tmp_path, monkeypatch, remote)
    hub = mod.Hub(cfg)

    async def scenario():
        await make_project(hub, state, remote)
        hub.start_modeling("p-demo", "import", "alice")
        await drain(hub, "p-demo")
        context = hub.architecture_context("p-demo")
        assert context["status"] == "ready" and not context.get("stale")

        project = hub.project_by_id("p-demo")
        project["sha"] = commit(remote, "app.py", "print('v4')\n")
        hub.save(project, "alice", "simulate_remote_move")
        stale = hub.architecture_context("p-demo")
        assert stale["stale"] is True and "older commit" in stale["text"]
        assert hub.architecture_detail(hub.project_by_id("p-demo"))["stale"] is True

        checkout = tmp_path / "p-demo"
        arch_dir = checkout / ".arch"
        arch_dir.mkdir()
        (arch_dir / "context.mmd").write_text(
            "flowchart LR\n  New[新版] --> Api", encoding="utf8",
        )
        provider = architecture.make_provider(
            repo=str(checkout), resolver=lambda: hub.architecture_context("p-demo"),
        )
        chosen = provider({})
        assert chosen["source"] == "checkout" and "新版" in chosen["text"]

        # Without checkout diagrams the stale snapshot still reaches the worker, flagged.
        (arch_dir / "context.mmd").unlink()
        arch_dir.rmdir()
        kept = provider({})
        assert kept["stale"] is True and "older commit" in kept["text"]
        await hub.aclose()

    asyncio.run(scenario())


class OrderedWorker(PlanFirstWorker):
    def __init__(self, log):
        super().__init__()
        self.log = log
        self.gates: dict[str, asyncio.Event] = {}

    def gate(self, code: str) -> asyncio.Event:
        return self.gates.setdefault(code, asyncio.Event())

    async def start(self, session, work):
        self.log.append(("start", work.code))
        await self.gate(work.code).wait()
        await super().start(session, work)


def test_dispatch_and_queued_promotion_sync_the_repository_before_start(tmp_path):
    log: list[tuple[str, str]] = []

    async def sync(trigger="dispatch"):
        log.append(("sync", trigger))
        return {"synced": True, "changed": True, "sha": "f" * 40}

    store = AgentStore.open(tmp_path / "core.db")
    driver = OrderedWorker(log)
    core = SuperAgent(
        store, model_client=ScriptedModel([]), pulse_interval_s=0, max_concurrent=1,
    )
    try:
        core.register_project(
            "p-one", "One", repository="team/one", driver=driver, sync_provider=sync,
            max_concurrent=1,
        )
        first = core.file_work(
            title="A", actor="u1", project="p-one", plan_first=False, acceptance=["独立功能"],
        )
        second = core.file_work(
            title="B", actor="u1", project="p-one", plan_first=False, acceptance=["独立功能"],
        )
        core.model_client.outputs.append({"checks": [{
            "code": first["code"], "relation": "compatible",
            "current": "g2", "peer": "g2", "basis": "independent_effects",
        }]})

        async def scenario():
            dispatched = await core.dispatch_work(first["code"], actor="u1")
            queued = await core.dispatch_work(second["code"], actor="u1")
            driver.gate(first["code"]).set()
            for _ in range(300):
                if ("start", second["code"]) in log:
                    break
                await asyncio.sleep(0.01)
            assert ("start", second["code"]) in log
            driver.gate(second["code"]).set()
            while await core.wait_workers():
                pass
            return dispatched, queued

        dispatched, queued = asyncio.run(scenario())
        assert dispatched["repo_sync"]["synced"] is True
        assert queued["work_status"] == "queued" and "repo_sync" not in queued
        assert log == [
            ("sync", "dispatch"), ("start", first["code"]),
            ("sync", "dispatch"), ("start", second["code"]),
        ]
    finally:
        core.close()


def test_delivery_integration_refreshes_the_repository(tmp_path):
    adapter = tmp_path / "adapter.py"
    adapter.write_text("""
import json, sys
data = json.load(sys.stdin)
state = dict(preview="ready", integrate="integrated", close="closed", release="released")[data["action"]]
print(json.dumps(dict(head_sha=data["head_sha"], state=state, smoke=True, target_sha="d"*40,
                      preview_url="https://preview.invalid/" + data["head_sha"],
                      pr_url="https://review.invalid/" + data["submission_id"])))
""", encoding="utf8")

    class Worker(PlanFirstWorker):
        async def start(self, session, work):
            self.session = session.id
            await self.core.worker_submit(
                self.session, head_sha="a" * 40, base_sha="b" * 40,
                changed_files=["src/file"],
                verification={"state": "passed", "acceptance": {"state": "passed", "items": []}},
            )

    triggers: list[str] = []

    async def sync(trigger="dispatch"):
        triggers.append(trigger)
        return {"synced": True, "changed": trigger == "delivery", "sha": "c" * 40}

    driver = Worker()
    core = SuperAgent(
        AgentStore.open(tmp_path / "core.db"), driver=driver,
        delivery_command=[sys.executable, str(adapter)],
    )
    driver.core = core
    try:
        core.register_project(
            "p-one", "One", repository="team/one", driver=driver,
            delivery_command=[sys.executable, str(adapter)], sync_provider=sync,
        )
        work = core.file_work(title="change", actor="person", plan_first=False, project="p-one")

        async def scenario():
            await core.dispatch_work(work["code"], actor="person")
            await core.wait_workers()
            sub = core.store.pending_submission_for_work(work["id"])
            core.delivery.mark_opened(work["id"], sub["id"], sub["head_sha"], "person")
            await core.review(
                work["code"], "approve", actor="person",
                head_sha=sub["head_sha"], submission_id=sub["id"],
            )

        asyncio.run(scenario())
        assert core.store.get_work(work["id"])["status"] == "done"
        assert triggers == ["dispatch", "delivery"]
    finally:
        core.close()


def test_webhook_push_synchronizes_the_branch_and_remodels(tmp_path, monkeypatch, remote):
    from fastapi.testclient import TestClient

    from skein.__main__ import build

    state, cfg = hub_config(tmp_path, monkeypatch, remote)
    admin = signed_in("alice", "admin")
    with TestClient(build(cfg)[0]) as client:
        created = client.post(
            "/internal/hub/import",
            json={"title": "Demo", "repository": "team/app", "branch": "main"},
            headers=admin,
        )
        assert created.status_code == 201, created.text
        key = created.json()["id"]
        path = f"/internal/hub/{key}"
        wait_until(
            lambda: client.get(path + "/architecture", headers=admin)
            .json()["architecture"]["status"] == "ready"
        )
        second = commit(remote, "app.py", "print('v2')\n")
        state["sha"] = second
        body = json.dumps({
            "repository": "team/app", "branch": "main", "sha": second,
        }).encode()
        pushed = client.post("/webhooks/repo", content=body, headers={
            "X-Skein-Signature-256": sign(state["webhook_secret"], body),
        })
        assert pushed.status_code == 200, pushed.text
        receipt = pushed.json()
        assert receipt["matched"] == 1
        result = receipt["results"][0]
        assert result["project"] == key and result["changed"] is True
        assert result["modeling"] is True and result["error"] == ""
        assert git(tmp_path / key, "rev-parse", "HEAD") == second
        detail = client.get(path + "/architecture", headers=admin).json()
        assert detail["project"]["sha"] == second
        assert detail["project"]["execution"]["sha"] == second
        wait_until(
            lambda: client.get(path + "/architecture", headers=admin)
            .json()["architecture"]["status"] == "ready"
            and client.get(path + "/architecture", headers=admin)
            .json()["architecture"]["sha"] == second
        )
        detail = client.get(path + "/architecture", headers=admin).json()
        assert detail["architecture"]["stale"] is False
        assert detail["architecture"]["history"][-1]["trigger"] == "webhook"
        calls = len(state["calls"])

        # Replays (GitHub-style header alias) and unknown branches/repositories are no-ops.
        replay = client.post("/webhooks/repo", content=body, headers={
            "X-Hub-Signature-256": sign(state["webhook_secret"], body),
        })
        assert replay.status_code == 200
        replayed = replay.json()["results"][0]
        assert replayed["skipped"] == "up_to_date" and replayed["changed"] is False
        assert len(state["calls"]) == calls
        for payload in (
            {"repository": "team/app", "branch": "feature/x", "sha": second},
            {"repository": "team/other", "branch": "main", "sha": second},
        ):
            raw = json.dumps(payload).encode()
            response = client.post("/webhooks/repo", content=raw, headers={
                "X-Skein-Signature-256": sign(state["webhook_secret"], raw),
            })
            assert response.status_code == 200
            assert response.json()["matched"] == 0


def test_webhook_requires_configured_secret_and_valid_signature(tmp_path, monkeypatch, remote):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    state, cfg = hub_config(tmp_path, monkeypatch, remote)
    hub = mod.Hub(cfg)
    app = FastAPI()
    app.include_router(hub.webhook_routes())
    body = json.dumps({"repository": "team/app", "branch": "main"}).encode()
    with TestClient(app) as client:
        assert client.post("/webhooks/repo", content=body).status_code == 401
        bad = client.post("/webhooks/repo", content=body, headers={
            "X-Skein-Signature-256": sign("wrong", body),
        })
        assert bad.status_code == 401 and bad.json()["detail"] == "invalid_signature"
        ok = client.post("/webhooks/repo", content=body, headers={
            "X-Skein-Signature-256": sign(state["webhook_secret"], body),
        })
        assert ok.status_code == 200 and ok.json()["matched"] == 0

        # Invalid payloads are rejected only after a valid signature.
        for raw in (
            b"{not json",
            json.dumps([1]).encode(),
            json.dumps({"repository": "team/app"}).encode(),
            json.dumps({"repository": "team/app", "branch": "main", "sha": "nope"}).encode(),
        ):
            response = client.post("/webhooks/repo", content=raw, headers={
                "X-Skein-Signature-256": sign(state["webhook_secret"], raw),
            })
            assert response.status_code == 422

        # Rotating the secret file takes effect without a restart; a missing secret is 503.
        secret = tmp_path / "webhook-secret"
        secret.write_text("rotated\n", encoding="utf8")
        assert client.post("/webhooks/repo", content=body, headers={
            "X-Skein-Signature-256": sign("hook-secret", body),
        }).status_code == 401
        assert client.post("/webhooks/repo", content=body, headers={
            "X-Skein-Signature-256": sign("rotated", body),
        }).status_code == 200
        secret.unlink()
        assert client.post("/webhooks/repo", content=body, headers={
            "X-Skein-Signature-256": sign("rotated", body),
        }).status_code == 503
    hub.db.close()


def test_webhook_route_is_absent_without_policy_secret(tmp_path, monkeypatch, remote):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    _state, cfg = hub_config(tmp_path, monkeypatch, remote)
    policy = json.loads((tmp_path / "policy.json").read_text(encoding="utf8"))
    policy.pop("webhook")
    (tmp_path / "policy.json").write_text(json.dumps(policy), encoding="utf8")
    hub = mod.Hub(cfg)
    app = FastAPI()
    app.include_router(hub.webhook_routes())
    body = json.dumps({"repository": "team/app", "branch": "main"}).encode()
    with TestClient(app) as client:
        response = client.post("/webhooks/repo", content=body, headers={
            "X-Skein-Signature-256": sign("hook-secret", body),
        })
        assert response.status_code == 404
        assert response.json()["detail"] == "webhook_not_configured"
    hub.db.close()

    policy["webhook"] = {"secret_file": "relative/path"}
    (tmp_path / "policy.json").write_text(json.dumps(policy), encoding="utf8")
    with pytest.raises(ValueError, match="invalid webhook resource"):
        mod.Hub(cfg)


def test_webhook_matches_the_development_branch_track(tmp_path, monkeypatch, remote):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    state, cfg = hub_config(tmp_path, monkeypatch, remote)
    hub = mod.Hub(cfg)
    develop_sha = "b" * 40
    state["shas"]["develop"] = develop_sha
    project = {
        "id": "p-demo", "repository": "team/app", "title": "Demo", "branch": "main",
        "develop_branch": "develop", "develop_sha": "a" * 40,
        "owner": "alice", "execution": {}, "history": [], "sha": state["sha"],
        "services": [], "architecture": hub._empty_architecture(),
        "develop_architecture": hub._empty_architecture(), "links": [],
    }
    hub.save(project, "alice", "import")
    app = FastAPI()
    app.include_router(hub.webhook_routes())
    body = json.dumps({
        "repository": "Team/App", "branch": "develop", "sha": develop_sha,
    }).encode()
    with TestClient(app) as client:
        response = client.post("/webhooks/repo", content=body, headers={
            "X-Skein-Signature-256": sign(state["webhook_secret"], body),
        })
        assert response.status_code == 200, response.text
        result, = response.json()["results"]
        assert result["role"] == "develop" and result["changed"] is True
        saved = hub.project_by_id("p-demo")
        assert saved["develop_sha"] == develop_sha
        assert saved["sha"] == state["sha"]
        wait_until(
            lambda: hub.project_by_id("p-demo")["develop_architecture"]["status"] == "ready"
        )
        saved = hub.project_by_id("p-demo")
        arch = saved["develop_architecture"]
        assert arch["sha"] == develop_sha
        assert arch["history"][-1]["trigger"] == "webhook"
    hub.db.close()
