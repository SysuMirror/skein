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
        assert saved["runtime"] == "" and len(saved["history"]) == 1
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
        path, ver = onboard(c, "只跑前端，接测试后端")
        state["result"] = {"checks": {"frontend": True, "backend": True, "readonly": 1}}
        assert not c.post(path + "/trial", json=ver).json()["draft"]["result"]["ok"]
        state["result"] = {}
        assert c.post(path + "/trial", json=ver).json()["draft"]["result"]["ok"]
        key = c.post(path + "/apply", json=ver).json()["runtime"]
        assert key.startswith("p-")
        route = "/internal/projects/" + key + "/agent/threads"
        assert c.get(route).status_code == 200
        assert c.get(route, headers=signed_in("other", "admin")).status_code == 403
    with TestClient(build(cfg)[0], headers=ADMIN) as c:
        assert c.get(route).status_code == 200
        assert c.get("/api/session").json()["projects"][0]["id"] == key


async def preview(sid, sha, user, body):
    return HTMLResponse(user)


def test_protected_preview(hub, tmp_path):
    from dataclasses import replace

    state, config = hub
    cat = tmp_path / "catalog.json"
    cat.write_text(json.dumps({"default": "demo", "projects": {"demo": {
        "agent": {**AGENT, "repo": str(tmp_path)}, "title": "Demo",
        "preview_handler": __name__ + ":preview",
    }}}))
    cfg = replace(config(modes=["stack"], runtime="demo"), projects_file=str(cat))
    with TestClient(build(cfg)[0], headers=ADMIN) as c:
        path, ver = onboard(c, "前后端一起跑")
        state["result"] = {"embedded": True, "expires_at": int(time.time()) + 150}
        url = c.post(path + "/trial", json=ver).json()["draft"]["result"]["url"]
        assert c.get(url).text == "alice"
        assert c.post(url, content=b"html").status_code == 415
        assert c.get(url, headers=signed_in("bob", "admin")).status_code == 404
        assert c.post(path + "/apply", json=ver).json()["runtime"] == "demo"
        assert c.get(url).headers["cache-control"] == "no-store"
        assert c.get(path + "/sandboxes").json() == {"items": []}


@pytest.mark.asyncio
async def test_private_adapter_contract():
    result = await mod.invoke({"command": [sys.executable, "-c",
        "import json,sys;print(json.dumps({'lines':len(json.load(sys.stdin)['credential'])}))"]}, {}, "abc")
    assert result == {"lines": 3}
