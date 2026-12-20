"""Worker execution boundary for the Super Agent core.

The core owns work state and decisions; a driver owns the actual coding-agent process in
its workspace. Drivers receive plain snapshots and call back into the core with
``worker_report`` (concerns/proposals/plans) and ``worker_submit`` (a reviewable
submission). The interface is intentionally small so a fake driver can exercise the
whole loop offline and a container or remote backend can implement the same four methods.
"""

from __future__ import annotations

from typing import Protocol

from skein.agent.models import ReportSnapshot, SessionSnapshot, WorkSnapshot


class WorkerUnavailable(RuntimeError):
    """No worker driver is configured on this control plane."""


class WorkerDriver(Protocol):
    async def start(self, session: SessionSnapshot, work: WorkSnapshot) -> None: ...

    async def resume(
        self,
        session: SessionSnapshot,
        work: WorkSnapshot,
        report: ReportSnapshot,
        decision: str,
        note: str,
    ) -> None: ...

    async def steer(
        self, session: SessionSnapshot, work: WorkSnapshot, text: str
    ) -> None: ...

    async def release(
        self, session: SessionSnapshot, work: WorkSnapshot, reason: str
    ) -> None: ...


__all__ = ["WorkerDriver", "WorkerUnavailable"]
