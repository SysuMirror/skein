"""HTTP surface for the Super Agent core.

A small FastAPI router over ``SuperAgent``: the Router chat, the event stream and its
decision ledger, work items, worker reports and submissions, the human gates and memory.
Each route declares its permission with ``require(...)`` from the host application; this
module never checks roles itself. Handlers run on the event loop, because the store is
shared with the core's background loop and is not safe to use from threads.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import Field

from skein import access
from skein.agent import models
from skein.agent.store import ConflictError
from skein.schemas import StrictModel


class EventIn(StrictModel):
    """A message for the Router's inbox, from a person or an integration."""

    text: str = Field(min_length=1, max_length=16_000)
    source: str = Field(default="api", min_length=1, max_length=64)
    external_id: str = Field(default="", max_length=200)
    thread_key: str = Field(default="", max_length=200)
    thread_title: str = Field(default="", max_length=200)
    payload: dict = Field(default_factory=dict)


class ChatIn(StrictModel):
    message: str = Field(min_length=1, max_length=16_000)
    thread_key: str = Field(default="primary", min_length=1, max_length=200)


class WorkIn(StrictModel):
    """Work a person files directly; plan-first unless they opt out."""

    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(default="", max_length=models.MAX_SUMMARY_CHARS)
    acceptance: list[str] = Field(default_factory=list, max_length=models.MAX_ACCEPTANCE_ITEMS)
    scope: dict = Field(default_factory=dict)
    plan_first: bool = True
    thread_key: str = Field(default="work", min_length=1, max_length=200)


class SteerIn(StrictModel):
    text: str = Field(min_length=1, max_length=4000)


class NoteIn(StrictModel):
    note: str = Field(default="", max_length=2000)


class DecisionIn(StrictModel):
    """A reviewer's verdict on a submission or an open report."""

    decision: Literal["approve", "reject", "request_changes"]
    note: str = Field(default="", max_length=2000)


class MemoryIn(StrictModel):
    content: str = Field(min_length=1, max_length=4000)
    scope: Literal["global", "thread", "work"] = "global"
    scope_id: str = Field(default="", max_length=200)
    tags: list[str] = Field(default_factory=list, max_length=10)


def _translate(exc: Exception) -> HTTPException:
    """A domain error becomes an HTTP status; nothing here inspects roles or state."""
    if isinstance(exc, ConflictError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, ValueError):
        status = 404 if str(exc).endswith("_not_found") else 422
        return HTTPException(status_code=status, detail=str(exc))
    if isinstance(exc, RuntimeError):
        # A missing or unavailable worker driver is a capacity problem, not a bug.
        return HTTPException(status_code=503, detail=str(exc))
    return HTTPException(status_code=500, detail=str(exc))


def guarded(
    handler: Callable[..., Awaitable[dict[str, Any]]],
) -> Callable[..., Awaitable[dict[str, Any]]]:
    @functools.wraps(handler)
    async def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return await handler(*args, **kwargs)
        except HTTPException:
            raise
        except Exception as exc:
            raise _translate(exc) from exc

    return wrapper


def create_agent_router(core: Any, require: Any) -> APIRouter:
    router = APIRouter(prefix="/internal/agent")
    read = require(access.READ)
    file_event = require(access.WORK_FILE)
    operate = require(access.WORK_OPERATE)
    review = require(access.WORK_REVIEW)
    talk = require(access.AGENT_CHAT)
    memory = require(access.MEMORY_MANAGE)

    @router.get("/state")
    async def state(_: Any = read) -> dict:
        return core.state()

    @router.get("/events")
    async def events(limit: int = 50, _: Any = read) -> dict:
        return {"events": core.store.recent_events(limit=limit)}

    @router.post("/events", status_code=202)
    @guarded
    async def ingest_event(body: EventIn, principal: Any = file_event) -> dict:
        event = core.ingest(
            source=body.source.strip(),
            text=body.text,
            external_id=body.external_id.strip() or None,
            actor=principal.label,
            thread_key=body.thread_key.strip() or "default",
            thread_title=body.thread_title,
            payload=body.payload,
        )
        return {"event": event, "created": not event.get("duplicate", False)}

    @router.post("/events/{event_id}/retry")
    @guarded
    async def retry_event(event_id: str, principal: Any = operate) -> dict:
        return core.retry_event(event_id, actor=principal.label)

    @router.get("/decisions")
    async def decisions(work: str = "", limit: int = 50, _: Any = read) -> dict:
        work = work.strip()
        if not work:
            return {"decisions": core.store.recent_decisions(limit=limit)}
        item = core.store.get_work(work)
        if item is None:
            raise HTTPException(status_code=404, detail="work_not_found")
        return {"decisions": core.store.list_decisions(work_id=str(item["id"]), limit=limit)}

    @router.post("/chat")
    @guarded
    async def chat(body: ChatIn, principal: Any = talk) -> dict:
        result = await core.converse(
            body.message, actor=principal.label, thread_key=body.thread_key
        )
        if result["event"]["status"] == models.EVENT_FAILED:
            raise HTTPException(status_code=503, detail="router_turn_failed")
        if result["event"]["status"] in (models.EVENT_PENDING, models.EVENT_PROCESSING):
            raise HTTPException(status_code=503, detail="router_reply_timeout")
        return {
            "reply": result["reply"],
            "event": result["event"],
            "thread_id": str(result["event"]["thread_id"]),
        }

    @router.get("/threads")
    async def threads(limit: int = 50, _: Any = read) -> dict:
        return {"threads": core.store.list_threads(limit=limit)}

    @router.get("/threads/{thread_id}/messages")
    async def thread_messages(thread_id: str, limit: int = 100, _: Any = read) -> dict:
        if core.store.get_thread(thread_id) is None:
            raise HTTPException(status_code=404, detail="thread_not_found")
        return {"messages": core.store.thread_messages(thread_id, limit=limit)}

    @router.get("/works")
    async def works(status: str = "", limit: int = 50, _: Any = read) -> dict:
        status = status.strip()
        if status and status not in models.WORK_STATUSES:
            raise HTTPException(status_code=422, detail=f"invalid work status: {status}")
        return {
            "works": core.store.list_works(limit=limit, statuses=[status] if status else None)
        }

    @router.post("/works", status_code=201)
    @guarded
    async def file_work(body: WorkIn, principal: Any = file_event) -> dict:
        return core.file_work(
            title=body.title,
            actor=principal.label,
            summary=body.summary,
            acceptance=body.acceptance,
            scope=body.scope,
            plan_first=body.plan_first,
            thread_key=body.thread_key,
        )

    @router.get("/works/{ref}")
    async def work_detail(ref: str, _: Any = read) -> dict:
        work = core.store.get_work(ref)
        if work is None:
            raise HTTPException(status_code=404, detail="work_not_found")
        work_id = str(work["id"])
        return {
            "work": work,
            "sessions": core.store.list_sessions(work_id=work_id),
            "reports": core.store.list_reports_for_work(work_id, limit=50),
            "latest_submission": core.store.latest_submission_for_work(work_id),
            "decisions": core.store.list_decisions(work_id=work_id, limit=100),
        }

    @router.post("/works/{ref}/dispatch")
    @guarded
    async def dispatch(ref: str, principal: Any = operate) -> dict:
        return await core.dispatch_work(ref, actor=principal.label)

    @router.post("/works/{ref}/steer")
    @guarded
    async def steer(ref: str, body: SteerIn, principal: Any = operate) -> dict:
        return await core.steer_worker(ref, body.text, actor=principal.label)

    @router.post("/works/{ref}/cancel")
    @guarded
    async def cancel(
        ref: str, principal: Any = operate, body: NoteIn | None = None
    ) -> dict:
        return await core.cancel_work(
            ref, actor=principal.label, note=body.note if body is not None else ""
        )

    @router.post("/works/{ref}/verify")
    @guarded
    async def verify(ref: str, principal: Any = operate) -> dict:
        return await core.rerun_verification(ref, actor=principal.label)

    @router.post("/works/{ref}/review")
    @guarded
    async def review_work(ref: str, body: DecisionIn, principal: Any = review) -> dict:
        return await core.review(ref, body.decision, actor=principal.label, note=body.note)

    @router.get("/reports")
    async def reports(limit: int = 50, _: Any = read) -> dict:
        return {"reports": core.store.list_open_reports(limit=limit)}

    @router.post("/reports/{report_id}/decision")
    @guarded
    async def decide_report(
        report_id: str, body: DecisionIn, principal: Any = review
    ) -> dict:
        return await core.decide_report(
            report_id, body.decision, actor=principal.label, note=body.note
        )

    @router.get("/memories")
    @guarded
    async def memories(
        query: str = "", scope: str = "", limit: int = 10, _: Any = read
    ) -> dict:
        return {
            "memories": core.store.recall_memories(query, scope=scope.strip(), limit=limit)
        }

    @router.post("/memories")
    @guarded
    async def remember(body: MemoryIn, principal: Any = memory) -> dict:
        stored = core.store.remember(
            scope=body.scope,
            content=body.content,
            scope_id=body.scope_id,
            tags=body.tags,
        )
        core.store.record_decision(
            actor=principal.label,
            action="remember",
            args={"scope": body.scope, "scope_id": body.scope_id, "tags": body.tags},
            result={"ok": True, "memory_id": stored["id"]},
        )
        return {"memory": stored}

    @router.delete("/memories/{memory_id}")
    @guarded
    async def forget(memory_id: str, principal: Any = memory) -> dict:
        if not core.store.forget(memory_id):
            raise HTTPException(status_code=404, detail="memory_not_found")
        core.store.record_decision(
            actor=principal.label,
            action="forget",
            args={"memory_id": memory_id},
            result={"ok": True},
        )
        return {"ok": True, "id": memory_id}

    return router


__all__ = ["create_agent_router"]
