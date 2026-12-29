import asyncio
import json
import subprocess
import sys
import time

import pytest
from fastapi.responses import HTMLResponse
from fastapi.testclient import TestClient
from helpers import TOKEN, header_config, machine, signed_in

from skein import project_hub as mod
from skein.__main__ import build

BASE = "/internal/hub"
ADMIN = signed_in("alice", "admin")
IMPORT = {"title": "Demo", "repository": "team/app", "branch": "develop"}
AGENT = {"worker": "local", "command": ["worker", "{prompt}"], "verify": "test",
         "acceptance": "repair", "delivery": ["deliver"]}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    state = {"sha": "a" * 40}
    resource = {"title": "Test", "command": ["private-runner"], "repositories": ["team/app"],
                "branches": ["develop"], "modes": ["inspect"], "logs": True, "credential": True}
    path = tmp_path / "policy.json"

    def config(**changes):
        path.write_text(json.dumps({"api_base": "https://example.com", "connections": {
            "test": {**resource, **changes}
        }}))
        return header_config(SKEIN_PROJECT_HUB=str(path), SKEIN_DB=str(tmp_path / "app.db"), SKEIN_TOKEN=TOKEN)

    async def discover(repo, branch, policy):
        return {"sha": state["sha"], "services": mod.detect({"ui/vite.config.ts", "ui/pnpm-lock.yaml",
                "api/app/main.py", "api/requirements.txt", "node_modules/lib/package.json"})}

    async def invoke(resource, data, credential=""):
        state["last"] = data
        if data["operation"] == "logs":
            assert credential == "ephemeral"
            return {"lines": 4, "errors": 2, "warnings": "raw", "content": credential}
        if data["operation"] == "provision":
            await asyncio.to_thread(subprocess.run, ["git", "clone", "-q", str(tmp_path / "origin"),
                            str(tmp_path / data["project"])], check=True)
        return {"sha": state["sha"], "checks": dict.fromkeys(mod.CHECKS[data["mode"]], True),
                "actual_sha": state["sha"], **state.get("result", {})}

    monkeypatch.setattr(mod, "invoke", invoke)
    monkeypatch.setattr(mod, "discover", discover)
    return state, config


def onboard(client, message):
    r = client.post(BASE + "/import", json=IMPORT)
    assert r.status_code == 201, r.text
    assert "private-runner" not in r.text
    assert len(r.json()["services"]) == 2
    assert "pnpm exec vite" in r.text
    path = BASE + "/" + r.json()["id"]
    r = client.post(path + "/plan", json={"message": message})
    assert r.status_code == 200, r.text
    return path, {"draft": r.json()["draft"]["id"]}


def test_read_only_scope_restore_and_drift(hub, tmp_path):
    state, config = hub
    with TestClient(build(config())[0]) as c:
        assert c.get(BASE).status_code == 401
        for headers in [machine(), signed_in("member")]:
            assert c.get(BASE, headers=headers).status_code == 403
        c.headers.update(ADMIN)
        assert c.post(BASE + "/import", json={**IMPORT, "branch": "main"}).status_code == 403
        path, ver = onboard(c, "只核对版本，不部署")
        assert c.post(BASE + "/import", json=IMPORT).status_code == 409
        assert c.post(path + "/plan", json={"mode": "stack"}).status_code == 409
        assert c.post(path + "/plan", json={"message": "password: invalid"}).status_code == 422
        assert c.post(path + "/apply", json=ver).status_code == 409
        state["result"] = {"actual_sha": "b" * 40}
        assert not c.post(path + "/trial", json=ver).json()["draft"]["result"]["ok"]
        assert c.post(path + "/apply", json=ver).status_code == 409
        state["result"] = {}
        assert c.post(path + "/trial", json=ver).json()["draft"]["result"]["ok"]
        saved = c.post(path + "/apply", json=ver).json()
        assert saved["execution"]["ready"] is False and saved["execution"]["status"] == "absent"
        assert len(saved["history"]) == 1
        other = signed_in("other", "admin")
        assert not c.get(BASE, headers=other).json()["projects"]
        assert c.get(path + "/sandboxes", headers=other).status_code == 404
        assert c.post(path + "/logs", json={"connection": "test"}).status_code == 422
        body = {"connection": "test", "credential": "ephemeral"}
        assert c.post(path + "/logs", json=body, headers=other).status_code == 404
        assert c.post(path + "/logs", json=body).json()["counts"] == {"lines": 4, "errors": 2}
        new = c.post(path + "/plan", json={"restore": 1}).json()["draft"]
        assert "result" not in new and new["revision"] == 2
        assert c.post(path + "/trial", json=ver).status_code == 409
        state["sha"] = "b" * 40
        assert c.post(path + "/trial", json={"draft": new["id"]}).status_code == 409
        assert c.get(BASE).json()["projects"][0]["draft"] is None
    assert b"ephemeral" not in (tmp_path / "project-hub.db").read_bytes()


def test_dynamic_frontend_provision_survives_restart(hub, tmp_path):
    state, config = hub
    repo = tmp_path / "origin"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "commit", "-qm", "init", "--allow-empty"], cwd=repo, check=True)
    state["sha"] = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    cfg = config(modes=["frontend"], profile={"agent": AGENT}, checkout_root=str(tmp_path))
    with TestClient(build(cfg)[0], headers=ADMIN) as c:
        created = c.post(BASE + "/import", json=IMPORT)
        assert created.status_code == 201, created.text
        project = created.json()
        key = project["id"]
        assert key.startswith("p-")
        assert project["execution"]["ready"] is True
        path = BASE + "/" + key
        assert c.get("/internal/agent/threads").status_code == 200
        assert c.get(path + "/sandboxes").status_code == 200
        filed = c.post("/internal/agent/works", json={
            "title": "Cross-project work", "project": key, "plan_first": False,
        })
        assert filed.status_code == 201, filed.text
        assert filed.json()["project"] == key
        assert filed.json()["project_title"] == "Demo"

        ver = {"draft": c.post(path + "/plan", json={"message": "只跑前端，接测试后端"}).json()["draft"]["id"]}
        state["result"] = {"checks": {"frontend": True, "backend": True, "readonly": 1}}
        assert not c.post(path + "/trial", json=ver).json()["draft"]["result"]["ok"]
        state["result"] = {"url": "https://example.com/preview"}
        assert c.post(path + "/trial", json=ver).json()["draft"]["result"]["ok"]
        applied = c.post(path + "/apply", json=ver).json()
        assert applied["execution"]["ready"] is True
    with TestClient(build(cfg)[0], headers=ADMIN) as c:
        assert c.get("/api/session").json()["projects"][0]["id"] == key
        assert c.get("/api/session").json()["projects"][0]["default"] is True
        works = c.get("/internal/agent/works").json()["works"]
        assert works[0]["project"] == key and works[0]["code"] == filed.json()["code"]
        assert c.get("/internal/agent/works/" + filed.json()["code"]).json()["work"]["project"] == key


async def preview(sid, sha, user, body):
    return HTMLResponse(user)


def test_protected_preview(hub, tmp_path):
    state, config = hub
    repo = tmp_path / "origin"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "commit", "-qm", "init", "--allow-empty"], cwd=repo, check=True)
    state["sha"] = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    cfg = config(
        modes=["stack"], checkout_root=str(tmp_path),
        profile={"agent": AGENT, "preview_handler": __name__ + ":preview"},
    )
    with TestClient(build(cfg)[0], headers=ADMIN) as c:
        path, ver = onboard(c, "前后端一起跑")
        state["result"] = {"embedded": True, "expires_at": int(time.time()) + 150}
        url = c.post(path + "/trial", json=ver).json()["draft"]["result"]["url"]
        assert c.get(url).text == "alice"
        assert c.post(url, content=b"html").status_code == 415
        assert c.get(url, headers=signed_in("bob", "admin")).status_code == 404
        assert c.post(path + "/apply", json=ver).json()["execution"]["ready"] is True
        assert c.get(url).headers["cache-control"] == "no-store"
        assert c.get(path + "/sandboxes").json() == {"items": []}


def test_private_adapter_contract():
    result = asyncio.run(mod.invoke({"command": [sys.executable, "-c",
        "import json,sys;print(json.dumps({'lines':len(json.load(sys.stdin)['credential'])}))"]}, {}, "abc"))
    assert result == {"lines": 3}


def test_read_only_ui_bridge(hub, tmp_path, monkeypatch):
    import httpx

    state, config = hub
    calls = []

    async def send(client, request, **kwargs):
        calls.append((request.method, str(request.url), request.headers.get("cookie")))
        return httpx.Response(200, json={"ok": True}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    route = "https://example.com/status"
    cfg = config(modes=["frontend"], bundle_root=str(tmp_path), probe="/api/status",
                 read_api={"/api/status": route})
    with TestClient(build(cfg)[0], headers=ADMIN) as c:
        path, ver = onboard(c, "只改前端")
        state["result"] = {"expires_at": int(time.time()) + 300}
        assert c.post(path + "/trial", json=ver).status_code == 502
        out = tmp_path / path.split("/")[-1] / ver["draft"] / "index.html"
        out.parent.mkdir(parents=True)
        out.write_text("<script>fetch('/api/status')</script>")
        result = c.post(path + "/trial", json=ver).json()["draft"]["result"]
        assert result["ok"] and result["checks"]["readonly"]
        url = result["url"]
        r = c.get(url)
        assert 'sandbox="allow-scripts"' in r.text and "fetch('/api/status')" not in r.text
        assert c.post(url, json={"method": "GET", "path": "/api/status"}).json() == {"ok": True}
        for method, dest in [("PUT", "/api/status"), ("GET", "/api/status?x=1"), ("GET", "/admin")]:
            assert c.post(url, json={"method": method, "path": dest}).status_code == 403
        assert calls == [("GET", route, None)] * 2
        out.write_text("changed")
        assert c.get(url).status_code == 409
        assert c.post(path + "/apply", json=ver).status_code == 409


def test_enable_execution_preserves_concurrent_modeling_result(hub, tmp_path, monkeypatch):
    state, config = hub
    repo = tmp_path / "origin"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
                    "commit", "-qm", "init", "--allow-empty"], cwd=repo, check=True)
    state["sha"] = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    cfg = config(modes=["stack"], profile={"agent": AGENT}, checkout_root=str(tmp_path))
    h = mod.Hub(cfg)
    project = {
        "id": "p-race", "repository": "team/app", "title": "Demo", "branch": "develop",
        "sha": state["sha"], "owner": "alice", "execution": {}, "history": [],
        "architecture": h._empty_architecture(), "links": [],
    }
    h.save(project, "alice", "import")
    original_invoke = mod.invoke

    async def slow_invoke(resource, data, credential=""):
        result = await original_invoke(resource, data, credential)
        if data.get("operation") == "provision":
            fresh = h.project_by_id("p-race")
            arch = dict(fresh["architecture"])
            arch.update({
                "status": "ready", "source": "modeling", "revision": "rev1",
                "sha": fresh["sha"], "summary": {"total": 7},
            })
            fresh["architecture"] = arch
            h.save(fresh, "system", "modeling_ready")
        return result

    monkeypatch.setattr(mod, "invoke", slow_invoke)
    seen = []

    async def activate(key, profile, owner):
        seen.append((key, profile.title, owner))

    result = asyncio.run(h.enable_execution("p-race", "test", "alice", activate))
    assert seen == [("p-race", "Demo", "alice")]
    assert result["execution"]["status"] == "ready"
    assert result["architecture"]["status"] == "ready"
    assert result["architecture"]["revision"] == "rev1"
