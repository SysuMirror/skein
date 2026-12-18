"""Public API for connectors: ``/api/v1``.

A connector has its own key. It may submit a trigger (idempotently), read the tickets its
source produced, and — when the deployment enables it — report model-call traces. It cannot
dispatch, review, cancel, read another source's tickets, or call the internal API.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AliasChoices, Field, field_validator

from skein import llm_trace, store, triggers
from skein.access import (
    API_TICKET_READ,
    API_TRACE_WRITE,
    API_TRIGGER_CREATE,
)
from skein.connectors import Connector, ConnectorStore
from skein.ratelimit import RateLimiter
from skein.schemas import StrictModel

PREFIX = "/api/v1"
DEFAULT_LIST_LIMIT = 50
MAX_LIST_LIMIT = 200
DEFAULT_RATE_LIMIT = 60

_SLUG = re.compile(r"[a-z0-9][a-z0-9_.:-]{0,63}")


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}


def bearer(request: Request) -> str:
    value = request.headers.get("authorization") or ""
    scheme, _, credential = value.strip().partition(" ")
    return credential.strip() if scheme.lower() == "bearer" else ""


def rate_headers(limit: int, retry_after: float) -> dict[str, str]:
    return {
        "Retry-After": str(int(retry_after) + 1),
        "X-RateLimit-Limit": str(limit),
        "X-RateLimit-Remaining": "0",
        "X-RateLimit-Reset": str(int(time.time() + retry_after) + 1),
    }


class TriggerCreateIn(StrictModel):
    title: str = Field(default="", max_length=200)
    # The trigger body is ``text`` everywhere in Skein; ``description`` stays accepted as
    # an alias for existing connectors. Unknown fields are rejected with 422.
    text: str = Field(
        default="",
        max_length=20_000,
        validation_alias=AliasChoices("text", "description"),
    )
    source: str = Field(min_length=1, max_length=64)
    external_id: str = Field(min_length=1, max_length=256)
    thread_key: str = Field(default="", max_length=256)
    # ``requester`` is the person in the source system; ``actor`` is accepted as an alias.
    requester: str = Field(
        default="",
        max_length=128,
        validation_alias=AliasChoices("requester", "actor"),
    )
    mentioned: bool = False
    severity: Literal["low", "normal", "high", "critical"] = "normal"
    category: str = Field(default="", max_length=32)
    labels: list[str] = Field(default_factory=list, max_length=20)
    links: list[str] = Field(default_factory=list, max_length=10)
    event_type: str = Field(default="", max_length=64)
    audience: Literal["", "public", "private"] = ""
    source_url: str = Field(default="", max_length=512)
    channel_message_id: str = Field(default="", max_length=128)

    @field_validator("source")
    @classmethod
    def _source(cls, value: str) -> str:
        slug = value.strip().lower()
        if _SLUG.fullmatch(slug) is None:
            raise ValueError(
                "lowercase letters, digits and _ . : - only; must start with a letter or digit"
            )
        if slug == "github":
            raise ValueError(
                "source 'github' is reserved for the signed webhook; use the internal API"
                " for testing or compensation"
            )
        return slug

    @field_validator("category")
    @classmethod
    def _category(cls, value: str) -> str:
        slug = value.strip().lower()
        if slug and _SLUG.fullmatch(slug) is None:
            raise ValueError("lowercase letters, digits and _ . : - only")
        return slug

    @field_validator("labels")
    @classmethod
    def _labels(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for value in values:
            item = value.strip()[:64]
            if item and item not in cleaned:
                cleaned.append(item)
        return cleaned

    @field_validator("links")
    @classmethod
    def _links(cls, values: list[str]) -> list[str]:
        for value in values:
            if not value.startswith(("http://", "https://")) or len(value) > 2048:
                raise ValueError("links must be http(s) URLs of at most 2048 characters")
        return values


class TraceIn(StrictModel):
    session_id: str = Field(default="", max_length=128)
    source: str = Field(default="", max_length=32)
    model: str = Field(default="", max_length=128)
    prompt: str = Field(default="", max_length=16_000)
    response: str = Field(default="", max_length=16_000)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    latency_ms: int = Field(default=0, ge=0)
    status: str = Field(default="ok", max_length=16)
    error: str = Field(default="", max_length=16_000)


def _ticket_view(row: sqlite3.Row, public_url: str) -> dict:
    return {
        "id": row["id"],
        "code": row["code"],
        "title": row["title"],
        "status": row["status"],
        "public_status": row["public_status"],
        "source": row["source"],
        "external_id": row["external_id"],
        "requester": row["requester"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "url": f"{public_url}/console/#/tickets/{row['id']}" if public_url else "",
    }


def install(
    app: FastAPI,
    conn: sqlite3.Connection,
    connectors: ConnectorStore,
    hub: Any,
    *,
    rate_limit: int = DEFAULT_RATE_LIMIT,
    trace_enabled: bool = False,
    public_url: str = "",
    router_intake: bool = False,
) -> None:
    limiter = RateLimiter(rate_limit, 60)
    trace_limiter = RateLimiter(600, 60)

    async def authenticate(request: Request) -> Connector:
        presented = bearer(request)
        connector = connectors.authenticate(presented)
        if connector is None:
            raise ApiError(401, "invalid_key", "missing, unknown or revoked connector key")
        digest = hashlib.sha256(presented.encode()).hexdigest()[:24]
        allowed, retry_after = limiter.hit(digest)
        if not allowed:
            raise ApiError(
                429,
                "rate_limited",
                "over the per-connector limit",
                headers=rate_headers(rate_limit, retry_after),
            )
        return connector

    router = APIRouter(prefix=PREFIX)

    @router.post("/triggers", status_code=201)
    async def create_trigger(
        body: TriggerCreateIn, connector: Connector = Depends(authenticate)
    ) -> JSONResponse:
        if connector.source != "*" and body.source != connector.source:
            raise ApiError(
                403,
                "source_mismatch",
                f"this connector may only submit source {connector.source!r}",
            )
        text = body.text.strip() or body.title.strip()
        if not text:
            raise ApiError(422, "empty_trigger", "title or text is required")
        payload = {
            "title": body.title,
            "severity": body.severity,
            "category": body.category,
            "labels": body.labels,
            "links": body.links,
            "connector": connector.name,
        }
        try:
            result = triggers.ingest(
                conn,
                triggers.TriggerIn(
                    source=body.source,
                    external_id=body.external_id,
                    connector_id=connector.id,
                    thread_key=body.thread_key,
                    title=body.title,
                    actor=body.requester,
                    text=text,
                    mentioned=body.mentioned,
                    payload=payload,
                    event_type=body.event_type,
                    audience=body.audience,
                    source_url=body.source_url,
                    channel_message_id=body.channel_message_id,
                ),
                router_intake=router_intake,
            )
        except triggers.TriggerConflict as exc:
            raise ApiError(409, "trigger_conflict", str(exc)) from exc
        except ValueError as exc:
            raise ApiError(422, "invalid_trigger", str(exc)) from exc

        delivery = await hub.deliver(result.trigger_id)
        if delivery.retryable:
            raise ApiError(
                503,
                "steer_pending",
                "follow-up recorded for delivery; retry with the same external_id",
            )
        ticket = (
            conn.execute("SELECT * FROM tickets WHERE id = ?", (result.ticket_id,)).fetchone()
            if result.ticket_id
            else None
        )
        body_out = {
            "created": result.created,
            "trigger": {
                "id": result.trigger_id,
                "state": delivery.state,
                "reason": delivery.reason,
            },
            "direct": delivery.direct,
            "ticket": _ticket_view(ticket, public_url) if ticket else None,
        }
        return JSONResponse(status_code=201 if result.created else 200, content=body_out)

    @router.get("/tickets")
    def list_tickets(
        connector: Connector = Depends(authenticate),
        status: str | None = None,
        limit: int = DEFAULT_LIST_LIMIT,
    ) -> dict:
        size = max(1, min(int(limit), MAX_LIST_LIMIT))
        if connector.source == "*":
            # An operator-issued multi-source connector sees the tickets it created
            # across sources; a source-scoped connector still sees only its own.
            sql = "SELECT * FROM tickets WHERE 1 = 1"
            params: list[object] = []
        else:
            sql = "SELECT * FROM tickets WHERE source = ?"
            params = [connector.source]
        if status:
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY updated_at DESC LIMIT ?"
        params.append(size)
        rows = conn.execute(sql, tuple(params)).fetchall()
        return {"tickets": [_ticket_view(row, public_url) for row in rows]}

    @router.get("/tickets/{ref}")
    def get_ticket(ref: str, connector: Connector = Depends(authenticate)) -> dict:
        row = store.ticket_ref(conn, ref)
        if row is None or (connector.source != "*" and row["source"] != connector.source):
            raise ApiError(404, "not_found", "no such ticket")
        return {"ticket": _ticket_view(row, public_url)}

    @router.get("/me")
    def me(connector: Connector = Depends(authenticate)) -> dict:
        scopes = [API_TRIGGER_CREATE, API_TICKET_READ]
        if trace_enabled:
            scopes.append(API_TRACE_WRITE)
        return {
            "connector": {
                "id": connector.id,
                "name": connector.name,
                "purpose": connector.purpose,
                "source": connector.source,
                "callback_url": connector.callback_url,
            },
            "scopes": scopes,
        }

    @router.post("/llm/calls")
    def record_llm_call(
        body: TraceIn, connector: Connector = Depends(authenticate)
    ) -> dict:
        if not trace_enabled:
            raise ApiError(404, "not_found", "trace ingestion is disabled")
        allowed, retry_after = trace_limiter.hit(connector.id)
        if not allowed:
            raise ApiError(
                429,
                "rate_limited",
                "over the trace limit",
                headers=rate_headers(600, retry_after),
            )
        call_id = llm_trace.record(
            conn, **body.model_dump(), actor=f"connector:{connector.name}"
        )
        return {"ok": True, "id": call_id}

    app.include_router(router)

    @app.exception_handler(ApiError)
    async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content={"detail": {"code": exc.code, "message": exc.message}},
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"detail": {"code": "invalid_request", "message": "invalid request body"}},
        )
