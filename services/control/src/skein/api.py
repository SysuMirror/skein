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
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AliasChoices, Field

from skein import (
    __version__,
    admission,
    db,
    github_webhook,
    inbox,
    llm_trace,
    logbuf,
    metrics,
    public_api,
    repair,
    routing,
    scheduler,
    store,
    triggers,
    watchdog,
)
from skein import (
    execution as change_execution,
)
from skein import (
    recovery as recovery_exec,
)
from skein import (
    scope as change_scope,
)
from skein.access import (
    BINDING_MANAGE,
    CONNECTOR_MANAGE,
    NODE_MANAGE,
    OPS_INGEST,
    READ,
    ROUTER_CHAT,
    TICKET_FILE,
    TICKET_OPERATE,
    TICKET_REVIEW,
    TRIGGER_INGEST,
)
from skein.auth import (
    CURRENT_PRINCIPAL,
    Authenticator,
    AuthUnavailable,
    Principal,
)
from skein.auth_middleware import AuthMiddleware
from skein.channel import ChannelHub
from skein.connectors import ConnectorStore
from skein.connectors_api import create_manage_router
from skein.incidents_api import create_incidents_router
from skein.llm import OpenAICompatModel
from skein.memory_api import create_memory_router
from skein.middlewares import BodyLimit, SameSiteOnly
from skein.node_tokens import NodeTokenStore
from skein.node_tokens_api import create_node_token_router
from skein.notify import Notifier
from skein.observations_api import create_observations_router
from skein.pr_review import create_pr_review_router, record_webhook_pull_request
from skein.ratelimit import RateLimiter
from skein.recovery_api import create_recovery_router
from skein.router import Router
from skein.schemas import StrictModel
from skein.services import get_service
from skein.session_store import TranscriptStore, TurnConflict
from skein.summary import summary as build_summary
from skein.ui_api import create_ui_router, repo_baseline_rows, ticket_detail, ticket_rows
from skein.verifier import Verifier
from skein.watchdog_api import create_watchdog_router

log = logging.getLogger("skein.api")


class TurnIn(StrictModel):
    worker_id: str
    ticket_id: str
    turn_index: int = Field(ge=0)
    data: str
    head_sha: str | None = None
    branch: str | None = None


class ReviewIn(StrictModel):
    decision: str
    candidate_id: str | None = None
    dispatch_id: str | None = None
    head_sha: str | None = None
    decision_id: str = ""
    comment: str = ""


class FollowupIn(StrictModel):
    text: str
    client_id: str


class FollowupVerdictIn(StrictModel):
    decision: str
    note: str = ""


class DispatchIn(StrictModel):
    """Optional JSON body for a manual dispatch; the query parameter still works."""

    repo_target: str = ""


class LLMCallIn(StrictModel):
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


class RouterChatIn(StrictModel):
    session_id: str = ""
    message: str
    client_message_id: str = ""


class RouterStateIn(StrictModel):
    paused: bool


class BindingIn(StrictModel):
    """Bind a Thread to a work record by hand (binding.manage)."""

    thread_id: str = Field(min_length=1, max_length=64)
    work_kind: str = Field(default="ticket", max_length=32)
    work_id: str = Field(min_length=1, max_length=64)
    demote: bool = False


class InternalTriggerIn(StrictModel):
    source: str
    external_id: str
    thread_key: str = ""
    title: str = ""
    # The trigger body is ``text``; ``description`` and ``requester`` are accepted as
    # aliases so the two trigger APIs share one vocabulary.
    text: str = Field(
        default="", validation_alias=AliasChoices("text", "description")
    )
    mentioned: bool = False
    actor: str = Field(
        default="", validation_alias=AliasChoices("actor", "requester")
    )
    # Ingress metadata (WP-2). The internal API also carries the fields the public
    # connector API must not set, for testing and compensation.
    event_type: str = ""
    audience: str = ""
    source_url: str = ""
    channel_message_id: str = ""
    verified_by: str = ""
    work_kind: str = ""
    work_id: str = ""


class ManualTicketIn(StrictModel):
    """A person filing a ticket from the console; the source is always ``manual``."""

    title: str = Field(min_length=1, max_length=200)
    text: str = Field(default="", max_length=20_000)


class TicketPatchIn(StrictModel):
    """Fields a ticket can gain after it is filed. Omitted keys are left unchanged."""

    service_id: str | None = None
    reproduction: str | None = None
    acceptance: list[str] | None = None
    scope: dict | None = None
    execution: dict | None = None


def create_app(
    conn: sqlite3.Connection,
    blob_root: str,
    token: str,
    *,
    node_tokens: NodeTokenStore | None = None,
    repo_targets: dict[str, str] | None = None,
    pr_service: Any | None = None,
    authenticator: Authenticator | None = None,
    connectors: ConnectorStore | None = None,
    notifier: Notifier | None = None,
    api_rate_limit: int = public_api.DEFAULT_RATE_LIMIT,
    api_body_limit: int = 256 * 1024,
    upload_body_limit: int = 16 * 1024 * 1024,
    api_trace: bool = False,
    public_url: str = "",
    docs: bool = False,
    llm_base: str = "",
    llm_key: str = "",
    llm_max_tokens: int = 1200,
    llm_extra_body: dict | None = None,
    router_model: str = "",
    router_mode: str = "off",
    router_intake: bool = False,
    router_max_per_source_per_day: int = 50,
    router_max_active: int = 20,
    router_max_batch: int = 8,
    router_min_confidence: float = 0.0,
    router_decision_stale: float = 600.0,
    router_rules_chat: str = "legacy",
    console_dir: str | None = None,
    retain_workers: bool = True,
    resume_context_items: int = 5,
    console_inbox_limit: int = 50,
    pr_review_mode: str = "off",
    pr_review_comment: bool = False,
    forge_reader: Any | None = None,
    review_require_verification: bool = True,
    review_require_delivery: bool = False,
    verifier: Verifier | None = None,
    review_require_control_verification: bool | None = None,
    control_verification_stale_s: float = 1800.0,
    github_webhook_secret: str = "",
    github_bot_login: str = "",
    github_trusted_associations: tuple[str, ...] = ("OWNER", "MEMBER", "COLLABORATOR"),
    github_webhook_rate_limit: int = 600,
    github_repos: dict[str, Any] | None = None,
    recovery_mode: str = "off",
    recovery_adapter_command: str = "",
    recovery_adapter_kind: str = "command",
    recovery_targets: dict | None = None,
    recovery_timeout: float = 300.0,
    incidents_enabled: bool = False,
    pilot_metrics_enabled: bool = False,
) -> FastAPI:
    app = FastAPI(
        title="skein-control",
        version=__version__,
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )
    transcripts = TranscriptStore(conn, blob_root)
    node_token_store = node_tokens or NodeTokenStore(conn)
    if connectors is None:
        connectors = ConnectorStore(conn)
    if notifier is None:
        notifier = Notifier(conn, connectors.callback_target, public_url=public_url)
    require_control = (
        verifier is not None
        if review_require_control_verification is None
        else review_require_control_verification
    )
    hub = ChannelHub(
        conn,
        node_token_store,
        repo_targets or {},
        pr_service=pr_service,
        retain_workers=retain_workers,
        notifier=notifier,
        verifier=verifier,
        require_control_verification=require_control,
        resume_context_items=resume_context_items,
    )
    app.state.hub = hub
    pr_enabled = pr_service is not None
    model = (
        OpenAICompatModel(llm_base, llm_key, max_tokens=llm_max_tokens, extra_body=llm_extra_body)
        if llm_base and llm_key
        else None
    )
    intake_enabled = bool(
        router_intake and model is not None and router_model and router_mode == "model"
    )
    router = Router(
        conn,
        hub,
        model_client=model,
        model=router_model,
        mode=router_mode,
        max_per_source_per_day=router_max_per_source_per_day,
        max_active=router_max_active,
        max_batch=router_max_batch,
        min_confidence=router_min_confidence,
        rules_chat=router_rules_chat,
        decision_stale=router_decision_stale,
        intake=intake_enabled,
        notifier=notifier,
    )

    def require(*permissions: str, human: bool = False) -> Any:
        async def dependency(request: Request) -> Principal:
            principal = getattr(request.state, "principal", None)
            if principal is None:
                raise HTTPException(status_code=401, detail="sign_in_required")
            if not all(principal.allows(permission) for permission in permissions):
                detail = "sign_in_required" if human and principal.is_machine else "forbidden"
                raise HTTPException(status_code=403, detail=detail)
            CURRENT_PRINCIPAL.set(principal)
            return principal

        return Depends(dependency)

    signed_in = require(ROUTER_CHAT, human=True)
    review_permission = require(TICKET_REVIEW, human=True)
    operate = require(TICKET_OPERATE)
    file_permission = require(TICKET_FILE)
    ingest_permission = require(TRIGGER_INGEST)
    binding_permission = require(BINDING_MANAGE)
    connector_manage = require(CONNECTOR_MANAGE)
    node_permission = require(NODE_MANAGE)

    async def authenticate_node(
        x_skein_node_token: str = Header(default="")
    ) -> str:
        node_id = await asyncio.to_thread(node_token_store.authenticate, x_skein_node_token)
        if node_id is None:
            raise HTTPException(status_code=401, detail="invalid_node_token")
        return node_id

    node_only = Depends(authenticate_node)

    pr_review_enabled = pr_review_mode == "read"

    def session_payload(principal: Principal) -> dict:
        return {
            "provider": getattr(authenticator, "name", ""),
            "login_url": getattr(authenticator, "login_url", ""),
            "logout_url": getattr(authenticator, "logout_url", ""),
            "user": principal.as_dict(),
            "permissions": principal.permissions(),
            "features": {"pr_review": pr_review_enabled},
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
        signed_out = {
            "provider": getattr(authenticator, "name", ""),
            "login_url": getattr(authenticator, "login_url", ""),
            "logout_url": getattr(authenticator, "logout_url", ""),
            # Deployment-level feature flags hold for signed-out visitors too.
            "features": {"pr_review": pr_review_enabled},
        }
        principal = getattr(request.state, "principal", None)
        if principal is None:
            return signed_out
        CURRENT_PRINCIPAL.set(principal)
        return session_payload(principal)

    @app.post("/api/session/logout")
    async def session_logout(request: Request) -> JSONResponse:
        logout_url = ""
        if authenticator is not None:
            logout = getattr(authenticator, "logout", None)
            if callable(logout):
                try:
                    logout_url = str(await logout(request) or "")
                except AuthUnavailable:
                    logout_url = ""
            if not logout_url:
                logout_url = str(getattr(authenticator, "logout_url", "") or "")
        response = JSONResponse({"ok": True, "logout_url": logout_url})
        cookie = str(getattr(authenticator, "session_cookie", "") or "")
        if cookie:
            response.delete_cookie(key=cookie, path="/")
        return response

    if authenticator is not None and getattr(authenticator, "session_cookie", ""):
        app.add_middleware(
            SameSiteOnly,
            cookie_name=str(authenticator.session_cookie),
            enabled=True,
        )
    app.add_middleware(
        AuthMiddleware,
        authenticator=authenticator,
        machine_token=token,
    )
    app.state.authenticator = authenticator
    app.state.node_tokens = node_token_store

    # Request bodies are capped before any model or database work: public connector
    # payloads and node transcript uploads have different, explicit limits.
    app.add_middleware(BodyLimit, limit=api_body_limit, under="/api/v1")
    app.add_middleware(
        BodyLimit, limit=upload_body_limit, under="/internal/worker/turn"
    )

    async def recovery_loop() -> None:
        while True:
            try:
                changed = await asyncio.to_thread(repair.converge, conn)
                for item in changed:
                    log.warning("orphaned dispatch %s (%s)", item["dispatch_id"], item["reason"])
                    await hub.release_worker(str(item["worker_id"]), str(item["reason"]))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("dispatch recovery failed")
            await asyncio.sleep(15)

    async def pr_recovery_loop() -> None:
        # Separate from orphan recovery: a slow forge call must not delay the 15s
        # dispatch rescue loop.
        while True:
            try:
                attempted = await hub.recover_pending_prs()
                if attempted:
                    log.info("recovered or retried %s draft PR(s)", attempted)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("draft PR recovery failed")
            await asyncio.sleep(60)

    async def callback_outbox_loop() -> None:
        # Connector status callbacks: ticket_status only queues the outbox row; this
        # drain delivers it and retries failures with backoff.
        while True:
            try:
                await asyncio.to_thread(notifier.flush_due)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("callback outbox flush failed")
            await asyncio.sleep(5)

    async def control_verification_loop() -> None:
        # A candidate can become reviewable without a result frame (a node loss after a
        # steer), so find missing checks even when no result handler runs. Error rows are
        # retried only at startup, not here, to avoid a new row every minute.
        while True:
            try:
                scheduled = await asyncio.to_thread(
                    hub.recover_control_verifications,
                    stale_after_s=control_verification_stale_s,
                )
                if scheduled:
                    log.info("scheduled %s control verification(s)", scheduled)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("control verification recovery failed")
            await asyncio.sleep(60)

    recovery_target_map = {
        str(key): str(value) for key, value in (recovery_targets or {}).items()
    }
    recovery_adapter_config = SimpleNamespace(
        recovery_adapter=recovery_adapter_kind,
        recovery_command=recovery_adapter_command,
        recovery_timeout=recovery_timeout,
        recovery_targets=recovery_target_map,
    )

    def build_recovery_adapter() -> Any:
        return recovery_exec.build_adapter(recovery_adapter_config)

    async def recovery_executor_loop() -> None:
        # observe records eligibility only, so sweep_attempts stays on execute.
        # observation_tick is a no-op until an execute action is actually observing.
        while True:
            try:
                adapter = await asyncio.to_thread(build_recovery_adapter)
                now = time.time()
                if recovery_mode == "execute":
                    await asyncio.to_thread(
                        recovery_exec.sweep_attempts, conn, adapter, now=now
                    )
                await asyncio.to_thread(
                    recovery_exec.observation_tick, conn, adapter, now=time.time()
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("recovery executor failed")
            await asyncio.sleep(15)

    @app.on_event("startup")
    async def start_recovery() -> None:
        recovered = await asyncio.to_thread(
            hub.recover_control_verifications, stale_after_s=0, retry_errors=True
        )
        if recovered:
            log.info("recovered or scheduled %s control verification(s)", recovered)
        # A chat turn left running by a crash would block the session forever.
        await asyncio.to_thread(router.sweep_stale)
        await asyncio.to_thread(recovery_exec.restart_sweep, conn, now=time.time())
        app.state.recovery_tasks = [
            asyncio.create_task(recovery_loop()),
            asyncio.create_task(pr_recovery_loop()),
            asyncio.create_task(callback_outbox_loop()),
            asyncio.create_task(control_verification_loop()),
            asyncio.create_task(router.run_chat_queue()),
        ]
        if recovery_mode in ("observe", "execute"):
            app.state.recovery_tasks.append(asyncio.create_task(recovery_executor_loop()))

    @app.on_event("shutdown")
    async def close_authenticator() -> None:
        tasks = list(getattr(app.state, "recovery_tasks", []))
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        close = getattr(authenticator, "aclose", None)
        if callable(close):
            await close()

    app.include_router(
        create_ui_router(
            conn,
            blob_root,
            require(READ),
            require_verification=review_require_verification,
            require_control_verification=require_control,
        )
    )
    app.include_router(create_manage_router(connectors, require))
    app.include_router(create_node_token_router(node_token_store, require))
    app.include_router(create_watchdog_router(conn, require))
    app.include_router(create_memory_router(conn, require))
    app.include_router(create_observations_router(conn, require))
    if recovery_mode != "off":
        app.include_router(
            create_recovery_router(
                conn,
                require,
                mode=recovery_mode,
                adapter_factory=build_recovery_adapter,
                targets=recovery_target_map,
            )
        )
    if incidents_enabled:
        app.include_router(create_incidents_router(conn, require))
    if pr_review_enabled:
        app.include_router(
            create_pr_review_router(
                conn,
                notifier,
                forge_reader,
                require,
                mode=pr_review_mode,
                allow_comment=pr_review_comment,
            )
        )
    if pilot_metrics_enabled:
        app.include_router(metrics.create_pilot_metrics_router(conn, require))
    public_api.install(
        app,
        conn,
        connectors,
        hub,
        rate_limit=api_rate_limit,
        trace_enabled=api_trace,
        public_url=public_url,
        router_intake=intake_enabled,
    )

    # Signed GitHub ingress (WP-2). No secret configured: the route does not exist.
    if github_webhook_secret:
        allowed_repos = {
            slug
            for slug in (
                str(getattr(target, "slug", target) or "").strip().lower()
                for target in (github_repos or {}).values()
            )
            if slug
        }
        webhook_limiter = (
            RateLimiter(github_webhook_rate_limit, 60)
            if github_webhook_rate_limit > 0
            else None
        )

        def _client_ip(request: Request) -> str:
            forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
            if forwarded:
                return forwarded
            return request.client.host if request.client else "unknown"

        def _webhook_ignored(event_name: str, payload: dict, reason: str) -> JSONResponse:
            db.record_audit(
                conn,
                "github",
                "github.webhook",
                {
                    "event": event_name,
                    "action": str(payload.get("action") or ""),
                    "reason": reason,
                },
            )
            return JSONResponse(status_code=202, content={"delivered": True, "ignored": reason})

        @app.post("/api/v1/github/webhook")
        async def receive_github_webhook(request: Request) -> JSONResponse:
            if webhook_limiter is not None:
                allowed, retry_after = webhook_limiter.hit(_client_ip(request))
                if not allowed:
                    return JSONResponse(
                        status_code=429,
                        content={"detail": "webhook rate limit exceeded"},
                        headers={"Retry-After": str(int(retry_after) + 1)},
                    )
            body = await request.body()
            if not github_webhook.verify_signature(
                github_webhook_secret,
                body,
                request.headers.get("x-hub-signature-256", ""),
            ):
                return JSONResponse(status_code=401, content={"detail": "invalid signature"})
            try:
                payload = json.loads(body)
            except ValueError:
                payload = None
            if not isinstance(payload, dict):
                return JSONResponse(
                    status_code=202, content={"delivered": True, "ignored": "malformed_payload"}
                )
            event_name = request.headers.get("x-github-event", "")
            if pr_review_enabled and event_name == "pull_request":
                record_webhook_pull_request(conn, payload, allowed_repos)
            normalized = github_webhook.normalize(
                event_name,
                str(payload.get("action") or ""),
                payload,
                bot_login=github_bot_login,
                trusted_associations=github_trusted_associations,
            )
            if isinstance(normalized, github_webhook.Ignored):
                return _webhook_ignored(event_name, payload, normalized.reason)
            if normalized.repo.lower() not in allowed_repos:
                return _webhook_ignored(event_name, payload, "repo_not_mapped")

            thread_key = normalized.thread_key
            if normalized.kind == "pull_request":
                pull = payload.get("pull_request")
                pull_body = str(pull.get("body") or "") if isinstance(pull, dict) else ""
                known_keys = {
                    str(row[0])
                    for row in conn.execute(
                        "SELECT thread_key FROM threads WHERE source = 'github'"
                    )
                }
                thread_key = github_webhook.resolve_thread_key(
                    normalized.repo, normalized.number, pull_body, known_keys
                )
            try:
                result = triggers.ingest(
                    conn,
                    triggers.TriggerIn(
                        source="github",
                        external_id=normalized.external_id,
                        thread_key=thread_key,
                        title=normalized.title,
                        actor=normalized.actor,
                        text=normalized.text,
                        mentioned=normalized.mentioned,
                        payload={
                            "event": event_name,
                            "action": str(payload.get("action") or ""),
                            "repo": normalized.repo,
                            "number": normalized.number,
                            "kind": normalized.kind,
                            "html_url": normalized.url,
                        },
                        event_type=normalized.event_type,
                        audience=normalized.audience,
                        source_url=normalized.source_url,
                        channel_message_id=normalized.channel_message_id,
                        verified_by="hmac",
                        record_only=normalized.record_only,
                    ),
                    router_intake=intake_enabled,
                )
            except triggers.TriggerConflict:
                # GitHub redelivers and rewrites nothing; the stored row is the truth.
                row = conn.execute(
                    "SELECT id FROM triggers WHERE source = 'github' AND external_id = ?",
                    (normalized.external_id,),
                ).fetchone()
                if row is None:
                    raise HTTPException(status_code=409, detail="trigger_conflict") from None
                result = triggers.IngestResult(
                    trigger_id=str(row["id"]),
                    created=False,
                    state="recorded",
                    reason="trigger_conflict",
                )
            if result.created:
                row = conn.execute(
                    "SELECT thread_id FROM triggers WHERE id = ?", (result.trigger_id,)
                ).fetchone()
                now = time.time()
                with db.write_connection(conn) as writer, writer:
                    writer.execute("BEGIN IMMEDIATE")
                    writer.execute(
                        "INSERT INTO thread_links"
                        " (id, thread_id, source, repo, kind, number, url, audience,"
                        "  created_at, updated_at)"
                        " VALUES (?, ?, 'github', ?, ?, ?, ?, ?, ?, ?)"
                        " ON CONFLICT(source, repo, kind, number) DO UPDATE SET"
                        " url = excluded.url, audience = excluded.audience,"
                        " updated_at = excluded.updated_at",
                        (
                            f"gl-{normalized.repo}-{normalized.kind}-{normalized.number}",
                            str(row["thread_id"]),
                            normalized.repo,
                            normalized.kind,
                            normalized.number,
                            normalized.url,
                            normalized.audience,
                            now,
                            now,
                        ),
                    )
            if result.created and result.ticket_id:
                notifier.queue_ticket_reply(result.ticket_id, "ticket.received")
            delivery = await hub.deliver(result.trigger_id)
            if delivery.retryable:
                return JSONResponse(
                    status_code=503,
                    content={"detail": "steer_pending; GitHub will retry"},
                )
            return JSONResponse(
                status_code=202,
                content={
                    "delivered": True,
                    "ignored": None,
                    "created": result.created,
                    "trigger": {
                        "id": result.trigger_id,
                        "state": delivery.state,
                        "reason": delivery.reason,
                    },
                    "direct": delivery.direct,
                },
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
        result = await router.chat(
            principal,
            body.session_id,
            message,
            client_message_id=body.client_message_id.strip()[:64],
        )
        return {"session_id": body.session_id or "primary", **result}

    @app.post("/internal/router/chat/async")
    async def router_chat_async(
        body: RouterChatIn, principal: Principal = signed_in
    ) -> JSONResponse:
        message = body.message.strip()
        if not message:
            raise HTTPException(status_code=400, detail="message_required")
        job = router.submit_chat_job(
            principal,
            body.session_id,
            message,
            client_message_id=body.client_message_id.strip()[:64],
        )
        return JSONResponse(
            status_code=200 if job.get("replayed") else 202, content=job
        )

    @app.get("/internal/router/jobs")
    def router_jobs(
        session_id: str = "", limit: int = 50, _: Principal = signed_in
    ) -> dict:
        return {
            "jobs": router.list_chat_jobs(session_id=session_id, limit=limit)
        }

    @app.get("/internal/router/jobs/{job_id}")
    def router_job(job_id: str, _: Principal = signed_in) -> dict:
        job = router.chat_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job_not_found")
        return job

    @app.post("/internal/router/jobs/{job_id}/stop")
    def router_job_stop(job_id: str, _: Principal = signed_in) -> dict:
        job = router.cancel_chat_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job_not_found")
        return job

    @app.get("/internal/routing/decisions")
    def routing_decisions(
        state: str = "",
        session_id: str = "",
        ticket_id: str = "",
        limit: int = 200,
        principal: Principal = signed_in,
    ) -> dict:
        return {
            "decisions": routing.decisions(
                conn,
                state=state.strip(),
                session_id=session_id.strip()[:64],
                ticket_id=ticket_id.strip(),
                limit=limit,
            ),
            "pending": routing.pending_count(conn),
        }

    @app.get("/internal/router/thread/{session_id}", dependencies=[require(READ)])
    def router_thread(session_id: str) -> dict:
        rows = conn.execute(
            "SELECT role, content, created_at FROM router_messages"
            " WHERE session_id = ? ORDER BY rowid",
            (session_id[:64],),
        ).fetchall()
        return {"session_id": session_id[:64], "messages": [dict(row) for row in rows]}

    @app.get("/internal/router/sessions", dependencies=[require(READ)])
    def router_sessions(limit: int = 30) -> dict:
        capped = min(max(1, int(limit)), 100)
        rows = conn.execute(
            "SELECT s.id, s.summary, s.created_at, s.updated_at,"
            " (SELECT m.content FROM router_messages m"
            "  WHERE m.session_id = s.id AND m.role = 'user'"
            "  ORDER BY m.rowid LIMIT 1) AS first_user,"
            " (SELECT COUNT(*) FROM router_messages m WHERE m.session_id = s.id)"
            "  AS message_count"
            " FROM router_sessions s"
            " WHERE EXISTS (SELECT 1 FROM router_messages m WHERE m.session_id = s.id)"
            " ORDER BY s.updated_at DESC LIMIT ?",
            (capped,),
        ).fetchall()
        return {"sessions": [dict(row) for row in rows]}

    @app.get("/internal/router/state", dependencies=[require(READ)])
    def router_state() -> dict:
        return router.state()

    @app.post("/internal/router/state")
    async def set_router_state(
        body: RouterStateIn, principal: Principal = signed_in
    ) -> dict:
        router.set_paused(body.paused, actor=principal.label)
        return router.state()

    @app.get("/internal/signals", dependencies=[require(READ)])
    def list_signals() -> dict:
        return {"signals": watchdog.signals(conn)}

    @app.get("/internal/repos/baselines", dependencies=[require(READ)])
    def list_repo_baselines() -> dict:
        return {"baselines": repo_baseline_rows(conn)}

    @app.post("/internal/repos/{repo_target}/probe")
    async def probe_repo_baseline(repo_target: str, _: Principal = operate) -> dict:
        return await hub.request_baseline_probe(repo_target)

    @app.get("/internal/tickets", dependencies=[require(READ)])
    def list_tickets(status: str | None = None, limit: int = 100) -> dict:
        return {"tickets": ticket_rows(conn, status=status, limit=limit)}

    @app.post("/internal/tickets")
    async def create_manual_ticket(
        body: ManualTicketIn, principal: Principal = file_permission
    ) -> dict:
        suffix = db.new_id()
        try:
            result = triggers.ingest(
                conn,
                triggers.TriggerIn(
                    source="manual",
                    external_id=f"console-{suffix}",
                    thread_key=f"console-{suffix}",
                    title=body.title,
                    actor=principal.label,
                    text=body.text,
                    mentioned=True,
                ),
            )
        except triggers.TriggerConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        delivery = await hub.deliver(result.trigger_id)
        if delivery.retryable:
            raise HTTPException(status_code=503, detail="steer_pending")
        return {
            "created": result.created,
            "trigger_id": result.trigger_id,
            "state": delivery.state,
            "reason": delivery.reason,
            "ticket_id": result.ticket_id,
            "direct": delivery.direct,
        }

    @app.patch("/internal/tickets/{ticket_id}")
    def patch_ticket(ticket_id: str, body: TicketPatchIn, _: Principal = operate) -> dict:
        # This route stays registered when incidents are off. The catalogue lookup
        # is a local read; it does not require the incidents router.
        if (
            body.service_id is None
            and body.reproduction is None
            and body.acceptance is None
            and body.scope is None
            and body.execution is None
        ):
            raise HTTPException(status_code=422, detail="nothing_to_update")
        found = conn.execute(
            "SELECT id, status FROM tickets WHERE id = ?", (ticket_id,)
        ).fetchone()
        if found is None:
            raise HTTPException(status_code=404, detail="ticket_not_found")
        if str(found["status"]) in store.CLOSED_TICKET_STATES:
            raise HTTPException(status_code=409, detail="ticket_closed")
        stored_scope = ""
        if body.scope is not None:
            try:
                stored_scope = json.dumps(
                    change_scope.normalize(body.scope), ensure_ascii=False
                )
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        stored_execution = ""
        if body.execution is not None:
            try:
                stored_execution = json.dumps(
                    change_execution.normalize(body.execution), ensure_ascii=False
                )
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        assignments: list[str] = []
        params: list[object] = []
        if body.service_id is not None:
            ref = body.service_id.strip()
            if ref:
                service = get_service(conn, ref)
                if service is None:
                    raise HTTPException(status_code=422, detail="service_not_found")
                stored_service = str(service["id"])
            else:
                stored_service = ""
            assignments.append("service_id = ?")
            params.append(stored_service)
        if body.reproduction is not None:
            assignments.append("reproduction = ?")
            params.append(body.reproduction)
        if body.acceptance is not None:
            assignments.append("acceptance = ?")
            params.append(
                json.dumps(store.clean_acceptance(body.acceptance), ensure_ascii=False)
            )
        if body.scope is not None:
            assignments.append("scope = ?")
            params.append(stored_scope)
        if body.execution is not None:
            assignments.append("execution = ?")
            params.append(stored_execution)
        assignments.append("updated_at = ?")
        params.append(time.time())
        params.append(ticket_id)
        conn.execute(
            f"UPDATE tickets SET {', '.join(assignments)} WHERE id = ?",
            params,
        )
        return ticket_detail(
            conn,
            ticket_id,
            require_verification=review_require_verification,
            require_control_verification=require_control,
        )

    @app.post("/internal/triggers", dependencies=[require(TRIGGER_INGEST)])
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
                    event_type=body.event_type,
                    audience=body.audience,
                    source_url=body.source_url,
                    channel_message_id=body.channel_message_id,
                    verified_by=body.verified_by,
                    work_kind=body.work_kind,
                    work_id=body.work_id,
                ),
                router_intake=intake_enabled,
            )
        except triggers.TriggerConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if result.created and result.ticket_id:
            notifier.queue_ticket_reply(result.ticket_id, "ticket.received")
        delivery = await hub.deliver(result.trigger_id)
        if delivery.retryable:
            raise HTTPException(status_code=503, detail="steer_pending")
        return {
            "created": result.created,
            "trigger_id": result.trigger_id,
            "state": delivery.state,
            "reason": delivery.reason,
            "ticket_id": result.ticket_id,
            "direct": delivery.direct,
        }

    @app.get("/internal/admission/policies", dependencies=[require(READ)])
    def get_admission_policies() -> dict:
        return admission.load_policies(conn)

    @app.get("/internal/bindings", dependencies=[require(READ)])
    def list_bindings(thread_id: str = "", limit: int = 200) -> dict:
        sql = (
            "SELECT thread_id, work_kind, work_id, mode, state, created_at, released_at"
            " FROM thread_bindings"
        )
        params: list[object] = []
        if thread_id:
            sql += " WHERE thread_id = ?"
            params.append(thread_id)
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(max(1, min(int(limit), 500)))
        return {"bindings": [dict(row) for row in conn.execute(sql, tuple(params))]}

    @app.post("/internal/bindings")
    def create_binding(body: BindingIn, principal: Principal = binding_permission) -> dict:
        result = store.bind_thread(
            conn,
            body.thread_id,
            body.work_kind,
            body.work_id,
            actor=principal.label,
            demote_conflicts=body.demote,
        )
        if not result["ok"]:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "binding_conflict",
                    "binding": result.get("binding"),
                },
            )
        return {"ok": True, "thread_id": body.thread_id, "work_id": body.work_id}

    @app.delete("/internal/bindings")
    def delete_binding(
        thread_id: str,
        work_kind: str,
        work_id: str,
        principal: Principal = binding_permission,
    ) -> dict:
        if not store.release_thread(
            conn, thread_id, work_kind, work_id, actor=principal.label
        ):
            raise HTTPException(status_code=404, detail="no_active_binding")
        return {"ok": True, "released": True}

    @app.post("/internal/outbox/{row_id}/retry")
    def retry_outbox(row_id: str, _: Principal = connector_manage) -> dict:
        exists = False
        retried = False
        with db.write_connection(conn) as writer, writer:
            writer.execute("BEGIN IMMEDIATE")
            cursor = writer.execute(
                "UPDATE outbox SET state = 'pending', next_attempt_at = 0,"
                " updated_at = ? WHERE id = ? AND state = 'failed'",
                (time.time(), row_id),
            )
            retried = cursor.rowcount == 1
            if not retried:
                exists = (
                    writer.execute(
                        "SELECT 1 FROM outbox WHERE id = ?", (row_id,)
                    ).fetchone()
                    is not None
                )
            writer.execute("COMMIT")
        if not retried:
            if not exists:
                raise HTTPException(status_code=404, detail="no_such_outbox_row")
            raise HTTPException(status_code=409, detail="row_is_not_failed")
        return {"id": row_id, "state": "pending"}

    @app.post("/internal/admission/policies")
    def set_admission_policies(
        body: dict, principal: Principal = ingest_permission
    ) -> dict:
        try:
            return admission.save_policies(conn, body, actor=principal.label)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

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
                item[key] = db.json_list(item[key])
            nodes.append(item)
        return {"nodes": nodes}

    @app.post("/internal/nodes/{node_id}/drain")
    def drain_node(node_id: str, principal: Principal = node_permission) -> dict:
        status = scheduler.set_draining(conn, node_id, True)
        if status is None:
            raise HTTPException(status_code=404, detail="node_not_found")
        db.record_audit(
            conn, principal.label, "node.drain", {"node_id": node_id}
        )
        return {"ok": True, "node_id": node_id, "status": status}

    @app.post("/internal/nodes/{node_id}/resume")
    def resume_node(node_id: str, principal: Principal = node_permission) -> dict:
        status = scheduler.set_draining(conn, node_id, False)
        if status is None:
            raise HTTPException(status_code=404, detail="node_not_found")
        db.record_audit(
            conn, principal.label, "node.resume", {"node_id": node_id}
        )
        return {"ok": True, "node_id": node_id, "status": status}

    @app.post("/internal/tickets/{ticket_id}/cancel")
    async def cancel_ticket(ticket_id: str, principal: Principal = operate) -> dict:
        ticket = store.ticket_ref(conn, ticket_id)
        if ticket is None:
            raise HTTPException(status_code=404, detail="ticket_not_found")
        if await hub.cancel_ticket(ticket_id):
            return {"cancelled": True}
        if str(ticket["status"]) == "staged":
            conflict = store.close_staged_ticket(conn, ticket_id, actor=principal.label)
            if conflict:
                raise HTTPException(status_code=409, detail=conflict)
            return {"cancelled": True, "closed": True}
        raise HTTPException(status_code=409, detail="no_live_dispatch")

    @app.get("/internal/tickets/{ticket_id}/decisions", dependencies=[require(READ)])
    def ticket_decisions(ticket_id: str) -> dict:
        ticket = store.ticket_ref(conn, ticket_id)
        if ticket is None:
            raise HTTPException(status_code=404, detail="ticket not found")
        return {
            "ticket_id": str(ticket["id"]),
            "decisions": store.decisions_for_work(conn, "ticket", str(ticket["id"])),
        }

    @app.get("/internal/inbox", dependencies=[require(READ)])
    def console_inbox() -> dict:
        return inbox.build(conn, limit=console_inbox_limit)

    async def _submit_followup(
        ticket: sqlite3.Row, text: str, client_id: str, actor: str
    ) -> dict:
        """Ingest one console follow-up on the ticket's thread and deliver it.

        The returned payload carries a ``retryable`` flag; each caller decides whether
        a not-yet-deliverable trigger is an HTTP 503 or just a reported state.
        """
        thread = conn.execute(
            "SELECT thread_key, source FROM threads WHERE id = ?",
            (str(ticket["thread_id"]),),
        ).fetchone()
        if thread is None:
            raise HTTPException(status_code=409, detail="thread_missing")
        result = triggers.ingest(
            conn,
            triggers.TriggerIn(
                source="console",
                external_id=f"{ticket['id']}:{client_id}",
                thread_key=str(thread["thread_key"]),
                # Join the ticket's own thread (threads key on source + thread_key),
                # so the follow-up rides the existing binding and worker.
                thread_source=str(thread["source"]),
                title=f"Follow-up on {ticket['code']}",
                actor=actor,
                text=text,
                mentioned=True,
                payload={"via": "console", "ticket_id": str(ticket["id"])},
                # Pin the trigger to this ticket even without a thread binding.
                work_kind="ticket",
                work_id=str(ticket["id"]),
            ),
        )
        if result.created and result.ticket_id:
            notifier.queue_ticket_reply(result.ticket_id, "ticket.received")
        delivery = await hub.deliver(result.trigger_id)
        return {
            "created": result.created,
            "trigger_id": result.trigger_id,
            "state": delivery.state,
            "reason": delivery.reason,
            "ticket_id": result.ticket_id,
            "direct": delivery.direct,
            "retryable": delivery.retryable,
        }

    @app.post("/internal/tickets/{ticket_id}/followup")
    async def ticket_followup(
        ticket_id: str, body: FollowupIn, principal: Principal = operate
    ) -> dict:
        ticket = store.ticket_ref(conn, ticket_id)
        if ticket is None:
            raise HTTPException(status_code=404, detail="ticket not found")
        if str(ticket["status"]) in ("done", "rejected"):
            raise HTTPException(status_code=409, detail="ticket_closed")
        text = body.text.strip()
        client_id = body.client_id.strip()[:64]
        if not text or not client_id:
            raise HTTPException(status_code=422, detail="text_and_client_id_required")
        try:
            payload = await _submit_followup(ticket, text, client_id, principal.label)
        except triggers.TriggerConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if payload.pop("retryable"):
            raise HTTPException(status_code=503, detail="steer_pending")
        return payload

    @app.websocket("/api/agent/channel")
    async def agent_channel(ws: WebSocket) -> None:
        await hub.serve(ws)

    @app.post("/internal/tickets/{ticket_id}/dispatch")
    async def dispatch_ticket(
        ticket_id: str,
        body: DispatchIn | None = None,
        repo_target: str | None = None,
        _: Principal = operate,
    ) -> dict:
        target = (body.repo_target if body is not None else "") or (repo_target or "")
        result = await hub.dispatch_ticket(ticket_id, target)
        if result.get("ok"):
            notifier.ticket_status(ticket_id, "working")
        return result

    @app.post("/internal/tickets/{ticket_id}/review")
    async def review_ticket(
        ticket_id: str, body: ReviewIn, principal: Principal = review_permission
    ) -> dict:
        if body.decision not in ("approve", "reject", "request_changes"):
            raise HTTPException(
                status_code=400,
                detail="decision must be approve, reject or request_changes",
            )
        comment = body.comment.strip()[:4000]
        if body.decision == "request_changes" and not comment:
            raise HTTPException(status_code=422, detail="comment_required")
        decision_id = body.decision_id.strip()[:64]
        conflict = store.apply_review(
            conn,
            ticket_id,
            body.decision,
            require_verification=review_require_verification,
            require_delivery=review_require_delivery or pr_enabled,
            require_pr=pr_enabled,
            require_control_verification=require_control,
            actor=principal.label,
            candidate_id=(
                body.candidate_id.strip() if body.candidate_id is not None else None
            ),
            dispatch_id=body.dispatch_id.strip() if body.dispatch_id is not None else None,
            head_sha=body.head_sha.strip() if body.head_sha is not None else None,
            decision_id=decision_id,
            reason=comment if body.decision == "request_changes" else "",
        )
        if conflict:
            raise HTTPException(status_code=409, detail=conflict)
        if body.decision == "request_changes":
            # First-class change request: the verdict is recorded and the ticket moves to
            # revising; the comment is delivered to the retained worker as a steer, or a
            # new worker is resumed from the current candidate.
            notifier.ticket_status(ticket_id, "revising")
            notifier.queue_ticket_reply(ticket_id, "review.changes_requested")
            followup: dict = {}
            ticket = store.ticket_ref(conn, ticket_id)
            if ticket is not None:
                try:
                    payload = await _submit_followup(
                        ticket,
                        comment,
                        f"review-{decision_id or db.new_id()[:12]}",
                        principal.label,
                    )
                    followup = {
                        key: payload[key]
                        for key in ("trigger_id", "state", "reason", "direct")
                    }
                    if payload.get("retryable"):
                        followup["retryable"] = True
                except HTTPException as exc:
                    followup = {"state": "not_delivered", "reason": str(exc.detail)}
                except (triggers.TriggerConflict, ValueError) as exc:
                    followup = {"state": "not_delivered", "reason": str(exc)}
            return {"ticket_id": ticket_id, "status": "revising", "followup": followup}
        status = "done" if body.decision == "approve" else "rejected"
        notifier.ticket_status(ticket_id, status)
        if body.decision == "approve":
            evidence = store.review_evidence(conn, ticket_id)
            notifier.queue_ticket_reply(
                ticket_id,
                "review.approved",
                verification=str(evidence.get("state") or ""),
            )
        for row in conn.execute(
            "SELECT id FROM workers WHERE ticket_id = ? AND state != 'released'",
            (ticket_id,),
        ).fetchall():
            await hub.release_worker(str(row["id"]), f"review:{body.decision}")
        return {"ticket_id": ticket_id, "status": status}

    @app.post("/internal/tickets/{ticket_id}/followups/{trigger_id}/verdict")
    def followup_verdict(
        ticket_id: str,
        trigger_id: str,
        body: FollowupVerdictIn,
        principal: Principal = review_permission,
    ) -> dict:
        error, decision = store.record_followup_verdict(
            conn,
            ticket_id,
            trigger_id,
            body.decision,
            actor=principal.label,
            note=body.note,
        )
        if error == "bad_decision":
            raise HTTPException(
                status_code=400, detail="decision must be accepted or rejected"
            )
        if error == "not_found":
            raise HTTPException(status_code=404, detail="followup_not_found")
        if error == "not_applied":
            raise HTTPException(status_code=409, detail="followup_not_applied")
        return {
            "ticket_id": ticket_id,
            "trigger_id": trigger_id,
            "decision": str((decision or {}).get("decision") or body.decision),
        }

    @app.post("/internal/worker/turn")
    def upload_turn(body: TurnIn, node_id: str = node_only) -> dict:
        worker = conn.execute(
            "SELECT node_id, ticket_id FROM workers WHERE id = ?", (body.worker_id,)
        ).fetchone()
        if (
            worker is None
            or str(worker["node_id"]) != node_id
            or str(worker["ticket_id"] or "") != body.ticket_id
        ):
            raise HTTPException(status_code=403, detail="worker_not_owned")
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
    "DispatchIn",
    "FollowupVerdictIn",
    "InternalTriggerIn",
    "LLMCallIn",
    "ReviewIn",
    "RouterChatIn",
    "TurnIn",
    "create_app",
]
