"""Connector credentials for the public API.

Mounted under ``/internal`` and protected by ``connector.manage``. Human identity and roles
come from the external authentication system; this module no longer manages users.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import Field

from skein import access
from skein.connectors import ConnectorStore
from skein.schemas import StrictModel


class ConnectorIn(StrictModel):
    name: str = Field(min_length=1)
    purpose: str = ""
    source: str = "*"
    callback_url: str = ""


class ConnectorPatch(StrictModel):
    purpose: str | None = None
    # Empty string clears the callback.
    callback_url: str | None = None
    # Rotate the callback signing secret when a callback URL is configured.
    new_callback_secret: bool = False


def _guard(call: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return call(*args, **kwargs)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def create_manage_router(
    connectors: ConnectorStore,
    require: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(prefix="/internal")
    manage_connectors = require(access.CONNECTOR_MANAGE)

    @router.get("/connectors")
    def list_connectors(_: Any = manage_connectors) -> dict:
        return {"connectors": [connector.as_dict() for connector in connectors.list()]}

    @router.post("/connectors", status_code=201)
    def issue_connector(body: ConnectorIn, principal: Any = manage_connectors) -> dict:
        issued = _guard(
            connectors.issue,
            body.name,
            body.purpose,
            body.callback_url,
            actor=principal.label,
            source=body.source,
        )
        return _issued_view(issued)

    @router.post("/connectors/{ref}/rotate")
    def rotate_connector(ref: str, principal: Any = manage_connectors) -> dict:
        return _issued_view(_guard(connectors.rotate, ref, actor=principal.label))

    @router.delete("/connectors/{ref}")
    def revoke_connector(ref: str, principal: Any = manage_connectors) -> dict:
        connector = _guard(connectors.revoke, ref, actor=principal.label)
        return {"connector": connector.as_dict()}

    @router.patch("/connectors/{ref}")
    def patch_connector(
        ref: str, body: ConnectorPatch, principal: Any = manage_connectors
    ) -> dict:
        secret = ""
        if body.purpose is not None:
            _guard(connectors.set_purpose, ref, body.purpose, actor=principal.label)
        if body.callback_url is not None:
            issued = _guard(
                connectors.set_callback,
                ref,
                body.callback_url,
                new_secret=body.new_callback_secret,
                actor=principal.label,
            )
            secret = issued.callback_secret
        connector = _guard(connectors.get, ref)
        if connector is None:
            raise HTTPException(status_code=404, detail=f"no such connector: {ref}")
        data = {"connector": connector.as_dict()}
        if secret:
            data["callback_secret"] = secret
        return data

    return router


def _issued_view(issued: Any) -> dict:
    data = {"connector": issued.connector.as_dict()}
    if issued.key:
        data["key"] = issued.key
    if issued.callback_secret:
        data["callback_secret"] = issued.callback_secret
    return data
