"""Durable Router memory API: list/recall, remember and forget."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import Field

from skein import access, memory
from skein.schemas import StrictModel


class MemoryIn(StrictModel):
    content: str = Field(min_length=1, max_length=memory.MAX_CONTENT_CHARS)
    scope: str = "global"
    scope_id: str = ""
    key: str = ""
    tags: list[str] = Field(default_factory=list)
    refs: dict = Field(default_factory=dict)
    confidence: float = 1.0
    ttl_s: float | None = None
    source: str = "api"


def create_memory_router(conn: Any, require: Any) -> APIRouter:
    router = APIRouter()
    read = require(access.READ)
    manage = require(access.MEMORY_MANAGE)

    @router.get("/internal/memories")
    def get_memories(
        q: str = "",
        scope: str = "",
        scope_id: str = "",
        tag: str = "",
        limit: int = 20,
        all: bool = False,
        _: Any = read,
    ) -> dict:
        if q.strip():
            try:
                items = memory.recall(
                    conn,
                    q,
                    scope=scope,
                    scope_id=scope_id,
                    tag=tag,
                    limit=limit,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return {"memories": items, "recalled": True}
        return {
            "memories": memory.list_memories(
                conn,
                scope=scope.strip(),
                scope_id=scope_id.strip(),
                tag=tag.strip(),
                limit=limit,
                include_deleted=all,
            ),
            "recalled": False,
        }

    @router.post("/internal/memories")
    def post_memory(body: MemoryIn, principal: Any = manage) -> dict:
        try:
            item = memory.remember(
                conn,
                body.content,
                scope=body.scope,
                scope_id=body.scope_id,
                key=body.key,
                tags=body.tags,
                refs=body.refs,
                confidence=body.confidence,
                ttl_s=body.ttl_s,
                source=body.source,
                actor=principal.label,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"memory": item}

    @router.delete("/internal/memories/{memory_id}")
    def delete_memory(memory_id: str, principal: Any = manage) -> dict:
        if not memory.forget(conn, memory_id, actor=principal.label):
            raise HTTPException(status_code=404, detail="memory_not_found")
        return {"forgotten": True, "memory_id": memory_id}

    return router
