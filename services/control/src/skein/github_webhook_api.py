"""Signed GitHub webhook ingress."""

from __future__ import annotations

import json
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from skein import db, github_webhook, store, triggers
from skein.pr_review import record_webhook_pull_request
from skein.ratelimit import RateLimiter


def install_github_webhook(
    app: FastAPI,
    conn: Any,
    *,
    hub: Any,
    notifier: Any,
    secret: str,
    bot_login: str,
    trusted_associations: tuple[str, ...],
    rate_limit: int,
    github_repos: dict[str, Any] | None,
    pr_review_enabled: bool,
    router_intake: bool,
) -> None:
    # Signed GitHub ingress (WP-2). No secret configured: the route does not exist.
    if not secret:
        return
    allowed_repos = {
        slug
        for slug in (
            str(getattr(target, "slug", target) or "").strip().lower()
            for target in (github_repos or {}).values()
        )
        if slug
    }
    webhook_limiter = (
        RateLimiter(rate_limit, 60)
        if rate_limit > 0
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
            secret,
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
            bot_login=bot_login,
            trusted_associations=trusted_associations,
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
                router_intake=router_intake,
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
            with db.write_transaction(conn) as writer:
                store.upsert_thread_link(
                    writer,
                    thread_id=str(row["thread_id"]),
                    source="github",
                    repo=normalized.repo,
                    kind=normalized.kind,
                    number=normalized.number,
                    url=normalized.url,
                    audience=normalized.audience,
                    now=now,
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
