"""Public facade for the Super Agent core vertical slice.

`SuperAgent` owns the event ingest path, the single Router loop, the small
work/session lifecycle and the human gates. Model/worker I/O happen behind the
ChatModel and WorkerDriver boundaries; all state transitions and ledgers stay durable
in AgentStore.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from skein.agent import models
from skein.agent.models import report_snapshot, session_snapshot, work_snapshot
from skein.agent.router import RouterLoop
from skein.agent.store import AgentStore, ConflictError
from skein.agent.worker import WorkerDriver
from skein.llm import ChatModel


class SuperAgent:
    def __init__(
        self,
        store: AgentStore,
        *,
        model_client: ChatModel | None = None,
        model: str = "router",
        driver: WorkerDriver | None = None,
    ) -> None:
        self.store = store
        self.model_client = model_client
        self.model = model
        self.driver = driver
        self.router = RouterLoop(self, store, model_client, model)
        if driver is not None and hasattr(driver, "bind"):
            driver.bind(self)
        self._wake = asyncio.Event()
        self._running = False

    @classmethod
    def open(
        cls,
        path: str,
        *,
        model_client: ChatModel | None = None,
        model: str = "router",
        driver: WorkerDriver | None = None,
    ) -> SuperAgent:
        return cls(
            AgentStore.open(path),
            model_client=model_client,
            model=model,
            driver=driver,
        )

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
        event_type: str = "message",
        payload: dict[str, Any] | None = None,
        thread_title: str = "",
    ) -> dict[str, Any]:
        """Store one idempotent event; message events also record the user message."""
        channel = str(source or "").strip()
        if not channel:
            raise ValueError("event source is required")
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
        if created and status == models.EVENT_PENDING and event_type == "message":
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

    async def chat(
        self,
        text: str,
        *,
        actor: str = "user",
        thread_key: str = "primary",
    ) -> str:
        event = self.ingest(
            source="console",
            text=text,
            actor=actor,
            thread_key=thread_key,
            event_type="message",
            thread_title="Console",
        )
        while True:
            current = self.store.get_event(str(event["id"]))
            if current is None or current["status"] not in (
                models.EVENT_PENDING,
                models.EVENT_PROCESSING,
            ):
                break
            turn = await self.run_once()
            if turn is None or not turn.get("ok"):
                break
        return self.store.reply_for_event(str(event["id"]))

    async def run_once(self, *, max_batch: int = 8) -> dict[str, Any] | None:
        return await self.router.process_pending(max_batch=max_batch)

    async def run_until_idle(self, *, max_turns: int = 20, max_batch: int = 8) -> list[dict[str, Any]]:
        turns: list[dict[str, Any]] = []
        for _ in range(max(0, int(max_turns))):
            if self.store.pending_event_count() == 0:
                break
            turn = await self.run_once(max_batch=max_batch)
            if turn is None or not turn.get("ok"):
                break
            turns.append(turn)
        return turns

    def wake(self) -> None:
        """Wake the background loop after a new event was enqueued."""
        self._wake.set()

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

    # ---------------- Router action execution ----------------

    async def apply_router_action(
        self,
        action: dict[str, Any],
        events: list[dict[str, Any]],
        *,
        turn_id: str,
    ) -> dict[str, Any]:
        by_id = {str(event["id"]): event for event in events}
        kind = str(action.get("type") or action.get("tool") or "").strip()
        base = {"event_id": "", "work_id": "", "session_id": "", "report_id": ""}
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
            event_id=ids.get("event_id", "") or base["event_id"],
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
                (item for item in events if item.get("type") == "message"),
                events[0] if events else None,
            )
            if event is None:
                raise ValueError("event_required")
            event_id = str(event["id"])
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
            dispatched = await self._dispatch_work(work["id"])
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
        result = await self._dispatch_work(work_ref)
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
        result = await self._steer_worker(work_ref, str(action.get("text") or ""))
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
    def _bounded_limit(raw: Any, default: int, maximum: int) -> int:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = default
        return max(1, min(value, maximum))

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
        kind = str(action.get("type") or action.get("tool") or "").strip().lower()
        try:
            if kind == "search":
                query = str(action.get("query") or "")
                status = str(action.get("status") or "").strip()
                limit = self._bounded_limit(action.get("limit"), 5, 10)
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
                limit = self._bounded_limit(action.get("limit"), 5, 10)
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

    # ---------------- work / worker orchestration ----------------

    async def _dispatch_work(self, work_ref: str) -> dict[str, Any]:
        if self.driver is None:
            raise RuntimeError("worker_driver_not_configured")
        work = self.store.get_work(work_ref)
        if work is None:
            raise ValueError("work_not_found")
        session = self.store.start_session(str(work["id"]))
        work = self.store.get_work(str(work["id"])) or work
        try:
            await self.driver.start(session_snapshot(session), work_snapshot(work))
        except Exception as exc:
            self.store.update_session_status(
                str(session["id"]), models.SESSION_FAILED, from_states=(models.SESSION_ACTIVE,)
            )
            self.store.update_work_status(
                str(work["id"]), models.WORK_OPEN, from_states=(models.WORK_ACTIVE,)
            )
            raise RuntimeError(f"worker_start_failed: {exc}") from exc
        session = self.store.get_session(str(session["id"])) or session
        work = self.store.get_work(str(work["id"])) or work
        return {
            "work_id": str(work["id"]),
            "work_code": str(work["code"]),
            "work_status": str(work["status"]),
            "session_id": str(session["id"]),
            "session_status": str(session["status"]),
        }

    async def dispatch_work(
        self, work_ref: str, *, actor: str = "router", node_id: str = ""
    ) -> dict[str, Any]:
        result = await self._dispatch_work(work_ref)
        if node_id:
            result["node_id"] = node_id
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
        submission = self.store.create_submission(
            work_id=str(session["work_id"]),
            session_id=str(session_id),
            branch=branch,
            head_sha=head_sha,
            changed_files=changed_files,
            verification=verification,
            summary=summary,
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
                "status": submission["status"],
            },
            work_id=str(session["work_id"]),
            session_id=str(session_id),
        )
        return submission

    async def _decide_report(
        self,
        report_ref: str,
        decision: str,
        *,
        actor: str,
        note: str = "",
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
        if report["kind"] == models.REPORT_PLAN:
            if work["status"] != models.WORK_WAITING or session["status"] != models.SESSION_WAITING:
                raise ConflictError("plan_subject_not_waiting")
            if value in ("approve", "request_changes") and self.driver is None:
                raise RuntimeError("worker_driver_not_configured")
            awaiting_session = session_snapshot(session)
            resolved = self.store.resolve_report(
                str(report["id"]),
                status=status,
                decision=value,
                actor=clean_actor,
                note=note,
            )
            if resolved is None:
                raise ConflictError("report_already_resolved")
            if value == "request_changes":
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
                await self.driver.resume(  # type: ignore[union-attr]
                    session_snapshot(session_now),
                    work_snapshot(work_now),
                    report_snapshot(resolved),
                    value,
                    note,
                )
                refreshed_work = self.store.get_work(str(work["id"])) or work_now
                refreshed_session = self.store.get_session(str(session["id"])) or session_now
                return {
                    "ok": True,
                    "report": self.store.get_report(str(report["id"])) or resolved,
                    "work_id": str(work["id"]),
                    "work_code": str(refreshed_work["code"]),
                    "work_status": str(refreshed_work["status"]),
                    "session_id": str(session["id"]),
                    "session_status": str(refreshed_session["status"]),
                    "resumed": True,
                }
            if value == "approve":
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
                await self.driver.resume(  # type: ignore[union-attr]
                    session_snapshot(session_now),
                    work_snapshot(work_now),
                    report_snapshot(resolved),
                    value,
                    note,
                )
                refreshed_work = self.store.get_work(str(work["id"])) or work_now
                refreshed_session = self.store.get_session(str(session["id"])) or session_now
                return {
                    "ok": True,
                    "report": self.store.get_report(str(report["id"])) or resolved,
                    "work_id": str(work["id"]),
                    "work_code": str(refreshed_work["code"]),
                    "work_status": str(refreshed_work["status"]),
                    "session_id": str(session["id"]),
                    "session_status": str(refreshed_session["status"]),
                    "resumed": True,
                }
            if not self.store.update_work_status(
                str(work["id"]), models.WORK_CANCELLED, from_states=(models.WORK_WAITING,)
            ) or not self.store.update_session_status(
                str(session["id"]),
                models.SESSION_RELEASED,
                from_states=(models.SESSION_WAITING,),
            ):
                raise ConflictError("plan_subject_not_waiting")
            work_now = self.store.get_work(str(work["id"])) or work
            session_now = self.store.get_session(str(session["id"])) or session
            if self.driver is not None:
                await self.driver.release(
                    awaiting_session,
                    work_snapshot(work_now),
                    "plan rejected",
                )
            return {
                "ok": True,
                "report": self.store.get_report(str(report["id"])) or resolved,
                "work_id": str(work["id"]),
                "work_code": str(work_now["code"]),
                "work_status": str(work_now["status"]),
                "session_id": str(session["id"]),
                "session_status": str(session_now["status"]),
                "resumed": False,
            }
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

    async def _steer_worker(self, work_ref: str, text: str) -> dict[str, Any]:
        clean = str(text or "").strip()[:4000]
        if not clean:
            raise ValueError("steer text is required")
        work = self.store.get_work(work_ref)
        if work is None:
            raise ValueError("work_not_found")
        session = self.store.live_session_for_work(str(work["id"]))
        if session is None or session["status"] != models.SESSION_ACTIVE:
            raise ConflictError("no_active_worker")
        if self.driver is None:
            raise RuntimeError("worker_driver_not_configured")
        await self.driver.steer(session_snapshot(session), work_snapshot(work), clean)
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
        clean_actor = str(actor or "").strip()
        if not clean_actor:
            raise ValueError("actor is required")
        value = str(decision or "").strip().lower()
        if value not in ("approve", "reject", "request_changes"):
            raise ValueError("decision must be approve, reject or request_changes")
        work = self.store.get_work(str(work_ref).strip())
        if work is None:
            raise ValueError("work_not_found")
        if work["status"] != models.WORK_REVIEW:
            raise ConflictError(f"work_not_in_review:{work['status']}")
        submission = self.store.pending_submission_for_work(str(work["id"]))
        if submission is None:
            raise ConflictError("no_pending_submission")
        session = self.store.get_session(str(submission["session_id"]))
        status = (
            models.SUBMISSION_APPROVED if value == "approve" else models.SUBMISSION_REJECTED
        )
        resolved = self.store.resolve_submission(
            str(submission["id"]),
            status=status,
            actor=clean_actor,
            note=note,
        )
        if resolved is None:
            raise ConflictError("submission_already_resolved")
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
            args={"work": work_ref, "decision": value, "note": note},
            result={
                "ok": True,
                "work_status": result["work_status"],
                "submission_id": resolved["id"],
                "submission_status": resolved["status"],
            },
            work_id=str(work["id"]),
            session_id=str(submission["session_id"]),
        )
        if self.driver is not None and session is not None:
            await self.driver.release(
                session_snapshot(session),
                work_snapshot(work_now),
                f"review {value}",
            )
        return result


__all__ = ["SuperAgent"]
