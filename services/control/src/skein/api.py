"""Control-plane HTTP surface: health, metrics, session, the Super Agent core and console.

Every route declares its permission with ``require(...)``; the matrix lives in
``skein.access``. The Super Agent core (``skein.agent``) owns all state; this module mounts
its router under ``/internal/agent`` and runs its loops in the app lifespan.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from skein import __version__, access, architecture, logbuf, metrics
from skein.agent import SuperAgent
from skein.agent.api import create_agent_router
from skein.auth import Authenticator, AuthUnavailable, Principal
from skein.auth_middleware import AuthMiddleware
from skein.background import TaskSupervisor
from skein.middlewares import BodyLimit, SameSiteOnly
from skein.project_hub import Hub


def create_app(
    agent: SuperAgent,
    *,
    token: str = "",
    authenticator: Authenticator | None = None,
    body_limit: int = 256 * 1024,
    docs: bool = False,
    console_dir: str | None = None,
    projects: dict[str, tuple[str, SuperAgent]] | None = None,
    hub: Hub | None = None,
    build_agent: Any = None,
) -> FastAPI:
    app = FastAPI(
        title="skein-control",
        version=__version__,
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.agent = agent
    projects = projects or {}
    instances = [agent, *(other for _, other in projects.values() if other is not agent)]
    catalog = [
        {"id": key, "title": title, "default": other is agent}
        for key, (title, other) in projects.items()
    ]
    owners = {p["id"]: p["owner"] for p in hub.all() if p["runtime"] == p["id"]} if hub else {}
    app.state.authenticator = authenticator
    supervisor = TaskSupervisor("skein-control")
    app.state.background_tasks = supervisor.tasks

    def require(*permissions: str, project: str = "") -> Any:
        async def dependency(request: Request) -> Principal:
            principal = getattr(request.state, "principal", None)
            if principal is None:
                raise HTTPException(status_code=401, detail="sign_in_required")
            if not all(principal.allows(permission) for permission in permissions):
                human_only = principal.is_machine and any(
                    permission in access.HUMAN_ONLY for permission in permissions
                )
                detail = "sign_in_required" if human_only else "forbidden"
                raise HTTPException(status_code=403, detail=detail)
            if project in owners and not access.project_visible(principal, owners[project]):
                raise HTTPException(status_code=403, detail="forbidden")
            return principal

        return Depends(dependency)

    def provider_fields() -> dict:
        return {
            "provider": getattr(authenticator, "name", ""),
            "login_url": getattr(authenticator, "login_url", ""),
            "logout_url": getattr(authenticator, "logout_url", ""),
        }

    def session_payload(principal: Principal) -> dict:
        return {
            **provider_fields(),
            "user": principal.as_dict(),
            "permissions": principal.permissions(),
            **({"projects": [
                row for row in catalog if row["id"] not in owners
                or access.project_visible(principal, owners[row["id"]])
            ]} if catalog else {}),
            **({"project_hub": True} if hub and principal.allows(access.PROJECT_MANAGE) else {}),
        }

    @app.get("/health/live")
    def live() -> dict:
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready() -> dict:
        agent.store.pending_event_count()
        return {"status": "ready"}

    @app.get("/metrics")
    def prometheus() -> PlainTextResponse:
        return PlainTextResponse(
            metrics.render(agent.store.metrics()), media_type="text/plain; version=0.0.4"
        )

    @app.get("/api/session")
    async def session_probe(request: Request) -> dict:
        principal = getattr(request.state, "principal", None)
        if principal is None:
            return provider_fields()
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
        )
    app.add_middleware(
        AuthMiddleware,
        authenticator=authenticator,
        machine_token=token,
    )
    app.add_middleware(BodyLimit, limit=body_limit, under="/internal/")

    async def start_agent(agent: SuperAgent) -> None:
        await agent.recover()
        supervisor.spawn(agent.run_forever(), name="agent-loop")
        if getattr(agent, "delivery", None):
            supervisor.spawn(agent.delivery.run_reaper(), name="preview-cleanup")
        if getattr(agent, "pulse_interval_s", 0) > 0:
            supervisor.spawn(agent.run_pulse(), name="pulse")
        run_watchdog = getattr(agent, "run_watchdog_forever", None)
        if getattr(agent, "watchdog", "off") == "on" and callable(run_watchdog):
            supervisor.spawn(run_watchdog(), name="watchdog")

    async def shutdown() -> None:
        await supervisor.shutdown()
        close = getattr(authenticator, "aclose", None)
        if callable(close):
            await close()
        for instance in instances:
            await instance.aclose()
        if hub:
            await hub.aclose()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            for instance in instances:
                await start_agent(instance)
            yield
        finally:
            await shutdown()

    app.router.lifespan_context = lifespan

    app.include_router(create_agent_router(agent, require))

    def mount_project(key, instance):
        def scoped(*permissions):
            return require(*permissions, project=key)

        app.include_router(create_agent_router(instance, scoped, prefix=f"/internal/projects/{key}/agent"))

    for key, (_, instance) in projects.items():
        mount_project(key, instance)

    async def activate(key, profile, owner):
        instance = build_agent(profile.config)
        instance.delivery.preview_handler = profile.handler
        instance.architecture_provider = architecture.make_provider(
            repo=profile.config.agent_repo,
            resolver=(lambda: hub.architecture_context(key)) if hub else None,
        )
        instance.workspace = {
            "project": profile.title,
            "repository": str(profile.config.agent_repo or ""),
        }
        if hub:
            instance.worker_note_provider = lambda key=key: hub.worker_logs_note(key)
        await start_agent(instance)
        owners[key] = owner
        instances.append(instance)
        projects[key] = (profile.title, instance)
        mount_project(key, instance)
        catalog.append({"id": key, "title": profile.title, "default": False})

    if hub:
        app.include_router(hub.routes(require, agent, projects, activate))

    @app.get("/internal/logs", dependencies=[require(access.READ)])
    def internal_logs(limit: int = 200, level: str = "", component: str = "") -> dict:
        return {
            "records": logbuf.recent(
                limit=min(max(0, limit), 1000),
                level=level or None,
                component=component or None,
            )
        }

    if console_dir:
        console_root = Path(console_dir)
    else:
        source_root = Path(__file__).resolve().parents[3] / "console"
        packaged_root = Path(__file__).resolve().parent / "console_dist"
        console_root = source_root if (source_root / "dist").is_dir() or not packaged_root.is_dir() else packaged_root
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


__all__ = ["create_app"]
