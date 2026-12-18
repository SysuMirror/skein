"""Ticket Thread observation subscriptions and the observation ledger API."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from skein import access, observations, store
from skein.schemas import StrictModel


class SubscribeIn(StrictModel):
    thread_id: str = ""
    thread_key: str = ""
    source: str = ""


def _error_status(message: str) -> int:
    if message in ("ticket_not_found", "thread_not_found"):
        return 404
    if message in ("thread_ambiguous", "too_many_observers"):
        return 409
    return 422


def create_observations_router(conn: Any, require: Any) -> APIRouter:
    router = APIRouter()
    read = require(access.READ)
    manage = require(access.BINDING_MANAGE)

    @router.get("/internal/tickets/{ticket_id}/observations")
    def get_observations(ticket_id: str, limit: int = 20, _: Any = read) -> dict:
        if store.ticket_ref(conn, ticket_id) is None:
            raise HTTPException(status_code=404, detail="ticket_not_found")
        return {
            "observations": observations.list_observations(
                conn, ticket_id, limit=min(max(1, int(limit)), 100)
            )
        }

    @router.get("/internal/tickets/{ticket_id}/subscriptions")
    def get_subscriptions(ticket_id: str, _: Any = read) -> dict:
        try:
            items = observations.list_subscriptions(conn, ticket_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"subscriptions": items}

    @router.post("/internal/tickets/{ticket_id}/subscriptions")
    def post_subscription(ticket_id: str, body: SubscribeIn, principal: Any = manage) -> dict:
        try:
            result = observations.subscribe(
                conn,
                ticket_id,
                thread_id=body.thread_id,
                thread_key=body.thread_key,
                source=body.source,
                actor=principal.label,
            )
        except ValueError as exc:
            message = str(exc)
            raise HTTPException(status_code=_error_status(message), detail=message) from exc
        return {"subscription": result}

    @router.delete("/internal/tickets/{ticket_id}/subscriptions/{thread_id}")
    def delete_subscription(
        ticket_id: str, thread_id: str, principal: Any = manage
    ) -> dict:
        if not observations.unsubscribe(
            conn, ticket_id, thread_id=thread_id, actor=principal.label
        ):
            raise HTTPException(status_code=404, detail="no_active_subscription")
        return {"ok": True, "released": True}

    return router
