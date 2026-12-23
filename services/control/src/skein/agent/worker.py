"""Worker execution boundary for the Super Agent core.

The core owns work state, scheduling, the per-session inbox and every decision; a driver owns
the actual coding-agent process in its workspace. Drivers receive plain snapshots and call back
with ``worker_report`` and ``worker_submit``; they never write the database.
"""

from __future__ import annotations

from typing import Protocol

from skein.agent.models import ReportSnapshot, SessionSnapshot, WorkSnapshot


class WorkerUnavailable(RuntimeError):
    """No worker driver is configured on this control plane."""


class WorkerVerifyUnsupported(RuntimeError):
    """The configured worker driver cannot re-run verification."""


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

    async def steer(self, session: SessionSnapshot, work: WorkSnapshot, text: str) -> None: ...

    async def release(self, session: SessionSnapshot, work: WorkSnapshot, reason: str) -> None: ...

    async def verify(self, session: SessionSnapshot, work: WorkSnapshot) -> dict: ...


__all__ = ["WorkerDriver", "WorkerUnavailable", "WorkerVerifyUnsupported"]
