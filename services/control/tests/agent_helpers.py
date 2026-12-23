"""Shared offline fakes for the Super Agent core tests: a scripted model, a function
model and worker drivers that report back at once. No network, no subprocesses."""

from __future__ import annotations

import asyncio
import json

from skein.agent import SuperAgent
from skein.agent.worker import WorkerDriver
from skein.llm import ChatResult


class ScriptedModel:
    """Replays a fixed list of outputs; afterwards it answers with no replies/actions."""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = 0

    async def complete(self, model, messages):
        self.calls += 1
        item = self.outputs.pop(0) if self.outputs else {"replies": [], "actions": []}
        if isinstance(item, Exception):
            raise item
        if isinstance(item, str):
            return ChatResult(item, 10, 5)
        return ChatResult(json.dumps(item, ensure_ascii=False), 10, 5)


class FunctionModel:
    """Answers each Router turn from ``handler(messages)``."""

    def __init__(self, handler):
        self.handler = handler

    async def complete(self, model, messages):
        payload = self.handler(messages)
        if isinstance(payload, Exception):
            raise payload
        return ChatResult(json.dumps(payload, ensure_ascii=False), 12, 6)


def context_of(messages):
    """The workspace context bundle of one Router call."""
    text = messages[-1]["content"]
    return json.loads(text.split("\n", 1)[1])


class PlanFirstWorker(WorkerDriver):
    """Offline worker: plans first when asked, otherwise submits immediately."""

    def __init__(self, *, revise_on_steer: bool = False):
        self.core: SuperAgent | None = None
        self.revise_on_steer = revise_on_steer
        self.started = []
        self.resumed = []
        self.steered = []
        self.verified = []
        self.released = []

    async def start(self, session, work):
        self.started.append((session.id, work.code, work.plan_first))
        if work.plan_first:
            await self.core.worker_report(  # type: ignore[union-attr]
                session.id,
                kind="plan",
                summary="Implementation plan ready",
                proposal={
                    "analysis": "The feature spans two modules.",
                    "steps": ["Add API", "Add UI"],
                    "files": ["src/api.py", "src/ui.py"],
                    "verification": "pytest -q",
                },
            )
        else:
            await self.core.worker_submit(  # type: ignore[union-attr]
                session.id,
                branch=f"fix/{work.code}",
                head_sha="sha-initial",
                changed_files=["src/api.py"],
                verification={"state": "passed", "command": "pytest -q", "exit_code": 0},
                summary="Implemented without a plan gate",
            )

    async def resume(self, session, work, report, decision, note):
        self.resumed.append((session.id, report.id, decision, note, work.code))
        if decision == "request_changes":
            await self.core.worker_report(  # type: ignore[union-attr]
                session.id,
                kind="plan",
                summary="Revised implementation plan",
                proposal={
                    "analysis": "Added the missing test and rollback steps.",
                    "steps": ["Add API", "Add tests", "Add rollback"],
                    "verification": "pytest -q",
                },
            )
            return
        await self.core.worker_submit(  # type: ignore[union-attr]
            session.id,
            branch=f"fix/{work.code}",
            head_sha="sha-approved",
            changed_files=["src/api.py", "src/ui.py"],
            verification={"state": "passed", "command": "pytest -q", "exit_code": 0},
            summary="Implemented the approved plan",
        )

    async def verify(self, session, work):
        self.verified.append((session.id, work.code))
        return {
            "state": "passed",
            "command": "pytest -q",
            "exit_code": 0,
            "log_tail": "3 passed",
        }

    async def steer(self, session, work, text):
        self.steered.append((session.id, text))
        if not self.revise_on_steer:
            return
        await self.core.worker_submit(  # type: ignore[union-attr]
            session.id,
            branch=f"fix/{work.code}",
            head_sha="sha-revised",
            changed_files=["src/api.py", "src/tests.py"],
            verification={"state": "passed", "command": "pytest -q", "exit_code": 0},
            summary="Revised after review",
        )

    async def release(self, session, work, reason):
        self.released.append((session.id, reason))


class GatedWorker(PlanFirstWorker):
    """A worker whose run only finishes once the test opens the gate."""

    def __init__(self):
        super().__init__()
        self.gate = asyncio.Event()
        self.entered = asyncio.Event()

    async def start(self, session, work):
        self.entered.set()
        await self.gate.wait()
        await super().start(session, work)


class DirectWorker(WorkerDriver):
    """Offline worker that submits at once and has no verification rerun method."""

    def __init__(self):
        self.core: SuperAgent | None = None
        self.released = []

    async def start(self, session, work):
        await self.core.worker_submit(  # type: ignore[union-attr]
            session.id,
            branch=f"fix/{work.code}",
            head_sha="sha-direct",
            changed_files=["src/app.py"],
            verification={"state": "passed", "command": "pytest -q", "exit_code": 0},
            summary="Submitted directly",
        )

    async def resume(self, session, work, report, decision, note):
        return None

    async def steer(self, session, work, text):
        return None

    async def release(self, session, work, reason):
        self.released.append((session.id, reason))


class CrashingWorker(PlanFirstWorker):
    """A worker whose process dies before it can report anything."""

    async def start(self, session, work):
        self.started.append((session.id, work.code, work.plan_first))
        raise RuntimeError("agent exited 1")


def run(core, awaitable):
    """Run one core call and let the background worker runs it started finish."""

    async def scenario():
        result = await awaitable
        await core.wait_workers()
        return result

    return asyncio.run(scenario())


def settle(core):
    """Drain pending events and the worker runs they start until nothing is left."""
    return asyncio.run(core.run_until_idle())
