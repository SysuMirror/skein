"""Service catalogue: unique names, id-or-name lookup, and the gated HTTP routes."""

from __future__ import annotations

import pytest
from helpers import machine, signed_in

from skein import db
from skein.config import Config
from skein.services import get_service, list_services, update_service, upsert_service

ADMIN = signed_in("u1", "admin")
MEMBER = signed_in("u2", "member")


@pytest.fixture()
def conn(tmp_path):
    connection = db.connect(tmp_path / "services.db")
    db.migrate(connection)
    yield connection
    connection.close()


def test_incidents_flag_defaults_off_and_parses_truthy_values():
    assert Config.from_env({}).incidents_enabled is False
    assert Config.from_env({"SKEIN_INCIDENTS": "0"}).incidents_enabled is False
    assert Config.from_env({"SKEIN_INCIDENTS": "1"}).incidents_enabled is True
    assert Config.from_env({"SKEIN_INCIDENTS": "yes"}).incidents_enabled is True


def test_upsert_creates_and_overlays_only_non_empty_fields(conn):
    created = upsert_service(
        conn,
        name="api",
        owner="sre",
        environment="prod",
        deploy_ref="deploy/api",
        repo_target="app",
        health_check="GET /health",
        dependencies=["billing"],
    )
    assert created["name"] == "api"
    assert created["owner"] == "sre"
    assert created["dependencies"] == ["billing"]
    assert created["id"]

    updated = upsert_service(conn, name="api", environment="staging", owner="")
    assert updated["id"] == created["id"]
    assert updated["owner"] == "sre"
    assert updated["environment"] == "staging"
    assert updated["deploy_ref"] == "deploy/api"
    assert updated["repo_target"] == "app"
    assert updated["health_check"] == "GET /health"
    assert updated["dependencies"] == ["billing"]
    assert updated["updated_at"] >= created["updated_at"]

    replaced = upsert_service(
        conn, name=" api ", dependencies=["billing", "not-a-service"]
    )
    assert replaced["id"] == created["id"]
    assert replaced["dependencies"] == ["billing", "not-a-service"]
    assert list_services(conn) == [replaced]


def test_name_is_required_and_dependencies_must_be_strings(conn):
    with pytest.raises(ValueError, match="name is required"):
        upsert_service(conn, name="  ")
    with pytest.raises(ValueError, match="dependencies"):
        upsert_service(conn, name="api", dependencies=["ok", 1])  # type: ignore[list-item]


def test_get_service_resolves_id_or_name(conn):
    created = upsert_service(conn, name="web", owner="edge")
    assert get_service(conn, created["id"]) == created
    assert get_service(conn, "web") == created
    assert get_service(conn, "missing") is None
    assert get_service(conn, "") is None


def test_update_by_id_renames_and_missing_id_returns_none(conn):
    created = upsert_service(conn, name="api", owner="sre")
    other = upsert_service(conn, name="web")
    renamed = update_service(conn, created["id"], name="edge", health_check="GET /ready")
    assert renamed is not None
    assert renamed["name"] == "edge"
    assert renamed["owner"] == "sre"
    assert renamed["health_check"] == "GET /ready"
    assert get_service(conn, "api") is None
    assert get_service(conn, "edge")["id"] == created["id"]
    with pytest.raises(ValueError, match="name already exists"):
        update_service(conn, created["id"], name="web")
    assert update_service(conn, "missing", name="other") is None
    assert get_service(conn, other["id"])["name"] == "web"


def test_service_routes_are_404_while_incidents_are_off(rigs):
    rig = rigs()
    assert rig.client.get("/internal/services", headers=machine()).status_code == 404
    assert rig.client.post(
        "/internal/services", headers=ADMIN, json={"name": "api"}
    ).status_code == 404
    assert rig.client.patch(
        "/internal/services/svc", headers=ADMIN, json={"owner": "sre"}
    ).status_code == 404


def test_service_routes_honor_read_and_incident_manage(rigs):
    rig = rigs(incidents_enabled=True)
    denied = rig.client.post("/internal/services", headers=MEMBER, json={"name": "api"})
    assert denied.status_code == 403
    assert denied.json()["detail"] == "forbidden"
    empty = rig.client.get("/internal/services", headers=MEMBER)
    assert empty.status_code == 200
    assert empty.json()["services"] == []

    # access.py grants machines incident.manage; the route declares that permission.
    created = rig.client.post(
        "/internal/services",
        headers=machine(),
        json={"name": "api", "owner": "sre", "dependencies": ["billing"]},
    )
    assert created.status_code == 200
    service = created.json()
    assert service["name"] == "api"
    assert service["dependencies"] == ["billing"]
    listed = rig.client.get("/internal/services", headers=machine())
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()["services"]] == [service["id"]]

    missing = rig.client.patch(
        "/internal/services/missing", headers=ADMIN, json={"owner": "edge"}
    )
    assert missing.status_code == 404
    assert missing.json()["reason"] == "service_not_found"
    blank = rig.client.post("/internal/services", headers=ADMIN, json={"name": ""})
    assert blank.status_code == 422
    assert blank.json()["reason"] == "name is required"

    renamed = rig.client.patch(
        f"/internal/services/{service['id']}",
        headers=ADMIN,
        json={"name": "edge", "environment": "prod"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "edge"
    assert renamed.json()["owner"] == "sre"
    assert renamed.json()["environment"] == "prod"
    # A name in the path is not an id.
    assert rig.client.patch(
        "/internal/services/edge", headers=ADMIN, json={"owner": "other"}
    ).status_code == 404
