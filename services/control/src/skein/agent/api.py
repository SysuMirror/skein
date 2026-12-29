"""HTTP surface for the Super Agent core.

A small FastAPI router over ``SuperAgent``: conversations, project sessions, the event
stream and its decision ledger, work items, worker reports and submissions, the human gates,
memory and the cross-conversation todo list. Each route declares its permission with
``require(...)`` from the host application; this module never checks roles itself. Handlers
run on the event loop, because the store is shared with the core's background loop and is not
safe to use from threads.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import Field

from skein import access
from skein.agent import feedback, models
from skein.agent.service import RateLimitError
from skein.agent.store import ConflictError
from skein.agent.worker import WorkerUnavailable, WorkerVerifyUnsupported
from skein.schemas import StrictModel


class EventIn(StrictModel):
    """A message or external trigger for the Router's inbox."""

    text: str = Field(min_length=1, max_length=16_000)
    source: str = Field(default="api", min_length=1, max_length=64)
    external_id: str = Field(default="", max_length=200)
    thread_key: str = Field(default="", max_length=200)
    thread_title: str = Field(default="", max_length=200)
    payload: dict = Field(default_factory=dict)
    kind: Literal["message", "trigger"] = "message"
    to_router: bool = False


class ChatIn(StrictModel):
    message: str = Field(min_length=1, max_length=16_000)
    thread_key: str = Field(default="primary", min_length=1, max_length=200)
    wait: float | None = Field(default=None, ge=0, le=300)


class ThreadIn(StrictModel):
    title: str = Field(default="", max_length=200)


class ThreadPatchIn(StrictModel):
    title: str | None = Field(default=None, max_length=200)
    archived: bool | None = None


class MessageIn(StrictModel):
    text: str = Field(min_length=1, max_length=16_000)
    to_router: bool = False
    target_project: str = Field(default="", max_length=64)
    mode: Literal["auto", "investigate", "plan"] = "auto"
    feedback_event_id: str = Field(default="", max_length=64)


class QuestionAnswerIn(StrictModel):
    answers: list[str] = Field(default_factory=list, max_length=8)
    text: str = Field(default="", max_length=1000)
    thread_id: str = Field(default="", max_length=64)


class SessionIn(StrictModel):
    title: str = Field(min_length=1, max_length=200)
    goal: str = Field(default="", max_length=4000)
    thread_id: str = Field(default="", max_length=64)


class SessionPatchIn(StrictModel):
    title: str | None = Field(default=None, max_length=200)
    goal: str | None = Field(default=None, max_length=4000)
    status: Literal["active", "archived"] | None = None


class AttachThreadIn(StrictModel):
    thread_id: str = Field(min_length=1, max_length=64)


class MergeSessionIn(StrictModel):
    into: str = Field(min_length=1, max_length=64)


class SplitSessionIn(StrictModel):
    title: str = Field(min_length=1, max_length=200)
    goal: str = Field(default="", max_length=4000)
    works: list[str] = Field(default_factory=list, max_length=200)


class WorkIn(StrictModel):
    """Work a person files directly; plan-first unless they opt out."""

    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(default="", max_length=models.MAX_SUMMARY_CHARS)
    acceptance: list[str] = Field(default_factory=list, max_length=models.MAX_ACCEPTANCE_ITEMS)
    scope: dict = Field(default_factory=dict)
    plan_first: bool = True
    thread_key: str = Field(default="work", min_length=1, max_length=200)
    session: str = Field(default="", max_length=64)
    project: str = Field(default="", max_length=64)
    plan_approval: Literal["human", "router"] = "router"


class WorkCorrectIn(StrictModel):
    title: str | None = Field(default=None, max_length=200)
    summary: str | None = Field(default=None, max_length=models.MAX_SUMMARY_CHARS)
    acceptance: list[str] | None = Field(default=None, max_length=models.MAX_ACCEPTANCE_ITEMS)
    scope: dict | None = None
    plan_first: bool | None = None
    plan_approval: Literal["human", "router"] | None = None


class SteerIn(StrictModel):
    text: str = Field(min_length=1, max_length=4000)


class NoteIn(StrictModel):
    note: str = Field(default="", max_length=2000)


class DecisionIn(StrictModel):
    """A reviewer's verdict on a submission or an open report."""

    decision: Literal["approve", "reject", "request_changes"]
    note: str = Field(default="", max_length=2000)


class ReviewIn(StrictModel):
    decision: Literal["approve", "reject", "request_changes"]
    note: str = Field(default="", max_length=2000)
    override: bool = False
    head_sha: str = Field(default="", max_length=64)
    submission_id: str = Field(default="", max_length=100)


class DeliveryIn(StrictModel):
    head_sha: str = Field(min_length=40, max_length=64)
    submission_id: str = Field(min_length=1, max_length=100)


class MemoryIn(StrictModel):
    content: str = Field(min_length=1, max_length=4000)
    scope: Literal["global", "session", "work"] = "global"
    scope_id: str = Field(default="", max_length=200)
    tags: list[str] = Field(default_factory=list, max_length=10)
    pinned: bool = False


class MemoryPatchIn(StrictModel):
    content: str | None = Field(default=None, max_length=4000)
    tags: list[str] | None = Field(default=None, max_length=10)
    pinned: bool | None = None


def _translate(exc: Exception) -> HTTPException:
    """A domain error becomes an HTTP status; nothing here inspects roles or state."""
    if isinstance(exc, RateLimitError):
        return HTTPException(status_code=429, detail=str(exc))
    if isinstance(exc, ConflictError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, (WorkerUnavailable, WorkerVerifyUnsupported)):
        return HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, ValueError):
        status = 404 if str(exc).endswith("_not_found") else 422
        return HTTPException(status_code=status, detail=str(exc))
    if isinstance(exc, RuntimeError):
        return HTTPException(status_code=500, detail=str(exc))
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


def _preview_notice(code: str, reason: str, status: int) -> HTMLResponse:
    """Offer a safe way back without redirecting to, or opening, a newer preview."""
    message = {
        "no_pending_submission": "当前没有待验收的提交。请返回任务查看验收结果或修改进度。",
        "delivery_stale": "待验收的提交已更新。请从任务页打开最新版本的沙箱。",
        "delivery_gate_blocked": "沙箱可能已过期或尚未就绪。请返回任务查看检查结果和启动选项。",
        "delivery_disabled": "该项目当前未启用沙箱预览。请返回任务查看验收方式。",
    }.get(reason, "暂时无法加载沙箱。请返回任务查看预览状态。")
    return HTMLResponse(
        f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>沙箱预览不可用</title>
<style>body{{max-width:32em;margin:12vh auto;padding:0 1.5em;font:1rem/1.65 system-ui}}
h1{{font-size:1.5rem}}</style>
<main><h1>沙箱预览不可用</h1><p>{message}</p>
<a href="/console/#/works/{quote(code, safe='')}">返回任务</a></main></html>""",
        status_code=status,
        headers={
            "Vary": "Accept, Sec-Fetch-Mode",
            "Content-Security-Policy": (
                "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"
            ),
        },
    )


def create_agent_router(core: Any, require: Any, *, prefix: str = "/internal/agent") -> APIRouter:
    router = APIRouter(prefix=prefix)
    read = require(access.READ)
    file_event = require(access.WORK_FILE)
    collect = require(access.FEEDBACK_FILE)
    operate = require(access.WORK_OPERATE)
    review = require(access.WORK_REVIEW)
    talk = require(access.AGENT_CHAT)
    memory = require(access.MEMORY_MANAGE)

    # ---------------- state, todos, events, decisions ----------------

    @router.get("/state")
    async def state(_: Any = read) -> dict:
        return core.state()

    @router.get("/todos")
    async def todos(_: Any = read) -> dict:
        return core.todos()

    @router.get("/feedback/projects")
    async def feedback_projects(_: Any = collect) -> dict:
        return {"projects": feedback.projects(core)}

    @router.post("/feedback")
    @guarded
    async def file_feedback(body: feedback.FeedbackIn, principal: Any = collect) -> dict:
        return feedback.accept(core, body, actor=principal.label)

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
            event_type=models.EVENT_TRIGGER if body.kind == "trigger" else models.EVENT_MESSAGE,
            to_router=body.to_router,
        )
        return {"event": event, "created": not event.get("duplicate", False)}

    @router.post("/events/{event_id}/retry")
    @guarded
    async def retry_event(event_id: str, principal: Any = operate) -> dict:
        event = core.store.retry_event(event_id, actor=principal.label)
        core.wake()
        return {"event": event}

    @router.get("/decisions")
    async def decisions(work: str = "", limit: int = 50, _: Any = read) -> dict:
        work = work.strip()
        if not work:
            return {"decisions": core.store.recent_decisions(limit=limit)}
        item = core.store.get_work(work)
        if item is None:
            raise HTTPException(status_code=404, detail="work_not_found")
        return {"decisions": core.store.list_decisions(work_id=str(item["id"]), limit=limit)}

    # ---------------- chat and conversations ----------------

    @router.post("/chat")
    @guarded
    async def chat(body: ChatIn, principal: Any = talk) -> dict:
        result = await core.converse(
            body.message, actor=principal.label, thread_key=body.thread_key, timeout=body.wait
        )
        if result["event"]["status"] == models.EVENT_FAILED:
            raise HTTPException(status_code=503, detail="router_turn_failed")
        return {
            "reply": result["reply"],
            "event": result["event"],
            "thread_id": result["thread_id"],
        }

    @router.get("/threads")
    async def threads(
        limit: int = 50, include_archived: bool = False, _: Any = read
    ) -> dict:
        return {"threads": core.list_threads(limit=limit, include_archived=include_archived)}

    @router.post("/threads", status_code=201)
    @guarded
    async def create_thread(body: ThreadIn, principal: Any = talk) -> dict:
        return {"thread": core.create_thread(title=body.title, actor=principal.label)}

    @router.get("/threads/{thread_id}")
    @guarded
    async def thread_detail(thread_id: str, _: Any = read) -> dict:
        detail = core.get_thread_detail(thread_id)
        feedback.present_messages(core.store, thread_id, detail["messages"])
        return detail

    @router.patch("/threads/{thread_id}")
    @guarded
    async def patch_thread(thread_id: str, body: ThreadPatchIn, principal: Any = talk) -> dict:
        return {
            "thread": core.update_thread(
                thread_id, title=body.title, archived=body.archived, actor=principal.label
            )
        }

    @router.get("/threads/{thread_id}/messages")
    @guarded
    async def thread_messages(
        thread_id: str,
        limit: int = 100,
        after: str = "",
        before: str = "",
        _: Any = read,
    ) -> dict:
        if core.store.get_thread(thread_id) is None:
            raise HTTPException(status_code=404, detail="thread_not_found")
        messages = core.store.thread_messages(
            thread_id, limit=limit, after=after.strip(), before=before.strip()
        )
        return {"messages": feedback.present_messages(core.store, thread_id, messages)}

    @router.post("/threads/{thread_id}/messages", status_code=202)
    @guarded
    async def post_message(thread_id: str, body: MessageIn, principal: Any = talk) -> dict:
        event, message = core.post_message(
            thread_id, body.text, actor=principal.label, to_router=body.to_router,
            target_project=body.target_project, mode=body.mode, feedback_event_id=body.feedback_event_id,
        )
        return {"event_id": event["id"], "message_id": message["id"], "event": event}

    @router.get("/questions")
    @guarded
    async def questions(thread_id: str = "", _: Any = read) -> dict:
        return {"questions": core.store.list_questions(thread_id.strip())}

    @router.post("/questions/{question_id}/answer", status_code=202)
    @guarded
    async def answer_question(
        question_id: str, body: QuestionAnswerIn, principal: Any = talk
    ) -> dict:
        try:
            return core.answer_question(
                question_id, body.answers, body.text, actor=principal.label,
                thread_id=body.thread_id.strip(),
            )
        except ValueError as exc:
            detail = str(exc)
            if detail == "question_not_found":
                raise HTTPException(status_code=404, detail=detail) from None
            raise HTTPException(status_code=422, detail=detail) from None

    # ---------------- project sessions ----------------

    @router.get("/sessions")
    async def sessions(
        limit: int = 50, status: str = "", thread: str = "", _: Any = read
    ) -> dict:
        return {
            "sessions": core.list_project_sessions(
                limit=limit, status=status.strip(), thread_id=thread.strip()
            )
        }

    @router.post("/sessions", status_code=201)
    @guarded
    async def create_session(body: SessionIn, principal: Any = operate) -> dict:
        return {
            "session": core.create_project_session(
                title=body.title,
                goal=body.goal,
                actor=principal.label,
                thread_id=body.thread_id.strip(),
            )
        }

    @router.get("/sessions/{ref}")
    @guarded
    async def session_detail(ref: str, _: Any = read) -> dict:
        return core.project_session_detail(ref)

    @router.patch("/sessions/{ref}")
    @guarded
    async def patch_session(ref: str, body: SessionPatchIn, principal: Any = operate) -> dict:
        return {
            "session": core.update_project_session(
                ref,
                title=body.title,
                goal=body.goal,
                status=body.status,
                actor=principal.label,
            )
        }

    @router.post("/sessions/{ref}/threads")
    @guarded
    async def attach_thread(ref: str, body: AttachThreadIn, principal: Any = operate) -> dict:
        return {
            "session": core.attach_thread(
                ref, body.thread_id, actor=principal.label
            )
        }

    @router.delete("/sessions/{ref}/threads/{thread_id}")
    @guarded
    async def detach_thread(ref: str, thread_id: str, principal: Any = operate) -> dict:
        core.detach_thread(ref, thread_id, actor=principal.label)
        return {"ok": True}

    @router.post("/sessions/{ref}/merge")
    @guarded
    async def merge_session(ref: str, body: MergeSessionIn, principal: Any = operate) -> dict:
        return {
            "session": core.merge_project_sessions(
                ref, body.into, actor=principal.label
            )
        }

    @router.post("/sessions/{ref}/split")
    @guarded
    async def split_session(ref: str, body: SplitSessionIn, principal: Any = operate) -> dict:
        return {
            "session": core.split_project_session(
                ref,
                title=body.title,
                goal=body.goal,
                work_refs=body.works,
                actor=principal.label,
            )
        }

    # ---------------- works and worker runs ----------------

    @router.get("/works")
    @guarded
    async def works(
        status: str = "", session: str = "", limit: int = 50, _: Any = read
    ) -> dict:
        status = status.strip()
        if status and status not in models.WORK_STATUSES:
            raise HTTPException(status_code=422, detail=f"invalid work status: {status}")
        session_id = ""
        if session.strip():
            item = core.store.get_project_session(session.strip())
            if item is None:
                raise HTTPException(status_code=404, detail="session_not_found")
            session_id = str(item["id"])
        return {
            "works": [
                core.work_view(work)
                for work in core.store.list_works(
                    limit=limit, statuses=[status] if status else None, session_id=session_id
                )
            ]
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
            session_ref=body.session.strip(),
            project=body.project.strip(),
            plan_approval=body.plan_approval,
        )

    @router.get("/works/{ref}")
    @guarded
    async def work_detail(ref: str, _: Any = read) -> dict:
        work = core.store.get_work(ref)
        if work is None:
            raise HTTPException(status_code=404, detail="work_not_found")
        work_id = str(work["id"])
        session = core.store.get_project_session(str(work["session_id"]))
        thread = core.store.get_thread(str(work["thread_id"])) if work.get("thread_id") else None
        latest = core.store.latest_submission_for_work(work_id)
        delivery, delivery_error = (
            core._submission_delivery_problem(work, latest) if latest else (None, "")
        )
        if delivery is None and latest is not None:
            delivery = core.delivery_for_work(work)
        return {
            "work": core.work_view(work),
            "project_session": session,
            "thread": thread,
            "sessions": core.store.list_sessions(work_id=work_id, limit=None),
            "reports": core.store.list_reports_for_work(work_id, limit=50),
            "submissions": core.store.list_submissions_for_work(work_id, limit=50),
            "latest_submission": latest,
            "submission_target": core.store.submission_target(str(latest["id"])) if latest else None,
            "delivery_error": delivery_error,
            "delivery": delivery.public(latest) if delivery and latest else None,
            "events": core.store.events_for_work(work_id, limit=200),
            "decisions": core.store.list_decisions(work_id=work_id, limit=100),
            "overlaps": core.work_overlaps(work_id),
            "followups": core.store.followups_for_work(work_id),
        }

    @router.get("/works/{ref}/architecture")
    @guarded
    async def work_architecture(ref: str, _: Any = read) -> dict:
        return core.work_architecture(ref)

    @router.get("/architecture/works")
    @guarded
    async def architecture_works(limit: int = 100, project: str = "", _: Any = read) -> dict:
        return {"works": core.list_architecture_works(limit=limit, project=project.strip())}

    @router.post("/works/{ref}/dispatch")
    @guarded
    async def dispatch(ref: str, principal: Any = operate) -> dict:
        return await core.dispatch_work(ref, actor=principal.label)

    @router.post("/works/{ref}/steer", status_code=202)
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
        return {
            "submission": await core.verify_submission(ref, actor=principal.label),
        }

    @router.post("/works/{ref}/correct", status_code=201)
    @guarded
    async def correct_work(ref: str, body: WorkCorrectIn, principal: Any = operate) -> dict:
        return await core.correct_work(
            ref,
            actor=principal.label,
            title=body.title,
            summary=body.summary,
            acceptance=body.acceptance,
            scope=body.scope,
            plan_first=body.plan_first,
            plan_approval=body.plan_approval,
        )

    @router.post("/works/{ref}/review")
    @guarded
    async def review_work(ref: str, body: ReviewIn, principal: Any = review) -> dict:
        return await core.review(
            ref,
            body.decision,
            actor=principal.label,
            note=body.note,
            override=body.override,
            head_sha=body.head_sha,
            submission_id=body.submission_id,
        )

    @router.get("/works/{ref}/preview/{sid}/{head}")
    @router.post("/works/{ref}/preview/{sid}/{head}")
    @guarded
    async def open_preview(
        ref: str, sid: str, head: str, request: Request, principal: Any = review,
    ) -> Response:
        work = core.store.get_work(ref)
        if work is None:
            raise ValueError("work_not_found")
        # Browser navigation gets recovery guidance. API clients and the embedded
        # preview's POST bridge retain their existing JSON error contract.
        media = request.headers.get("accept", "").partition(",")[0].strip().lower()
        navigate = (
            request.method == "GET"
            and media == "text/html"
            and request.headers.get("sec-fetch-mode", "navigate") == "navigate"
        )
        try:
            response = await serve_preview(work, sid, head, request, principal)
        except (ConflictError, HTTPException) as exc:
            if not navigate:
                raise
            error = exc if isinstance(exc, HTTPException) else _translate(exc)
            response = _preview_notice(work["code"], error.detail, error.status_code)
        else:
            if navigate and response.status_code >= 400:
                response = _preview_notice(work["code"], "preview_unavailable", response.status_code)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    async def serve_preview(
        work: dict, sid: str, head: str, request: Request, principal: Any,
    ) -> Response:
        ref = work["id"]
        delivery = core.delivery_for_work(work)
        if not delivery:
            raise ConflictError("delivery_disabled")
        entry = request.method == "GET"
        current = delivery.open_preview(ref, sid, head, principal.label, audit=False)
        if current.get("embedded") and delivery.preview_handler:
            if not entry and request.headers.get("content-type", "").split(";")[0] != "application/json":
                raise HTTPException(415, "json_required")
            # Never forward control-plane cookies, authorization headers or a raw Request.
            body = None if entry else await request.body()
            try:
                response = await delivery.preview_handler(sid, head, principal.sub, body)
            except Exception:  # noqa: BLE001 - keep adapter diagnostics private
                raise HTTPException(502, "preview_unavailable") from None
            if entry and response.status_code < 400:
                delivery.mark_opened(ref, sid, head, principal.label)
        elif entry and current.get("preview_url"):
            delivery.mark_opened(ref, sid, head, principal.label)
            response = RedirectResponse(current["preview_url"], status_code=303)
        else:
            raise ConflictError("delivery_gate_blocked")
        return response

    @router.post("/works/{ref}/delivery/{action}")
    @guarded
    async def delivery(
        ref: str, action: Literal["preview", "release"], body: DeliveryIn, principal: Any = review,
    ) -> dict:
        result = await core.deliver(
            ref, action, actor=principal.label, head_sha=body.head_sha,
            submission_id=body.submission_id,
        )
        result.pop("preview_url", None)
        return result

    # ---------------- reports ----------------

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

    # ---------------- memories ----------------

    @router.get("/memories")
    @guarded
    async def memories(
        query: str = "",
        scope: str = "",
        scope_id: str = "",
        limit: int = 50,
        pinned: bool | None = None,
        _: Any = read,
    ) -> dict:
        return {
            "memories": core.list_memories(
                query=query,
                scope=scope.strip(),
                scope_id=scope_id.strip(),
                limit=limit,
                pinned=pinned,
            )
        }

    @router.post("/memories")
    @guarded
    async def remember(body: MemoryIn, principal: Any = memory) -> dict:
        return {
            "memory": core.remember_memory(
                content=body.content,
                scope=body.scope,
                scope_id=body.scope_id,
                tags=body.tags,
                pinned=body.pinned,
                actor=principal.label,
            )
        }

    @router.patch("/memories/{memory_id}")
    @guarded
    async def update_memory(memory_id: str, body: MemoryPatchIn, principal: Any = memory) -> dict:
        return {
            "memory": core.update_memory(
                memory_id,
                content=body.content,
                tags=body.tags,
                pinned=body.pinned,
                actor=principal.label,
            )
        }

    @router.delete("/memories/{memory_id}")
    @guarded
    async def forget(memory_id: str, principal: Any = memory) -> dict:
        core.forget_memory(memory_id, actor=principal.label)
        return {"ok": True, "id": memory_id}

    # ---------------- watchdog (Phase 3) ----------------

    @router.get("/watchdog/brief")
    @guarded
    async def watchdog_brief(_: Any = read) -> dict:
        return core.watchdog_brief()

    @router.get("/watchdog/findings")
    async def watchdog_findings(
        status: str = "", limit: int = 50, _: Any = read
    ) -> dict:
        return {"findings": core.store.list_findings(status=status.strip(), limit=limit)}

    @router.patch("/watchdog/findings/{finding_id}")
    @guarded
    async def resolve_finding(
        finding_id: str, principal: Any = operate, resolved: bool = True
    ) -> dict:
        finding = core.store.resolve_finding(finding_id, resolved=resolved)
        if finding is None:
            raise HTTPException(status_code=404, detail="finding_not_found")
        core.store.record_decision(
            actor=principal.label,
            action="finding_resolved" if resolved else "finding_reopened",
            args={"finding": finding_id},
            result={"ok": True},
        )
        return {"finding": finding}

    return router


__all__ = ["create_agent_router"]
