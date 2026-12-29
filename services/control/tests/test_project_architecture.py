"""Project management: background architecture modeling, project links and scoping."""

import json
import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from helpers import TOKEN, header_config, machine, signed_in

from skein import project_hub as mod
from skein.__main__ import build

BASE = "/internal/hub"
ADMIN = signed_in("alice", "admin")
IMPORT = {"title": "Demo", "repository": "team/app", "branch": "develop"}
OTHER = {"title": "Other", "repository": "team/other", "branch": "develop"}

DIAGRAMS = {
    "context.mmd": (
        "flowchart LR\n  Web[前端] --> Api[接口]\n"
        "%% @review id=r1 author=ai:architect kind=proposal status=open targets=Api | 拆分接口\n"
    ),
    "impl/seq-order.mmd": "sequenceDiagram\n  Client->>Api: 下单\n  Api->>Db: 写入",
}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    state = {"sha": "a" * 40, "model_error": None, "model_calls": []}
    resource = {
        "title": "Test", "command": ["private-runner"], "repositories": ["team/*"],
        "branches": ["develop"], "modes": ["inspect"],
    }
    path = tmp_path / "policy.json"

    def config(extra=None, env=None, **changes):
        data = {
            "api_base": "https://example.com",
            "connections": {"test": {**resource, **changes}},
            "modeling": {"command": ["private-modeler"], "repositories": ["team/*"]},
        }
        if extra:
            data.update(extra)
        path.write_text(json.dumps(data))
        return header_config(
            SKEIN_PROJECT_HUB=str(path), SKEIN_DB=str(tmp_path / "app.db"), SKEIN_TOKEN=TOKEN,
            **(env or {}),
        )

    async def discover(repo, branch, policy):
        sha = state.get("shas", {}).get(branch, state["sha"])
        return {"sha": sha, "services": mod.detect({"api/app/main.py"})}

    async def invoke(resource, data, credential=""):
        if data["operation"] == "model":
            state["model_calls"].append(data)
            if state["model_error"]:
                raise state["model_error"]
            return {"files": dict(state.get("files", DIAGRAMS))}
        if data["operation"] == "logs":
            state["log_calls"] = state.get("log_calls", []) + [data]
            return {"lines": 4, "errors": 1, "warnings": 2, "healthy": 1, "unavailable": 0}
        return {"sha": state["sha"], "actual_sha": state["sha"],
                "checks": dict.fromkeys(mod.CHECKS[data["mode"]], True)}

    monkeypatch.setattr(mod, "invoke", invoke)
    monkeypatch.setattr(mod, "discover", discover)
    return state, config


def wait_architecture(client, path, statuses=("ready", "failed"), timeout=5.0, role=""):
    deadline = time.time() + timeout
    payload = None
    url = path + "/architecture" + (f"?role={role}" if role else "")
    while time.time() < deadline:
        payload = client.get(url).json()
        if payload["architecture"]["status"] in statuses:
            return payload
        time.sleep(0.05)
    raise AssertionError(f"architecture stayed in {payload and payload['architecture']['status']}")


def test_background_modeling_runs_on_import_and_serves_snapshot(hub):
    state, config = hub
    with TestClient(build(config())[0]) as client:
        client.headers.update(ADMIN)
        created = client.post(BASE + "/import", json=IMPORT)
        assert created.status_code == 201, created.text
        project = created.json()
        assert project["architecture"]["status"] in ("modeling", "ready")
        assert project["architecture"]["modeling_available"] is True
        path = BASE + "/" + project["id"]

        detail = wait_architecture(client, path)
        architecture = detail["architecture"]
        assert architecture["status"] == "ready"
        assert architecture["source"] == "modeling"
        assert architecture["summary"]["total"] == 2
        assert architecture["summary"]["architecture"] == 1
        assert architecture["summary"]["impl"] == 1
        assert architecture["summary"]["open_annotations"] == 1
        diagrams = {item["path"]: item for item in architecture["diagrams"]}
        assert diagrams["context.mmd"]["kind"] == "OVERVIEW"
        assert diagrams["context.mmd"]["annotations"][0]["kind"] == "proposal"
        assert diagrams["impl/seq-order.mmd"]["kind"] == "SEQUENCE"
        assert architecture["history"][-1]["trigger"] == "import"
        assert detail["project"]["architecture"]["status"] == "ready"
        assert detail["project"]["links"] == []

        assert state["model_calls"][-1]["operation"] == "model"
        assert state["model_calls"][-1]["repository"] == "team/app"
        assert state["model_calls"][-1]["sha"] == "a" * 40
        assert state["model_calls"][-1]["trigger"] == "import"

        # Manual refresh runs the modeler again and replaces the snapshot.
        state["files"] = {"context.mmd": "flowchart LR\n  A[单域] --> B[收敛]"}
        refreshed = client.post(path + "/architecture/refresh")
        assert refreshed.status_code == 200, refreshed.text
        assert refreshed.json()["architecture"]["status"] in ("modeling", "ready")
        detail = wait_architecture(client, path)
        assert detail["architecture"]["summary"]["total"] == 1
        assert detail["architecture"]["revision"] != architecture["revision"]
        assert detail["architecture"]["history"][-1]["trigger"] == "manual"
        assert state["model_calls"][-1]["trigger"] == "manual"


def test_modeling_failure_is_visible_and_keeps_fallback(hub):
    state, config = hub
    state["model_error"] = HTTPException(502, "连接检查失败，请核对授权或查看节点诊断")
    with TestClient(build(config())[0]) as client:
        client.headers.update(ADMIN)
        project = client.post(BASE + "/import", json=IMPORT).json()
        path = BASE + "/" + project["id"]
        detail = wait_architecture(client, path)
        assert detail["architecture"]["status"] == "failed"
        assert detail["architecture"]["error"]
        assert detail["architecture"]["diagrams"] == []
        assert detail["architecture"]["history"][-1]["status"] == "failed"
        # An empty modeler result is a failure too, not a silent ready.
        state["model_error"] = None
        state["files"] = {}
        assert client.post(path + "/architecture/refresh").status_code == 200
        detail = wait_architecture(client, path, statuses=("ready", "failed"))
        assert detail["architecture"]["status"] == "failed"


def test_modeling_requires_policy_scope_and_manage_permission(hub):
    _state, config = hub
    cfg = config(extra={"modeling": {"command": ["private-modeler"], "repositories": ["team/app"]}})
    with TestClient(build(cfg)[0]) as client:
        assert client.post(BASE + "/import", json=IMPORT).status_code == 401
        client.headers.update(ADMIN)
        app = client.post(BASE + "/import", json=IMPORT).json()
        wait_architecture(client, BASE + "/" + app["id"])
        other = client.post(BASE + "/import", json=OTHER)
        assert other.status_code == 201, other.text
        assert other.json()["architecture"]["status"] == "absent"
        assert other.json()["architecture"]["modeling_available"] is False
        path = BASE + "/" + other.json()["id"]
        assert client.post(path + "/architecture/refresh").status_code == 409
        assert client.get(path + "/architecture").json()["architecture"]["diagrams"] == []

        for headers in (machine(), signed_in("member")):
            assert client.get(BASE + "/" + app["id"] + "/architecture", headers=headers).status_code == 403
            assert client.post(
                BASE + "/" + app["id"] + "/architecture/refresh", headers=headers
            ).status_code == 403
        assert client.get(BASE + "/" + app["id"] + "/architecture",
                          headers=signed_in("other", "admin")).status_code == 404


def test_project_links_and_shared_environment_siblings(hub):
    _state, config = hub
    with TestClient(build(config())[0]) as client:
        client.headers.update(ADMIN)
        first = client.post(BASE + "/import", json=IMPORT).json()
        second = client.post(BASE + "/import", json=OTHER).json()
        a, b = first["id"], second["id"]

        assert client.post(BASE + "/" + a + "/links", json={"target": a}).status_code == 422
        assert client.post(BASE + "/" + a + "/links", json={"target": "p-missing"}).status_code == 404
        created = client.post(
            BASE + "/" + a + "/links",
            json={"target": b, "relation": "coupled", "note": "共享订单事件格式"},
        )
        assert created.status_code == 201, created.text
        links = created.json()["links"]
        assert [(item["target"], item["relation"], item["direction"]) for item in links] == [
            (b, "coupled", "out")
        ]
        assert links[0]["title"] == "Other" and links[0]["note"] == "共享订单事件格式"

        incoming = client.get(BASE + "/" + b + "/architecture").json()["project"]["links"]
        assert incoming[0]["target"] == a and incoming[0]["direction"] == "in"
        assert incoming[0]["relation"] == "coupled"

        # An unrelated administrator cannot see or mutate the link.
        stranger = signed_in("other", "admin")
        assert client.get(BASE + "/" + a + "/architecture", headers=stranger).status_code == 404
        assert client.post(
            BASE + "/" + a + "/links", json={"target": b}, headers=stranger
        ).status_code == 404

        assert client.delete(BASE + "/" + a + "/links/" + b).status_code == 200
        assert client.delete(BASE + "/" + a + "/links/" + b).status_code == 404
        assert client.get(BASE + "/" + a + "/architecture").json()["project"]["links"] == []

        # Applying the same connection on two projects derives a shared-environment link.
        for project in (first, second):
            path = BASE + "/" + project["id"]
            draft = client.post(path + "/plan", json={"mode": "inspect"}).json()["draft"]
            r = client.post(path + "/trial", json={"draft": draft["id"]})
            assert r.status_code == 200, r.text
            r = client.post(path + "/apply", json={"draft": draft["id"]})
            assert r.status_code == 200, r.text
        derived = client.get(BASE + "/" + a + "/architecture").json()["project"]["links"]
        assert any(
            item["target"] == b and item["relation"] == "shared-environment"
            and item["direction"] == "derived" and item["environment"] == "Test"
            for item in derived
        )


def test_architecture_context_only_ready_models_are_injected(hub):
    import asyncio

    state, config = hub
    hub_obj = mod.Hub(config())
    project = {
        "id": "p-local", "repository": "team/app", "title": "Demo", "branch": "develop",
        "owner": "alice", "execution": {}, "history": [], "sha": "a" * 40, "services": [],
        "architecture": hub_obj._empty_architecture(), "links": [],
    }
    hub_obj.save(project, "alice", "import")

    async def scenario():
        hub_obj.start_modeling(project["id"], "manual", "alice")
        for _ in range(100):
            await asyncio.sleep(0.02)
            arch = hub_obj.project_by_id(project["id"])["architecture"]
            if arch["status"] in ("ready", "failed"):
                break
        assert arch["status"] == "ready"
        context = hub_obj.architecture_context(project["id"])
        assert context["status"] == "ready"
        assert context["source"] == "modeling"
        assert ".arch/context.mmd" in context["text"]
        assert "living architecture model under .arch/ is complete" in context["text"]

        state["model_error"] = HTTPException(502, "bad")
        hub_obj.start_modeling(project["id"], "manual", "alice")
        for _ in range(100):
            await asyncio.sleep(0.02)
            arch = hub_obj.project_by_id(project["id"])["architecture"]
            if arch["status"] == "failed":
                break
        assert arch["status"] == "failed"
        assert hub_obj.architecture_context(project["id"]) is None
        assert hub_obj.architecture_detail(hub_obj.project_by_id(project["id"]))["diagrams"] == []
        await hub_obj.aclose()

    asyncio.run(scenario())


def test_native_modeling_runs_platform_modeler(hub, monkeypatch):
    state, config = hub
    seen: dict = {}

    async def native(client, model, **kwargs):
        seen.update(kwargs)
        seen["model"] = model
        return {"sha": kwargs["sha"], "files": dict(DIAGRAMS)}

    monkeypatch.setattr(mod.modeling, "model_repository", native)
    cfg = config(
        extra={"modeling": {"repositories": ["team/*"]}},
        env={
            "SKEIN_LLM_BASE": "https://model.example/v1",
            "SKEIN_LLM_KEY": "test-key",
            "SKEIN_AGENT_MODEL": "arch-model",
        },
    )
    with TestClient(build(cfg)[0]) as client:
        client.headers.update(ADMIN)
        created = client.post(BASE + "/import", json=IMPORT)
        assert created.status_code == 201, created.text
        path = BASE + "/" + created.json()["id"]
        detail = wait_architecture(client, path)
        architecture = detail["architecture"]
        assert architecture["status"] == "ready", architecture
        assert architecture["source"] == "modeling"
        assert architecture["summary"]["total"] == 2
    assert state["model_calls"] == []
    assert seen["repository"] == "team/app"
    assert seen["branch"] == "develop"
    assert seen["sha"] == state["sha"]
    assert seen["model"] == "arch-model"
    assert seen["checkout"] == ""


def test_native_modeling_reports_unconfigured_model(hub):
    _, config = hub
    cfg = config(extra={"modeling": {"repositories": ["team/*"]}})
    with TestClient(build(cfg)[0]) as client:
        client.headers.update(ADMIN)
        created = client.post(BASE + "/import", json=IMPORT)
        assert created.status_code == 201, created.text
        path = BASE + "/" + created.json()["id"]
        detail = wait_architecture(client, path)
        architecture = detail["architecture"]
        assert architecture["status"] == "failed"
        assert "模型网关未配置" in architecture["error"]
        assert "模型网关未配置" in client.get(path + "/architecture").text


def test_modeling_policy_accepts_omitted_command_but_rejects_empty(hub):
    _, config = hub
    bad = config(extra={"modeling": {"repositories": ["team/*"], "command": []}})
    with pytest.raises(SystemExit):
        build(bad)
    bad_native = config(extra={"modeling": {"repositories": [], "command": None}})
    with pytest.raises(SystemExit):
        build(bad_native)
    bad_proxy = config(extra={"modeling": {"repositories": ["team/*"], "proxy": "socks://x"}})
    with pytest.raises(SystemExit):
        build(bad_proxy)


def test_import_with_develop_branch_and_group_models_both(hub):
    state, config = hub
    state["shas"] = {"dev": "b" * 40}
    with TestClient(build(config())[0]) as client:
        client.headers.update(ADMIN)
        created = client.post(BASE + "/import", json={
            **IMPORT, "develop_branch": "dev", "group": "sse_market",
            "group_title": "SSE_Market",
        })
        assert created.status_code == 201, created.text
        project = created.json()
        assert project["group"] == {"id": "sse_market", "title": "SSE_Market"}
        assert project["develop_branch"] == "dev"
        path = BASE + "/" + project["id"]

        main_detail = wait_architecture(client, path)
        dev_detail = wait_architecture(client, path, role="develop")
        assert main_detail["architecture"]["branch"] == "develop"
        assert dev_detail["architecture"]["role"] == "develop"
        assert dev_detail["architecture"]["branch"] == "dev"
        assert dev_detail["architecture"]["status"] == "ready"
        assert dev_detail["architecture"]["sha"] == "b" * 40
        branches = {item["role"]: item for item in main_detail["architecture"]["branches"]}
        assert branches["main"]["branch"] == "develop"
        assert branches["develop"]["branch"] == "dev"
        assert branches["develop"]["status"] == "ready"
        calls = state["model_calls"]
        assert {(item["branch"], item["sha"]) for item in calls} == {
            ("develop", "a" * 40), ("dev", "b" * 40),
        }

        other = client.post(BASE + "/import", json={
            **OTHER, "group": "sse_market", "group_title": "SSE_Market",
        })
        assert other.status_code == 201, other.text
        wait_architecture(client, BASE + "/" + other.json()["id"])
        index = client.get(BASE).json()
        assert len(index["groups"]) == 1
        group = index["groups"][0]
        assert group["id"] == "sse_market"
        assert group["title"] == "SSE_Market"
        assert group["summary"]["repositories"] == 2
        assert group["summary"]["modeled"] == 2
        assert group["summary"]["diagrams"] == 4
        assert {item["id"] for item in group["repositories"]} == {
            project["id"], other.json()["id"],
        }


def test_group_and_develop_branch_on_existing_project(hub):
    state, config = hub
    with TestClient(build(config())[0]) as client:
        client.headers.update(ADMIN)
        project = client.post(BASE + "/import", json=IMPORT).json()
        path = BASE + "/" + project["id"]
        wait_architecture(client, path)
        grouped = client.post(path + "/group", json={"id": "sse_market", "title": "SSE_Market"})
        assert grouped.status_code == 200, grouped.text
        assert grouped.json()["group"] == {"id": "sse_market", "title": "SSE_Market"}

        state["shas"] = {"dev": "c" * 40}
        state["model_calls"].clear()
        developed = client.post(path + "/develop", json={"branch": "dev"})
        assert developed.status_code == 200, developed.text
        assert developed.json()["develop_branch"] == "dev"
        detail = wait_architecture(client, path, role="develop")
        assert detail["architecture"]["status"] == "ready"
        assert detail["architecture"]["sha"] == "c" * 40
        assert state["model_calls"][-1]["branch"] == "dev"
        # The main branch model is still the default baseline.
        main = client.get(path + "/architecture").json()["architecture"]
        assert main["role"] == "main"
        assert main["sha"] == "a" * 40

        bad_group = client.post(path + "/group", json={"id": "Bad ID!", "title": "x"})
        assert bad_group.status_code == 422
        same_branch = client.post(path + "/develop", json={"branch": "develop"})
        assert same_branch.status_code == 422


def test_group_and_develop_routes_require_project_manage(hub):
    _, config = hub
    with TestClient(build(config())[0]) as client:
        client.headers.update(ADMIN)
        project = client.post(BASE + "/import", json=IMPORT).json()
        wait_architecture(client, BASE + "/" + project["id"])
        client.headers.update(signed_in("bob", "member"))
        assert client.post(BASE + "/" + project["id"] + "/group", json={"id": "sse_market"}).status_code == 403
        assert client.post(BASE + "/" + project["id"] + "/develop", json={"branch": "dev"}).status_code == 403
        assert client.post(BASE + "/" + project["id"] + "/architecture/refresh?role=develop").status_code == 403


def test_logs_connection_queries_imported_project_without_plan(hub):
    state, config = hub
    cfg = config(logs=True, worker_hint="Read pod logs for {repository}@{branch} ({project})")
    with TestClient(build(cfg)[0]) as client:
        client.headers.update(ADMIN)
        project = client.post(BASE + "/import", json=IMPORT).json()
        path = BASE + "/" + project["id"]
        wait_architecture(client, path)
        assert any(item["logs"] for item in project["connections"])

        result = client.post(path + "/logs", json={"connection": "test"})
        assert result.status_code == 200, result.text
        assert result.json()["counts"] == {
            "lines": 4, "errors": 1, "warnings": 2, "healthy": 1, "unavailable": 0,
        }
        call = state["log_calls"][-1]
        assert call["operation"] == "logs"
        assert call["repository"] == "team/app"
        assert call["branch"] == "develop"
        assert call["project"] == project["id"]
        assert call["sha"] == state["sha"]
        assert call["connection"] == "test"

        hub_obj = mod.Hub(cfg)
        try:
            note = hub_obj.worker_logs_note(project["id"])
            assert note == f"Read pod logs for team/app@develop ({project['id']})"
            assert hub_obj.worker_logs_note("missing") == ""
        finally:
            import asyncio
            asyncio.run(hub_obj.aclose())

        client.headers.update(signed_in("bob", "member"))
        assert client.post(path + "/logs", json={"connection": "test"}).status_code == 403
