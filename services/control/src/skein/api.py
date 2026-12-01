"""Control-plane HTTP surface: health, login, triggers, tickets, workers, Router, transcripts.

Every route declares its permission with ``require(...)``; the matrix lives in
``skein.access``. The public connector API is in ``skein.public_api``. There is no chat
proxy, no in-process job runner, and no administrator Agent: the Router is the only
human-facing agent.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from skein import (
    __version__,
    db,
    llm_trace,
    logbuf,
    metrics,
    public_api,
    store,
    triggers,
    watchdog,
)
from skein.access import (
    OPS_INGEST,
    READ,
    ROUTER_CHAT,
    TICKET_FILE,
    TICKET_OPERATE,
    TICKET_REVIEW,
)
from skein.accounts import Directory
from skein.auth import (
    CURRENT_PRINCIPAL,
    AuthRejected,
    AuthUnavailable,
    Principal,
    SessionVerifier,
    token_matches,
)
from skein.auth_providers import MinimalConfig
from skein.auth_providers import build as build_login
from skein.channel import ChannelHub
from skein.connectors import ConnectorStore, valid_key_shape
from skein.connectors_api import create_manage_router
from skein.llm import OpenAICompatModel
from skein.middlewares import SameSiteOnly
from skein.notify import Notifier
from skein.ratelimit import RateLimiter
from skein.router import Router
from skein.session_store import TranscriptStore, TurnConflict
from skein.summary import summary as build_summary
from skein.ui_api import create_ui_router, ticket_rows

log = logging.getLogger("skein.api")

LOGIN_PER_MINUTE = 10
LOGIN_FAILURES = 20
LOGIN_FAILURE_WINDOW_S = 900


class TurnIn(BaseModel):
    worker_id: str
    ticket_id: str
    turn_index: int = Field(ge=0)
    data: str
    head_sha: str | None = None
    branch: str | None = None


class ReviewIn(BaseModel):
    decision: str


class LoginIn(BaseModel):
    email: str = ""
    password: str = ""
    token: str = ""


class LLMCallIn(BaseModel):
    session_id: str = ""
    actor: str = ""
    source: str = ""
    model: str = ""
    prompt: str = ""
    response: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    status: str = "ok"
    error: str = ""


class RouterChatIn(BaseModel):
    session_id: str = ""
    message: str


class InternalTriggerIn(BaseModel):
    source: str
    external_id: str
    thread_key: str = ""
    title: str = ""
    text: str = ""
    mentioned: bool = False
    actor: str = ""


def create_app(
    conn: sqlite3.Connection,
    blob_root: str,
    token: str,
    *,
    node_token: str = "",
    repo_targets: dict[str, str] | None = None,
    pr_service: Any | None = None,
    login: SessionVerifier | None = None,
    directory: Directory | None = None,
    connectors: ConnectorStore | None = None,
    notifier: Notifier | None = None,
    api_rate_limit: int = public_api.DEFAULT_RATE_LIMIT,
    api_trace: bool = False,
    public_url: str = "",
    docs: bool = False,
    llm_base: str = "",
    llm_key: str = "",
    router_model: str = "",
    router_mode: str = "off",
    console_dir: str | None = None,
    retain_workers: bool = True,
) -> FastAPI:
    app = FastAPI(
        title="skein-control",
        version=__version__,
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )
    transcripts = TranscriptStore(conn, blob_root)
    hub = ChannelHub(
        conn,
        node_token,
        repo_targets or {},
        pr_service=pr_service,
        retain_workers=retain_workers,
    )
    model = OpenAICompatModel(llm_base, llm_key) if llm_base and llm_key else None
    router = Router(
        conn,
        hub,
        model_client=model,
        model=router_model,
        mode=router_mode,
    )

    if login is None:
        login, directory, _ = build_login(MinimalConfig(token), conn)
    if directory is None:
        directory = Directory(conn)
    if connectors is None:
        connectors = ConnectorStore(conn)
    if notifier is None:
        notifier = Notifier(conn, connectors.callback_target, public_url=public_url)

    login_limiter = RateLimiter(LOGIN_PER_MINUTE, 60)
    account_limiter = RateLimiter(LOGIN_FAILURES, LOGIN_FAILURE_WINDOW_S)

    async def _verify_in_thread(call: Any, *args: Any) -> Principal:
        try:
            return await asyncio.to_thread(call, *args)
        except AuthRejected as error:
            raise HTTPException(status_code=error.status, detail=error.code) from error
        except AuthUnavailable as error:
            raise HTTPException(status_code=503, detail="sso_unavailable") from error

    async def authenticate(
        request: Request, x_skein_token: str = Header(default="")
    ) -> Principal:
        if valid_key_shape(public_api.bearer(request)):
            raise HTTPException(status_code=403, detail="connector_key_not_allowed")
        if x_skein_token:
            if token and token_matches(x_skein_token, token):
                return Principal.machine()
            raise HTTPException(status_code=401, detail="invalid_token")
        return await _verify_in_thread(login.verify, request.cookies)

    def require(*permissions: str, human: bool = False) -> Any:
        async def dependency(
            request: Request, x_skein_token: str = Header(default="")
        ) -> Principal:
            principal = await authenticate(request, x_skein_token)
            if not all(principal.allows(permission) for permission in permissions):
                detail = "sign_in_required" if human and principal.is_machine else "forbidden"
                raise HTTPException(status_code=403, detail=detail)
            CURRENT_PRINCIPAL.set(principal)
            return principal

        return Depends(dependency)

    signed_in = require(ROUTER_CHAT, human=True)
    review_permission = require(TICKET_REVIEW, human=True)
    operate = require(TICKET_OPERATE)

    async def authenticate_node(
        x_skein_node_token: str = Header(default="")
    ) -> Principal:
        if not node_token or not token_matches(x_skein_node_token, node_token):
            raise HTTPException(status_code=401, detail="invalid_node_token")
        return Principal.machine()

    node_only = Depends(authenticate_node)

    def session_payload(principal: Principal) -> dict:
        return {
            "mode": login.mode,
            "provider": login.provider.name,
            "user": principal.as_dict(),
            "permissions": principal.permissions(),
        }

    @app.get("/health/live")
    def live() -> dict:
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready() -> dict:
        conn.execute("SELECT 1").fetchone()
        return {"status": "ready"}

    @app.get("/metrics")
    def prometheus() -> PlainTextResponse:
        return PlainTextResponse(metrics.render(conn), media_type="text/plain; version=0.0.4")

    @app.get("/api/session")
    async def session_probe(request: Request) -> dict:
        signed_out = {"mode": login.mode, "provider": login.provider.name}
        if login.cookie_value(request.cookies) is None:
            return signed_out
        try:
            principal = await _verify_in_thread(login.verify, request.cookies)
        except HTTPException as exc:
            if exc.status_code == 401:
                return signed_out
            raise
        CURRENT_PRINCIPAL.set(principal)
        return session_payload(principal)

    @app.post("/api/session/login")
    async def session_login(request: Request, body: LoginIn) -> JSONResponse:
        client_ip = request.client.host if request.client else "?"
        allowed, retry_after = login_limiter.hit(client_ip)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="too_many_attempts",
                headers={"Retry-After": str(int(retry_after) + 1)},
            )
        if login.mode == "token":
            if not body.token:
                raise HTTPException(status_code=400, detail="token_required")
            identifier, secret = body.token, ""
        else:
            identifier, secret = body.email.strip(), body.password
        locked = account_limiter.retry_after(identifier) if login.mode == "local" else 0.0
        if locked > 0:
            raise HTTPException(
                status_code=429,
                detail="too_many_attempts",
                headers={"Retry-After": str(int(locked) + 1)},
            )
        try:
            principal, session = await asyncio.to_thread(
                login.login, identifier, secret
            )
        except AuthRejected as error:
            if login.mode == "local":
                account_limiter.hit(identifier)
            raise HTTPException(status_code=error.status, detail=error.code) from error
        except AuthUnavailable as error:
            raise HTTPException(status_code=503, detail="sso_unavailable") from error
        db.record_audit(
            conn,
            principal.label,
            "session.login",
            {"provider": login.provider.name, "sub": principal.sub},
        )
        response = JSONResponse(session_payload(principal))
        session_value = str(session.get("session") or "")
        if session_value:
            domain = login.cookie_domain_for(str(session.get("cookie_domain") or "") or None)
            response.set_cookie(
                key=str(session.get("cookie_name") or login.cookie_names[0]),
                value=session_value,
                domain=domain,
                max_age=int(session.get("cookie_max_age") or login.cookie_max_age),
                path="/",
                httponly=True,
                secure=login.cookie_secure,
                samesite="lax",
            )
            login.note_login(session_value, domain)
        CURRENT_PRINCIPAL.set(principal)
        return response

    @app.post("/api/session/logout")
    async def session_logout(request: Request) -> JSONResponse:
        session = login.cookie_value(request.cookies)
        if session:
            await asyncio.to_thread(login.revoke, session)
        response = JSONResponse({"ok": True})
        domain = login.logout_cookie_domain()
        for name in login.cookie_names:
            response.delete_cookie(key=name, domain=domain, path="/")
        return response

    app.add_middleware(
        SameSiteOnly,
        cookie_name=login.cookie_names[0],
        enabled=login.mode != "sso",
    )

    app.include_router(create_ui_router(conn, blob_root, require(READ)))
    app.include_router(create_manage_router(directory, connectors, require))
    public_api.install(
        app,
        conn,
        connectors,
        hub,
        rate_limit=api_rate_limit,
        trace_enabled=api_trace,
        public_url=public_url,
    )

    @app.get("/internal/summary", dependencies=[require(READ)])
    def internal_summary() -> dict:
        return build_summary(conn)

    @app.get("/internal/logs", dependencies=[require(READ)])
    def internal_logs(limit: int = 200, level: str = "", component: str = "") -> dict:
        return {
            "records": logbuf.recent(
                limit=min(max(0, limit), 1000),
                level=level or None,
                component=component or None,
            )
        }

    @app.post("/internal/llm/calls", dependencies=[require(OPS_INGEST)])
    def record_llm_call(body: LLMCallIn) -> dict:
        call_id = llm_trace.record(conn, **body.model_dump())
        return {"ok": True, "id": call_id}

    @app.get("/internal/llm/calls", dependencies=[require(READ)])
    def list_llm_calls(
        session_id: str | None = None, source: str | None = None, limit: int = 200
    ) -> dict:
        return {"calls": llm_trace.calls(conn, session_id=session_id, source=source, limit=limit)}

    @app.get("/internal/llm/sessions", dependencies=[require(READ)])
    def list_llm_sessions(limit: int = 100) -> dict:
        return {"sessions": llm_trace.sessions(conn, limit=limit)}

    @app.post("/internal/router/chat")
    async def router_chat(body: RouterChatIn, principal: Principal = signed_in) -> dict:
        message = body.message.strip()
        if not message:
            raise HTTPException(status_code=400, detail="message_required")
        result = await router.chat(principal, body.session_id, message)
        return {"session_id": body.session_id or "primary", **result}

    @app.get("/internal/router/thread/{session_id}", dependencies=[require(READ)])
    def router_thread(session_id: str) -> dict:
        rows = conn.execute(
            "SELECT role, content, created_at FROM router_messages"
            " WHERE session_id = ? ORDER BY rowid",
            (session_id[:64],),
        ).fetchall()
        return {"session_id": session_id[:64], "messages": [dict(row) for row in rows]}

    @app.get("/internal/signals", dependencies=[require(READ)])
    def list_signals() -> dict:
        return {"signals": watchdog.signals(conn)}

    @app.get("/internal/tickets", dependencies=[require(READ)])
    def list_tickets(status: str | None = None, limit: int = 100) -> dict:
        return {"tickets": ticket_rows(conn, status=status, limit=limit)}

    @app.post("/internal/triggers", dependencies=[require(TICKET_FILE)])
    async def create_trigger(body: InternalTriggerIn) -> dict:
        try:
            result = triggers.ingest(
                conn,
                triggers.TriggerIn(
                    source=body.source,
                    external_id=body.external_id,
                    thread_key=body.thread_key,
                    title=body.title,
                    actor=body.actor,
                    text=body.text,
                    mentioned=body.mentioned,
                ),
            )
        except triggers.TriggerConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        delivered = False
        if result.direct:
            delivered = await hub.steer(result.worker_id, result.trigger_id, body.text)
        return {
            "created": result.created,
            "trigger_id": result.trigger_id,
            "state": result.state,
            "reason": result.reason,
            "ticket_id": result.ticket_id,
            "direct": delivered,
        }

    @app.get("/internal/nodes", dependencies=[require(READ)])
    def list_nodes() -> dict:
        rows = conn.execute(
            "SELECT id, name, host, repo_targets, capabilities, status, max_workers, last_seen"
            " FROM nodes ORDER BY id"
        ).fetchall()
        nodes = []
        for row in rows:
            item = dict(row)
            for key in ("repo_targets", "capabilities"):
                try:
                    item[key] = json.loads(item[key] or "[]")
                except ValueError:
                    item[key] = []
            nodes.append(item)
        return {"nodes": nodes}

    @app.post("/internal/tickets/{ticket_id}/cancel")
    async def cancel_ticket(ticket_id: str, _: Principal = operate) -> dict:
        if not await hub.cancel_ticket(ticket_id):
            raise HTTPException(status_code=409, detail="no_live_dispatch")
        return {"cancelled": True}

    @app.websocket("/api/agent/channel")
    async def agent_channel(ws: WebSocket) -> None:
        await hub.serve(ws)

    @app.post("/internal/tickets/{ticket_id}/dispatch")
    async def dispatch_ticket(
        ticket_id: str, repo_target: str | None = None, _: Principal = operate
    ) -> dict:
        result = await hub.dispatch_ticket(ticket_id, repo_target)
        if result.get("ok"):
            notifier.ticket_status(ticket_id, "working")
        return result

    @app.post("/internal/tickets/{ticket_id}/review")
    async def review_ticket(
        ticket_id: str, body: ReviewIn, _: Principal = review_permission
    ) -> dict:
        if body.decision not in ("approve", "reject"):
            raise HTTPException(status_code=400, detail="decision must be approve or reject")
        status = "done" if body.decision == "approve" else "rejected"
        if not store.transition_ticket(conn, ticket_id, ("review",), status):
            raise HTTPException(status_code=409, detail="ticket_not_in_review")
        principal = CURRENT_PRINCIPAL.get()
        db.record_audit(
            conn,
            principal.label if principal else "human",
            "review",
            {"ticket_id": ticket_id, "decision": body.decision},
        )
        notifier.ticket_status(ticket_id, status)
        for row in conn.execute(
            "SELECT id FROM workers WHERE ticket_id = ? AND state != 'released'",
            (ticket_id,),
        ).fetchall():
            await hub.release_worker(str(row["id"]), f"review:{body.decision}")
        return {"ticket_id": ticket_id, "status": status}

    @app.post("/internal/worker/turn", dependencies=[node_only])
    def upload_turn(body: TurnIn) -> dict:
        try:
            data = base64.b64decode(body.data, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(status_code=400, detail="invalid base64")
        try:
            turn = transcripts.append_turn(
                body.worker_id,
                body.ticket_id,
                body.turn_index,
                data,
                body.head_sha,
                body.branch,
            )
        except TurnConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"worker_id": turn.worker_id, "turn_index": turn.turn_index, "sha256": turn.sha256}

    if router_mode != "off":

        @app.on_event("startup")
        async def start_router() -> None:
            asyncio.create_task(router.run_forever())

    console_root = (
        Path(console_dir) if console_dir else Path(__file__).resolve().parents[3] / "console"
    )
    dist_dir = console_root / "dist"
    if dist_dir.is_dir():
        app.mount(
            "/console",
            StaticFiles(directory=str(dist_dir), html=True),
            name="console",
        )

        @app.get("/")
        def root() -> RedirectResponse:
            return RedirectResponse(url="/console/")

    return app


__all__ = [
    "InternalTriggerIn",
    "LLMCallIn",
    "LoginIn",
    "ReviewIn",
    "RouterChatIn",
    "TurnIn",
    "create_app",
]
