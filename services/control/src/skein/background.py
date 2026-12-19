"""Background task supervision for the control-plane HTTP app.

Long-lived loops and fire-and-forget tasks are owned by one supervisor so shutdown
cancels and awaits them, and unexpected failures are logged instead of disappearing.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

log = logging.getLogger("skein.background")


class TaskSupervisor:
    def __init__(self, name: str = "skein-control") -> None:
        self._name = name
        self.tasks: list[asyncio.Task[Any]] = []

    def spawn(self, coro: Coroutine[Any, Any, Any], *, name: str = "") -> asyncio.Task[Any]:
        task = asyncio.create_task(coro, name=f"{self._name}:{name}" if name else None)
        self.tasks.append(task)
        task.add_done_callback(self._on_done)
        return task

    def _on_done(self, task: asyncio.Task[Any]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            log.error(
                "background task %s failed",
                task.get_name(),
                exc_info=(type(exc), exc, exc.__traceback__),
            )

    async def shutdown(self, timeout: float = 5.0) -> None:
        running = [task for task in self.tasks if not task.done()]
        for task in running:
            task.cancel()
        if not running:
            return
        _, pending = await asyncio.wait(running, timeout=timeout)
        for task in pending:
            log.warning("background task %s did not stop within %.1fs", task.get_name(), timeout)
