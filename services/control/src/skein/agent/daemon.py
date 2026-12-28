"""Stateless edge daemon for the remote WorkerDriver (``python -m skein.agent.daemon``).

It runs the local worktree driver against a repository on this machine and exposes it over
a small HTTP API protected by the per-node token. It stores no Router state, database,
conversation or memory: each request carries snapshots and the daemon answers with the
callbacks the driver recorded. Control-plane and model credentials are never accepted here.
"""

from __future__ import annotations

import argparse
import hmac
import json
import math
import sys
from collections.abc import Callable
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from skein.agent.local_driver import LocalWorktreeWorkerDriver
from skein.agent.remote_daemon_driver import snapshot_from_dict
from skein.config import parse_verify_rules


class RunBody(BaseModel):
    model_config = ConfigDict(extra="allow")

    session: dict[str, Any]
    work: dict[str, Any]


class ResumeBody(RunBody):
    report: dict[str, Any]
    decision: str = Field(max_length=64)
    note: str = Field(default="", max_length=8000)


class SteerBody(RunBody):
    text: str = Field(max_length=16000)


class ReleaseBody(RunBody):
    reason: str = Field(default="", max_length=500)


class _Recorder:
    """Stands in for the core during one daemon request and records its callbacks."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def worker_report(
        self,
        session_id: str,
        *,
        kind: str,
        summary: str,
        proposal: dict[str, Any] | None = None,
    ) -> None:
        self.events.append(
            {
                "type": "report",
                "args": {
                    "session_id": str(session_id),
                    "kind": kind,
                    "summary": summary,
                    "proposal": proposal or {},
                },
            }
        )

    async def worker_submit(
        self,
        session_id: str,
        *,
        branch: str,
        head_sha: str,
        base_sha: str = "",
        changed_files: list[str] | None = None,
        verification: dict[str, Any] | None = None,
        architecture: dict[str, Any] | None = None,
        summary: str = "",
    ) -> None:
        self.events.append(
            {
                "type": "submission",
                "args": {
                    "session_id": str(session_id),
                    "branch": branch,
                    "head_sha": head_sha,
                    "base_sha": base_sha,
                    "changed_files": list(changed_files or []),
                    "verification": dict(verification or {}),
                    "architecture": dict(architecture or {}),
                    "summary": summary,
                },
            }
        )


def _parse_session_work(payload: dict[str, Any]):
    try:
        session = snapshot_from_dict("session", payload["session"])
        work = snapshot_from_dict("work", payload["work"])
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"invalid snapshots: {exc}") from exc
    return session, work


def _parse_report(payload: dict[str, Any]):
    try:
        return snapshot_from_dict("report", payload["report"])
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"invalid report: {exc}") from exc


def create_daemon_app(
    driver_factory: Callable[[], LocalWorktreeWorkerDriver],
    *,
    token: str,
) -> FastAPI:
    if not str(token or "").strip():
        raise ValueError("daemon token is required")
    expected = f"Bearer {str(token).strip()}"
    app = FastAPI(title="Skein Worker Daemon", docs_url=None, redoc_url=None)

    def authorize(authorization: str = Header(default="")) -> None:
        # Node-identity check only; this service holds no human roles or permissions.
        if not authorization or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="unauthorized")

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True}

    async def _run_with(driver: LocalWorktreeWorkerDriver, recorder: _Recorder, action):
        driver.bind(recorder)
        try:
            return await action()
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}") from exc

    @app.post("/v1/start", dependencies=[Depends(authorize)])
    async def start(body: RunBody) -> dict[str, Any]:
        session, work = _parse_session_work(body.model_dump())
        driver = driver_factory()
        recorder = _Recorder()
        await _run_with(driver, recorder, lambda: driver.start(session, work))
        return {"ok": True, "events": recorder.events}

    @app.post("/v1/resume", dependencies=[Depends(authorize)])
    async def resume(body: ResumeBody) -> dict[str, Any]:
        session, work = _parse_session_work(body.model_dump())
        report = _parse_report(body.model_dump())
        driver = driver_factory()
        recorder = _Recorder()
        await _run_with(
            driver,
            recorder,
            lambda: driver.resume(session, work, report, body.decision, body.note),
        )
        return {"ok": True, "events": recorder.events}

    @app.post("/v1/steer", dependencies=[Depends(authorize)])
    async def steer(body: SteerBody) -> dict[str, Any]:
        session, work = _parse_session_work(body.model_dump())
        driver = driver_factory()
        recorder = _Recorder()
        await _run_with(driver, recorder, lambda: driver.steer(session, work, body.text))
        return {"ok": True, "events": recorder.events}

    @app.post("/v1/verify", dependencies=[Depends(authorize)])
    async def verify(body: RunBody) -> dict[str, Any]:
        session, work = _parse_session_work(body.model_dump())
        driver = driver_factory()
        recorder = _Recorder()
        result = await _run_with(
            driver, recorder, lambda: driver.verify(session, work)
        )
        return {"ok": True, "result": result}

    @app.post("/v1/release", dependencies=[Depends(authorize)])
    async def release(body: ReleaseBody) -> dict[str, Any]:
        session, work = _parse_session_work(body.model_dump())
        driver = driver_factory()
        recorder = _Recorder()
        await _run_with(driver, recorder, lambda: driver.release(session, work, body.reason))
        return {"ok": True}

    return app


def build_driver_factory(
    *,
    repo: str,
    worktrees: str,
    agent_command: list[str],
    verify_command: str = "",
    verify_rules: dict[str, dict] | None = None,
    stall_timeout_s: float = 0.0,
    pass_through: tuple[str, ...] = (),
    agent_timeout_s: float = 900.0,
    verify_timeout_s: float = 300.0,
) -> Callable[[], LocalWorktreeWorkerDriver]:
    def factory() -> LocalWorktreeWorkerDriver:
        return LocalWorktreeWorkerDriver(
            repo_path=repo,
            worktree_root=worktrees,
            agent_command=agent_command,
            verify_command=verify_command,
            verify_rules=verify_rules,
            stall_timeout_s=stall_timeout_s,
            pass_through=pass_through,
            agent_timeout_s=agent_timeout_s,
            verify_timeout_s=verify_timeout_s,
        )

    return factory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m skein.agent.daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7901)
    parser.add_argument("--token", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--worktrees", required=True)
    parser.add_argument("--agent-command", required=True, help="JSON array of strings")
    parser.add_argument("--verify", default="")
    parser.add_argument("--verify-rules", default="{}")
    parser.add_argument("--stall-timeout", type=float, default=0.0)
    parser.add_argument("--agent-env", default="", help="comma-separated pass-through env names")
    parser.add_argument("--agent-timeout", type=float, default=900.0)
    parser.add_argument("--verify-timeout", type=float, default=300.0)
    args = parser.parse_args(argv)
    try:
        command = json.loads(args.agent_command)
    except json.JSONDecodeError:
        command = None
    if not (
        isinstance(command, list)
        and command
        and all(isinstance(part, str) and part.strip() for part in command)
    ):
        print("--agent-command must be a JSON array of non-empty strings", file=sys.stderr)
        return 2
    try:
        rules = parse_verify_rules(args.verify_rules)
    except ValueError as exc:
        parser.error(str(exc))
    if not math.isfinite(args.stall_timeout) or not 0 <= args.stall_timeout < args.agent_timeout:
        parser.error("--stall-timeout must be zero or below --agent-timeout")
    factory = build_driver_factory(
        repo=args.repo,
        worktrees=args.worktrees,
        agent_command=list(command),
        verify_command=args.verify,
        verify_rules=rules,
        stall_timeout_s=args.stall_timeout,
        pass_through=tuple(item.strip() for item in args.agent_env.split(",") if item.strip()),
        agent_timeout_s=args.agent_timeout,
        verify_timeout_s=args.verify_timeout,
    )
    app = create_daemon_app(factory, token=args.token)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


__all__ = ["build_driver_factory", "create_daemon_app", "main"]

if __name__ == "__main__":  # pragma: no cover - CLI entry
    raise SystemExit(main())
