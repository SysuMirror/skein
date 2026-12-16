"""Recovery routes. Unregistered while recovery mode is ``off`` (those paths are 404).

Permissions are declared with ``require(...)``. ``recovery.operate`` is signed-in only;
the route body does not inspect roles.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from skein import access, recovery
from skein.schemas import StrictModel


class RecoveryIn(StrictModel):
    runbook_id: str
    version: int
    action_kind: str
    action_name: str
    target: str
    idempotency_key: str


class EscalateIn(StrictModel):
    reason: str = ""


_CREATE_STATUS = {
    "incident_not_found": 404,
    "target_busy": 409,
}
_RECONCILE_STATUS = {
    "action_not_found": 404,
    "not_unknown": 409,
}
_ESCALATE_STATUS = {
    "action_not_found": 404,
}


def create_recovery_router(
    conn: Any,
    require: Any,
    *,
    mode: str,
    adapter_factory: Any,
    targets: dict | None = None,
) -> APIRouter:
    router = APIRouter()
    view = require(access.INCIDENT_MANAGE)
    operate = require(access.RECOVERY_OPERATE, human=True)
    allowed = dict(targets or {})

    @router.get("/internal/incidents/{id}/recovery")
    def list_recovery(id: str, _: Any = view) -> JSONResponse:
        found = recovery.list_actions(conn, id)
        if found is None:
            return JSONResponse(
                status_code=404, content={"ok": False, "reason": "incident_not_found"}
            )
        return JSONResponse(status_code=200, content=found)

    @router.post("/internal/incidents/{id}/recovery")
    def authorize_recovery(
        id: str, body: RecoveryIn, principal: Any = operate
    ) -> JSONResponse:
        result = recovery.create_action(
            conn,
            incident_id=id,
            runbook_id=body.runbook_id,
            version=body.version,
            action_kind=body.action_kind,
            action_name=body.action_name,
            target=body.target,
            idempotency_key=body.idempotency_key,
            actor=principal.label,
            mode=mode,
            targets=allowed,
        )
        return _respond(result, ok_status=201, statuses=_CREATE_STATUS)

    @router.post("/internal/recovery/{id}/reconcile")
    def reconcile_recovery(id: str, principal: Any = operate) -> JSONResponse:
        result = recovery.reconcile(
            conn,
            id,
            _adapter(adapter_factory),
            actor=principal.label,
            now=time.time(),
        )
        return _respond(result, ok_status=200, statuses=_RECONCILE_STATUS)

    @router.post("/internal/recovery/{id}/escalate")
    def escalate_recovery(id: str, body: EscalateIn, principal: Any = operate) -> JSONResponse:
        result = recovery.escalate(
            conn,
            id,
            actor=principal.label,
            reason=body.reason,
            now=time.time(),
        )
        return _respond(result, ok_status=200, statuses=_ESCALATE_STATUS)

    return router


def _respond(result: dict, *, ok_status: int, statuses: dict[str, int]) -> JSONResponse:
    if result.get("ok"):
        return JSONResponse(status_code=ok_status, content=result)
    reason = str(result.get("reason") or "")
    return JSONResponse(status_code=statuses.get(reason, 422), content=result)


def _adapter(factory: Any) -> Any:
    """Reconcile does not probe. A broken command must not block settling ``unknown``."""
    try:
        return factory()
    except Exception:  # noqa: BLE001 - reconcile must not depend on a broken adapter
        return None


__all__ = ["EscalateIn", "RecoveryIn", "create_recovery_router"]
