"""Project selection cannot redirect commands, data or credentials between deployments."""

import json

import pytest
from fastapi.testclient import TestClient
from helpers import header_config, signed_in

from skein.__main__ import build
from skein.projects import load_projects


def catalog(tmp_path):
    path = tmp_path / "projects.json"
    projects = {}
    for key in ("one", "two"):
        (tmp_path / key).mkdir()
        projects[key] = {
            "title": key.title(),
            "agent": {
                "repo": str(tmp_path / key),
                "worker": "local",
                "command": ["worker", "{prompt}"],
                "verify": "test",
                "acceptance": "repair",
                "delivery": ["deliver", key],
            },
        }
    path.write_text(json.dumps({"projects": projects, "default": "one"}))
    return header_config(SKEIN_PROJECTS_FILE=str(path), SKEIN_DB=str(tmp_path / "default.db"))


def test_catalog_routes_share_auth_but_isolate_state(tmp_path):
    app, _ = build(catalog(tmp_path))
    with TestClient(app) as client:
        route = "/internal/projects/two/agent/threads"
        assert "projects" not in client.get("/api/session").json()
        assert client.get(route).status_code == 401
        client.headers.update(signed_in("operator", "admin"))
        assert client.get("/api/session").json()["projects"] == [
            {"id": "one", "title": "One", "default": True},
            {"id": "two", "title": "Two", "default": False},
        ]
        assert client.post(route, json={"title": "Second"}).status_code == 201
        assert len(client.get(route).json()["threads"]) == 1
        for prefix in ("/internal/agent", "/internal/projects/one/agent"):
            assert client.get(prefix + "/threads").json()["threads"] == []
        assert client.get("/internal/projects/unknown/agent/threads").status_code == 404


@pytest.mark.parametrize("invalid", ["duplicate", "missing", "handler", "shared", "unverified"])
def test_catalog_rejects_invalid_entries(tmp_path, invalid):
    cfg = catalog(tmp_path)
    path = tmp_path / "projects.json"
    data = json.loads(path.read_text())
    spec = data["projects"]["two"]
    if invalid == "handler":
        spec["preview_handler"] = "sys:version"
    if invalid == "shared":
        spec["agent"]["repo"] = str(tmp_path / "one")
    if invalid == "missing":
        data["default"] = "three"
    if invalid == "unverified":
        spec["agent"]["verify"] = ""
    text = json.dumps(data)
    if invalid == "duplicate":
        text = '{"default": "one",' + text[1:]
    path.write_text(text)
    with pytest.raises(ValueError):
        load_projects(cfg)
