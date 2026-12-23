"""Public facade for the Super Agent core.

`SuperAgent` owns the event ingest path, the single Router loop, the small
work/session lifecycle and the human gates. Model/worker I/O happen behind the
ChatModel and WorkerDriver boundaries; all state transitions and ledgers stay durable
in AgentStore.

Worker runs never block their caller: the core starts them as tracked background tasks,
so the Router loop and HTTP handlers stay responsive while an employee works. Every
outcome (report, submission, failure) comes back through the same event stream.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Coroutine
from typing import Any

from skein.agent import models
from skein.agent.models import (
    WorkSnapshot,
    report_snapshot,
    session_snapshot,
    work_snapshot,
)
from skein.agent.router import RouterLoop
from skein.agent.store import AgentStore, ConflictError
from skein.agent.worker import WorkerDriver, WorkerUnavailable
from skein.llm import ChatModel

log = logging.getLogger("skein.agent.service")

WorkerRun = Callable[[], Coroutine[Any, Any, None]]


class SuperAgent:
    def __init__(
        self,
        store: AgentStore,
        *,
        model_client: ChatModel | None = None,
        model: str = "router",
        driver: WorkerDriver | None = None,
        chat_timeout: float = 120.0,
    ) -> None:
        self.store = store
        self.model_client = model_client
        self.model = model
        self.driver = driver
        self.chat_timeout = chat_timeout
        self.router = RouterLoop(self, store, model_client, model)
        if driver is not None and hasattr(driver, "bind"):
            driver.bind(self)
        self._wake = asyncio.Event()
        self._running = False
        self._turn_lock = asyncio.Lock()
        self._worker_tasks: dict[str, asyncio.Task[None]] = {}

    def close(self) -> None:
        self.store.close()

    # ---------------- event ingest and loop control ----------------

    def ingest(
        self,
        *,
        source: str,
        text: str,
        external_id: str | None = None,
        actor: str = "",
        thread_key: str | None = None,
        event_type: str = models.EVENT_MESSAGE,
        payload: dict[str, Any] | None = None,
        thread_title: str = "",
    ) -> dict[str, Any]:
        """Store one idempotent event; message events also record the user message."""
        channel = str(source or "").strip()
        if not channel:
            raise ValueError("event source is required")
        if channel.lower() in models.RESERVED_SOURCES:
            raise ValueError("reserved_event_source")
        body = str(text or "")
        key = str(thread_key or "default").strip()[:200] or "default"
        external = str(external_id or f"{channel}:{uuid.uuid4().hex}").strip()
        thread = self.store.ensure_thread(channel, key, title=thread_title)
        status = models.EVENT_PENDING if body.strip() else models.EVENT_IGNORED
        event, created = self.store.enqueue_event(
            source=channel,
            external_id=external,
            event_type=event_type,
            thread_id=str(thread["id"]),
            actor=actor,
            text=body,
            payload=payload,
            status=status,
        )
        if created and status == models.EVENT_PENDING and event_type == models.EVENT_MESSAGE:
            self.store.append_message(
                str(thread["id"]),
                "user",
                body[:16000],
                channel=channel,
                event_id=str(event["id"]),
            )
        if created and status == models.EVENT_PENDING:
            self.wake()
        if not created:
            event = {**event, "duplicate": True}
        return event

    async def converse(
        self,
        text: str,
        *,
        actor: str = "user",
        thread_key: str = "primary",
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send one message and wait for the Router's reply.

        Returns ``{"event": <event>, "reply": <text>}``. The background loop may claim
        the event instead of this caller, so the reply is read from the thread once the
        event is done. ``reply`` is empty when the Router stayed silent or the event was
        still waiting when ``chat_timeout`` passed; a late reply still lands in the thread.
        """
        event = self.ingest(
            source="console",
            text=text,
            actor=actor,
            thread_key=thread_key,
            event_type=models.EVENT_MESSAGE,
            thread_title="Console",
        )
        event_id = str(event["id"])
        current = event
        wait = self.chat_timeout if timeout is None else timeout
        deadline = time.monotonic() + max(0.0, float(wait))
        delay = 0.01
        while True:
            current = self.store.get_event(event_id) or current
            if current["status"] not in (models.EVENT_PENDING, models.EVENT_PROCESSING):
                break
            if time.monotonic() >= deadline:
                break
            if current["status"] == models.EVENT_PENDING and not self._running:
                # Without the background loop this caller drives the turn itself.
                await self.run_once()
                delay = 0.01
            await asyncio.sleep(delay)
            delay = min(delay * 2, 0.2)
        return {"event": current, "reply": self.store.reply_for_event(event_id)}

    async def chat(
        self,
        text: str,
        *,
        actor: str = "user",
        thread_key: str = "primary",
        timeout: float | None = None,
    ) -> str:
        """`converse` as the reply text alone."""
        result = await self.converse(
            text, actor=actor, thread_key=thread_key, timeout=timeout
        )
        return str(result["reply"])

    def file_work(
        self,
        *,
        title: str,
        actor: str,
        summary: str = "",
        acceptance: list[str] | None = None,
        scope: dict[str, Any] | None = None,
        plan_first: bool = True,
        thread_key: str = "work",
    ) -> dict[str, Any]:
        """A person files work directly, without the Router: the model-free fallback.

        The work starts `open` and a `work_filed` event asks the Router to assign it.
        """
        clean_actor = str(actor or "").strip()
        if not clean_actor:
            raise ValueError("actor is required")
        key = str(thread_key or "").strip()[:200] or "work"
        thread = self.store.ensure_thread("console", key)
        work = self.store.create_work(
            thread_id=str(thread["id"]),
            title=title,
            summary=summary,
            acceptance=acceptance,
            scope=scope,
            plan_first=plan_first,
        )
        event = self.ingest(
            source="console",
            text=f"{clean_actor} filed work {work['code']}: {work['title']}",
            external_id=f"work-filed:{work['id']}",
            actor=clean_actor,
            thread_key=key,
            event_type=models.EVENT_WORK_FILED,
            payload={"work_id": str(work["id"]), "work_code": str(work["code"])},
        )
        self.store.record_decision(
            actor=clean_actor,
            action="file_work",
            args={"title": title, "plan_first": plan_first},
            result={
                "ok": True,
                "work_id": str(work["id"]),
                "work_code": str(work["code"]),
                "event_id": str(event["id"]),
            },
            event_id=str(event["id"]),
            work_id=str(work["id"]),
        )
        return {**work, "event_id": str(event["id"])}

    def state(self) -> dict[str, Any]:
        """A compact read of the core for operators: loop, workers, queue and work counts."""
        return {
            "running": self._running,
            "driver": type(self.driver).__name__ if self.driver is not None else "",
            "model": self.model,
            "pending_events": self.store.pending_event_count(),
            "failed_events": self.store.failed_event_count(),
            "workers": sum(1 for task in self._worker_tasks.values() if not task.done()),
            "open_reports": self.store.open_report_count(),
            "works": self.store.work_counts(),
        }

    async def run_once(self, *, max_batch: int = 8) -> dict[str, Any] | None:
        # One Router turn at a time, whoever triggers it: the loop, a chat request or a test.
        async with self._turn_lock:
            return await self.router.process_pending(max_batch=max_batch)

    async def run_until_idle(
        self, *, max_turns: int = 20, max_batch: int = 8
    ) -> list[dict[str, Any]]:
        """Drain pending events and the worker runs they start (offline and test use)."""
        turns: list[dict[str, Any]] = []
        for _ in range(max(0, int(max_turns))):
            if self.store.pending_event_count() == 0:
                if not await self.wait_workers():
                    break
                continue
            turn = await self.run_once(max_batch=max_batch)
            if turn is None or not turn.get("ok"):
                break
            turns.append(turn)
        return turns

    async def wait_workers(self) -> bool:
        """Wait for every in-flight worker run; True when there was one to wait for."""
        tasks = [task for task in self._worker_tasks.values() if not task.done()]
        if not tasks:
            return False
        await asyncio.gather(*tasks, return_exceptions=True)
        return True

    def wake(self) -> None:
        """Wake the background loop after a new event was enqueued."""
        self._wake.set()

    def retry_event(self, event_id: str, *, actor: str = "router") -> dict[str, Any]:
        """Return a failed event to the queue after the cause was fixed.

        The pending failure notice for the event is superseded (marked ``ignored``) so the
        Router processes the retried event instead of explaining a failure to the client.
        """
        clean_actor = str(actor or "").strip()
        if not clean_actor:
            raise ValueError("actor is required")
        event = self.store.get_event(str(event_id).strip())
        if event is None:
            raise ValueError("event_not_found")
        if event["status"] != models.EVENT_FAILED:
            raise ConflictError(f"event_not_failed:{event['status']}")
        requeued = self.store.requeue_failed_event(str(event["id"]))
        if requeued is None:
            raise ConflictError("event_not_failed")
        payload = requeued.get("payload") or {}
        self.store.record_decision(
            actor=clean_actor,
            action="retry_event",
            args={
                "event_id": str(event["id"]),
                "type": str(event["type"]),
                "source": str(event["source"]),
            },
            result={"ok": True, "status": requeued["status"], "attempts": 0},
            event_id=str(event["id"]),
            work_id=str(payload.get("work_id") or ""),
            session_id=str(payload.get("session_id") or ""),
        )
        self.wake()
        return {"ok": True, "event": requeued}

    def stop(self) -> None:
        """Ask run_forever to exit after the current turn."""
        self._running = False
        self._wake.set()

    async def run_forever(self, *, poll_interval: float = 0.5) -> None:
        """Continuously drain pending events until stop() is called."""
        self._running = True
        try:
            while self._running:
                turn = await self.run_once()
                if turn is not None:
                    continue
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=poll_interval)
                except asyncio.TimeoutError:
                    pass
                self._wake.clear()
        finally:
            self._running = False

    async def recover(self) -> dict[str, int]:
        """Requeue what a crash left in flight; call once before the loop starts."""
        events = self.store.requeue_processing_events()
        # A local worker process cannot be re-attached, so a session that was running
        # when the process died is lost; its work goes back to the Router.
        lost = self.store.list_sessions(statuses=(models.SESSION_ACTIVE,))
        for session in lost:
            work = self.store.get_work(str(session["work_id"]))
            if work is None:
                self.store.update_session_status(str(session["id"]), models.SESSION_FAILED)
                continue
            self._worker_failed(
                str(session["id"]), work_snapshot(work), "control plane restarted"
            )
            await self._release(str(session["id"]), work_snapshot(work), "control plane restarted")
        if events or lost:
            log.info(
                "recovered %s interrupted event(s) and %s worker session(s)",
                events,
                len(lost),
            )
        return {"events": events, "sessions": len(lost)}

    async def aclose(self) -> None:
        """Stop the loop, cancel in-flight worker runs and close the store."""
        self.stop()
        for session_id, task in list(self._worker_tasks.items()):
            if task.done():
                continue
            session = self.store.get_session(session_id)
            work = (
                self.store.get_work(str(session["work_id"]))
                if session is not None
                else None
            )
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if session is not None and work is not None:
                await self._release(
                    str(session["id"]), work_snapshot(work), "control plane stopped"
                )
        self.store.close()

    # ---------------- Router action execution ----------------

    async def apply_router_action(
        self,
        action: dict[str, Any],
        events: list[dict[str, Any]],
        *,
        turn_id: str,
    ) -> dict[str, Any]:
        by_id = {str(event["id"]): event for event in events}
        kind = models.action_kind(action)
        if kind:
            action = {**action, "type": kind}
        try:
            if kind == "create_work":
                result, ids = await self._action_create_work(action, events, by_id)
            elif kind == "dispatch_work":
                result, ids = await self._action_dispatch_work(action)
            elif kind == "decide_report":
                result, ids = await self._action_decide_report(action)
            elif kind == "steer_worker":
                result, ids = await self._action_steer_worker(action)
            elif kind == "cancel_work":
                result, ids = await self._action_cancel_work(action)
            elif kind == "remember":
                result, ids = self._action_remember(action)
            else:
                raise ValueError(f"unknown action type: {kind or '(empty)'}")
            ok = not result.get("error")
            if ok:
                result = {"ok": True, **result}
        except Exception as exc:  # noqa: BLE001 - action failures are recorded in the ledger
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            ids = self._action_ids(action, by_id, {})
        decision = self.store.record_decision(
            actor="router",
            action=kind or "unknown",
            args=action,
            result=result,
            turn_id=turn_id,
            event_id=ids.get("event_id", ""),
            work_id=ids.get("work_id", ""),
            session_id=ids.get("session_id", ""),
            report_id=ids.get("report_id", ""),
        )
        return {**result, "decision_id": decision["id"]}

    def _action_ids(
        self,
        action: dict[str, Any],
        by_id: dict[str, dict[str, Any]],
        ids: dict[str, str],
    ) -> dict[str, str]:
        event_id = str(action.get("event") or ids.get("event_id") or "")
        if event_id and event_id not in by_id:
            event_id = ""
        work_id = str(ids.get("work_id") or "")
        session_id = str(ids.get("session_id") or "")
        report_id = str(ids.get("report_id") or "")
        work_ref = str(action.get("work") or "")
        if not work_id and work_ref:
            work = self.store.get_work(work_ref)
            if work is not None:
                work_id = str(work["id"])
        report_ref = str(action.get("report") or "")
        if not report_id and report_ref:
            report = self.store.get_report(report_ref)
            if report is not None:
                report_id = str(report["id"])
                work_id = work_id or str(report["work_id"])
        return {
            "event_id": event_id,
            "work_id": work_id,
            "session_id": session_id,
            "report_id": report_id,
        }

    async def _action_create_work(
        self,
        action: dict[str, Any],
        events: list[dict[str, Any]],
        by_id: dict[str, dict[str, Any]],
    ) -> tuple[dict[str, Any], dict[str, str]]:
        event_id = str(action.get("event") or "")
        if event_id:
            event = by_id.get(event_id)
            if event is None:
                raise ValueError("event_not_in_batch")
        else:
            event = next(
                (item for item in events if item.get("type") == models.EVENT_MESSAGE),
                events[0] if events else None,
            )
            if event is None:
                raise ValueError("event_required")
            event_id = str(event["id"])
        if action.get("dispatch") is True:
            self._require_autonomy(str(event["thread_id"]), "(new work)", "create_work")
        work = self.store.create_work(
            thread_id=str(event["thread_id"]),
            title=str(action.get("title") or ""),
            summary=str(action.get("summary") or ""),
            acceptance=action.get("acceptance") if isinstance(action.get("acceptance"), list) else [],
            scope=action.get("scope") if isinstance(action.get("scope"), dict) else {},
            plan_first=action.get("plan_first") is True,
            origin_event_id=event_id,
        )
        result: dict[str, Any] = {
            "work_id": work["id"],
            "work_code": work["code"],
            "work_status": work["status"],
        }
        ids = {"event_id": event_id, "work_id": work["id"], "session_id": "", "report_id": ""}
        if action.get("dispatch") is True:
            dispatched = await self._dispatch_work(work["id"], autonomous=True)
            result.update(
                {
                    "session_id": dispatched["session_id"],
                    "session_status": dispatched["session_status"],
                    "work_status": dispatched["work_status"],
                }
            )
            ids["session_id"] = dispatched["session_id"]
        return result, ids

    async def _action_dispatch_work(
        self, action: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        work_ref = str(action.get("work") or "").strip()
        if not work_ref:
            raise ValueError("work is required")
        result = await self._dispatch_work(work_ref, autonomous=True)
        return result, {
            "event_id": "",
            "work_id": result["work_id"],
            "session_id": result["session_id"],
            "report_id": "",
        }

    async def _action_decide_report(
        self, action: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        report_ref = str(action.get("report") or "").strip()
        if not report_ref:
            raise ValueError("report is required")
        result = await self._decide_report(
            report_ref,
            str(action.get("decision") or ""),
            actor="router",
            note=str(action.get("note") or ""),
            autonomous=True,
        )
        report = result.get("report") or {}
        return result, {
            "event_id": "",
            "work_id": str(result.get("work_id") or report.get("work_id") or ""),
            "session_id": str(result.get("session_id") or report.get("session_id") or ""),
            "report_id": str(report.get("id") or report_ref),
        }

    async def _action_steer_worker(
        self, action: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        work_ref = str(action.get("work") or "").strip()
        if not work_ref:
            raise ValueError("work is required")
        result = await self._steer_worker(
            work_ref, str(action.get("text") or ""), autonomous=True
        )
        return result, {
            "event_id": "",
            "work_id": result["work_id"],
            "session_id": result["session_id"],
            "report_id": "",
        }

    async def _action_cancel_work(
        self, action: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        work_ref = str(action.get("work") or "").strip()
        if not work_ref:
            raise ValueError("work is required")
        result = await self._cancel_work(
            work_ref, actor="router", note=str(action.get("note") or "")
        )
        return result, {
            "event_id": "",
            "work_id": result["work_id"],
            "session_id": result["session_id"],
            "report_id": "",
        }

    def _action_remember(
        self, action: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        scope = str(action.get("scope") or "global").strip().lower()
        memory = self.store.remember(
            scope=scope,
            content=str(action.get("content") or ""),
            scope_id=str(action.get("scope_id") or ""),
            tags=action.get("tags") if isinstance(action.get("tags"), list) else [],
        )
        return {"memory": memory}, {"event_id": "", "work_id": "", "session_id": "", "report_id": ""}

    # ---------------- read-only Router tools ----------------

    @staticmethod
    def _work_brief(work: dict[str, Any], *, full: bool = False) -> dict[str, Any]:
        brief: dict[str, Any] = {
            "id": str(work["id"]),
            "code": str(work["code"]),
            "thread_id": str(work["thread_id"]),
            "title": str(work["title"]),
            "status": str(work["status"]),
            "plan_first": bool(work["plan_first"]),
            "summary": str(work.get("summary") or "")[: (1000 if full else 300)],
        }
        if full:
            brief["acceptance"] = list(work.get("acceptance") or [])
            brief["scope"] = dict(work.get("scope") or {})
        return brief

    def read_tool(self, action: dict[str, Any]) -> dict[str, Any]:
        """Execute one read-only Router tool (search / inspect / recall)."""
        kind = models.action_kind(action)
        try:
            if kind == "search":
                query = str(action.get("query") or "")
                status = str(action.get("status") or "").strip()
                limit = models.bounded_limit(action.get("limit"), 5, 10)
                works = self.store.search_works(query, status=status, limit=limit)
                return {
                    "ok": True,
                    "tool": "search",
                    "query": query,
                    "results": [self._work_brief(work) for work in works],
                }
            if kind == "inspect":
                ref = str(action.get("work") or action.get("ref") or "").strip()
                work = self.store.get_work(ref)
                if work is None:
                    return {"ok": False, "tool": "inspect", "error": "work_not_found", "work": ref}
                reports = [
                    {
                        "id": str(report["id"]),
                        "session_id": str(report["session_id"]),
                        "kind": str(report["kind"]),
                        "summary": str(report["summary"])[:500],
                        "needs_decision": bool(report["needs_decision"]),
                        "status": str(report["status"]),
                        "decision": str(report["decision"]),
                        "decision_note": str(report["decision_note"])[:300],
                    }
                    for report in self.store.list_reports_for_work(str(work["id"]), limit=10)
                ]
                submission = self.store.latest_submission_for_work(str(work["id"]))
                if submission is not None:
                    submission = {
                        "id": str(submission["id"]),
                        "status": str(submission["status"]),
                        "branch": str(submission["branch"]),
                        "head_sha": str(submission["head_sha"]),
                        "changed_files": list(submission["changed_files"]),
                        "verification": submission["verification"],
                        "summary": str(submission["summary"])[:500],
                    }
                decisions = [
                    {
                        "actor": str(item["actor"]),
                        "action": str(item["action"]),
                        "created_at": item["created_at"],
                    }
                    for item in self.store.list_decisions(work_id=str(work["id"]), limit=10)
                ]
                return {
                    "ok": True,
                    "tool": "inspect",
                    "work": self._work_brief(work, full=True),
                    "reports": reports,
                    "latest_submission": submission,
                    "recent_decisions": decisions,
                }
            if kind == "recall":
                query = str(action.get("query") or "")
                scope = str(action.get("scope") or "").strip().lower()
                limit = models.bounded_limit(action.get("limit"), 5, 10)
                memories = self.store.recall_memories(query, scope=scope, limit=limit)
                return {
                    "ok": True,
                    "tool": "recall",
                    "query": query,
                    "memories": [
                        {
                            "id": str(memory["id"]),
                            "scope": str(memory["scope"]),
                            "scope_id": str(memory["scope_id"]),
                            "content": str(memory["content"])[:800],
                            "tags": list(memory["tags"]),
                        }
                        for memory in memories
                    ],
                }
            return {"ok": False, "tool": kind or "unknown", "error": "unknown_read_tool"}
        except (TypeError, ValueError) as exc:
            return {"ok": False, "tool": kind, "error": str(exc)}

    # ---------------- worker runs ----------------

    def _require_autonomy(self, thread_id: str, work_code: str, kind: str) -> None:
        """Refuse an automatic worker launch once the request's budget is spent.

        One client request (a message or filed work in the thread) authorizes a bounded
        number of Router-initiated launches. Past it the Router must stop and ask the
        client; the notice event tells it so, once per request.
        """
        used = self.store.autonomous_launches(thread_id)
        if used < models.MAX_AUTONOMOUS_LAUNCHES:
            return
        human_id, _ = self.store.human_activity(thread_id)
        _, created = self.store.enqueue_event(
            source="system",
            external_id=f"autonomy-budget:{human_id or thread_id}",
            event_type=models.EVENT_NOTICE,
            thread_id=thread_id,
            actor="system",
            text=(
                f"Automatic worker launches for this request are used up ({used}/"
                f"{models.MAX_AUTONOMOUS_LAUNCHES}); {kind} for {work_code} was not"
                " started. Nothing more starts automatically until the client responds."
                " Tell the client where things stand, what you tried and what you need"
                " them to decide; do not claim the work is done."
            ),
            payload={
                "reason": "autonomy_budget_exhausted",
                "action": kind,
                "work_code": work_code,
                "used": used,
                "limit": models.MAX_AUTONOMOUS_LAUNCHES,
            },
        )
        if created:
            self.wake()
        raise ConflictError("autonomy_budget_exhausted")

    def _spawn_worker(
        self, session: dict[str, Any], work: dict[str, Any], run: WorkerRun
    ) -> None:
        """Start one worker-driver call in the background."""
        session_id = str(session["id"])
        running = self._worker_tasks.get(session_id)
        if running is not None and not running.done():
            raise ConflictError("worker_busy")
        self._worker_tasks[session_id] = asyncio.create_task(
            self._watch_worker(session_id, work_snapshot(work), run)
        )

    async def _watch_worker(
        self, session_id: str, work: WorkSnapshot, run: WorkerRun
    ) -> None:
        task = asyncio.current_task()
        try:
            await run()
        except asyncio.CancelledError:
            self._worker_failed(session_id, work, "worker run cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - a failed run is reported upward, never raised
            self._worker_failed(session_id, work, f"{type(exc).__name__}: {exc}")
            await self._release(session_id, work, "worker failed")
        finally:
            if self._worker_tasks.get(session_id) is task:
                del self._worker_tasks[session_id]

    async def _release(self, session_id: str, work: WorkSnapshot, reason: str) -> None:
        """Free a session's worker resources; a failed cleanup is logged, never raised."""
        session = self.store.get_session(session_id)
        driver = self.driver
        if session is None or driver is None:
            return
        try:
            await driver.release(session_snapshot(session), work, reason)
        except Exception:
            log.warning("worker release failed for session %s", session_id, exc_info=True)

    def _worker_failed(self, session_id: str, work: WorkSnapshot, error: str) -> None:
        """A worker run died: close what it left open, return the work to `open`, tell the Router.

        Nothing to do once the session stopped being live (the work was cancelled or
        reviewed in the meantime).
        """
        session = self.store.get_session(session_id)
        if session is None or session["status"] not in (
            models.SESSION_ACTIVE,
            models.SESSION_WAITING,
        ):
            return
        work_id = str(session["work_id"])
        reason = error[:1000]
        for report in self.store.list_reports_for_work(work_id, limit=20):
            if (
                report["status"] == models.REPORT_OPEN
                and str(report["session_id"]) == session_id
            ):
                self.store.resolve_report(
                    str(report["id"]),
                    status=models.REPORT_REJECTED,
                    decision="reject",
                    actor=session_id,
                    note=f"worker failed: {reason}",
                )
        self.store.update_session_status(session_id, models.SESSION_FAILED)
        current = self.store.get_work(work_id)
        if current is not None and current["status"] in (
            models.WORK_ACTIVE,
            models.WORK_WAITING,
        ):
            self.store.update_work_status(
                work_id,
                models.WORK_OPEN,
                from_states=(models.WORK_ACTIVE, models.WORK_WAITING),
            )
        failures = self.store.consecutive_worker_failures(work_id) + 1
        event, _ = self.store.enqueue_event(
            source="worker",
            external_id=f"worker-failed:{session_id}",
            event_type=models.EVENT_WORKER_FAILED,
            thread_id=work.thread_id,
            actor=session_id,
            text=f"Worker run for {work.code} failed (failure {failures}): {reason}",
            payload={
                "session_id": session_id,
                "work_id": work_id,
                "error": reason,
                "failed": failures,
            },
        )
        self.store.record_decision(
            actor=session_id,
            action="worker_failed",
            args={"session_id": session_id, "work": work.code, "error": reason},
            result={"ok": False, "error": reason, "failed": failures},
            event_id=str(event["id"]),
            work_id=work_id,
            session_id=session_id,
        )
        log.warning("worker session %s for %s failed: %s", session_id, work.code, reason)
        self.wake()

    # ---------------- work / worker orchestration ----------------

    async def _dispatch_work(
        self, work_ref: str, *, autonomous: bool = False
    ) -> dict[str, Any]:
        driver = self.driver
        if driver is None:
            raise WorkerUnavailable("worker_driver_not_configured")
        work = self.store.get_work(work_ref)
        if work is None:
            raise ValueError("work_not_found")
        if autonomous:
            self._require_autonomy(str(work["thread_id"]), str(work["code"]), "dispatch")
        session = self.store.start_session(str(work["id"]))
        started = session_snapshot(session)
        work = self.store.get_work(str(work["id"])) or work
        brief = work_snapshot(work)
        self._spawn_worker(session, work, lambda: driver.start(started, brief))
        return {
            "work_id": str(work["id"]),
            "work_code": str(work["code"]),
            "work_status": str(work["status"]),
            "session_id": str(session["id"]),
            "session_status": str(session["status"]),
        }

    async def dispatch_work(
        self, work_ref: str, *, actor: str = "router"
    ) -> dict[str, Any]:
        result = await self._dispatch_work(work_ref)
        self.store.record_decision(
            actor=actor,
            action="dispatch_work",
            args={"work": work_ref},
            result={"ok": True, **result},
            work_id=result["work_id"],
            session_id=result["session_id"],
        )
        return result

    async def worker_report(
        self,
        session_id: str,
        *,
        kind: str,
        summary: str,
        proposal: dict[str, Any] | None = None,
        needs_decision: bool | None = None,
    ) -> dict[str, Any]:
        session = self.store.get_session(str(session_id))
        if session is None:
            raise ValueError("session_not_found")
        needs = bool(needs_decision) if needs_decision is not None else False
        report, event = self.store.create_report(
            work_id=str(session["work_id"]),
            session_id=str(session_id),
            kind=kind,
            summary=summary,
            proposal=proposal,
            needs_decision=needs,
        )
        self.store.record_decision(
            actor=str(session_id),
            action="worker_report",
            args={
                "kind": kind,
                "summary": summary,
                "proposal": proposal or {},
                "needs_decision": bool(report["needs_decision"]),
            },
            result={
                "ok": True,
                "report_id": report["id"],
                "event_id": event["id"],
                "status": report["status"],
            },
            event_id=str(event["id"]),
            work_id=str(session["work_id"]),
            session_id=str(session_id),
            report_id=str(report["id"]),
        )
        self.wake()
        return self.store.get_report(str(report["id"])) or report

    async def worker_submit(
        self,
        session_id: str,
        *,
        branch: str = "",
        head_sha: str = "",
        changed_files: list[str] | None = None,
        verification: dict[str, Any] | None = None,
        summary: str = "",
    ) -> dict[str, Any]:
        session = self.store.get_session(str(session_id))
        if session is None:
            raise ValueError("session_not_found")
        work = self.store.get_work(str(session["work_id"]))
        submission = self.store.create_submission(
            work_id=str(session["work_id"]),
            session_id=str(session_id),
            branch=branch,
            head_sha=head_sha,
            changed_files=changed_files,
            verification=verification,
            summary=summary,
        )
        checks = verification.get("state", "") if isinstance(verification, dict) else ""
        code = str(work["code"]) if work is not None else str(session["work_id"])
        event, _ = self.store.enqueue_event(
            source="worker",
            external_id=f"submission:{submission['id']}",
            event_type=models.EVENT_SUBMISSION,
            thread_id=str(work["thread_id"]) if work is not None else "",
            actor=str(session_id),
            text=f"{code} is ready for review ({checks or 'verification not reported'}):"
            f" {' '.join(str(summary or '').split())[:300]}",
            payload={
                "submission_id": submission["id"],
                "work_id": str(session["work_id"]),
                "session_id": str(session_id),
                "branch": branch,
                "head_sha": head_sha,
                "changed_files": changed_files or [],
                "verification": verification or {},
            },
        )
        self.store.record_decision(
            actor=str(session_id),
            action="worker_submit",
            args={
                "branch": branch,
                "head_sha": head_sha,
                "changed_files": changed_files or [],
            },
            result={
                "ok": True,
                "submission_id": submission["id"],
                "event_id": event["id"],
                "status": submission["status"],
            },
            event_id=str(event["id"]),
            work_id=str(session["work_id"]),
            session_id=str(session_id),
        )
        self.wake()
        return submission

    async def _decide_report(
        self,
        report_ref: str,
        decision: str,
        *,
        actor: str,
        note: str = "",
        autonomous: bool = False,
    ) -> dict[str, Any]:
        clean_actor = str(actor or "").strip()
        if not clean_actor:
            raise ValueError("actor is required")
        value = str(decision or "").strip().lower()
        if value not in ("approve", "reject", "request_changes"):
            raise ValueError("decision must be approve, reject or request_changes")
        report = self.store.get_report(str(report_ref).strip())
        if report is None:
            raise ValueError("report_not_found")
        if report["status"] != models.REPORT_OPEN:
            raise ConflictError(f"report_already_resolved:{report['status']}")
        work = self.store.get_work(str(report["work_id"]))
        session = self.store.get_session(str(report["session_id"]))
        if work is None or session is None:
            raise RuntimeError("report_subject_missing")
        status = (
            models.REPORT_APPROVED
            if value == "approve"
            else models.REPORT_REJECTED
            if value == "reject"
            else models.REPORT_REVISING
        )
        if report["kind"] != models.REPORT_PLAN:
            if value == "request_changes":
                raise ValueError("request_changes is only supported for plan reports")
            resolved = self.store.resolve_report(
                str(report["id"]),
                status=status,
                decision=value,
                actor=clean_actor,
                note=note,
            )
            if resolved is None:
                raise ConflictError("report_already_resolved")
            return {
                "ok": True,
                "report": resolved,
                "work_id": str(work["id"]),
                "work_code": str(work["code"]),
                "work_status": str(work["status"]),
                "session_id": str(session["id"]),
                "session_status": str(session["status"]),
                "resumed": False,
            }

        # A plan report pauses its work: the decision either resumes the worker or ends it.
        if work["status"] != models.WORK_WAITING or session["status"] != models.SESSION_WAITING:
            raise ConflictError("plan_subject_not_waiting")
        driver = self.driver
        if value != "reject" and driver is None:
            raise WorkerUnavailable("worker_driver_not_configured")
        if autonomous and value != "reject":
            self._require_autonomy(str(work["thread_id"]), str(work["code"]), "decide_report")
        resolved = self.store.resolve_report(
            str(report["id"]),
            status=status,
            decision=value,
            actor=clean_actor,
            note=note,
        )
        if resolved is None:
            raise ConflictError("report_already_resolved")
        if value == "reject":
            if not self.store.update_work_status(
                str(work["id"]), models.WORK_CANCELLED, from_states=(models.WORK_WAITING,)
            ) or not self.store.update_session_status(
                str(session["id"]),
                models.SESSION_RELEASED,
                from_states=(models.SESSION_WAITING,),
            ):
                raise ConflictError("plan_subject_not_waiting")
            await self._release(str(session["id"]), work_snapshot(work), "plan rejected")
            resolved = self.store.get_report(str(report["id"])) or resolved
            return {
                "ok": True,
                "report": resolved,
                "work_id": str(work["id"]),
                "work_code": str(work["code"]),
                "work_status": models.WORK_CANCELLED,
                "session_id": str(session["id"]),
                "session_status": models.SESSION_RELEASED,
                "resumed": False,
            }
        if not self.store.update_work_status(
            str(work["id"]), models.WORK_ACTIVE, from_states=(models.WORK_WAITING,)
        ) or not self.store.update_session_status(
            str(session["id"]),
            models.SESSION_ACTIVE,
            from_states=(models.SESSION_WAITING,),
        ):
            raise ConflictError("plan_subject_not_waiting")
        work_now = self.store.get_work(str(work["id"])) or work
        session_now = self.store.get_session(str(session["id"])) or session
        resumed_session = session_snapshot(session_now)
        resumed_work = work_snapshot(work_now)
        plan = report_snapshot(resolved)
        self._spawn_worker(
            session_now,
            work_now,
            lambda: driver.resume(resumed_session, resumed_work, plan, value, note),
        )
        return {
            "ok": True,
            "report": self.store.get_report(str(report["id"])) or resolved,
            "work_id": str(work["id"]),
            "work_code": str(work_now["code"]),
            "work_status": str(work_now["status"]),
            "session_id": str(session["id"]),
            "session_status": str(session_now["status"]),
            "resumed": True,
        }

    async def decide_report(
        self,
        report_ref: str,
        decision: str,
        *,
        actor: str,
        note: str = "",
    ) -> dict[str, Any]:
        result = await self._decide_report(
            report_ref, decision, actor=actor, note=note
        )
        report = result.get("report") or {}
        self.store.record_decision(
            actor=actor,
            action="decide_report",
            args={"report": report_ref, "decision": decision, "note": note},
            result={
                "ok": True,
                "status": report.get("status", ""),
                "work_status": result.get("work_status", ""),
                "session_status": result.get("session_status", ""),
                "resumed": bool(result.get("resumed")),
            },
            work_id=str(result.get("work_id") or ""),
            session_id=str(result.get("session_id") or ""),
            report_id=str(report.get("id") or report_ref),
        )
        return result

    async def _steer_worker(
        self, work_ref: str, text: str, *, autonomous: bool = False
    ) -> dict[str, Any]:
        clean = str(text or "").strip()[:4000]
        if not clean:
            raise ValueError("steer text is required")
        work = self.store.get_work(work_ref)
        if work is None:
            raise ValueError("work_not_found")
        session = self.store.live_session_for_work(str(work["id"]))
        if session is None or session["status"] != models.SESSION_ACTIVE:
            raise ConflictError("no_active_worker")
        driver = self.driver
        if driver is None:
            raise WorkerUnavailable("worker_driver_not_configured")
        if autonomous:
            self._require_autonomy(str(work["thread_id"]), str(work["code"]), "steer_worker")
        active = session_snapshot(session)
        brief = work_snapshot(work)
        self._spawn_worker(session, work, lambda: driver.steer(active, brief, clean))
        return {
            "work_id": str(work["id"]),
            "work_code": str(work["code"]),
            "session_id": str(session["id"]),
            "text": clean,
        }

    async def steer_worker(
        self, work_ref: str, text: str, *, actor: str = "router"
    ) -> dict[str, Any]:
        result = await self._steer_worker(work_ref, text)
        self.store.record_decision(
            actor=actor,
            action="steer_worker",
            args={"work": work_ref, "text": text},
            result={"ok": True, **{k: v for k, v in result.items() if k != "ok"}},
            work_id=result["work_id"],
            session_id=result["session_id"],
        )
        return result

    async def review(
        self,
        work_ref: str,
        decision: str,
        *,
        actor: str,
        note: str = "",
    ) -> dict[str, Any]:
        """A person's verdict on a submitted change: approve, reject, or send it back.

        ``request_changes`` keeps the session and its worktree: the submission becomes
        ``revising``, the work and session return to ``active``, and the worker is steered
        with the reviewer's note to build a new submission on the same branch.
        """
        clean_actor = str(actor or "").strip()
        if not clean_actor:
            raise ValueError("actor is required")
        value = str(decision or "").strip().lower()
        if value not in ("approve", "reject", "request_changes"):
            raise ValueError("decision must be approve, reject or request_changes")
        clean_note = str(note or "").strip()[:2000]
        if value == "request_changes" and not clean_note:
            raise ValueError("note is required for request_changes")
        work = self.store.get_work(str(work_ref).strip())
        if work is None:
            raise ValueError("work_not_found")
        if work["status"] != models.WORK_REVIEW:
            raise ConflictError(f"work_not_in_review:{work['status']}")
        submission = self.store.pending_submission_for_work(str(work["id"]))
        if submission is None:
            raise ConflictError("no_pending_submission")
        driver = self.driver
        if value == "request_changes" and driver is None:
            raise WorkerUnavailable("worker_driver_not_configured")
        session = self.store.get_session(str(submission["session_id"]))
        status = {
            "approve": models.SUBMISSION_APPROVED,
            "reject": models.SUBMISSION_REJECTED,
            "request_changes": models.SUBMISSION_REVISING,
        }[value]
        resolved = self.store.resolve_submission(
            str(submission["id"]),
            status=status,
            actor=clean_actor,
            note=clean_note,
        )
        if resolved is None:
            raise ConflictError("submission_already_resolved")
        if value == "request_changes":
            if not self.store.update_work_status(
                str(work["id"]), models.WORK_ACTIVE, from_states=(models.WORK_REVIEW,)
            ) or not self.store.update_session_status(
                str(submission["session_id"]),
                models.SESSION_ACTIVE,
                from_states=(models.SESSION_SUBMITTED,),
            ):
                raise ConflictError("submission_subject_not_review")
            work_now = self.store.get_work(str(work["id"])) or work
            session_now = self.store.get_session(str(submission["session_id"])) or session
            if session_now is None:
                raise RuntimeError("session_not_found")
            result = {
                "ok": True,
                "work_id": str(work["id"]),
                "work_code": str(work_now["code"]),
                "work_status": str(work_now["status"]),
                "submission": resolved,
                "session_id": str(submission["session_id"]),
                "session_status": str(session_now["status"]),
                "resumed": True,
            }
            self.store.record_decision(
                actor=clean_actor,
                action="review",
                args={"work": work_ref, "decision": value, "note": clean_note},
                result={
                    "ok": True,
                    "work_status": result["work_status"],
                    "submission_id": resolved["id"],
                    "submission_status": resolved["status"],
                    "resumed": True,
                },
                work_id=str(work["id"]),
                session_id=str(submission["session_id"]),
            )
            active_session = session_snapshot(session_now)
            active_work = work_snapshot(work_now)
            self._spawn_worker(
                session_now,
                work_now,
                lambda: driver.steer(active_session, active_work, clean_note),
            )
            return result
        work_target = models.WORK_DONE if value == "approve" else models.WORK_CANCELLED
        if not self.store.update_work_status(
            str(work["id"]), work_target, from_states=(models.WORK_REVIEW,)
        ):
            raise ConflictError("work_not_in_review")
        self.store.update_session_status(
            str(submission["session_id"]),
            models.SESSION_RELEASED,
            from_states=(models.SESSION_SUBMITTED,),
        )
        work_now = self.store.get_work(str(work["id"])) or work
        session_now = self.store.get_session(str(submission["session_id"])) or session
        result = {
            "ok": True,
            "work_id": str(work["id"]),
            "work_code": str(work_now["code"]),
            "work_status": str(work_now["status"]),
            "submission": resolved,
            "session_id": str(submission["session_id"]),
            "session_status": str(session_now["status"]) if session_now else "",
        }
        self.store.record_decision(
            actor=clean_actor,
            action="review",
            args={"work": work_ref, "decision": value, "note": clean_note},
            result={
                "ok": True,
                "work_status": result["work_status"],
                "submission_id": resolved["id"],
                "submission_status": resolved["status"],
            },
            work_id=str(work["id"]),
            session_id=str(submission["session_id"]),
        )
        if session is not None:
            await self._release(
                str(session["id"]), work_snapshot(work_now), f"review {value}"
            )
        return result

    async def rerun_verification(
        self, work_ref: str, *, actor: str = "reviewer"
    ) -> dict[str, Any]:
        """Re-run verification on the pending submission's worktree.

        The original node-reported verification stays intact; the fresh run is stored
        beside it as ``verification.rerun`` and recorded in the decision ledger.
        """
        clean_actor = str(actor or "").strip()
        if not clean_actor:
            raise ValueError("actor is required")
        work = self.store.get_work(str(work_ref).strip())
        if work is None:
            raise ValueError("work_not_found")
        if work["status"] != models.WORK_REVIEW:
            raise ConflictError(f"work_not_in_review:{work['status']}")
        submission = self.store.pending_submission_for_work(str(work["id"]))
        if submission is None:
            raise ConflictError("no_pending_submission")
        driver = self.driver
        if driver is None:
            raise WorkerUnavailable("worker_driver_not_configured")
        verify = getattr(driver, "verify", None)
        if not callable(verify):
            raise WorkerUnavailable("worker_verify_not_supported")
        session = self.store.get_session(str(submission["session_id"]))
        if session is None:
            raise RuntimeError("session_not_found")
        if session["status"] != models.SESSION_SUBMITTED:
            raise ConflictError(f"session_not_submitted:{session['status']}")
        checked = await verify(session_snapshot(session), work_snapshot(work))
        if not isinstance(checked, dict):
            checked = {}
        rerun = {
            "state": str(checked.get("state") or "skipped"),
            "command": str(checked.get("command") or ""),
            "exit_code": checked.get("exit_code"),
            "log_tail": str(checked.get("log_tail") or "")[-4000:],
            "by": clean_actor,
            "at": time.time(),
        }
        updated = self.store.record_submission_rerun(str(submission["id"]), rerun)
        if updated is None:
            raise ConflictError("submission_already_resolved")
        self.store.record_decision(
            actor=clean_actor,
            action="verify",
            args={
                "work": work_ref,
                "submission_id": str(submission["id"]),
                "branch": str(submission["branch"]),
                "head_sha": str(submission["head_sha"]),
            },
            result={
                "ok": True,
                "state": rerun["state"],
                "command": rerun["command"],
                "exit_code": rerun["exit_code"],
            },
            work_id=str(work["id"]),
            session_id=str(submission["session_id"]),
        )
        return {
            "ok": True,
            "work_id": str(work["id"]),
            "work_code": str(work["code"]),
            "work_status": str(work["status"]),
            "submission": updated,
            "verification": rerun,
        }

    async def _cancel_work(self, work_ref: str, *, actor: str, note: str = "") -> dict[str, Any]:
        clean_actor = str(actor or "").strip()
        if not clean_actor:
            raise ValueError("actor is required")
        work = self.store.get_work(str(work_ref).strip())
        if work is None:
            raise ValueError("work_not_found")
        work_id = str(work["id"])
        if work["status"] in (models.WORK_DONE, models.WORK_CANCELLED):
            raise ConflictError(f"work_already_closed:{work['status']}")
        session = self.store.live_session_for_work(work_id)
        closing_note = note or "work cancelled"
        for report in self.store.list_reports_for_work(work_id, limit=50):
            if report["status"] == models.REPORT_OPEN:
                self.store.resolve_report(
                    str(report["id"]),
                    status=models.REPORT_REJECTED,
                    decision="reject",
                    actor=clean_actor,
                    note=closing_note,
                )
        submission = self.store.pending_submission_for_work(work_id)
        if submission is not None:
            self.store.resolve_submission(
                str(submission["id"]),
                status=models.SUBMISSION_REJECTED,
                actor=clean_actor,
                note=closing_note,
            )
        if not self.store.update_work_status(
            work_id,
            models.WORK_CANCELLED,
            from_states=(
                models.WORK_OPEN,
                models.WORK_ACTIVE,
                models.WORK_WAITING,
                models.WORK_REVIEW,
            ),
        ):
            raise ConflictError("work_already_closed")
        # State first, then stop the run: a cancelled run must not report itself as a failure.
        if session is not None:
            self.store.update_session_status(str(session["id"]), models.SESSION_RELEASED)
            running = self._worker_tasks.get(str(session["id"]))
            if running is not None and not running.done():
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)
            await self._release(str(session["id"]), work_snapshot(work), "work cancelled")
        result = {
            "ok": True,
            "work_id": work_id,
            "work_code": str(work["code"]),
            "work_status": models.WORK_CANCELLED,
            "session_id": str(session["id"]) if session is not None else "",
            "session_status": models.SESSION_RELEASED if session is not None else "",
        }
        return result

    async def cancel_work(
        self, work_ref: str, *, actor: str, note: str = ""
    ) -> dict[str, Any]:
        result = await self._cancel_work(work_ref, actor=actor, note=note)
        self.store.record_decision(
            actor=actor,
            action="cancel_work",
            args={"work": work_ref, "note": note},
            result={key: value for key, value in result.items() if key != "ok"},
            work_id=result["work_id"],
            session_id=result["session_id"],
        )
        return result


__all__ = ["SuperAgent"]
