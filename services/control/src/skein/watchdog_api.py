"""Watchdog facts and findings API.

The external Watchdog process polls the brief over HTTP and reports durable findings; it
never opens the domain database. Permissions are declared with ``require(...)``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import Field

from skein import access, watchdog
from skein.schemas import StrictModel


class FindingIn(StrictModel):
    summary: str = Field(min_length=1, max_length=400)
    detail: dict | None = None
    severity: str = "info"
    target_kind: str = "dispatch"
    target_id: str = ""
    ticket_id: str = ""
    dispatch_id: str = ""
    node_id: str = ""
    signal_kind: str = ""
    source: str = "model"
    action: str = "note"
    model: str = ""
    dedup_key: str = ""
    run_id: str = ""


class ResolveIn(StrictModel):
    state: str = "resolved"
    note: str = ""


def create_watchdog_router(conn: Any, require: Any) -> APIRouter:
    router = APIRouter()
    read = require(access.READ)
    report = require(access.OPS_INGEST)

    @router.get("/internal/watchdog/brief")
    def get_brief(limit: int = 20, _: Any = read) -> dict:
        return watchdog.brief(conn, limit=min(max(1, int(limit)), 100))

    @router.get("/internal/watchdog/findings")
    def get_findings(
        state: str = "open", target_id: str = "", limit: int = 50, _: Any = read
    ) -> dict:
        return {
            "findings": watchdog.list_findings(
                conn,
                state=state.strip(),
                target_id=target_id.strip(),
                limit=min(max(1, int(limit)), 200),
            )
        }

    @router.post("/internal/watchdog/findings")
    def post_finding(body: FindingIn, principal: Any = report) -> dict:
        try:
            finding, created = watchdog.create_finding(
                conn,
                summary=body.summary,
                detail=body.detail,
                severity=body.severity,
                target_kind=body.target_kind,
                target_id=body.target_id,
                ticket_id=body.ticket_id,
                dispatch_id=body.dispatch_id,
                node_id=body.node_id,
                signal_kind=body.signal_kind,
                source=body.source,
                action=body.action,
                model=body.model,
                dedup_key=body.dedup_key,
                run_id=body.run_id,
                actor=principal.label,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"finding": finding, "created": created}

    @router.post("/internal/watchdog/findings/{finding_id}/resolve")
    def post_resolve(
        finding_id: str, body: ResolveIn, principal: Any = report
    ) -> dict:
        try:
            finding = watchdog.resolve_finding(
                conn,
                finding_id,
                state=body.state,
                resolved_by=principal.label,
                note=body.note,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if finding is None:
            raise HTTPException(status_code=409, detail="finding_not_open")
        return {"finding": finding}

    return router
