"""Service catalogue and incident routes.

Unregistered while ``SKEIN_INCIDENTS`` is off, so those paths answer 404. Permissions
are declared with ``require(...)``. The route body does not inspect roles.
``PATCH /internal/tickets/{id}`` lives on the main API and stays registered either way.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import Field

from skein import access, incidents, services
from skein.schemas import StrictModel


class ServiceIn(StrictModel):
    name: str = ""
    owner: str = ""
    environment: str = ""
    deploy_ref: str = ""
    repo_target: str = ""
    health_check: str = ""
    dependencies: list[str] | None = None


class IncidentOpenIn(StrictModel):
    service_id: str
    environment: str = ""
    fingerprint: str = ""
    title: str = ""


class IncidentPatchIn(StrictModel):
    state: str | None = None
    ticket_id: str | None = None
    note: str = ""


class IncidentEventIn(StrictModel):
    kind: str = Field(min_length=1)
    source: str = Field(min_length=1)
    external_id: str = ""
    fingerprint: str | None = None
    payload: dict | None = None


def create_incidents_router(conn: Any, require: Any) -> APIRouter:
    router = APIRouter()
    view = require(access.READ)
    manage = require(access.INCIDENT_MANAGE)

    @router.get("/internal/services")
    def list_services(_: Any = view) -> JSONResponse:
        return JSONResponse(
            status_code=200, content={"services": services.list_services(conn)}
        )

    @router.post("/internal/services")
    def upsert_service(body: ServiceIn, _: Any = manage) -> JSONResponse:
        try:
            service = services.upsert_service(
                conn,
                name=body.name,
                owner=body.owner,
                environment=body.environment,
                deploy_ref=body.deploy_ref,
                repo_target=body.repo_target,
                health_check=body.health_check,
                dependencies=body.dependencies,
            )
        except ValueError as exc:
            return _error(422, str(exc))
        return JSONResponse(status_code=200, content=service)

    @router.patch("/internal/services/{service_id}")
    def patch_service(service_id: str, body: ServiceIn, _: Any = manage) -> JSONResponse:
        try:
            service = services.update_service(
                conn,
                service_id,
                name=body.name,
                owner=body.owner,
                environment=body.environment,
                deploy_ref=body.deploy_ref,
                repo_target=body.repo_target,
                health_check=body.health_check,
                dependencies=body.dependencies,
            )
        except ValueError as exc:
            return _error(422, str(exc))
        if service is None:
            return _error(404, "service_not_found")
        return JSONResponse(status_code=200, content=service)

    @router.get("/internal/incidents")
    def list_incidents(service: str = "", state: str = "", _: Any = view) -> JSONResponse:
        return JSONResponse(
            status_code=200,
            content={
                "incidents": incidents.list_incidents(
                    conn, service_ref=service, state=state
                )
            },
        )

    @router.post("/internal/incidents")
    def open_incident(body: IncidentOpenIn, _: Any = manage) -> JSONResponse:
        result = incidents.open_incident(
            conn,
            service_ref=body.service_id,
            environment=body.environment,
            fingerprint=body.fingerprint,
            title=body.title,
        )
        if not result.get("ok"):
            return _error(404, str(result.get("reason") or "service_not_found"))
        return JSONResponse(status_code=200, content=result)

    @router.patch("/internal/incidents/{incident_id}")
    def patch_incident(
        incident_id: str, body: IncidentPatchIn, principal: Any = manage
    ) -> JSONResponse:
        if body.state is None and body.ticket_id is None:
            return _error(422, "nothing_to_update")
        if body.state is not None:
            code = incidents.transition(
                conn,
                incident_id,
                body.state,
                actor=principal.label,
                note=body.note,
            )
            if code:
                status = 404 if code == "incident_not_found" else 409
                return _error(status, code)
        if body.ticket_id is not None:
            code = incidents.set_incident_ticket(conn, incident_id, body.ticket_id)
            if code:
                return _error(404, code)
        found = incidents.get_incident(conn, incident_id)
        if found is None:
            return _error(404, "incident_not_found")
        return JSONResponse(status_code=200, content=found)

    @router.post("/internal/incidents/{incident_id}/events")
    def add_event(
        incident_id: str, body: IncidentEventIn, _: Any = manage
    ) -> JSONResponse:
        # The path selects the service. Joining still follows record_event, so the
        # event can land on the active incident for this fingerprint.
        incident = incidents.get_incident(conn, incident_id)
        if incident is None:
            return _error(404, "incident_not_found")
        fingerprint = (
            incident["fingerprint"] if body.fingerprint is None else body.fingerprint
        )
        result = incidents.record_event(
            conn,
            service_ref=str(incident["service_id"]),
            kind=body.kind,
            source=body.source,
            external_id=body.external_id,
            fingerprint=str(fingerprint),
            environment=str(incident["environment"]),
            title=str(incident["title"]),
            payload=body.payload,
        )
        if not result.get("ok"):
            status = 404 if result.get("reason") == "service_not_found" else 422
            return _error(status, str(result.get("reason") or "rejected"))
        return JSONResponse(status_code=200, content=result)

    return router


def _error(status: int, reason: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"ok": False, "reason": reason})


__all__ = [
    "IncidentEventIn",
    "IncidentOpenIn",
    "IncidentPatchIn",
    "ServiceIn",
    "create_incidents_router",
]
