"""Management API for per-node tokens.

The raw token is returned exactly once; only its SHA-256 is stored. A token is bound to a
node id, so it can register only that node and upload only that node's workers.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import Field

from skein import access
from skein.node_tokens import NodeTokenStore
from skein.schemas import StrictModel


class NodeTokenIn(StrictModel):
    node_id: str = Field(min_length=1, max_length=128)


def _issued_view(issued: Any) -> dict:
    return {"id": issued.id, "node_id": issued.node_id, "token": issued.token}


def create_node_token_router(
    tokens: NodeTokenStore,
    require: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(prefix="/internal")
    manage = require(access.NODE_MANAGE)

    @router.get("/node-tokens")
    def list_tokens(_: Any = manage) -> dict:
        return {"tokens": [token.as_dict() for token in tokens.list()]}

    @router.post("/node-tokens", status_code=201)
    def issue_token(body: NodeTokenIn, principal: Any = manage) -> dict:
        try:
            issued = tokens.issue(body.node_id, actor=principal.label)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _issued_view(issued)

    @router.post("/node-tokens/{node_id}/rotate")
    def rotate_token(node_id: str, principal: Any = manage) -> dict:
        try:
            issued = tokens.rotate(node_id, actor=principal.label)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _issued_view(issued)

    @router.delete("/node-tokens/{token_id}")
    def revoke_token(token_id: str, principal: Any = manage) -> dict:
        if not tokens.revoke(token_id, actor=principal.label):
            raise HTTPException(status_code=404, detail="no such active node token")
        return {"revoked": True, "id": token_id}

    return router


__all__ = ["NodeTokenIn", "create_node_token_router"]
