"""Remote daemon WorkerDriver (Phase 4).

The control plane owns all state; a small stateless daemon on the worker's own machine
executes the WorkItemDriver commands in its local environment and returns the callbacks it
recorded (worker_report / worker_submit). The daemon holds its local worktrees and nothing
else; the only credential sent is the per-node token, never the control-plane token or the
model gateway key. If the daemon is unreachable the run fails upward as a worker failure
instead of blocking the Router.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import httpx

from skein.agent.models import ReportSnapshot, SessionSnapshot, WorkSnapshot
from skein.agent.worker import WorkerUnavailable

Snapshot = SessionSnapshot | WorkSnapshot | ReportSnapshot


def snapshot_to_dict(snapshot: Snapshot) -> dict[str, Any]:
    data = asdict(snapshot)
    if isinstance(snapshot, WorkSnapshot):
        data["session_memory"] = list(snapshot.session_memory)
        data["corrections"] = list(snapshot.corrections)
    return data


def snapshot_from_dict(kind: str, data: dict[str, Any]) -> Snapshot:
    payload = dict(data or {})
    if kind == "work":
        memory = payload.get("session_memory") or []
        if not isinstance(memory, list):
            memory = []
        payload["session_memory"] = tuple(str(item) for item in memory)
        return WorkSnapshot(
            id=str(payload.get("id") or ""),
            code=str(payload.get("code") or ""),
            session_id=str(payload.get("session_id") or ""),
            thread_id=str(payload.get("thread_id") or ""),
            title=str(payload.get("title") or ""),
            summary=str(payload.get("summary") or ""),
            status=str(payload.get("status") or ""),
            acceptance=[str(x) for x in payload.get("acceptance") or []],
            scope=dict(payload.get("scope") or {}),
            plan_first=bool(payload.get("plan_first")),
            origin_event_id=str(payload.get("origin_event_id") or ""),
            session_memory=payload["session_memory"],
            corrections=tuple(str(v) for v in payload.get("corrections") or []),
            architecture=dict(payload.get("architecture") or {}),
            runtime_note=str(payload.get("runtime_note") or ""),
            project=str(payload.get("project") or ""),
            repository=str(payload.get("repository") or ""),
        )
    if kind == "report":
        return ReportSnapshot(
            id=str(payload.get("id") or ""),
            work_id=str(payload.get("work_id") or ""),
            work_code=str(payload.get("work_code") or ""),
            session_id=str(payload.get("session_id") or ""),
            kind=str(payload.get("kind") or ""),
            summary=str(payload.get("summary") or ""),
            proposal=dict(payload.get("proposal") or {}),
            status=str(payload.get("status") or "open"),
        )
    return SessionSnapshot(
        id=str(payload.get("id") or ""),
        work_id=str(payload.get("work_id") or ""),
        status=str(payload.get("status") or ""),
        branch=str(payload.get("branch") or ""),
        head_sha=str(payload.get("head_sha") or ""),
        summary=str(payload.get("summary") or ""),
    )


class RemoteDaemonWorkerDriver:
    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        timeout_s: float = 900.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not str(base_url or "").strip():
            raise ValueError("daemon url is required")
        if not str(token or "").strip():
            raise ValueError("daemon token is required")
        self.base_url = str(base_url).strip().rstrip("/")
        self.token = str(token).strip()
        self.timeout_s = max(1.0, float(timeout_s))
        self.transport = transport
        self.core: Any = None

    def bind(self, core: Any) -> None:
        self.core = core

    async def _call(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.token}"}
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url,
                headers=headers,
                timeout=httpx.Timeout(self.timeout_s),
                transport=self.transport,
            ) as client:
                response = await client.post(path, json=payload)
        except httpx.TimeoutException as exc:
            raise WorkerUnavailable("daemon_timeout") from exc
        except httpx.HTTPError as exc:
            raise WorkerUnavailable("daemon_unreachable") from exc
        if response.status_code in (401, 403):
            raise WorkerUnavailable("daemon_auth_failed")
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail")
            except Exception:  # noqa: BLE001
                detail = response.text[:300]
            raise RuntimeError(f"daemon error {response.status_code}: {detail}")
        try:
            data = response.json()
        except ValueError as exc:
            raise RuntimeError("daemon returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise RuntimeError("daemon returned an invalid response")  # noqa: TRY004
        return data

    async def _replay(self, events: list[dict[str, Any]]) -> None:
        if self.core is None:
            raise RuntimeError("remote daemon driver is not bound to a core")
        for event in events or []:
            kind = str(event.get("type") or "")
            args = dict(event.get("args") or {})
            session_id = str(args.pop("session_id", "") or "")
            if kind == "report":
                await self.core.worker_report(
                    session_id,
                    kind=str(args.get("kind") or ""),
                    summary=str(args.get("summary") or ""),
                    proposal=args.get("proposal") or {},
                )
            elif kind == "submission":
                await self.core.worker_submit(
                    session_id,
                    branch=str(args.get("branch") or ""),
                    head_sha=str(args.get("head_sha") or ""),
                    base_sha=str(args.get("base_sha") or ""),
                    changed_files=list(args.get("changed_files") or []),
                    verification=dict(args.get("verification") or {}),
                    architecture=dict(args.get("architecture") or {}),
                    summary=str(args.get("summary") or ""),
                )

    async def start(self, session: SessionSnapshot, work: WorkSnapshot) -> None:
        data = await self._call(
            "/v1/start",
            {"session": snapshot_to_dict(session), "work": snapshot_to_dict(work)},
        )
        await self._replay(list(data.get("events") or []))

    async def resume(
        self,
        session: SessionSnapshot,
        work: WorkSnapshot,
        report: ReportSnapshot,
        decision: str,
        note: str,
    ) -> None:
        data = await self._call(
            "/v1/resume",
            {
                "session": snapshot_to_dict(session),
                "work": snapshot_to_dict(work),
                "report": snapshot_to_dict(report),
                "decision": decision,
                "note": note,
            },
        )
        await self._replay(list(data.get("events") or []))

    async def steer(self, session: SessionSnapshot, work: WorkSnapshot, text: str) -> None:
        data = await self._call(
            "/v1/steer",
            {
                "session": snapshot_to_dict(session),
                "work": snapshot_to_dict(work),
                "text": text,
            },
        )
        await self._replay(list(data.get("events") or []))

    async def verify(self, session: SessionSnapshot, work: WorkSnapshot) -> dict[str, Any]:
        data = await self._call(
            "/v1/verify",
            {"session": snapshot_to_dict(session), "work": snapshot_to_dict(work)},
        )
        result = data.get("result")
        if not isinstance(result, dict):
            raise RuntimeError("daemon verify returned no result")  # noqa: TRY004
        return result

    async def release(self, session: SessionSnapshot, work: WorkSnapshot, reason: str) -> None:
        await self._call(
            "/v1/release",
            {
                "session": snapshot_to_dict(session),
                "work": snapshot_to_dict(work),
                "reason": reason,
            },
        )


__all__ = [
    "RemoteDaemonWorkerDriver",
    "Snapshot",
    "snapshot_from_dict",
    "snapshot_to_dict",
]
