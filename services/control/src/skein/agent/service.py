"""Public facade for the Super Agent core.

``SuperAgent`` owns event ingest and routing, the single Router loop, conversations and
project sessions, the work/worker lifecycle, the human gates, durable memory and the
deterministic Pulse that wakes the Router for overdue items. Model and worker I/O happen
behind the ChatModel and WorkerDriver boundaries; all state stays durable in AgentStore.

Worker runs never block their caller: the core starts them as tracked background tasks, keeps
follow-up instructions in a per-session inbox, and limits concurrency with a FIFO queue.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections import deque
from collections.abc import Callable, Coroutine
from dataclasses import replace
from typing import Any

from skein import architecture, redact
from skein.agent import acceptance, context, coordination, models
from skein.agent.delivery import Delivery, serialized
from skein.agent.models import (
    WorkSnapshot,
    report_snapshot,
    session_snapshot,
    work_snapshot,
)
from skein.agent.reviewer import AcceptanceAgent
from skein.agent.router import RouterLoop
from skein.agent.store import AgentStore, ConflictError
from skein.agent.worker import WorkerDriver, WorkerUnavailable, WorkerVerifyUnsupported
from skein.llm import ChatModel

log = logging.getLogger("skein.agent.service")

WorkerRun = Callable[[], Coroutine[Any, Any, None]]

_ROUTER_PREFIX = re.compile(r"^\s*/router(?:\s+|[:：]\s*)(.+)$", re.DOTALL)


def _summarize_architecture(data: dict[str, Any] | None) -> dict[str, Any]:
    return architecture.summarize_changes(data or {})


class RuntimeCore:
    """Per-project facade bound to a worker driver; delegates state to the one core."""

    def __init__(self, agent: SuperAgent, runtime: ProjectRuntime) -> None:
        object.__setattr__(self, "_agent", agent)
        object.__setattr__(self, "_runtime", runtime)

    def __getattr__(self, name: str) -> Any:
        runtime = object.__getattribute__(self, "_runtime")
        if hasattr(runtime, name):
            return getattr(runtime, name)
        return getattr(object.__getattribute__(self, "_agent"), name)


class ProjectRuntime:
    """One executable repository target behind the single global Super Agent.

    The conversation, Router, store and worker lifecycle are shared; only the execution
    adapter (driver, verification, acceptance, delivery, architecture, logs) is per target.
    """

    def __init__(
        self,
        agent: SuperAgent,
        key: str,
        title: str = "",
        *,
        repository: str = "",
        checkout: str = "",
        workspace: dict[str, Any] | None = None,
        driver: WorkerDriver | None = None,
        delivery_command: list[str] | None = None,
        preview_handler: Any = None,
        acceptance_mode: str = "off",
        case_runners: dict[str, dict] | None = None,
        max_concurrent: int = 2,
        architecture_provider: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
        worker_note_provider: Callable[[dict[str, Any]], str | None] | None = None,
    ) -> None:
        self.key = str(key or "")
        self.title = str(title or "")
        self.repository = str(repository or "")
        self.checkout = str(checkout or "")
        if workspace is not None:
            self.workspace = dict(workspace)
        elif self.title or self.repository:
            self.workspace = {"project": self.title, "repository": self.repository}
        else:
            self.workspace = {}
        self.driver = driver
        self.delivery = None
        if delivery_command:
            # Aliases of the same checkout must serialize integration and release.
            target = ("repository", self.repository.lower()) if self.repository else ("project", self.key)
            queue = agent._delivery_queues.setdefault(target, asyncio.Lock())
            self.delivery = Delivery(agent.store, delivery_command, self.key, queue=queue)
        if self.delivery is not None and preview_handler is not None:
            self.delivery.preview_handler = preview_handler
        self.acceptance_mode = str(acceptance_mode or "off")
        self.case_runners = dict(case_runners or {})
        self.max_concurrent = max(1, int(max_concurrent or 1))
        self.architecture_provider = architecture_provider
        self.worker_note_provider = worker_note_provider
        self.core = RuntimeCore(agent, self)
        if self.driver is not None:
            if hasattr(self.driver, "bind"):
                self.driver.bind(self.core)
            elif hasattr(self.driver, "core"):
                self.driver.core = self.core

    def architecture_summary(self) -> dict[str, Any]:
        provider = self.architecture_provider
        if not callable(provider):
            return {}
        try:
            ctx = provider({}) or {}
        except Exception:  # noqa: BLE001 - an unreachable model must not break Router turns
            return {}
        if not (isinstance(ctx, dict) and ctx.get("status") == "ready"):
            return {}
        return {
            key: ctx.get(key)
            for key in ("status", "source", "revision", "summary", "diagrams")
            if ctx.get(key) is not None
        }

    def describe(self, *, include_architecture: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.key,
            "title": self.title or self.key or "默认项目",
            "repository": self.repository or str(self.workspace.get("repository") or ""),
            "workers": self.driver is not None,
        }
        if include_architecture:
            arch = self.architecture_summary()
            if arch:
                diagrams = arch.get("diagrams")
                if isinstance(diagrams, list) and len(diagrams) > 12:
                    arch = {**arch, "diagrams": diagrams[:12], "diagrams_truncated": len(diagrams)}
                data["architecture"] = arch
        return data


class RateLimitError(Exception):
    """An external source exceeded its per-minute intake budget."""


def split_router_prefix(text: str) -> tuple[str, bool]:
    """Strip an explicit ``/router`` prefix and report that it was present."""
    raw = str(text or "")
    match = _ROUTER_PREFIX.match(raw)
    if not match:
        return raw, False
    return match.group(1).strip(), True


class SuperAgent:
    def __init__(
        self,
        store: AgentStore,
        *,
        model_client: ChatModel | None = None,
        model: str = "router",
        driver: WorkerDriver | None = None,
        delivery_command: list[str] | None = None,
        acceptance_mode: str = "off",
        reviewer_model: str = "",
        case_runners: dict[str, dict] | None = None,
        chat_wait_s: float = 30.0,
        thread_messages: int = 12,
        thread_summary_after: int = 30,
        memory_inline: int = 12,
        pulse_interval_s: float = 30.0,
        feedback_cooldown_s: float = 300.0,
        waiting_remind_after_s: float = 600.0,
        max_concurrent: int = 2,
        intake_rules: dict[str, Any] | None = None,
        intake_rate_limit: int = 0,
        watchdog: str = "off",
        watchdog_interval_s: float = 60.0,
        watchdog_model: str = "",
        architecture_provider: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
        worker_note_provider: Callable[[dict[str, Any]], str | None] | None = None,
    ) -> None:
        self.store = store
        self.model_client = model_client
        self.model = model
        self.reviewer = AcceptanceAgent(model_client, reviewer_model.strip() or model)
        self.chat_wait_s = max(0.0, float(chat_wait_s))
        self.thread_messages = max(1, int(thread_messages))
        self.thread_summary_after = max(0, int(thread_summary_after))
        self.memory_inline = max(1, int(memory_inline))
        self.pulse_interval_s = max(0.0, float(pulse_interval_s))
        self.feedback_cooldown_s = max(0.0, float(feedback_cooldown_s))
        self.waiting_remind_after_s = max(0.0, float(waiting_remind_after_s))
        self.intake_rules = dict(intake_rules or {})
        self.intake_rate_limit = max(0, int(intake_rate_limit))
        self._intake_hits: dict[str, deque[float]] = {}
        self.watchdog = str(watchdog or "off").strip().lower()
        self.watchdog_interval_s = max(0.0, float(watchdog_interval_s))
        self.watchdog_model = str(watchdog_model or "").strip()
        self._runtimes: dict[str, ProjectRuntime] = {}
        self._worker_runtime: dict[str, str] = {}
        self._busy_works: set[str] = set()
        self._delivery_queues: dict[tuple[str, str], asyncio.Lock] = {}
        self.default_runtime = ProjectRuntime(
            self, "", "",
            driver=driver,
            delivery_command=delivery_command,
            acceptance_mode=acceptance_mode,
            case_runners=case_runners,
            max_concurrent=max_concurrent,
            architecture_provider=architecture_provider,
            worker_note_provider=worker_note_provider,
        )
        self._runtimes[""] = self.default_runtime
        self.router = RouterLoop(self, store, model_client, model)
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._running = False
        self._closing = False
        self._turn_lock = asyncio.Lock()
        self._worker_tasks: dict[str, asyncio.Task[None]] = {}

    @property
    def driver(self) -> WorkerDriver | None:
        return self.default_runtime.driver

    @driver.setter
    def driver(self, value: WorkerDriver | None) -> None:
        self._set_default("driver", value)
        if value is not None:
            if hasattr(value, "bind"):
                value.bind(self.default_runtime.core)
            elif hasattr(value, "core"):
                value.core = self.default_runtime.core

    @property
    def delivery(self) -> Delivery | None:
        return self.default_runtime.delivery

    @delivery.setter
    def delivery(self, value: Delivery | None) -> None:
        self._set_default("delivery", value)

    @property
    def acceptance_mode(self) -> str:
        return self.default_runtime.acceptance_mode

    @acceptance_mode.setter
    def acceptance_mode(self, value: str) -> None:
        self._set_default("acceptance_mode", str(value or "off"))

    @property
    def case_runners(self) -> dict[str, dict]:
        return self.default_runtime.case_runners

    @case_runners.setter
    def case_runners(self, value: dict[str, dict] | None) -> None:
        self._set_default("case_runners", dict(value or {}))

    @property
    def max_concurrent(self) -> int:
        return self.default_runtime.max_concurrent

    @max_concurrent.setter
    def max_concurrent(self, value: int) -> None:
        self._set_default("max_concurrent", max(1, int(value)))

    @property
    def architecture_provider(self) -> Callable[[dict[str, Any]], dict[str, Any] | None] | None:
        return self.default_runtime.architecture_provider

    @architecture_provider.setter
    def architecture_provider(self, value: Any) -> None:
        self._set_default("architecture_provider", value)

    @property
    def worker_note_provider(self) -> Callable[[dict[str, Any]], str | None] | None:
        return self.default_runtime.worker_note_provider

    @worker_note_provider.setter
    def worker_note_provider(self, value: Any) -> None:
        self._set_default("worker_note_provider", value)

    @property
    def workspace(self) -> dict[str, Any]:
        return self.default_runtime.workspace

    @workspace.setter
    def workspace(self, value: dict[str, Any] | None) -> None:
        self._set_default("workspace", dict(value or {}))

    def _set_default(self, name: str, value: Any) -> None:
        runtime = getattr(self, "default_runtime", None)
        if runtime is not None:
            setattr(runtime, name, value)

    # ---------------- project execution targets ----------------

    def register_project(
        self,
        key: str,
        title: str,
        *,
        repository: str = "",
        checkout: str = "",
        workspace: dict[str, Any] | None = None,
        driver: WorkerDriver | None = None,
        delivery_command: list[str] | None = None,
        preview_handler: Any = None,
        acceptance_mode: str = "off",
        case_runners: dict[str, dict] | None = None,
        max_concurrent: int = 2,
        architecture_provider: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
        worker_note_provider: Callable[[dict[str, Any]], str | None] | None = None,
    ) -> ProjectRuntime:
        """Add or replace one repository execution target on the shared core."""
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", key):
            raise ValueError("invalid project id")
        runtime = ProjectRuntime(
            self, key, title,
            repository=repository, checkout=checkout, workspace=workspace,
            driver=driver, delivery_command=delivery_command,
            preview_handler=preview_handler, acceptance_mode=acceptance_mode,
            case_runners=case_runners, max_concurrent=max_concurrent,
            architecture_provider=architecture_provider,
            worker_note_provider=worker_note_provider,
        )
        self._runtimes[key] = runtime
        return runtime

    def runtime_for(self, key: str = "") -> ProjectRuntime | None:
        return self._runtimes.get(str(key or ""))

    def runtime_for_work(self, work: Any) -> ProjectRuntime | None:
        key = str(work.get("project") or "") if isinstance(work, dict) else str(
            getattr(work, "project", "") or ""
        )
        return self._runtimes.get(key)

    def delivery_for_work(self, work: Any) -> Delivery | None:
        runtime = self.runtime_for_work(work)
        return runtime.delivery if runtime is not None else None

    def deliveries(self) -> list[Delivery]:
        return [rt.delivery for rt in self._runtimes.values() if rt.delivery is not None]

    def project_summaries(self, events: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """Compact project directory; only repositories relevant to this batch carry architecture."""
        runtimes = [
            (key, rt) for key, rt in self._runtimes.items() if key and rt.driver is not None
        ]
        focus: set[str] = set()
        if events:
            blob = json.dumps(events, ensure_ascii=False).lower()
            for key, rt in runtimes:
                names = [
                    key.lower(), rt.title.lower(),
                    (rt.repository or "").lower(), rt.repository.split("/")[-1].lower(),
                ]
                if any(
                    name and re.search(
                        r"(?<![a-z0-9_-])" + re.escape(name) + r"(?![a-z0-9_-])", blob
                    )
                    for name in names
                ):
                    focus.add(key)
            for event in events:
                payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
                work_id = str(payload.get("work_id") or "")
                if work_id:
                    work = self.store.get_work(work_id)
                    if work is not None and work.get("project") in {key for key, _ in runtimes}:
                        focus.add(str(work["project"]))
            for session_id in context.focus_session_ids(self.store, events):
                for work in self.store.works_in_session(session_id, limit=50):
                    project = str(work.get("project") or "")
                    if project in {key for key, _ in runtimes}:
                        focus.add(project)
        return [
            rt.describe(include_architecture=key in focus) for key, rt in runtimes
        ]

    def list_projects(self) -> list[dict[str, Any]]:
        rows = [
            {"id": rt.key, "title": rt.title or rt.key,
             "repository": rt.repository, "default": False}
            for key, rt in self._runtimes.items() if key
        ]
        if rows:
            rows[0]["default"] = True
        return rows

    def project_info(self, key: str) -> dict[str, Any]:
        runtime = self.runtime_for(key)
        return {
            "project_title": runtime.title if runtime else "",
            "repository": runtime.repository if runtime else "",
        }

    def work_view(self, work: dict[str, Any]) -> dict[str, Any]:
        info = self.project_info(str(work.get("project") or ""))
        return {
            **work,
            "project_title": info["project_title"],
            "repository": str(work.get("repository") or info["repository"]),
        }

    def _select_runtime(self, raw: str = "", session: dict[str, Any] | None = None) -> ProjectRuntime:
        del session
        named = [rt for key, rt in self._runtimes.items() if key]
        text = str(raw or "").strip()
        if text:
            runtime = self._runtimes.get(text)
            if runtime is not None and (runtime.key or not named):
                return runtime
            for runtime in named:
                if text.lower() in (
                    runtime.key.lower(), runtime.title.lower(), runtime.repository.lower(),
                ):
                    return runtime
            raise ValueError("project_not_found")
        if not named:
            return self.default_runtime
        if len(named) == 1:
            return named[0]
        raise ValueError("project_required")

    def work_busy(self, work_id: str) -> bool:
        return str(work_id or "") in self._busy_works

    def _submission_delivery_problem(
        self, work: dict[str, Any], submission: dict[str, Any]
    ) -> tuple[Any, str]:
        """Return (delivery, error) for a submission's stored delivery obligation."""
        target = self.store.submission_target(str(submission["id"]))
        runtime = self.runtime_for_work(work)
        delivery = runtime.delivery if runtime is not None else None
        current_command = (
            json.dumps(list(delivery.command), ensure_ascii=False) if delivery is not None else "[]"
        )
        if target is not None:
            stored_command = json.dumps(
                [str(item) for item in (target.get("delivery_command") or [])], ensure_ascii=False
            )
            required = bool(target.get("delivery_required"))
            if not required:
                if current_command != stored_command:
                    return None, "delivery_config_changed"
                return None, ""
            if delivery is None:
                return None, "delivery_target_unavailable"
            if current_command != stored_command:
                return None, "delivery_config_changed"
            return delivery, ""
        # Legacy submissions without a stored target: keep the previous runtime check.
        return delivery, ""

    def _any_driver(self) -> bool:
        return any(rt.driver is not None for rt in self._runtimes.values())

    @classmethod
    def open(
        cls,
        path: str,
        *,
        model_client: ChatModel | None = None,
        model: str = "router",
        driver: WorkerDriver | None = None,
        **kwargs: Any,
    ) -> SuperAgent:
        return cls(AgentStore.open(path), model_client=model_client, model=model, driver=driver, **kwargs)

    def close(self) -> None:
        self.store.close()

    # ---------------- ingest, conversations, routing ----------------

    def _intake_decision(self, source: str) -> str:
        rules = self.intake_rules
        if not rules:
            return "candidate"
        if source in rules and isinstance(rules[source], str):
            value = str(rules[source]).strip().lower()
            if value in ("ignore", "record", "candidate", "process"):
                return value
        sources = rules.get("sources")
        if isinstance(sources, dict) and isinstance(sources.get(source), str):
            value = str(sources[source]).strip().lower()
            if value in ("ignore", "record", "candidate", "process"):
                return value
        default = str(rules.get("default") or "candidate").strip().lower()
        return default if default in ("ignore", "record", "candidate", "process") else "candidate"

    def _check_intake_rate(self, source: str) -> None:
        if self.intake_rate_limit <= 0:
            return
        now = time.monotonic()
        hits = self._intake_hits.setdefault(source, deque())
        cutoff = now - 60.0
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if len(hits) >= self.intake_rate_limit:
            self.store.record_decision(
                actor="system",
                action="intake_rate_limited",
                args={"source": source, "limit": self.intake_rate_limit},
                result={"ok": False, "error": "intake_rate_limited"},
            )
            raise RateLimitError("intake_rate_limited")
        hits.append(now)

    def ingest(
        self,
        *,
        source: str,
        text: str,
        external_id: str | None = None,
        actor: str = "",
        thread_key: str | None = None,
        thread_title: str = "",
        payload: dict[str, Any] | None = None,
        event_type: str = models.EVENT_MESSAGE,
        to_router: bool = False,
    ) -> dict[str, Any]:
        """Store one idempotent event; message events also record the user message."""
        channel = str(source or "").strip()
        if not channel:
            raise ValueError("event source is required")
        if channel.lower() in models.RESERVED_SOURCES:
            raise ValueError("reserved_event_source")
        if event_type not in (models.EVENT_MESSAGE, models.EVENT_TRIGGER):
            raise ValueError(f"invalid external event type: {event_type}")
        if channel.lower() == "system":
            raise ValueError("reserved_event_source")
        clean_text = redact.redact_text(str(text or ""))
        clean_payload = redact.redact_value(payload if isinstance(payload, dict) else {})
        if not isinstance(clean_payload, dict):
            clean_payload = {}
        # Intake callers can supply their own channel name, including "console".
        # Only the chat path below can vouch for a signed-in message or card answer.
        for key in ("chat_origin", "plan_answer", "sole_plan_id", "request_mode", "feedback_event_id"):
            clean_payload.pop(key, None)
        stripped, prefixed = split_router_prefix(clean_text)
        if prefixed and stripped:
            clean_text = redact.redact_text(stripped)
            to_router = True
        if to_router:
            clean_payload["to_router"] = True
        key = str(thread_key or "default").strip()[:200] or "default"
        external = str(external_id or f"{channel}:{uuid.uuid4().hex}").strip()
        if not self.store.event_exists(channel, external):
            self._check_intake_rate(channel)
        thread = self.store.ensure_thread(channel, key, title=thread_title)
        if event_type == models.EVENT_MESSAGE and not thread.get("title") and clean_text.strip():
            thread = self.store.update_thread(str(thread["id"]), title=clean_text.strip()[:40]) or thread
        status = models.EVENT_PENDING if clean_text.strip() else models.EVENT_IGNORED
        rule = self._intake_decision(channel)
        if rule in ("ignore", "record"):
            status = models.EVENT_IGNORED
            clean_payload.setdefault("intake", rule)
        elif rule == "process":
            clean_payload.setdefault("intake", "process")
        message_role = "user" if event_type == models.EVENT_MESSAGE else ""
        event, _, created = self.store.ingest_event(
            source=channel,
            external_id=external,
            event_type=event_type,
            thread_id=str(thread["id"]),
            actor=actor,
            text=clean_text,
            payload=clean_payload,
            status=status,
            message_role=message_role,
        )
        if not created:
            return {**event, "duplicate": True}
        if status == models.EVENT_PENDING:
            if not self.route_direct(event):
                self.wake()
            if event_type == models.EVENT_TRIGGER:
                self.store.touch_project_sessions_for_thread(str(thread["id"]))
        return event

    def route_direct(self, event: dict[str, Any]) -> bool:
        """Deliver a follow-up in a subscribed thread straight to its workers (Fast Path)."""
        if not isinstance(event, dict) or event.get("status") != models.EVENT_PENDING:
            return False
        if event.get("type") not in (models.EVENT_MESSAGE, models.EVENT_TRIGGER):
            return False
        if (event.get("payload") or {}).get("to_router") is True:
            return False
        thread_id = str(event.get("thread_id") or "")
        if not thread_id:
            return False
        subs = self.store.active_subscriptions_for_thread(thread_id)
        if not subs:
            return False
        target = str((event.get("payload") or {}).get("target_project") or "").strip()
        delivered: list[dict[str, Any]] = []
        for sub in subs:
            session_id = str(sub["session_id"])
            sub_work = self.store.get_work(str(sub["work_id"]))
            if sub_work is None or sub_work["status"] in (
                models.WORK_DONE, models.WORK_CANCELLED,
            ):
                continue
            if target and sub_work.get("project") != target:
                continue
            if self.work_busy(str(sub["work_id"])):
                continue
            try:
                self.store.enqueue_inbox(
                    session_id,
                    str(event.get("text") or ""),
                    kind="direct",
                    source_event_id=str(event["id"]),
                )
            except ValueError:
                continue
            delivered.append(sub)
            if sub["session_status"] == models.SESSION_ACTIVE and not self._running_for(session_id):
                self._drain_inbox_and_run(session_id)
        if not delivered:
            return False
        self.store.mark_event_status(str(event["id"]), models.EVENT_DONE)
        event["status"] = models.EVENT_DONE
        first = delivered[0]
        self.store.record_decision(
            actor="system",
            action="direct_through",
            args={"event_id": str(event["id"]), "thread_id": thread_id},
            result={"ok": True, "sessions": [item["session_id"] for item in delivered],
                    "work_code": first["work_code"]},
            event_id=str(event["id"]),
            work_id=str(first["work_id"]),
            session_id=str(first["session_id"]),
        )
        return True

    def post_message(
        self,
        thread_id: str,
        text: str,
        *,
        actor: str = "user",
        to_router: bool = False,
        target_project: str = "",
        mode: str = "auto",
        feedback_event_id: str = "",
        question_id: str = "",
        plan_answer: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Append a user message to a conversation and enqueue it for its Router/worker."""
        thread = self.store.get_thread(thread_id)
        if thread is None:
            raise ValueError("thread_not_found")
        if mode not in ("auto", "investigate", "plan") or (mode != "auto" and question_id):
            raise ValueError("invalid_request_mode")
        if feedback_event_id:
            from skein.agent.feedback import feedback_data

            source = self.store.get_event(feedback_event_id)
            evidence = feedback_data(source) if source else None
            if (
                mode != "investigate" or not evidence or source["thread_id"] != thread_id
                or (target_project and target_project != evidence["project"])
            ):
                raise ValueError("invalid_feedback_event")
            target_project = evidence["project"]
        body = str(text or "").strip()
        if not body:
            raise ValueError("message text is required")
        clean_text = redact.redact_text(body)
        stripped, prefixed = split_router_prefix(clean_text)
        if prefixed and stripped:
            clean_text = redact.redact_text(stripped)
            to_router = True
        if not thread.get("title"):
            thread = self.store.update_thread(thread_id, title=clean_text[:40]) or thread
        channel = str(thread.get("channel") or "console")
        external_id = f"msg:{uuid.uuid4().hex}"
        payload: dict[str, Any] = {
            "thread_id": thread_id, "chat_origin": "answer" if question_id else "message",
        }
        if channel == models.FEEDBACK_SOURCE:
            channel = "console"
        if mode != "auto":
            payload["request_mode"] = mode
            to_router = True
        if feedback_event_id:
            payload["feedback_event_id"] = feedback_event_id
        if question_id:
            payload["question_id"] = question_id
        if plan_answer:
            # A signed-in console answer can belong to a thread opened by a trigger.
            channel = "console"
            payload["plan_answer"] = plan_answer
            payload["report_id"] = plan_answer["report"]
        if to_router:
            payload["to_router"] = True
        target = str(target_project or "").strip()[:64]
        if target:
            payload["target_project"] = target
        if channel == "console" and not question_id and mode == "auto":
            # Snapshot the sole candidate before other approvals or revisions can
            # change what a free-form message might refer to while it is queued.
            plans = self.store.open_plans(thread_id)
            if len(plans) == 1:
                only = plans[0]
                refs = set(re.findall(r"W-[A-F0-9]{6}", clean_text.upper()))
                if (not target or target == only["project"]) and refs <= {only["work_code"]}:
                    payload["sole_plan_id"] = only["report_id"]
        event, message, created = self.store.ingest_event(
            source=channel,
            external_id=external_id,
            event_type=models.EVENT_MESSAGE,
            thread_id=thread_id,
            actor=actor,
            text=clean_text,
            payload=payload,
            status=models.EVENT_PENDING,
            message_role="user",
        )
        assert message is not None
        if created and not self.route_direct(event):
            self.wake()
        return event, message

    async def converse(
        self,
        text: str,
        *,
        actor: str = "user",
        thread_key: str = "primary",
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send one message on the console thread and wait briefly for the Router's reply."""
        thread = self.store.ensure_thread("console", thread_key)
        event, _ = self.post_message(str(thread["id"]), text, actor=actor)
        event_id = str(event["id"])
        current = event
        wait = self.chat_wait_s if timeout is None else timeout
        deadline = time.monotonic() + max(0.0, float(wait))
        delay = 0.01
        while True:
            current = self.store.get_event(event_id) or current
            if current["status"] not in (models.EVENT_PENDING, models.EVENT_PROCESSING):
                break
            if time.monotonic() >= deadline:
                break
            if current["status"] == models.EVENT_PENDING and not self._running:
                await self.run_once()
                delay = 0.01
            await asyncio.sleep(delay)
            delay = min(delay * 2, 0.2)
        return {
            "event": current,
            "reply": self.store.reply_for_event(event_id),
            "thread_id": str(thread["id"]),
        }

    async def chat(
        self,
        text: str,
        *,
        actor: str = "user",
        thread_key: str = "primary",
        timeout: float | None = None,
    ) -> str:
        result = await self.converse(text, actor=actor, thread_key=thread_key, timeout=timeout)
        return str(result["reply"])

    # ---------------- conversations and project sessions ----------------

    def create_thread(self, *, title: str = "", actor: str = "") -> dict[str, Any]:
        thread = self.store.create_thread(title=title)
        self.store.record_decision(
            actor=actor or "user",
            action="thread_created",
            args={"thread_id": str(thread["id"]), "title": title},
            result={"ok": True},
        )
        return thread

    def thread_summary(self, thread: dict[str, Any]) -> dict[str, Any]:
        data = dict(thread)
        data["pending_events"] = self.store.thread_pending_count(str(thread["id"]))
        data["sessions"] = [
            {"id": s["id"], "code": s["code"], "title": s["title"]}
            for s in self.store.list_project_sessions_for_thread(str(thread["id"]))
        ]
        return data

    def list_threads(self, *, limit: int = 50, include_archived: bool = False) -> list[dict[str, Any]]:
        return [self.thread_summary(t) for t in self.store.list_threads(limit=limit, include_archived=include_archived)]

    def get_thread_detail(self, thread_id: str) -> dict[str, Any]:
        thread = self.store.get_thread(thread_id)
        if thread is None:
            raise ValueError("thread_not_found")
        data = self.thread_summary(thread)
        data["messages"] = self.store.thread_messages(thread_id, limit=200)
        data["questions"] = self.store.list_questions(thread_id)
        data["works"] = [self.work_view(w) for w in self.store.thread_works(thread_id)]
        data["subscriptions"] = [
            {
                "id": str(row["subscription_id"]),
                "session_id": str(row["session_id"]),
                "work_id": str(row["work_id"]),
                "work_code": str(row.get("work_code") or ""),
                "session_status": str(row["session_status"]),
            }
            for row in self.store.active_subscriptions_for_thread(thread_id)
        ]
        return data

    def update_thread(
        self, thread_id: str, *, title: str | None = None, archived: bool | None = None, actor: str = ""
    ) -> dict[str, Any]:
        updated = self.store.update_thread(thread_id, title=title, archived=archived)
        if updated is None:
            raise ValueError("thread_not_found")
        self.store.record_decision(
            actor=actor or "user",
            action="thread_updated",
            args={"thread_id": thread_id, "title": title, "archived": archived},
            result={"ok": True},
        )
        return self.thread_summary(updated)

    def create_project_session(
        self, *, title: str, goal: str = "", actor: str = "", thread_id: str = ""
    ) -> dict[str, Any]:
        session = self.store.create_project_session(title=title, goal=goal)
        if thread_id:
            session = self.store.attach_thread(str(session["id"]), thread_id) or session
        self.store.record_decision(
            actor=actor or "router",
            action="create_session",
            args={"session": session["code"], "title": session["title"], "goal": goal, "thread_id": thread_id},
            result={"ok": True, "session_id": session["id"], "code": session["code"]},
        )
        return session

    def attach_thread(self, session_ref: str, thread_id: str, *, actor: str = "") -> dict[str, Any]:
        session = self.store.get_project_session(session_ref)
        if session is None:
            raise ValueError("session_not_found")
        updated = self.store.attach_thread(str(session["id"]), thread_id)
        if updated is None:
            raise ValueError("thread_not_found")
        self.store.record_decision(
            actor=actor or "router",
            action="attach_thread",
            args={"session": session["code"], "thread_id": thread_id},
            result={"ok": True},
        )
        return updated

    def detach_thread(self, session_ref: str, thread_id: str, *, actor: str = "") -> None:
        session = self.store.get_project_session(session_ref)
        if session is None:
            raise ValueError("session_not_found")
        removed = self.store.detach_thread(str(session["id"]), thread_id)
        if not removed:
            raise ValueError("thread_link_not_found")
        self.store.record_decision(
            actor=actor or "router",
            action="detach_thread",
            args={"session": session["code"], "thread_id": thread_id},
            result={"ok": True},
        )

    def update_project_session(
        self,
        ref: str,
        *,
        title: str | None = None,
        goal: str | None = None,
        status: str | None = None,
        actor: str = "",
    ) -> dict[str, Any]:
        updated = self.store.update_project_session(ref, title=title, goal=goal, status=status)
        if updated is None:
            raise ValueError("session_not_found")
        self.store.record_decision(
            actor=actor or "router",
            action="update_session",
            args={"session": updated["code"], "title": title, "goal": goal, "status": status},
            result={"ok": True},
        )
        return updated

    def list_project_sessions(
        self, *, limit: int = 50, status: str = "", thread_id: str = ""
    ) -> list[dict[str, Any]]:
        return self.store.list_project_sessions(limit=limit, status=status, thread_id=thread_id)

    def project_session_detail(self, ref: str) -> dict[str, Any]:
        session = self.store.get_project_session(ref)
        if session is None:
            raise ValueError("session_not_found")
        return {
            "session": session,
            "works": self.store.works_in_session(str(session["id"]), limit=100),
            "threads": self.store.list_threads_for_session(str(session["id"])),
            "memories": self.store.list_memories(scope="session", scope_id=str(session["id"]), limit=100),
        }

    # ---------------- work filing and Router action execution ----------------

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
        session_ref: str = "",
        project: str = "",
        plan_approval: str = "router",
    ) -> dict[str, Any]:
        """A person files work directly, without the Router: the model-free fallback."""
        clean_actor = str(actor or "").strip()
        if not clean_actor:
            raise ValueError("actor is required")
        key = str(thread_key or "").strip()[:200] or "work"
        thread = self.store.ensure_thread("console", key)
        session: dict[str, Any] | None = None
        if session_ref:
            session = self.store.get_project_session(session_ref)
            if session is None:
                raise ValueError("session_not_found")
        else:
            attached = self.store.list_project_sessions_for_thread(str(thread["id"]))
            if attached:
                session = attached[0]
        runtime = self._select_runtime(project, session)
        if session is None:
            session = self.store.create_project_session(title=title)
            self.store.attach_thread(str(session["id"]), str(thread["id"]))
            self.store.record_decision(
                actor=clean_actor,
                action="create_session",
                args={"session": session["code"], "title": session["title"], "thread_id": str(thread["id"])},
                result={"ok": True, "session_id": session["id"], "code": session["code"]},
            )
        work = self.store.create_work(
            session_id=str(session["id"]),
            thread_id=str(thread["id"]),
            title=title,
            summary=summary,
            acceptance=acceptance,
            scope=scope,
            plan_first=plan_first,
            project=runtime.key,
            repository=runtime.repository,
            plan_approval=plan_approval,
        )
        event, _ = self.store.enqueue_event(
            source="console",
            external_id=f"work-filed:{work['id']}",
            event_type=models.EVENT_WORK_FILED,
            thread_id=str(thread["id"]),
            actor=clean_actor,
            text=f"{clean_actor} filed work {work['code']}: {work['title']}"
                 f" [{runtime.title or runtime.key or 'default'}]",
            payload={
                "work_id": str(work["id"]),
                "work_code": str(work["code"]),
                "session_id": str(session["id"]),
                "session_code": str(session["code"]),
                "project": runtime.key,
                "project_title": runtime.title,
                "repository": runtime.repository,
            },
        )
        self.store.record_decision(
            actor=clean_actor,
            action="file_work",
            args={"title": title, "plan_first": plan_first, "session": session["code"],
                  "project": runtime.key, "plan_approval": work.get("plan_approval", "router")},
            result={
                "ok": True,
                "work_id": str(work["id"]),
                "work_code": str(work["code"]),
                "event_id": str(event["id"]),
                "session_id": str(session["id"]),
                "session_code": str(session["code"]),
                "project": runtime.key,
            },
            event_id=str(event["id"]),
            work_id=str(work["id"]),
        )
        self.store.touch_project_session(str(session["id"]))
        self.wake()
        return {**self.work_view(work), "event_id": str(event["id"]),
                "session_code": str(session["code"])}

    def merge_project_sessions(
        self, source_ref: str, target_ref: str, *, actor: str = "user"
    ) -> dict[str, Any]:
        source = self.store.get_project_session(source_ref)
        if source is None:
            raise ValueError("session_not_found")
        target = self.store.get_project_session(target_ref)
        if target is None:
            raise ValueError("session_not_found")
        if str(source["id"]) == str(target["id"]):
            raise ValueError("cannot merge a session into itself")
        merged = self.store.merge_project_sessions(str(source["id"]), str(target["id"]))
        if merged is None:
            raise ValueError("session_not_found")
        self.store.record_decision(
            actor=actor,
            action="session_merged",
            args={"source": str(source["code"]), "into": str(target["code"])},
            result={
                "ok": True,
                "session_code": str(merged["code"]),
                "works_moved": merged["works_moved"],
                "memories_moved": merged["memories_moved"],
                "memories_deduped": merged["memories_deduped"],
            },
        )
        return merged

    def split_project_session(
        self,
        source_ref: str,
        *,
        title: str,
        goal: str = "",
        work_refs: list[str] | None = None,
        actor: str = "user",
    ) -> dict[str, Any]:
        source = self.store.get_project_session(source_ref)
        if source is None:
            raise ValueError("session_not_found")
        clean_title = " ".join(str(title or "").split())[:200]
        if not clean_title:
            raise ValueError("project session title is required")
        work_ids: list[str] = []
        for ref in work_refs or []:
            work = self.store.get_work(str(ref or "").strip())
            if work is None:
                raise ValueError("work_not_found")
            if str(work["session_id"]) != str(source["id"]):
                raise ValueError("work_not_in_source_session")
            if str(work["id"]) not in work_ids:
                work_ids.append(str(work["id"]))
        if not work_ids:
            raise ValueError("at least one work is required to split")
        created = self.store.create_project_session(title=clean_title, goal=str(goal or ""))
        moved = self.store.move_works_to_session(
            str(source["id"]), str(created["id"]), work_ids
        )
        self.store.record_decision(
            actor=actor,
            action="session_split",
            args={
                "source": str(source["code"]),
                "session": str(created["code"]),
                "works": work_refs or [],
            },
            result={
                "ok": True,
                "session_code": str(created["code"]),
                "session_title": str(created["title"]),
                "works_moved": moved,
            },
            session_id=str(created["id"]),
        )
        updated = self.store.get_project_session(str(created["id"])) or created
        updated["works_moved"] = moved
        return updated

    def state(self) -> dict[str, Any]:
        drivers = [rt.driver for rt in self._runtimes.values() if rt.driver is not None]
        driver = self.driver or (drivers[0] if drivers else None)
        capacity = sum(
            rt.max_concurrent for rt in self._runtimes.values() if rt.driver is not None
        ) or self.max_concurrent
        return {
            "running": self._running,
            "driver": type(driver).__name__ if driver is not None else "",
            "model": self.model,
            "pending_events": self.store.pending_event_count(),
            "failed_events": self.store.failed_event_count(),
            "workers": self._running_worker_count(),
            "queued_works": self.store.count_queued_works(),
            "max_concurrent": capacity,
            "projects": len([key for key in self._runtimes if key]),
            "open_reports": len(self.store.list_open_reports(limit=100)),
            "open_findings": self.store.open_finding_count(),
            "works": self.store.work_counts(),
        }

    async def run_once(self, *, max_batch: int = 8) -> dict[str, Any] | None:
        async with self._turn_lock:
            turn = await self.router.process_pending(max_batch=max_batch)
            if turn and turn.get("ok"):
                threads: set[str] = set()
                sessions: set[str] = set()
                event_ids = turn.get("events", [])
                for event_id in event_ids:
                    event = self.store.get_event(str(event_id))
                    if event is None:
                        continue
                    if event.get("thread_id"):
                        threads.add(str(event["thread_id"]))
                    work_id = str((event.get("payload") or {}).get("work_id") or "")
                    if work_id:
                        work = self.store.get_work(work_id)
                        if work is not None:
                            sessions.add(str(work["session_id"]))
                for thread_id in list(threads):
                    for session in self.store.list_project_sessions_for_thread(thread_id):
                        sessions.add(str(session["id"]))
                if threads:
                    await self._maybe_summarize_threads(threads)
                if sessions:
                    await self._maybe_summarize_sessions(sessions)
            return turn

    async def run_until_idle(
        self, *, max_turns: int = 20, max_batch: int = 8
    ) -> list[dict[str, Any]]:
        """Drain pending events and the worker runs they start (offline and test use)."""
        turns: list[dict[str, Any]] = []
        for _ in range(max(0, int(max_turns))):
            if self.store.pending_event_count() == 0:
                if self._running_worker_count():
                    await self.wait_workers()
                    continue
                if self._any_driver() and self.store.count_queued_works():
                    await self._promote_queued()
                    if self._running_worker_count():
                        continue
                break
            turn = await self.run_once(max_batch=max_batch)
            if turn is None or not turn.get("ok"):
                break
            turns.append(turn)
            if self._running_worker_count():
                await self.wait_workers()
        return turns

    async def wait_workers(self) -> bool:
        tasks = [task for task in self._worker_tasks.values() if not task.done()]
        if not tasks:
            return False
        await asyncio.gather(*tasks, return_exceptions=True)
        return True

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._running = False
        self._wake.set()
        self._stop.set()

    async def run_forever(self, *, poll_interval: float = 0.5) -> None:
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

    async def run_pulse(self) -> None:
        interval = self.pulse_interval_s
        if interval <= 0:
            return
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                pass
            try:
                self.pulse_once()
            except Exception:
                log.warning("pulse failed", exc_info=True)

    async def run_delivery_reaper(self) -> None:
        """Reap expired previews across every project runtime's delivery adapter."""
        while not self._stop.is_set():
            for delivery in self.deliveries():
                try:
                    await delivery.reap()
                except Exception:
                    log.warning("preview reap failed", exc_info=True)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=30)
                break
            except asyncio.TimeoutError:
                pass

    def _announced_submissions(self, thread_id: str) -> set[str]:
        """Avoid repeating a review request while it is still at the end of the chat."""
        announced: set[str] = set()
        for message in reversed(self.store.recent_thread_messages(thread_id, limit=6)):
            if message["role"] != "assistant":
                break
            event = self.store.get_event(str(message["event_id"]))
            if not event:
                break
            payload = event["payload"]
            if event["type"] == models.EVENT_SUBMISSION:
                announced.add(str(payload.get("submission_id") or ""))
            elif event["type"] == models.EVENT_TICK:
                announced.update(
                    str(item["submission_id"]) for item in payload.get("items", [])
                    if isinstance(item, dict) and item.get("submission_id")
                )
            else:
                break
        return announced

    def pulse_once(self, *, now: float | None = None) -> list[dict[str, Any]]:
        """Deterministically enqueue at most one tick per thread with overdue items."""
        current = time.time() if now is None else float(now)
        threshold = self.waiting_remind_after_s
        if threshold <= 0:
            return []
        items: list[dict[str, Any]] = []

        for report in self.store.list_open_reports(limit=200):
            if report["kind"] == models.REPORT_PROGRESS:
                continue
            if current - float(report["created_at"]) < threshold:
                continue
            work = self.store.get_work(str(report["work_id"]))
            if work is None or not work.get("thread_id"):
                continue
            if report["kind"] == models.REPORT_PLAN and work["plan_approval"] == "human":
                # The persistent card and todo already notify the decision maker.
                continue
            items.append(
                {
                    "key": f"report:{report['id']}",
                    "kind": f"report:{report['kind']}",
                    "thread_id": str(work["thread_id"]),
                    "work_id": str(work["id"]),
                    "work_code": str(work["code"]),
                    "report_id": str(report["id"]),
                    "age": int(current - float(report["created_at"])),
                }
            )

        for work in self.store.list_works(statuses=[models.WORK_REVIEW], limit=200):
            submission = self.store.pending_submission_for_work(str(work["id"]))
            if submission is None or not work.get("thread_id"):
                continue
            if current - float(submission["created_at"]) < threshold:
                continue
            items.append(
                {
                    "key": f"submission:{submission['id']}",
                    "kind": "submission",
                    "thread_id": str(work["thread_id"]),
                    "work_id": str(work["id"]),
                    "work_code": str(work["code"]),
                    "submission_id": str(submission["id"]),
                    "age": int(current - float(submission["created_at"])),
                }
            )

        for session_id, task in list(self._worker_tasks.items()):
            if task.done():
                continue
            session = self.store.get_session(session_id)
            if session is None or session["status"] != models.SESSION_ACTIVE:
                continue
            work = self.store.get_work(str(session["work_id"]))
            if work is None or not work.get("thread_id"):
                continue
            last = max(
                float(session["updated_at"]),
                self.store.last_worker_activity(session_id, str(work["id"])),
            )
            # The local driver can still be editing without emitting a report.
            runtime = self.runtime_for_work(work)
            driver = runtime.driver if runtime is not None else None
            stall_window = float(getattr(driver, "stall_timeout_s", 0.0) or 0.0)
            if current - last < max(threshold, stall_window):
                continue
            items.append(
                {
                    "key": f"stalled:{session_id}",
                    "kind": "stalled_worker",
                    "thread_id": str(work["thread_id"]),
                    "work_id": str(work["id"]),
                    "work_code": str(work["code"]),
                    "session_id": session_id,
                    "age": int(current - last),
                }
            )

        for event in self.store.recent_events(limit=200):
            if event["status"] != models.EVENT_FAILED:
                continue
            if current - float(event["updated_at"]) < threshold:
                continue
            items.append(
                {
                    "key": f"failed_event:{event['id']}",
                    "kind": "failed_event",
                    "thread_id": str(event["thread_id"]),
                    "event_id": str(event["id"]),
                    "age": int(current - float(event["updated_at"])),
                }
            )

        if not items:
            return []
        recent_keys = self.store.reminded_keys_since(current - self.feedback_cooldown_s)
        due = [item for item in items if item["key"] not in recent_keys]
        if not due:
            return []

        by_thread: dict[str, list[dict[str, Any]]] = {}
        for item in due:
            by_thread.setdefault(item["thread_id"], []).append(item)
        created: list[dict[str, Any]] = []
        for thread_id, thread_items in by_thread.items():
            if self.store.pending_tick_count(thread_id) > 0:
                continue
            announced = self._announced_submissions(thread_id)
            thread_items = [
                item for item in thread_items if item.get("submission_id") not in announced
            ]
            if not thread_items:
                continue
            text = "Pulse reminder: {count} item(s) need attention: {kinds}".format(
                count=len(thread_items),
                kinds=", ".join(sorted({item["kind"] for item in thread_items})),
            )
            event, was_created = self.store.enqueue_event(
                source="system",
                external_id=f"tick:{thread_id}:{uuid.uuid4().hex}",
                event_type=models.EVENT_TICK,
                thread_id=thread_id,
                actor="system",
                text=text,
                payload={"items": thread_items},
            )
            if not was_created:
                continue
            keys = [item["key"] for item in thread_items]
            self.store.record_decision(
                actor="system",
                action="reminder",
                args={"thread_id": thread_id, "keys": keys, "event_id": str(event["id"])},
                result={"ok": True, "count": len(thread_items)},
                event_id=str(event["id"]),
            )
            created.append(event)
        if created:
            self.wake()
        return created

    async def recover(self) -> dict[str, int]:
        """Requeue what a crash left in flight; call once before the loop starts."""
        events = self.store.requeue_processing_events()
        lost = self.store.list_sessions(statuses=(models.SESSION_ACTIVE,))
        for session in lost:
            work = self.store.get_work(str(session["work_id"]))
            if work is None:
                self.store.update_session_status(str(session["id"]), models.SESSION_FAILED)
                continue
            self._worker_failed(str(session["id"]), work_snapshot(work), "control plane restarted")
            await self._release(str(session["id"]), work_snapshot(work), "control plane restarted")
        promoted = 0
        if self._any_driver() and not self._closing:
            promoted = await self._promote_queued()
        if events or lost:
            log.info(
                "recovered %s interrupted event(s) and %s worker session(s)",
                events,
                len(lost),
            )
        return {"events": events, "sessions": len(lost), "promoted": promoted}

    async def aclose(self) -> None:
        """Stop loops, cancel in-flight worker runs, release them and close the store."""
        self._closing = True
        self.stop()
        for session_id, task in list(self._worker_tasks.items()):
            if task.done():
                continue
            session = self.store.get_session(session_id)
            work = self.store.get_work(str(session["work_id"])) if session is not None else None
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if session is not None and work is not None:
                await self._release(str(session["id"]), work_snapshot(work), "control plane stopped")
        close = getattr(self.model_client, "aclose", None)
        if callable(close):
            await close()
        self.store.close()

    # ---------------- Router action execution ----------------

    def _check_work_thread(
        self, action: dict[str, Any], by_id: dict[str, dict[str, Any]],
    ) -> None:
        """A comparison may reveal a work code, never grant control of its thread."""
        ref = str(action.get("event") or "").strip()
        sources = [by_id[ref]] if ref else list(by_id.values())
        threads = {event.get("thread_id") for event in sources}
        if action["type"] == "decide_report":
            report = self.store.get_report(str(action.get("report") or "").strip())
            work = self.store.get_work(report["work_id"]) if report else None
            if not sources and work and work["plan_approval"] == "human":
                raise ConflictError("human_plan_approval_required")
        else:
            work = self.store.get_work(str(action.get("work") or "").strip())
        if work and (not work["thread_id"] or threads != {work["thread_id"]}):
            raise ConflictError("work_thread_mismatch")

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
            if action.get("event") and str(action["event"]).strip() not in by_id:
                raise ValueError("event_not_in_batch")
            if kind in ("dispatch_work", "decide_report", "steer_worker", "cancel_work", "correct_work"):
                self._check_work_thread(action, by_id)
            if kind == "create_session":
                result, ids = self._action_create_session(action, events, by_id)
            elif kind == "use_session":
                result, ids = self._action_use_session(action, events, by_id)
            elif kind == "create_work":
                result, ids = await self._action_create_work(action, events, by_id)
            elif kind == "dispatch_work":
                result, ids = await self._action_dispatch_work(action)
            elif kind == "decide_report":
                result, ids = await self._action_decide_report(action, events)
            elif kind == "steer_worker":
                source = by_id.get(str(action.get("event") or ""))
                if not source and len(events) == 1:
                    source = events[0]
                source_id = source["id"] if source and source["type"] == models.EVENT_MESSAGE else ""
                result, ids = await self._action_steer_worker(action, source_id)
            elif kind == "cancel_work":
                result, ids = await self._action_cancel_work(action)
            elif kind == "remember":
                result, ids = self._action_remember(action, by_id)
            elif kind == "subscribe":
                result, ids = self._action_subscribe(action, events, by_id)
            elif kind == "unsubscribe":
                result, ids = self._action_unsubscribe(action, events, by_id)
            elif kind == "ignore":
                result, ids = self._action_ignore(action, events, by_id)
            elif kind == "ask_user":
                result, ids = self._action_ask_user(action, events, by_id)
            elif kind == "correct_work":
                result, ids = await self._action_correct_work(action)
            else:
                raise ValueError(f"unknown action type: {kind or '(empty)'}")
            ok = not result.get("error")
            if ok:
                result = {"ok": True, **result}
        except Exception as exc:  # noqa: BLE001 - action failures are recorded in the ledger
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            if isinstance(exc, ConflictError) and str(exc) == "plan_choice_required":
                result["needs_plan_choice"] = True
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

    @staticmethod
    def _event_for_action(
        action: dict[str, Any],
        events: list[dict[str, Any]],
        by_id: dict[str, dict[str, Any]],
    ) -> dict[str, Any] | None:
        event_id = str(action.get("event") or "")
        if event_id:
            event = by_id.get(event_id)
            if event is None:
                raise ValueError("event_not_in_batch")
            return event
        for preferred in (models.EVENT_MESSAGE, models.EVENT_TRIGGER, models.EVENT_WORK_FILED, models.EVENT_TICK):
            for event in events:
                if event.get("type") == preferred:
                    return event
        return events[0] if events else None

    def _action_create_session(
        self, action: dict[str, Any], events: list[dict[str, Any]], by_id: dict[str, dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        event = self._event_for_action(action, events, by_id)
        if event is None:
            raise ValueError("event_required")
        title = str(action.get("title") or "").strip()
        if not title:
            raise ValueError("session title is required")
        session = self.store.create_project_session(title=title, goal=str(action.get("goal") or ""))
        thread_id = str(event.get("thread_id") or "")
        if thread_id:
            session = self.store.attach_thread(str(session["id"]), thread_id) or session
        return (
            {
                "session_id": session["id"],
                "session_code": session["code"],
                "session_title": session["title"],
                "thread_id": thread_id,
            },
            {
                "event_id": str(event["id"]),
                "work_id": "",
                "session_id": "",
                "report_id": "",
            },
        )

    def _action_use_session(
        self, action: dict[str, Any], events: list[dict[str, Any]], by_id: dict[str, dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        event = self._event_for_action(action, events, by_id)
        if event is None:
            raise ValueError("event_required")
        ref = str(action.get("session") or action.get("code") or action.get("session_id") or "").strip()
        if not ref:
            raise ValueError("session is required")
        session = self.store.get_project_session(ref)
        if session is None:
            raise ValueError("session_not_found")
        updated = self.store.attach_thread(str(session["id"]), str(event["thread_id"]))
        if updated is None:
            raise ValueError("thread_not_found")
        self.store.record_decision(
            actor="router",
            action="attach_thread",
            args={"session": session["code"], "thread_id": str(event["thread_id"])},
            result={"ok": True},
            event_id=str(event["id"]),
        )
        return (
            {
                "session_id": session["id"],
                "session_code": session["code"],
                "session_title": session["title"],
                "thread_id": str(event["thread_id"]),
            },
            {"event_id": str(event["id"]), "work_id": "", "session_id": "", "report_id": ""},
        )

    async def _action_create_work(
        self,
        action: dict[str, Any],
        events: list[dict[str, Any]],
        by_id: dict[str, dict[str, Any]],
    ) -> tuple[dict[str, Any], dict[str, str]]:
        event = self._event_for_action(action, events, by_id)
        if event is None:
            raise ValueError("event_required")
        event_id = str(event["id"])
        thread_id = str(event.get("thread_id") or "")
        session_ref = str(action.get("session") or action.get("session_id") or "").strip()
        session = None
        if session_ref:
            session = self.store.get_project_session(session_ref)
            if session is None:
                raise ValueError("session_not_found")
        else:
            attached = self.store.list_project_sessions_for_thread(thread_id)
            if attached:
                session = attached[0]
        raw_project = str(
            action.get("project") or action.get("project_id") or action.get("repository") or ""
        ).strip()
        runtime = self._select_runtime(raw_project, session)
        # Exact file sets within the same repository can identify an accidental second
        # assignment; different repositories legitimately share relative paths.
        files = set(models.clean_scope(action.get("scope")).get("allow", []))
        if (
            session and action.get("parallel") is not True and files
            and not any(char in path for path in files for char in "*?[")
        ):
            for sub in self.store.active_subscriptions_for_thread(thread_id):
                if sub["session_status"] == models.SESSION_SUBMITTED:
                    continue
                other = self.store.get_work(sub["work_id"])
                if (
                    other and other["session_id"] == session["id"]
                    and str(other.get("project") or "") == runtime.key
                    and set(other["scope"].get("allow", [])) == files
                ):
                    raise ConflictError(f"same_files_in_progress: {other['code']}")
        if session is None:
            title = str(action.get("title") or "").strip() or "未命名项目"
            session = self.create_project_session(
                title=title, goal=str(action.get("summary") or ""), actor="router", thread_id=thread_id
            )
        else:
            self.store.attach_thread(str(session["id"]), thread_id)
        if action.get("dispatch") is True:
            self._require_autonomy(thread_id, "(new work)", "create_work")
        work = self.store.create_work(
            session_id=str(session["id"]),
            thread_id=thread_id,
            title=str(action.get("title") or ""),
            summary=str(action.get("summary") or ""),
            acceptance=action.get("acceptance") if isinstance(action.get("acceptance"), list) else [],
            scope=action.get("scope") if isinstance(action.get("scope"), dict) else {},
            plan_first=action.get("plan_first") is True or action.get("plan_approval") == "human",
            origin_event_id=event_id,
            project=runtime.key,
            repository=runtime.repository,
            plan_approval=str(action.get("plan_approval") or "router"),
        )
        self.store.touch_project_session(str(session["id"]))
        result: dict[str, Any] = {
            "work_id": work["id"],
            "work_code": work["code"],
            "work_status": work["status"],
            "session_id": str(session["id"]),
            "session_code": str(session["code"]),
            "project": runtime.key,
            "project_title": runtime.title,
            "repository": runtime.repository,
            "plan_approval": work.get("plan_approval", "router"),
        }
        ids = {"event_id": event_id, "work_id": work["id"], "session_id": "", "report_id": ""}
        if action.get("dispatch") is True:
            dispatched = await self._dispatch_work(work["id"], autonomous=True)
            result.update(
                {
                    "work_status": dispatched["work_status"],
                    "worker_session_id": dispatched["session_id"],
                    "worker_session_status": dispatched["session_status"],
                    "overlap_with": dispatched.get("overlap_with", []),
                    "coordination_note": dispatched["coordination_note"],
                    "plan_first": dispatched["plan_first"],
                    "plan_approval": dispatched["plan_approval"],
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

    def _human_decision_actor(
        self, action: dict[str, Any], events: list[dict[str, Any]]
    ) -> tuple[str, str]:
        ref = str(action.get("event") or "").strip()
        source = next((event for event in events if str(event.get("id")) == ref), None) if ref else None
        if source is None and not ref and len(events) == 1:
            source = events[0]
        if not source or source.get("type") != models.EVENT_MESSAGE or source.get("source") != "console":
            return "", ""
        payload = source.get("payload")
        if not isinstance(payload, dict) or payload.get("chat_origin") not in ("message", "answer"):
            return "", ""
        report = self.store.get_report(str(action["report"]).strip())
        if payload["chat_origin"] == "answer" and (
            "plan_answer" in payload or (report and report["kind"] == models.REPORT_PLAN)
        ):
            answer = models.plan_answer(source)
            if not answer or any(action.get(k) != answer[k] for k in ("report", "decision", "note")):
                raise ConflictError("plan_answer_mismatch")
        work = self.store.get_work(report["work_id"]) if report else None
        if work and work["thread_id"] != source.get("thread_id"):
            raise ConflictError("report_thread_mismatch")
        if (
            report and report["kind"] == models.REPORT_PLAN and report["status"] == models.REPORT_OPEN
            and work and payload["chat_origin"] == "message"
        ):
            # A competing assignment may have appeared after the message was queued.
            _, conflict = self._coordinate_work(work)
            if conflict or (work["plan_approval"] == "human" and (
                payload.get("sole_plan_id") != report["id"] or self.store.requires_plan_choice(work["id"])
            )):
                raise ConflictError("plan_choice_required")
        actor = str(source.get("actor") or "").strip()
        if actor and actor not in ("system", "router", "reviewer", "machine"):
            return actor, str(source["id"])
        return "", ""

    async def _action_decide_report(
        self, action: dict[str, Any], events: list[dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        report_ref = str(action.get("report") or "").strip()
        if not report_ref:
            raise ValueError("report is required")
        human_actor, source_event = self._human_decision_actor(action, events)
        result = await self._decide_report(
            report_ref,
            str(action.get("decision") or ""),
            actor=human_actor or "router",
            note=str(action.get("note") or ""),
            autonomous=not bool(human_actor),
        )
        report = result.get("report") or {}
        return result, {
            "event_id": source_event,
            "work_id": str(result.get("work_id") or report.get("work_id") or ""),
            "session_id": str(result.get("worker_session_id") or report.get("session_id") or ""),
            "report_id": str(report.get("id") or report_ref),
        }

    async def _action_steer_worker(
        self, action: dict[str, Any], source_id: str
    ) -> tuple[dict[str, Any], dict[str, str]]:
        work_ref = str(action.get("work") or "").strip()
        if not work_ref:
            raise ValueError("work is required")
        result = await self._steer_worker(
            work_ref, str(action.get("text") or ""), autonomous=True, source_id=source_id
        )
        return result, {
            "event_id": source_id,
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
        self, action: dict[str, Any], by_id: dict[str, dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        scope = str(action.get("scope") or "global").strip().lower()
        ref = ""
        if scope == "session":
            ref = str(action.get("session") or action.get("scope_id") or "").strip()
        elif scope == "work":
            ref = str(action.get("work") or action.get("scope_id") or "").strip()
        if not ref and action.get("event") in by_id:
            event = by_id[action["event"]]
            ref = str((event.get("payload") or {}).get("work_id") or "")
            if scope == "session":
                work = self.store.get_work(ref) if ref else None
                ref = str(work["session_id"]) if work is not None else ""
        memory = self.store.remember(
            scope=scope,
            content=redact.redact_text(str(action.get("content") or "")),
            scope_id=ref,
            tags=action.get("tags") if isinstance(action.get("tags"), list) else [],
            source="router",
            created_by="router",
            pinned=action.get("pinned") is True,
        )
        event_id = str(action.get("event") or "")
        if event_id and event_id not in by_id:
            event_id = ""
        return (
            {"memory_id": memory["id"], "memory": memory, "deduplicated": bool(memory.get("deduplicated"))},
            {"event_id": event_id, "work_id": "", "session_id": "", "report_id": ""},
        )

    def _action_work_and_session(
        self, action: dict[str, Any], events: list[dict[str, Any]], by_id: dict[str, dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any] | None]:
        event_id = str(action.get("event") or "")
        event = by_id.get(event_id) if event_id else None
        work_ref = str(
            action.get("work") or action.get("work_code") or action.get("work_id") or ""
        ).strip()
        if not work_ref and event is not None:
            work_ref = str((event.get("payload") or {}).get("work_id") or "")
        if not work_ref:
            raise ValueError("work is required")
        work = self.store.get_work(work_ref)
        if work is None:
            raise ValueError("work_not_found")
        session = self.store.live_session_for_work(str(work["id"]))
        if session is None or session["status"] not in models.LIVE_SESSION_STATUSES:
            raise ConflictError("no_active_worker")
        return (
            work,
            session,
            {
                "event_id": event_id if event is not None else "",
                "work_id": str(work["id"]),
                "session_id": str(session["id"]),
                "report_id": "",
            },
            event,
        )

    def _action_subscribe(
        self, action: dict[str, Any], events: list[dict[str, Any]], by_id: dict[str, dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        work, session, ids, event = self._action_work_and_session(action, events, by_id)
        thread_id = str(action.get("thread_id") or action.get("thread") or "").strip()
        if not thread_id and event is not None:
            thread_id = str(event.get("thread_id") or "")
        if not thread_id:
            thread_id = str(work.get("thread_id") or "")
        if not thread_id:
            raise ValueError("thread is required")
        if self.store.get_thread(thread_id) is None:
            raise ValueError("thread_not_found")
        self.store.subscribe(thread_id, str(session["id"]))
        return (
            {
                "work_id": str(work["id"]),
                "work_code": str(work["code"]),
                "session_id": str(session["id"]),
                "thread_id": thread_id,
                "subscribed": True,
            },
            ids,
        )

    def _action_unsubscribe(
        self, action: dict[str, Any], events: list[dict[str, Any]], by_id: dict[str, dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        work, session, ids, _ = self._action_work_and_session(action, events, by_id)
        thread_id = str(action.get("thread_id") or action.get("thread") or "").strip()
        if thread_id:
            released = self.store.release_subscription(str(session["id"]), thread_id)
        else:
            released = self.store.release_subscriptions(str(session["id"]))
        return (
            {
                "work_id": str(work["id"]),
                "work_code": str(work["code"]),
                "session_id": str(session["id"]),
                "thread_id": thread_id,
                "released": released,
                "unsubscribed": True,
            },
            ids,
        )

    def _action_ask_user(
        self, action: dict[str, Any], events: list[dict[str, Any]], by_id: dict[str, dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        report_id = str(action.get("report") or "").strip()
        if report_id and not action.get("event"):
            # Match by report within this batch, never by position or title.
            event = next((
                item for item in events if item["source"] == "worker" and item["type"] == "report"
                and isinstance(item.get("payload"), dict) and item["payload"].get("report_id") == report_id
            ), None)
        else:
            event = self._event_for_action(action, events, by_id)
        if event is None:
            raise ValueError("event_required")
        if report_id:
            # A decision card has server-owned choices. Other questions, including
            # clarifications about rules, keep the Router's own options.
            report = self.store.get_report(report_id)
            work = self.store.get_work(report["work_id"]) if report else None
            if not (
                report and report["kind"] == models.REPORT_PLAN
                and report["status"] == models.REPORT_OPEN
                and work and work["thread_id"] == event["thread_id"]
                and event["source"] == "worker" and event["type"] == "report"
                and isinstance(event.get("payload"), dict)
                and event["payload"].get("report_id") == report_id
            ):
                raise ConflictError("plan_question_mismatch")
            action.update(models.plan_question(work["code"], report["summary"]))
        elif models.is_worker_submission(event):
            # A submission already has a versioned review. A generic answer can
            # neither record that review nor replace the preview requirement.
            payload = event["payload"]
            return (
                {"review_required": True, "submission_id": payload["submission_id"],
                 "work_code": payload["work_code"]},
                {"event_id": event["id"], "work_id": payload["work_id"],
                 "session_id": payload["session_id"]},
            )
        question = " ".join(str(action.get("question") or "").split())[:500]
        if not question:
            raise ValueError("question is required")
        options: list[dict[str, Any]] = []
        raw_options = action.get("options")
        if isinstance(raw_options, list):
            for item in raw_options[:4]:
                if isinstance(item, str):
                    label, description, recommended = item, "", False
                elif isinstance(item, dict):
                    label = str(item.get("label") or "")
                    description = str(item.get("description") or "")
                    recommended = bool(item.get("recommended"))
                else:
                    continue
                label = " ".join(label.split())[:80]
                description = " ".join(description.split())[:200]
                if label and not any(option["label"] == label for option in options):
                    options.append({
                        "label": label, "description": description,
                        "recommended": recommended,
                    })
        if len(options) == 1:
            options.append({"label": "其他（请说明）", "description": "", "recommended": False})
        question_id = models.plan_question_id(report_id) if report_id else "q_" + uuid.uuid4().hex[:12]
        event_id = str(event["id"])
        return (
            {
                "question_id": question_id,
                "thread_id": str(event.get("thread_id") or ""),
                "event_id": event_id,
                "question": question,
                "options": options,
            },
            {"event_id": event_id, "work_id": "", "session_id": "", "report_id": report_id},
        )

    def answer_question(
        self,
        question_id: str,
        answers: list[str] | None,
        text: str = "",
        *,
        actor: str = "user",
        thread_id: str = "",
    ) -> dict[str, Any]:
        questions = self.store.list_questions(for_answer=question_id)
        question = next((item for item in questions if item["id"] == question_id), None)
        if question is None:
            raise ValueError("question_not_found")
        if thread_id and str(question["thread_id"]) != str(thread_id):
            raise ValueError("question_thread_mismatch")
        labels = {option["label"] for option in question["options"]}
        chosen = [str(item).strip() for item in (answers or []) if str(item).strip()]
        chosen = [item for item in chosen if item in labels]
        if not question["multi_select"]:
            chosen = chosen[:1]
        else:
            chosen = chosen[:8]
        extra = " ".join(str(text or "").split())[:1000]
        if not chosen and not extra:
            raise ValueError("answer_required")
        parts = list(chosen)
        if extra:
            parts.append(extra)
        thread_id = question["thread_id"]
        content = "回答确认问题（" + (question["header"] or "确认") + "）：" + "；".join(parts)
        plan_answer = None
        if question.get("report_id"):
            if len(answers or []) != 1 or not chosen:
                raise ValueError("answer_required")
            decision = next(
                opt.get("decision") for opt in question["options"] if opt["label"] == chosen[0]
            )
            if chosen[0] not in models.PLAN_CHOICES or decision != models.PLAN_CHOICES[chosen[0]][0]:
                raise ValueError("invalid_plan_answer")
            if decision == "request_changes" and not extra:
                raise ValueError("note is required for request_changes")
            target = (
                self.project_info(question["project"])["project_title"]
                or question["repository"] or question["project"]
            )
            content = f"{question['work_code']} {target} · {content}"
            plan_answer = {
                "report": question["report_id"], "decision": decision,
                "note": redact.redact_text(extra),
            }
        event, message = self.post_message(
            thread_id, content, actor=actor, to_router=True,
            question_id=question_id, plan_answer=plan_answer,
        )
        self.store.record_decision(
            actor=actor,
            action="answer_question",
            args={
                "question_id": question_id,
                "thread_id": thread_id,
                "answers": chosen,
                "text": extra,
            },
            result={"ok": True, "event_id": str(event["id"])},
            event_id=question["event_id"],
        )
        return {
            "question_id": question_id,
            "thread_id": thread_id,
            "answer": content,
            "event_id": str(event["id"]),
            "message_id": str(message["id"]) if message else "",
        }

    async def _action_correct_work(
        self, action: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        work_ref = str(action.get("work") or "").strip()
        if not work_ref:
            raise ValueError("work is required")
        old = self.store.get_work(work_ref)
        if old is None:
            raise ValueError("work_not_found")
        result = await self.correct_work(
            work_ref,
            actor="router",
            title=action.get("title") if isinstance(action.get("title"), str) else None,
            summary=action.get("summary") if isinstance(action.get("summary"), str) else None,
            acceptance=action.get("acceptance") if isinstance(action.get("acceptance"), list) else None,
            scope=action.get("scope") if isinstance(action.get("scope"), dict) else None,
            plan_first=action.get("plan_first") if isinstance(action.get("plan_first"), bool) else None,
            plan_approval=(
                str(action.get("plan_approval"))
                if action.get("plan_approval") in ("human", "router") else None
            ),
        )
        work = result["work"]
        return result, {
            "event_id": "",
            "work_id": str(work["id"]),
            "session_id": str(result["session"]["id"]),
            "report_id": "",
        }

    def _action_ignore(
        self, action: dict[str, Any], events: list[dict[str, Any]], by_id: dict[str, dict[str, Any]]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        event = self._event_for_action(action, events, by_id)
        if event is None:
            raise ValueError("event_required")
        self.store.mark_event_status(str(event["id"]), models.EVENT_IGNORED)
        return (
            {"event_id": str(event["id"]), "ignored": True, "reason": str(action.get("reason") or "")},
            {"event_id": str(event["id"]), "work_id": "", "session_id": "", "report_id": ""},
        )

    # ---------------- read-only Router tools ----------------

    @staticmethod
    def _work_brief(work: dict[str, Any], *, full: bool = False) -> dict[str, Any]:
        brief: dict[str, Any] = {
            "id": str(work["id"]),
            "code": str(work["code"]),
            "session_id": str(work["session_id"]),
            "thread_id": str(work.get("thread_id") or ""),
            "title": str(work["title"]),
            "status": str(work["status"]),
            "plan_first": bool(work["plan_first"]),
            "plan_approval": str(work.get("plan_approval") or "router"),
            "project": str(work.get("project") or ""),
            "repository": str(work.get("repository") or ""),
            "summary": str(work.get("summary") or "")[: (1000 if full else 300)],
        }
        if full:
            brief["acceptance"] = list(work.get("acceptance") or [])
            brief["scope"] = dict(work.get("scope") or {})
        return brief

    def _visible_scopes_for_events(self, events: list[dict[str, Any]] | None) -> list[tuple[str, str]]:
        batch = events or []
        focus = context.focus_session_ids(self.store, batch)
        return context._visible_memory_scopes(self.store, batch, focus)

    def read_tool(self, action: dict[str, Any], events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Execute one read-only Router tool (search / inspect / recall)."""
        kind = models.action_kind(action)
        try:
            if kind == "search":
                query = str(action.get("query") or "")
                status = str(action.get("status") or "").strip()
                session_ref = str(action.get("session") or action.get("session_id") or "").strip()
                session_id = ""
                batch = events or []
                focus = set(context.focus_session_ids(self.store, batch)) if events is not None else set()
                thread_ids = {
                    str(item.get("thread_id") or "") for item in batch if item.get("thread_id")
                }
                if session_ref:
                    session = self.store.get_project_session(session_ref)
                    if session is None:
                        return {"ok": False, "tool": "search", "error": "session_not_found"}
                    session_id = str(session["id"])
                    if events is not None and session_id not in focus:
                        return {"ok": False, "tool": "search", "error": "session_not_in_scope"}
                limit = models.bounded_limit(action.get("limit"), 5, 10)
                fetch_limit = limit if events is None else 50
                works = self.store.search_works(
                    query, status=status, session_id=session_id, limit=fetch_limit
                )
                if events is not None:
                    works = [work for work in works if str(work["session_id"]) in focus][:limit]
                threads = self.store.search_threads(query, limit=min(limit, 5)) if query else []
                if events is not None:
                    threads = [thread for thread in threads if str(thread["id"]) in thread_ids]
                return {
                    "ok": True,
                    "tool": "search",
                    "query": query,
                    "results": [self._work_brief(work) for work in works],
                    "threads": [
                        {
                            "id": t["id"],
                            "channel": t["channel"],
                            "title": str(t["title"])[:120],
                            "summary": str(t["summary"])[:200],
                        }
                        for t in threads
                    ],
                }
            if kind == "inspect":
                ref = str(
                    action.get("id")
                    or action.get("ref")
                    or action.get("work")
                    or action.get("session")
                    or action.get("report")
                    or action.get("submission")
                    or action.get("thread")
                    or ""
                ).strip()
                if not ref:
                    return {"ok": False, "tool": "inspect", "error": "id is required"}
                result = self._inspect_object(ref)
                if result is None:
                    return {"ok": False, "tool": "inspect", "error": "not_found", "id": ref}
                if events is not None and not self._inspect_visible(result, events):
                    return {"ok": False, "tool": "inspect", "error": "not_in_scope", "id": ref}
                return {"ok": True, "tool": "inspect", **result}
            if kind == "recall":
                query = str(action.get("query") or "")
                scope = str(action.get("scope") or "").strip().lower()
                limit = models.bounded_limit(action.get("limit"), 5, 10)
                visible = self._visible_scopes_for_events(events)
                scope_id = ""
                if scope:
                    if scope not in models.MEMORY_SCOPES:
                        return {"ok": False, "tool": "recall", "error": f"invalid memory scope: {scope}"}
                    if scope == "session":
                        ref = str(action.get("session") or action.get("scope_id") or "").strip()
                        session = self.store.get_project_session(ref) if ref else None
                        if session is None:
                            return {"ok": False, "tool": "recall", "error": "session_not_found"}
                        scope_id = str(session["id"])
                        if ("session", scope_id) not in visible:
                            return {"ok": False, "tool": "recall", "error": "memory_not_visible"}
                    elif scope == "work":
                        ref = str(action.get("work") or action.get("scope_id") or "").strip()
                        work = self.store.get_work(ref) if ref else None
                        if work is None:
                            return {"ok": False, "tool": "recall", "error": "work_not_found"}
                        scope_id = str(work["id"])
                        if ("work", scope_id) not in visible:
                            return {"ok": False, "tool": "recall", "error": "memory_not_visible"}
                memories = self.store.recall_memories(
                    query,
                    scope=scope,
                    scope_id=scope_id,
                    visible=None if scope else visible,
                    limit=limit,
                )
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
                            "pinned": bool(memory["pinned"]),
                        }
                        for memory in memories
                    ],
                }
            return {"ok": False, "tool": kind or "unknown", "error": "unknown_read_tool"}
        except (TypeError, ValueError) as exc:
            return {"ok": False, "tool": kind, "error": str(exc)}

    def _inspect_visible(self, result: dict[str, Any], events: list[dict[str, Any]]) -> bool:
        focus = set(context.focus_session_ids(self.store, events))
        thread_ids = {str(item.get("thread_id") or "") for item in events if item.get("thread_id")}
        kind = str(result.get("kind") or "")
        work = result.get("work") if isinstance(result.get("work"), dict) else None
        if work:
            return (
                str(work.get("session_id") or "") in focus
                or (str(work.get("thread_id") or "") and str(work.get("thread_id")) in thread_ids)
            )
        if kind == "project_session":
            session = result.get("session") or {}
            return str(session.get("id") or "") in focus
        if kind == "thread":
            thread = result.get("thread") or {}
            return str(thread.get("id") or "") in thread_ids
        if kind == "event":
            event = result.get("event") or {}
            return str(event.get("thread_id") or "") in thread_ids
        return False

    def _inspect_object(self, ref: str) -> dict[str, Any] | None:
        if ref.startswith("rp_"):
            report = self.store.get_report(ref)
            if report is None:
                return None
            work = self.store.get_work(str(report["work_id"]))
            return {
                "kind": "report",
                "report": report,
                "work": self._work_brief(work, full=True) if work else None,
                "session_code": (self.store.get_project_session(work["session_id"]) or {}).get("code", "") if work else "",
            }
        if ref.startswith("sub_"):
            submission = self.store.get_submission(ref)
            if submission is None:
                return None
            work = self.store.get_work(str(submission["work_id"]))
            return {
                "kind": "submission",
                "submission": submission,
                "work": self._work_brief(work, full=True) if work else None,
                "effective_verification": models.effective_verification(submission),
                "effective_scope": models.effective_scope(submission),
            }
        if ref.startswith("ws_"):
            worker_session = self.store.get_session(ref)
            if worker_session is None:
                return None
            work = self.store.get_work(str(worker_session["work_id"]))
            return {
                "kind": "worker_session",
                "session": worker_session,
                "work": self._work_brief(work, full=True) if work else None,
                "inbox_pending": len(self.store.pending_inbox(ref)),
                "subscriptions": self.store.list_subscriptions(ref),
            }
        if ref.startswith("ev_"):
            event = self.store.get_event(ref)
            if event is None or event["source"] == models.FEEDBACK_SOURCE:
                return None
            return {"kind": "event", "event": event}
        if ref.startswith("th_"):
            thread = self.store.get_thread(ref)
            if thread is None:
                return None
            return {
                "kind": "thread",
                "thread": self.thread_summary(thread),
                "messages": self.store.model_history(ref, limit=20),
                "works": [w["code"] for w in self.store.list_works(limit=20) if w.get("thread_id") == ref],
            }
        if ref.startswith(("S-", "ps_")):
            session = self.store.get_project_session(ref)
            if session is None:
                return None
            return {
                "kind": "project_session",
                **self.project_session_detail(str(session["id"])),
            }
        work = self.store.get_work(ref)
        if work is not None:
            reports = self.store.list_reports_for_work(str(work["id"]), limit=10)
            submissions = [
                {
                    "id": s["id"],
                    "status": s["status"],
                    "branch": s["branch"],
                    "head_sha": s["head_sha"],
                    "base_sha": s["base_sha"],
                    "changed_files": s["changed_files"],
                    "verification": models.effective_verification(s),
                    "scope_check": s["scope_check"],
                    "summary": s["summary"][:500],
                }
                for s in [self.store.latest_submission_for_work(str(work["id"]))]
                if s is not None
            ]
            session = self.store.get_project_session(str(work["session_id"]))
            return {
                "kind": "work",
                "work": self._work_brief(work, full=True),
                # A different goal may be outside this turn's visible context.
                "overlaps": [
                    {k: item[k] for k in ("code", "status", "files", "kind") if k in item}
                    for item in self.store.overlapping_works(work, include_open=True)[:8]
                ],
                "session_code": session["code"] if session else "",
                "sessions": [
                    {"id": s["id"], "status": s["status"], "branch": s["branch"]}
                    for s in self.store.list_sessions(work_id=str(work["id"]), limit=10)
                ],
                "reports": [
                    {
                        "id": r["id"],
                        "kind": r["kind"],
                        "summary": r["summary"][:500],
                        "status": r["status"],
                        "decision": r["decision"],
                        "decision_note": r["decision_note"][:300],
                    }
                    for r in reports
                ],
                "latest_submission": submissions[0] if submissions else None,
                "followups": self.store.followups_for_work(str(work["id"])),
                "recent_decisions": [
                    {"actor": d["actor"], "action": d["action"], "created_at": d["created_at"]}
                    for d in self.store.list_decisions(work_id=str(work["id"]), limit=10)
                ],
            }
        return None

    # ---------------- worker runs ----------------

    def _running_worker_count(self, project: str | None = None) -> int:
        if project is None:
            return sum(1 for task in self._worker_tasks.values() if not task.done())
        return sum(
            1 for session_id, task in self._worker_tasks.items()
            if not task.done() and self._worker_runtime.get(session_id, "") == project
        )

    def _running_for(self, session_id: str) -> bool:
        task = self._worker_tasks.get(session_id)
        return task is not None and not task.done()

    def _session_memory(self, session_id: str, limit: int = 10) -> list[str]:
        if not session_id:
            return []
        memories = self.store.recall_memories("", scope="session", scope_id=session_id, limit=limit)
        out: list[str] = []
        used = 0
        for memory in memories:
            text = str(memory["content"])
            if used + len(text) > 1500 and out:
                break
            out.append(text)
            used += len(text)
        return out

    def _brief(self, work: dict[str, Any]) -> WorkSnapshot:
        runtime = self.runtime_for_work(work) or self.default_runtime
        context_data: dict[str, Any] = {}
        provider = runtime.architecture_provider
        if callable(provider):
            try:
                context_data = provider(work) or {}
            except Exception:  # noqa: BLE001 - an unreachable model must not block dispatch
                context_data = {}
        if not (
            isinstance(context_data, dict)
            and context_data.get("status") == "ready"
            and context_data.get("text")
        ):
            context_data = {}
        runtime_note = ""
        note_provider = runtime.worker_note_provider
        if callable(note_provider):
            try:
                runtime_note = str(note_provider(work) or "").strip()
            except Exception:  # noqa: BLE001 - a runtime hint must not block dispatch
                runtime_note = ""
        return work_snapshot(
            work,
            session_memory=self._session_memory(str(work.get("session_id") or "")),
            architecture=context_data,
            runtime_note=runtime_note[:1200],
        )

    def _require_autonomy(self, thread_id: str, work_code: str, kind: str) -> None:
        used = self.store.autonomous_launches(thread_id)
        if used < models.MAX_AUTONOMOUS_LAUNCHES:
            return
        human_id, _ = self.store.human_activity(thread_id)
        text = (
            f"Automatic worker launches for this request are used up ({used}/"
            f"{models.MAX_AUTONOMOUS_LAUNCHES}); {kind} for {work_code} was not started."
            " Nothing more starts automatically until the client responds. Tell the client where"
            " things stand, what you tried and what you need them to decide; do not claim the"
            " work is done."
        )
        _, _, created = self.store.ingest_event(
            source="system",
            external_id=f"autonomy-budget:{human_id or thread_id}",
            event_type=models.EVENT_NOTICE,
            thread_id=thread_id,
            actor="system",
            text=text,
            payload={
                "reason": "autonomy_budget_exhausted",
                "action": kind,
                "work_code": work_code,
                "used": used,
                "limit": models.MAX_AUTONOMOUS_LAUNCHES,
            },
            status=models.EVENT_PENDING,
            message_role="system",
        )
        if created:
            self.wake()
        raise ConflictError("autonomy_budget_exhausted")

    @staticmethod
    def _merge_inbox(items: list[dict[str, Any]]) -> str:
        texts = [str(item["text"]).strip() for item in items if str(item.get("text") or "").strip()]
        if not texts:
            return ""
        if len(texts) == 1:
            return texts[0]
        return "Follow-up updates:\n" + "\n".join(f"- {text}" for text in texts)

    def _consume_inbox_text(self, session_id: str) -> str:
        return self._merge_inbox(self.store.consume_inbox(session_id))

    def _spawn_worker(
        self, session: dict[str, Any], work: dict[str, Any], run: WorkerRun
    ) -> None:
        session_id = str(session["id"])
        if self._running_for(session_id):
            raise ConflictError("worker_busy")
        runtime = self.runtime_for_work(work)
        if runtime is None:
            raise WorkerUnavailable("project_runtime_unavailable")
        if runtime.driver is None:
            raise WorkerUnavailable("worker_driver_not_configured")
        self._worker_runtime[session_id] = runtime.key
        self._worker_tasks[session_id] = asyncio.create_task(
            self._watch_worker(session_id, self._brief(work), run)
        )

    def _drain_inbox_and_run(self, session_id: str) -> bool:
        """If a live active session is idle and has queued input, start the next run."""
        if self._running_for(session_id):
            return False
        session = self.store.get_session(session_id)
        if session is None or session["status"] != models.SESSION_ACTIVE:
            return False
        items = self.store.consume_inbox(session_id)
        text = self._merge_inbox(items)
        if not text:
            return False
        work = self.store.get_work(str(session["work_id"]))
        if work is None:
            return False
        runtime = self.runtime_for_work(work)
        if runtime is None or runtime.driver is None:
            return False
        snap = session_snapshot(session)
        brief = self._brief(work)
        driver = runtime.driver
        self._spawn_worker(session, work, lambda: driver.steer(snap, brief, text))
        return True

    async def _watch_worker(
        self, session_id: str, work: WorkSnapshot, run: WorkerRun
    ) -> None:
        task = asyncio.current_task()
        current_run = run
        try:
            while True:
                await current_run()
                session = self.store.get_session(session_id)
                if session is None or session["status"] != models.SESSION_ACTIVE:
                    break
                items = self.store.consume_inbox(session_id)
                text = self._merge_inbox(items)
                if not text:
                    break
                work_row = self.store.get_work(str(session["work_id"]))
                runtime = self.runtime_for_work(work_row) if work_row is not None else None
                if work_row is None or runtime is None or runtime.driver is None:
                    break
                work = self._brief(work_row)
                self.store.record_decision(
                    actor="system",
                    action="followups_dispatched",
                    args={"count": len(items)},
                    result={"ok": True, "count": len(items)},
                    work_id=work.id,
                    session_id=session_id,
                )
                snap = session_snapshot(session)
                driver = runtime.driver
                current_run = lambda snap=snap, work=work, text=text, driver=driver: driver.steer(
                    snap, work, text
                )
        except asyncio.CancelledError:
            self._worker_failed(session_id, work, "worker run cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - a failed run is reported upward, never raised
            self._worker_failed(session_id, work, f"{type(exc).__name__}: {exc}")
            await self._release(session_id, work, "worker failed")
        finally:
            if self._worker_tasks.get(session_id) is task:
                del self._worker_tasks[session_id]
                self._worker_runtime.pop(session_id, None)
            if not self._closing:
                await self._promote_queued()

    async def _release(self, session_id: str, work: WorkSnapshot, reason: str) -> None:
        """Free a session's worker resources; a failed cleanup is logged, never raised."""
        session = self.store.get_session(session_id)
        dropped = self.store.clear_inbox(session_id)
        self.store.release_subscriptions(session_id)
        if dropped:
            self.store.record_decision(
                actor="system",
                action="inbox_dropped",
                args={"session_id": session_id, "count": dropped, "reason": reason},
                result={"ok": True},
                work_id=work.id,
                session_id=session_id,
            )
        runtime = self.runtime_for_work(work)
        driver = runtime.driver if runtime is not None else None
        if session is None or driver is None:
            return
        try:
            await driver.release(session_snapshot(session), work, reason)
        except Exception:
            log.warning("worker release failed for session %s", session_id, exc_info=True)

    def _worker_failed(self, session_id: str, work: WorkSnapshot, error: str) -> None:
        """A worker run died: close what it left open, return the work to ``open``, tell the Router."""
        session = self.store.get_session(session_id)
        if session is None or session["status"] not in (
            models.SESSION_ACTIVE,
            models.SESSION_WAITING,
        ):
            return
        work_id = str(session["work_id"])
        reason = error[:1000]
        for report in self.store.list_reports_for_work(work_id, limit=20):
            if report["status"] == models.REPORT_OPEN and str(report["session_id"]) == session_id:
                self.store.resolve_report(
                    str(report["id"]),
                    status=models.REPORT_REJECTED,
                    decision="reject",
                    actor=session_id,
                    note=f"worker failed: {reason}",
                )
        self.store.update_session_status(session_id, models.SESSION_FAILED)
        current = self.store.get_work(work_id)
        if current is not None and current["status"] in (models.WORK_ACTIVE, models.WORK_WAITING):
            self.store.update_work_status(
                work_id,
                models.WORK_OPEN,
                from_states=(models.WORK_ACTIVE, models.WORK_WAITING),
            )
        failures = self.store.consecutive_worker_failures(work_id)
        event, _ = self.store.enqueue_event(
            source="worker",
            external_id=f"worker-failed:{session_id}",
            event_type=models.EVENT_WORKER_FAILED,
            thread_id=work.thread_id,
            actor=session_id,
            text=f"Worker run for {work.code} failed (failure {failures + 1}): {reason}",
            payload={
                "session_id": session_id,
                "work_id": work_id,
                "work_code": work.code,
                "error": reason,
                "failed": failures + 1,
            },
        )
        self.store.record_decision(
            actor=session_id,
            action="worker_failed",
            args={"session_id": session_id, "work": work.code, "error": reason},
            result={"ok": False, "error": reason, "failed": failures + 1},
            event_id=str(event["id"]),
            work_id=work_id,
            session_id=session_id,
        )
        log.warning("worker session %s for %s failed: %s", session_id, work.code, reason)
        self.wake()

    # ---------------- work / worker orchestration ----------------

    def architecture_summary(self) -> dict[str, Any]:
        """Compact architecture-model status for the Router context (no diagram bodies)."""
        provider = self.architecture_provider
        if not callable(provider):
            return {}
        try:
            ctx = provider({}) or {}
        except Exception:  # noqa: BLE001 - an unreachable model must not break Router turns
            return {}
        if not (isinstance(ctx, dict) and ctx.get("status") == "ready"):
            return {}
        return {
            key: ctx.get(key)
            for key in ("status", "source", "revision", "summary", "diagrams")
            if ctx.get(key) is not None
        }

    def work_architecture(self, work_ref: str) -> dict[str, Any]:
        """Architecture model changes recorded by a work item's submissions."""
        work = self.store.get_work(work_ref)
        if work is None:
            raise ValueError("work_not_found")
        submissions = self.store.list_submissions_for_work(str(work["id"]), limit=100)
        history: list[dict[str, Any]] = []
        diagrams: list[dict[str, Any]] = []
        modeled = False
        latest_summary: dict[str, Any] = {}
        for submission in submissions:
            evidence = submission.get("architecture")
            if not isinstance(evidence, dict) or not evidence:
                continue
            summary = architecture.summarize_changes(evidence)
            modeled = modeled or summary["modeled"]
            history.append({
                "submission_id": submission["id"],
                "status": submission["status"],
                "head_sha": submission["head_sha"],
                "created_at": submission["created_at"],
                "summary": summary,
            })
            if summary["diagrams"] or evidence.get("diagrams") is not None:
                diagrams = [
                    item for item in (evidence.get("diagrams") or [])
                    if isinstance(item, dict) and item.get("path")
                ]
                latest_summary = summary
        return {
            "work": {
                "id": str(work["id"]),
                "code": str(work["code"]),
                "title": str(work["title"]),
                "status": str(work["status"]),
            },
            "modeled": modeled,
            "architecture_status": "ready" if modeled else "absent",
            "base_revision": latest_summary.get("base_revision", ""),
            "after_revision": latest_summary.get("after_revision", ""),
            "diagrams": diagrams,
            "history": history,
            "summary": latest_summary or architecture.summarize_changes({}),
        }

    def list_architecture_works(
        self, *, limit: int = 100, project: str = ""
    ) -> list[dict[str, Any]]:
        """Works whose submissions changed the architecture model, newest first."""
        bounded = models.bounded_limit(limit, 100, 200)
        project_key = str(project or "").strip()
        items: list[dict[str, Any]] = []
        for work in self.store.list_works(limit=200):
            if project_key and str(work.get("project") or "") != project_key:
                continue
            submissions = self.store.list_submissions_for_work(str(work["id"]), limit=50)
            evidence_list = [
                submission for submission in submissions
                if isinstance(submission.get("architecture"), dict) and submission["architecture"]
            ]
            if not evidence_list:
                continue
            latest_submission = None
            latest: dict[str, Any] = {}
            for submission in reversed(evidence_list):
                summary = architecture.summarize_changes(submission["architecture"])
                if summary["diagrams"]:
                    latest_submission, latest = submission, summary
                    break
            if latest_submission is None:
                continue
            paths = [
                {
                    "path": str(item["path"]),
                    "kind": str(item.get("kind") or architecture.diagram_kind(str(item["path"]))),
                    "layer": str(item.get("layer") or architecture.diagram_layer(str(item["path"]))),
                    "file_status": str(item.get("file_status") or "modified"),
                }
                for item in (latest_submission["architecture"].get("diagrams") or [])
                if isinstance(item, dict) and item.get("path")
            ]
            items.append({
                "work": {
                    "id": str(work["id"]), "code": str(work["code"]),
                    "title": str(work["title"]), "status": str(work["status"]),
                },
                "modeled": any(
                    architecture.summarize_changes(item["architecture"])["modeled"]
                    for item in evidence_list
                ),
                "diagrams": latest["diagrams"],
                "added_lines": latest["added_lines"],
                "removed_lines": latest["removed_lines"],
                "annotations_added": latest["annotations_added"],
                "annotations_resolved": latest["annotations_resolved"],
                "base_revision": latest["base_revision"],
                "after_revision": latest["after_revision"],
                "paths": paths,
                "submissions": len(evidence_list),
                "updated_at": max(float(item["created_at"]) for item in evidence_list),
            })
        items.sort(key=lambda item: item["updated_at"], reverse=True)
        return items[:bounded]

    def work_overlaps(self, work_ref: str) -> list[dict[str, Any]]:
        """Unfinished work on the same repository, including other conversations."""
        work = self.store.get_work(str(work_ref or "").strip())
        if work is None:
            raise ValueError("work_not_found")
        return self.store.overlapping_works(work, include_open=True)

    def _coordinate_work(self, work: dict[str, Any]) -> tuple[list[str], str]:
        """Final synchronous gate for overlapping files or competing goals."""
        overlaps = self.store.overlapping_works(work)
        note = models.coordination_note(overlaps)
        if note and not self.store.requires_plan_choice(work["id"]):
            self.store.require_human_plan(work["id"])
            work.update(plan_first=True, plan_approval="human")
        return [item["code"] for item in overlaps], note

    def _start_work_now(self, work: dict[str, Any], note: str) -> tuple[dict[str, Any], dict[str, Any]]:
        runtime = self.runtime_for_work(work)
        if runtime is None:
            raise WorkerUnavailable("project_runtime_unavailable")
        driver = runtime.driver
        if driver is None:
            raise WorkerUnavailable("worker_driver_not_configured")
        session = self.store.start_session(str(work["id"]))
        if work.get("thread_id"):
            self.store.subscribe(str(work["thread_id"]), str(session["id"]))
        self.store.touch_project_session(str(work["session_id"]))
        work_now = self.store.get_work(str(work["id"])) or work
        started = session_snapshot(session)
        brief = self._brief(work_now)
        if note:
            brief = replace(brief, runtime_note=f"{note}\n{brief.runtime_note}".strip())
        self._spawn_worker(session, work_now, lambda: driver.start(started, brief))
        return session, work_now

    async def _dispatch_work(
        self, work_ref: str, *, autonomous: bool = False
    ) -> dict[str, Any]:
        work = self.store.get_work(work_ref)
        if work is None:
            raise ValueError("work_not_found")
        runtime = self.runtime_for_work(work)
        if runtime is None:
            raise WorkerUnavailable("project_runtime_unavailable")
        if runtime.driver is None:
            raise WorkerUnavailable("worker_driver_not_configured")
        if work["status"] != models.WORK_OPEN:
            raise ConflictError(f"work_not_open:{work['status']}")
        await coordination.check_goals(self.store, self.model_client, self.model, work)
        if self._closing or self.runtime_for_work(work) is not runtime:
            raise WorkerUnavailable("project_runtime_unavailable")
        if autonomous:
            self._require_autonomy(str(work["thread_id"] or ""), str(work["code"]), "dispatch")
        overlap, note = self._coordinate_work(work)
        if self._running_worker_count(runtime.key) >= runtime.max_concurrent:
            if not self.store.update_work_status(
                str(work["id"]), models.WORK_QUEUED, from_states=(models.WORK_OPEN,)
            ):
                raise ConflictError("work_not_open")
            return {
                "work_id": str(work["id"]),
                "work_code": str(work["code"]),
                "work_status": models.WORK_QUEUED,
                "session_id": "",
                "session_status": "",
                "project": runtime.key,
                "overlap_with": overlap,
                "coordination_note": note,
                "plan_first": work["plan_first"],
                "plan_approval": work["plan_approval"],
            }
        session, work_now = self._start_work_now(work, note)
        return {
            "work_id": str(work["id"]),
            "work_code": str(work["code"]),
            "work_status": str(work_now["status"]),
            "session_id": str(session["id"]),
            "session_status": str(session["status"]),
            "project": runtime.key,
            "overlap_with": overlap,
            "coordination_note": note,
            "plan_first": work_now["plan_first"],
            "plan_approval": work_now["plan_approval"],
        }

    async def dispatch_work(self, work_ref: str, *, actor: str = "router") -> dict[str, Any]:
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

    async def _promote_queued(self) -> int:
        if not self._any_driver() or self._closing:
            return 0
        promoted = 0
        while True:
            queued = self.store.queued_works(limit=50)
            if not queued:
                break
            started = False
            for work in queued:
                runtime = self.runtime_for_work(work)
                if runtime is None or runtime.driver is None:
                    continue
                if self._running_worker_count(runtime.key) >= runtime.max_concurrent:
                    continue
                try:
                    await coordination.check_goals(self.store, self.model_client, self.model, work)
                    if (self._closing or self.runtime_for_work(work) is not runtime
                            or self._running_worker_count(runtime.key) >= runtime.max_concurrent):
                        continue
                    _, note = self._coordinate_work(work)
                    session, work_now = self._start_work_now(work, note)
                except Exception as exc:  # noqa: BLE001
                    log.warning("could not promote queued work %s: %s", work["code"], exc)
                    continue
                started = True
                promoted += 1
                self.store.record_decision(
                    actor="system",
                    action="work_promoted",
                    args={"work": work["code"], "from": models.WORK_QUEUED},
                    result={"ok": True, "work_status": str(work_now["status"]), "session_id": str(session["id"])},
                    work_id=str(work["id"]),
                    session_id=str(session["id"]),
                )
                break
            if not started:
                break
        return promoted

    async def worker_report(
        self,
        session_id: str,
        *,
        kind: str,
        summary: str,
        proposal: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        session = self.store.get_session(str(session_id))
        if session is None:
            raise ValueError("session_not_found")
        work = self.store.get_work(str(session["work_id"]))
        if (
            work and work["status"] == models.WORK_ACTIVE and session["status"] == models.SESSION_ACTIVE
            and kind == models.REPORT_PLAN and str(summary or "").strip()
        ):
            self._coordinate_work(work)
            if (
                models.plan_scope_warning(proposal or {}, work["scope"])
                and not self.store.requires_plan_choice(work["id"])
            ):
                self.store.require_human_plan(work["id"])
        report, event = self.store.create_report(
            work_id=str(session["work_id"]),
            session_id=str(session_id),
            kind=kind,
            summary=summary,
            proposal=proposal,
        )
        session_info = self.store.get_session(str(session_id))
        self.store.record_decision(
            actor=str(session_id),
            action="worker_report",
            args={
                "kind": kind,
                "summary": summary,
                "proposal": proposal or {},
            },
            result={
                "ok": True,
                "report_id": report["id"],
                "event_id": event["id"],
                "status": report["status"],
                "session_status": session_info["status"] if session_info else "",
            },
            event_id=str(event["id"]),
            work_id=str(session["work_id"]),
            session_id=str(session_id),
            report_id=str(report["id"]),
        )
        if work is not None:
            self.store.touch_project_session(str(work["session_id"]))
        self.wake()
        return self.store.get_report(str(report["id"])) or report

    async def worker_submit(
        self,
        session_id: str,
        *,
        branch: str = "",
        head_sha: str = "",
        base_sha: str = "",
        changed_files: list[str] | None = None,
        verification: dict[str, Any] | None = None,
        architecture: dict[str, Any] | None = None,
        summary: str = "",
    ) -> dict[str, Any]:
        session = self.store.get_session(str(session_id))
        if session is None:
            raise ValueError("session_not_found")
        work = self.store.get_work(str(session["work_id"]))
        if work is None:
            raise ValueError("work_not_found")
        # A submission normally moves the session out of active. Leave it active if a
        # follow-up arrived mid-run so _watch_worker can drain the inbox on this branch.
        # No await separates the inbox check from create_submission.
        if session["status"] == models.SESSION_ACTIVE and self._running_for(str(session_id)):
            pending = self.store.pending_inbox(str(session_id))
            if pending:
                result = {"status": "deferred", "pending": len(pending)}
                self.store.record_decision(
                    actor=str(session_id),
                    action="submission_deferred",
                    args={"head_sha": head_sha},
                    result={"ok": True, **result},
                    work_id=str(work["id"]),
                    session_id=str(session_id),
                )
                return result
        scope_check = models.check_scope(changed_files or [], work.get("scope") or {})
        submit_runtime = self.runtime_for_work(work) or self.default_runtime
        submit_delivery = submit_runtime.delivery
        submission = self.store.create_submission(
            work_id=str(session["work_id"]),
            session_id=str(session_id),
            branch=branch,
            head_sha=head_sha,
            base_sha=base_sha,
            changed_files=changed_files,
            verification=verification,
            scope_check=scope_check,
            architecture=architecture,
            summary=summary,
            project=str(work.get("project") or submit_runtime.key),
            repository=str(work.get("repository") or submit_runtime.repository),
            delivery_required=submit_delivery is not None,
            delivery_command=list(submit_delivery.command) if submit_delivery is not None else [],
        )
        state = (
            str((verification or {}).get("state"))
            if isinstance(verification, dict)
            else ""
        )
        review = verification.get("acceptance") if isinstance(verification, dict) else None
        notice = ":"
        runtime = self.runtime_for_work(work) or self.default_runtime
        if runtime.acceptance_mode != "off" and isinstance(review, dict):
            gaps = [i["evidence"] for i in review.get("items", []) if i["state"] != "met"]
            gaps.extend(
                c["reason"] for c in review.get("quality", {}).get("checks", [])
                if c["verdict"] in ("block", "uncertain")
            )
            for suite in review.get("independent", []):
                if suite["state"] != "passed":
                    gaps.append(suite.get("reason") or f"Independent examples failed: {suite['name']}")
            detail = " / ".join(gaps) or review.get("reason", "")
            notice = (
                f". Overall checks {review.get('state')} after {review.get('repairs', 0)} repairs. "
                f"Code review: {review.get('quality', {}).get('state', 'not reported')}. "
                f"{detail[:400]}"
            )
        event, _ = self.store.enqueue_event(
            source="worker",
            external_id=f"submission:{submission['id']}",
            event_type=models.EVENT_SUBMISSION,
            thread_id=str(work.get("thread_id") or ""),
            actor=str(session_id),
            text=f"{work['code']} submitted ({state or 'verification not reported'}){notice}"
            f" {' '.join(str(summary or '').split())[:300]}",
            payload={
                "submission_id": submission["id"],
                "work_id": str(session["work_id"]),
                "work_code": str(work["code"]),
                "session_id": str(session_id),
                "branch": branch,
                "head_sha": head_sha,
                "changed_files": changed_files or [],
                "verification": verification or {},
                "scope_check": scope_check,
                "architecture": _summarize_architecture(architecture),
            },
        )
        self.store.record_decision(
            actor=str(session_id),
            action="worker_submit",
            args={
                "branch": branch,
                "head_sha": head_sha,
                "base_sha": base_sha,
                "changed_files": changed_files or [],
                "scope_check": scope_check,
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
        self.store.touch_project_session(str(work["session_id"]))
        self.wake()
        if runtime.delivery and runtime.delivery.preview_eligible(submission):
            try:
                await self.deliver(work["code"], "preview", actor="system",
                                   head_sha=head_sha, submission_id=submission["id"])
            except ConflictError:
                # A failed deployment remains reviewable and retryable on the same SHA.
                pass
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
        if value == "request_changes" and not str(note or "").strip():
            raise ValueError("note is required for request_changes")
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
                "worker_session_id": str(session["id"]),
                "session_status": str(session["status"]),
                "resumed": False,
            }
        if work["status"] != models.WORK_WAITING or session["status"] != models.SESSION_WAITING:
            raise ConflictError("plan_subject_not_waiting")
        if autonomous and work["plan_approval"] != "human":
            # Another assignment may have started after this report was filed.
            self._coordinate_work(work)
        if autonomous and str(work.get("plan_approval") or "router") != "router":
            raise ConflictError("human_plan_approval_required")
        if value == "approve" and models.plan_scope_warning(report["proposal"], work["scope"]):
            raise ConflictError("plan_out_of_scope")
        runtime = self.runtime_for_work(work)
        driver = runtime.driver if runtime is not None else None
        if value != "reject" and driver is None:
            raise WorkerUnavailable("worker_driver_not_configured")
        if autonomous and value != "reject":
            self._require_autonomy(str(work["thread_id"] or ""), str(work["code"]), "decide_report")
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
                str(session["id"]), models.SESSION_RELEASED, from_states=(models.SESSION_WAITING,)
            ):
                raise ConflictError("plan_subject_not_waiting")
            await self._release(str(session["id"]), self._brief(work), "plan rejected")
            resolved = self.store.get_report(str(report["id"])) or resolved
            return {
                "ok": True,
                "report": resolved,
                "work_id": str(work["id"]),
                "work_code": str(work["code"]),
                "work_status": models.WORK_CANCELLED,
                "worker_session_id": str(session["id"]),
                "session_status": models.SESSION_RELEASED,
                "resumed": False,
            }
        if not self.store.update_work_status(
            str(work["id"]), models.WORK_ACTIVE, from_states=(models.WORK_WAITING,)
        ) or not self.store.update_session_status(
            str(session["id"]), models.SESSION_ACTIVE, from_states=(models.SESSION_WAITING,)
        ):
            raise ConflictError("plan_subject_not_waiting")
        work_now = self.store.get_work(str(work["id"])) or work
        session_now = self.store.get_session(str(session["id"])) or session
        extra = self._consume_inbox_text(str(session["id"]))
        effective_note = f"{note}\n\n{extra}".strip() if extra else note
        resumed_session = session_snapshot(session_now)
        resumed_work = self._brief(work_now)
        plan = report_snapshot(resolved)
        self._spawn_worker(
            session_now,
            work_now,
            lambda: driver.resume(resumed_session, resumed_work, plan, value, effective_note),
        )
        return {
            "ok": True,
            "report": self.store.get_report(str(report["id"])) or resolved,
            "work_id": str(work["id"]),
            "work_code": str(work_now["code"]),
            "work_status": str(work_now["status"]),
            "worker_session_id": str(session["id"]),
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
        result = await self._decide_report(report_ref, decision, actor=actor, note=note)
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
            session_id=str(result.get("worker_session_id") or ""),
            report_id=str(report.get("id") or report_ref),
        )
        return result

    @serialized
    async def _steer_worker(
        self, work_ref: str, text: str, *, autonomous: bool = False, source_id: str = ""
    ) -> dict[str, Any]:
        clean = str(text or "").strip()[:4000]
        if not clean:
            raise ValueError("steer text is required")
        work = self.store.get_work(work_ref)
        if work is None:
            raise ValueError("work_not_found")
        session = self.store.live_session_for_work(str(work["id"]))
        if session is None or session["status"] not in models.LIVE_SESSION_STATUSES:
            raise ConflictError("no_active_worker")
        runtime = self.runtime_for_work(work)
        driver = runtime.driver if runtime is not None else None
        if driver is None:
            raise WorkerUnavailable("worker_driver_not_configured")
        if autonomous:
            self._require_autonomy(str(work["thread_id"] or ""), str(work["code"]), "steer_worker")
        self.store.enqueue_inbox(str(session["id"]), clean, kind="steer", source_event_id=source_id)
        queued = True
        if session["status"] == models.SESSION_ACTIVE and not self._running_for(str(session["id"])):
            items = self.store.consume_inbox(str(session["id"]))
            combined = self._merge_inbox(items)
            snap = session_snapshot(session)
            brief = self._brief(work)
            self._spawn_worker(session, work, lambda: driver.steer(snap, brief, combined))
            queued = False
        return {
            "work_id": str(work["id"]),
            "work_code": str(work["code"]),
            "work_status": str(work["status"]),
            "session_id": str(session["id"]),
            "session_status": str(session["status"]),
            "queued": queued,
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

    @serialized
    async def deliver(
        self, work_ref: str, action: str, *, actor: str, head_sha: str, submission_id: str,
    ) -> dict:
        work = self.store.get_work(work_ref)
        if not work:
            raise ValueError("work_not_found")
        sub = self.store.latest_submission_for_work(work["id"])
        if not sub:
            raise ConflictError("no_pending_submission")
        delivery, problem = self._submission_delivery_problem(work, sub)
        if problem:
            raise ConflictError(problem)
        if not delivery:
            raise ConflictError("delivery_disabled")
        delivery.check(sub, head_sha, submission_id)
        if action == "preview" and work["status"] == models.WORK_REVIEW:
            return await delivery.preview(sub, actor)
        if action == "release" and work["status"] == models.WORK_DONE:
            return await delivery.release(sub, actor)
        raise ConflictError("delivery_invalid_state")

    @serialized
    async def review(
        self,
        work_ref: str,
        decision: str,
        *,
        actor: str,
        note: str = "",
        override: bool = False,
        head_sha: str = "",
        submission_id: str = "",
    ) -> dict[str, Any]:
        """A person's verdict on a submitted change: approve, reject, or send it back."""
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
        runtime = self.runtime_for_work(work)
        driver = runtime.driver if runtime is not None else None
        delivery, delivery_problem = self._submission_delivery_problem(work, submission)
        if delivery_problem:
            raise ConflictError(delivery_problem)
        if value == "request_changes" and driver is None:
            raise WorkerUnavailable("worker_driver_not_configured")
        target = self.store.submission_target(str(submission["id"]))
        delivery_required = bool(target and target.get("delivery_required"))
        if delivery_required or delivery is not None:
            if delivery is None:
                raise ConflictError("delivery_target_unavailable")
            delivery.check(submission, head_sha, submission_id)
            if override:
                raise ConflictError("gate_blocked")
            if self._running_for(submission["session_id"]):
                raise ConflictError("worker_busy")
            if value == "approve":
                state = delivery.current(submission)
                if state.get("state") == "ready" and not delivery.preview_verified(submission, state):
                    raise ConflictError("preview_not_verified")
        elif (submission_id and submission_id != submission["id"]) or (
            head_sha and head_sha != submission["head_sha"]
        ):
            # Older review-only clients omit version fields. If a client supplies
            # one, a tab switch or resubmission must never retarget its verdict.
            raise ConflictError("delivery_stale")
        blocked_reasons: list[str] = []
        if value == "approve":
            verification = models.effective_verification(submission)
            scope = models.effective_scope(submission)
            if str(verification.get("state") or "skipped") == "failed":
                blocked_reasons.append("verification_failed")
            if str(scope.get("state") or "skipped") == "violated":
                blocked_reasons.append("scope_violated")
            if self.store.pending_inbox(str(submission["session_id"])):
                blocked_reasons.append("pending_followups")
            if blocked_reasons and not override:
                raise ConflictError("gate_blocked")
            if blocked_reasons and override and not clean_note:
                raise ValueError("note is required for override")
        session = self.store.get_session(str(submission["session_id"]))
        if delivery is not None:
            if value == "approve":
                result = await delivery.integrate(submission, clean_actor)
                if result["state"] in ("conflict", "stale"):
                    require_base = getattr(driver, "require_base", None)
                    if not callable(require_base):
                        raise WorkerUnavailable("worker_update_not_supported")
                    require_base(submission["session_id"], result["target_sha"])
                    value = "request_changes"
                    reason = "合并冲突" if result["state"] == "conflict" else "目标分支已更新"
                    clean_note = f"{reason}，请合入最新基线，保留双方改动并重新提交验收。"
            if value != "approve":
                await delivery.close(submission, clean_actor)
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
            override=bool(override and value == "approve"),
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
            self.store.record_decision(
                actor=clean_actor,
                action="review",
                args={"work": work_ref, "decision": value, "note": clean_note},
                result={
                    "ok": True,
                    "work_status": str(work_now["status"]),
                    "submission_id": resolved["id"],
                    "submission_status": resolved["status"],
                    "resumed": True,
                },
                work_id=str(work["id"]),
                session_id=str(submission["session_id"]),
            )
            extra = self._consume_inbox_text(str(session_now["id"]))
            effective_note = f"{clean_note}\n\n{extra}".strip() if extra else clean_note
            active_session = session_snapshot(session_now)
            active_work = self._brief(work_now)
            self._spawn_worker(
                session_now,
                work_now,
                lambda: driver.steer(active_session, active_work, effective_note),
            )
            return {
                "ok": True,
                "work_id": str(work["id"]),
                "work_code": str(work_now["code"]),
                "work_status": str(work_now["status"]),
                "submission": resolved,
                "session_id": str(submission["session_id"]),
                "session_status": str(session_now["status"]),
                "resumed": True,
            }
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
                "override": bool(resolved.get("review_override")),
            },
            work_id=str(work["id"]),
            session_id=str(submission["session_id"]),
        )
        if value == "approve" and blocked_reasons and override:
            self.store.record_decision(
                actor=clean_actor,
                action="gate_overrides",
                args={"work": work_ref, "submission_id": resolved["id"], "reasons": blocked_reasons},
                result={"ok": True, "note": clean_note},
                work_id=str(work["id"]),
                session_id=str(submission["session_id"]),
            )
        if session is not None:
            await self._release(
                str(session["id"]), self._brief(work_now), f"review {value}"
            )
        return result

    @serialized
    async def verify_submission(self, work_ref: str, *, actor: str = "operator") -> dict[str, Any]:
        work = self.store.get_work(work_ref)
        if work is None:
            raise ValueError("work_not_found")
        if work["status"] != models.WORK_REVIEW:
            raise ConflictError(f"work_not_in_review:{work['status']}")
        submission = self.store.pending_submission_for_work(str(work["id"]))
        if submission is None:
            raise ConflictError("no_pending_submission")
        runtime = self.runtime_for_work(work)
        driver = runtime.driver if runtime is not None else None
        if driver is None:
            raise WorkerUnavailable("worker_driver_not_configured")
        verify_fn = getattr(driver, "verify", None)
        if not callable(verify_fn):
            raise WorkerVerifyUnsupported("worker_verify_not_supported")
        session = self.store.get_session(str(submission["session_id"]))
        if session is None:
            raise RuntimeError("session_not_found")
        raw = await verify_fn(session_snapshot(session), self._brief(work))
        data = dict(raw) if isinstance(raw, dict) else {"state": "failed", "log_tail": str(raw)[-1000:]}
        rerun = {
            "state": str(data.get("state") or "failed"),
            "command": str(data.get("command") or ""),
            "exit_code": data.get("exit_code"),
            "log_tail": str(data.get("log_tail") or "")[-4000:],
            "actor": actor,
            "at": time.time(),
        }
        original = submission.get("verification") or {}
        if original.get("checks") is not None:
            required = {c["name"] for c in original["checks"]}
            completed = {c["name"] for c in data.get("checks", [])}
            if required - completed or data.get("checks") is None:
                rerun["state"] = "failed"
                rerun["log_tail"] = "Rerun omitted required checks. Restore the verification rules."
        for key in ("checks", "uncovered"):
            if isinstance(data.get(key), list):
                rerun[key] = data[key]
        # Test reruns cannot erase a semantic failure on the submitted revision.
        previous = models.effective_verification(submission).get("acceptance") or original.get("acceptance")
        acceptance_mode = runtime.acceptance_mode if runtime is not None else self.acceptance_mode
        if previous:
            rerun["acceptance"] = previous
            if previous.get("independent") and acceptance_mode == "off":
                rerun["state"] = "failed"
                rerun["log_tail"] = "Independent checks are disabled. Restore the original settings."
            if (
                acceptance_mode != "off"
                and not any(i["state"] == "missing" for i in previous["items"])
                and not acceptance.quality_blockers(previous)
                and rerun["state"] == "passed" and not self.store.pending_inbox(session["id"])
            ):
                await acceptance.assess(
                    runtime.core, runtime.driver, self._brief(work), session["id"],
                    submission["head_sha"], submission["changed_files"], rerun, rerun=True,
                )
            if rerun["acceptance"]["state"] != "passed" or rerun["state"] != "passed":
                rerun["state"] = "failed"
        updated = self.store.set_verification_rerun(str(submission["id"]), rerun) or submission
        self.store.record_decision(
            actor=actor,
            action="verify",
            args={"work": work_ref, "submission_id": str(submission["id"])},
            result={"ok": True, "state": rerun["state"], "exit_code": rerun["exit_code"]},
            work_id=str(work["id"]),
            session_id=str(submission["session_id"]),
        )
        delivery = runtime.delivery if runtime is not None else None
        if (
            delivery and delivery.current(updated)["state"] == "waiting"
            and delivery.preview_eligible(updated)
        ):
            # verify_submission already owns the work lock.
            try:
                await delivery.preview(updated, "system")
            except ConflictError:
                pass  # Same retryable deployment failure as a first submission.
        return updated

    @serialized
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
            runtime = self.runtime_for_work(work)
            delivery = runtime.delivery if runtime is not None else None
            if delivery:
                await delivery.close(submission, clean_actor)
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
                models.WORK_QUEUED,
                models.WORK_ACTIVE,
                models.WORK_WAITING,
                models.WORK_REVIEW,
            ),
        ):
            raise ConflictError("work_already_closed")
        if session is not None:
            self.store.update_session_status(str(session["id"]), models.SESSION_RELEASED)
            running = self._worker_tasks.get(str(session["id"]))
            if running is not None and not running.done():
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)
            await self._release(str(session["id"]), self._brief(work), "work cancelled")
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

    async def correct_work(
        self,
        work_ref: str,
        *,
        actor: str,
        title: str | None = None,
        summary: str | None = None,
        acceptance: list[str] | None = None,
        scope: dict[str, Any] | None = None,
        plan_first: bool | None = None,
        plan_approval: str | None = None,
    ) -> dict[str, Any]:
        """Create a clean follow-up work with confirmed rules and keep the old record."""
        clean_actor = str(actor or "").strip()
        if not clean_actor:
            raise ValueError("actor is required")
        old = self.store.get_work(str(work_ref or "").strip())
        if old is None:
            raise ValueError("work_not_found")
        old_session = self.store.get_project_session(str(old["session_id"]))
        thread_id = str(old.get("thread_id") or "")
        clean_title = " ".join(str(title if title is not None else old["title"]).split())[:200]
        if not clean_title:
            raise ValueError("work title is required")
        clean_summary = str(summary if summary is not None else old.get("summary") or "")
        clean_acceptance = list(acceptance if acceptance is not None else old.get("acceptance") or [])
        clean_scope = dict(scope if scope is not None else old.get("scope") or {})
        clean_plan_first = bool(old.get("plan_first")) if plan_first is None else bool(plan_first)
        clean_approval = str(
            plan_approval if plan_approval is not None else old.get("plan_approval") or "router"
        ).strip().lower()
        if clean_approval not in ("human", "router"):
            raise ValueError("invalid plan approval")
        session = self.store.create_project_session(
            title=f"{(old_session or {}).get('title') or clean_title}（修正）"[:200],
            goal=clean_summary,
        )
        if thread_id:
            self.store.attach_thread(str(session["id"]), thread_id)
        new = self.store.create_work(
            session_id=str(session["id"]),
            thread_id=thread_id,
            title=clean_title,
            summary=clean_summary,
            acceptance=clean_acceptance,
            scope=clean_scope,
            plan_first=clean_plan_first,
            origin_event_id=str(old.get("origin_event_id") or ""),
            project=str(old.get("project") or ""),
            repository=str(old.get("repository") or ""),
            plan_approval=clean_approval,
        )
        event, _ = self.store.enqueue_event(
            source="console",
            external_id=f"work-filed:{new['id']}",
            event_type=models.EVENT_WORK_FILED,
            thread_id=thread_id,
            actor=clean_actor,
            text=f"{clean_actor} filed corrected work {new['code']} (supersedes {old['code']})",
            payload={
                "work_id": str(new["id"]),
                "work_code": str(new["code"]),
                "session_id": str(session["id"]),
                "session_code": str(session["code"]),
                "project": str(old.get("project") or ""),
                "project_title": self.project_info(str(old.get("project") or ""))["project_title"],
                "repository": str(old.get("repository") or ""),
                "supersedes": str(old["code"]),
            },
        )
        superseded = False
        if old["status"] not in (models.WORK_DONE, models.WORK_CANCELLED):
            try:
                await self.cancel_work(
                    str(old["code"]), actor=clean_actor, note=f"修正后新建 {new['code']}",
                )
                superseded = True
            except ConflictError:
                superseded = False
        original_event = (
            self.store.get_event(str(old.get("origin_event_id") or ""))
            if old.get("origin_event_id") else None
        )
        self.store.record_decision(
            actor=clean_actor,
            action="correct_work",
            args={
                "work": str(old["code"]),
                "new_work": str(new["code"]),
                "old_rules": {
                    "acceptance": old.get("acceptance") or [],
                    "scope": old.get("scope") or {},
                },
                "new_rules": {"acceptance": clean_acceptance, "scope": clean_scope},
            },
            result={"ok": True, "work_code": str(new["code"]), "superseded": superseded},
            work_id=str(old["id"]),
        )
        self.wake()
        return {
            "ok": True,
            "work": self.work_view(new),
            "code": str(new["code"]),
            "session": session,
            "event_id": str(event["id"]),
            "superseded": str(old["code"]) if superseded else "",
            "old_status": str(old["status"]),
            "carried": {
                "request": str((original_event or {}).get("text") or "")[:2000],
                "title": clean_title,
                "summary": clean_summary,
                "acceptance": clean_acceptance,
                "scope": clean_scope,
                "project": str(old.get("project") or ""),
                "repository": str(old.get("repository") or ""),
                "plan_first": clean_plan_first,
                "plan_approval": clean_approval,
            },
        }

    # ---------------- memory and todos ----------------

    def remember_memory(
        self,
        *,
        content: str,
        scope: str = "global",
        scope_id: str = "",
        tags: list[str] | None = None,
        pinned: bool = False,
        actor: str = "user",
        source: str = "",
    ) -> dict[str, Any]:
        memory = self.store.remember(
            scope=scope,
            content=redact.redact_text(content),
            scope_id=scope_id,
            tags=tags,
            source=source or f"human:{actor}",
            created_by=actor,
            pinned=pinned,
        )
        self.store.record_decision(
            actor=actor,
            action="remember",
            args={"scope": scope, "scope_id": scope_id, "tags": tags or [], "pinned": pinned},
            result={"ok": True, "memory_id": memory["id"]},
        )
        return memory

    def update_memory(
        self,
        memory_id: str,
        *,
        content: str | None = None,
        tags: list[str] | None = None,
        pinned: bool | None = None,
        actor: str = "user",
    ) -> dict[str, Any]:
        updated = self.store.update_memory(
            memory_id,
            content=redact.redact_text(content) if content is not None else None,
            tags=tags,
            pinned=pinned,
        )
        if updated is None:
            raise ValueError("memory_not_found")
        self.store.record_decision(
            actor=actor,
            action="memory_updated",
            args={"memory_id": memory_id, "pinned": pinned, "tags": tags},
            result={"ok": True},
        )
        return updated

    def forget_memory(self, memory_id: str, *, actor: str = "user") -> None:
        if not self.store.forget(memory_id):
            raise ValueError("memory_not_found")
        self.store.record_decision(
            actor=actor,
            action="forget",
            args={"memory_id": memory_id},
            result={"ok": True},
        )

    def list_memories(
        self,
        *,
        query: str = "",
        scope: str = "",
        scope_id: str = "",
        limit: int = 50,
        pinned: bool | None = None,
    ) -> list[dict[str, Any]]:
        resolved = str(scope_id or "").strip()
        if resolved and scope == "session":
            session = self.store.get_project_session(resolved)
            if session is not None:
                resolved = str(session["id"])
        elif resolved and scope == "work":
            work = self.store.get_work(resolved)
            if work is not None:
                resolved = str(work["id"])
        return self.store.recall_memories(
            query, scope=scope, scope_id=resolved, limit=limit, pinned=pinned
        )

    def todos(self) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        cache_sessions: dict[str, dict[str, Any] | None] = {}

        def session_info(session_id: str) -> dict[str, Any]:
            if session_id not in cache_sessions:
                cache_sessions[session_id] = self.store.get_project_session(session_id)
            session = cache_sessions[session_id] or {}
            return {"id": session_id, "code": session.get("code", ""), "title": session.get("title", "")}

        for report in self.store.list_open_reports(limit=200):
            if report["kind"] == models.REPORT_PROGRESS:
                continue
            work = self.store.get_work(str(report["work_id"]))
            if work is None:
                continue
            items.append(
                {
                    "kind": "report",
                    "report_kind": report["kind"],
                    "id": str(report["id"]),
                    "title": str(report["summary"])[:160],
                    "work_id": str(work["id"]),
                    "work_code": str(work["code"]),
                    "project_session": session_info(str(work["session_id"])),
                    "thread_id": str(work.get("thread_id") or ""),
                    "created_at": report["created_at"],
                    "age_seconds": max(0.0, time.time() - float(report["created_at"])),
                }
            )
        for work in self.store.list_works(statuses=[models.WORK_REVIEW], limit=200):
            submission = self.store.pending_submission_for_work(str(work["id"]))
            if submission is None:
                continue
            verification = models.effective_verification(submission)
            scope = models.effective_scope(submission)
            pending = self.store.followups_for_work(str(work["id"])).get("pending", 0)
            blocked = (
                pending > 0
                or str(verification.get("state") or "skipped") == "failed"
                or str(scope.get("state") or "skipped") == "violated"
            )
            items.append(
                {
                    "kind": "submission",
                    "id": str(submission["id"]),
                    "title": str(work["title"])[:160],
                    "work_id": str(work["id"]),
                    "work_code": str(work["code"]),
                    "project_session": session_info(str(work["session_id"])),
                    "thread_id": str(work.get("thread_id") or ""),
                    "verification_state": str(verification.get("state") or "skipped"),
                    "scope_state": str(scope.get("state") or "skipped"),
                    "blocked": blocked,
                    "pending_followups": pending,
                    "created_at": submission["created_at"],
                    "age_seconds": max(0.0, time.time() - float(submission["created_at"])),
                }
            )
        for event in self.store.recent_events(limit=200):
            if event["status"] != models.EVENT_FAILED:
                continue
            items.append(
                {
                    "kind": "failed_event",
                    "id": str(event["id"]),
                    "title": str(event["text"])[:160],
                    "event_type": str(event["type"]),
                    "thread_id": str(event["thread_id"]),
                    "attempts": int(event["attempts"]),
                    "created_at": event["created_at"],
                    "age_seconds": max(0.0, time.time() - float(event["updated_at"])),
                }
            )
        for finding in self.store.list_findings(status="open", limit=100):
            items.append(
                {
                    "kind": "finding",
                    "id": str(finding["id"]),
                    "finding_key": str(finding["key"]),
                    "severity": str(finding["severity"]),
                    "title": str(finding["summary"])[:160],
                    "created_at": finding["created_at"],
                    "age_seconds": max(0.0, time.time() - float(finding["created_at"])),
                }
            )
        listed_reports = {item["id"] for item in items if item["kind"] == "report"}
        for question in self.store.list_questions():
            if question.get("report_id") in listed_reports:
                continue  # One plan has two entry points but only one pending decision.
            items.append(
                {
                    "kind": "question",
                    "id": str(question["id"]),
                    "title": str(question["question"])[:160],
                    "header": str(question.get("header") or ""),
                    "thread_id": str(question.get("thread_id") or ""),
                    "created_at": float(question.get("created_at") or 0),
                    "age_seconds": max(
                        0.0, time.time() - float(question.get("created_at") or time.time())
                    ),
                }
            )
        items.sort(key=lambda item: float(item.get("created_at") or 0.0))
        counts = {
            "reports": sum(1 for i in items if i["kind"] == "report"),
            "submissions": sum(1 for i in items if i["kind"] == "submission"),
            "questions": sum(1 for i in items if i["kind"] == "question"),
            "failed_events": sum(1 for i in items if i["kind"] == "failed_event"),
            "findings": sum(1 for i in items if i["kind"] == "finding"),
            "total": len(items),
        }
        return {"todos": items, "counts": counts}

    # ---------------- summaries ----------------

    async def _maybe_summarize_threads(self, thread_ids: set[str]) -> None:
        if self.thread_summary_after <= 0 or self.model_client is None:
            return
        for thread_id in thread_ids:
            thread = self.store.get_thread(thread_id)
            if thread is None:
                continue
            messages = self.store.model_history(
                thread_id, after=str(thread.get("summary_upto_message_id") or ""), limit=400
            )
            if len(messages) <= self.thread_summary_after:
                continue
            keep = min(5, max(1, self.thread_summary_after // 2))
            to_summarize = messages[:-keep]
            if not to_summarize:
                continue
            lines = "\n".join(
                f"{m['role']} ({m['author'] or '-'}): {m['content']}" for m in to_summarize
            )
            prompt = [
                {
                    "role": "system",
                    "content": (
                        "You summarize a conversation between a client and the Router. Keep"
                        " decisions, constraints, open questions and object codes (S-XXXXXX,"
                        " W-XXXXXX). Reply with a compact plain-text summary only, no JSON."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Previous summary:\n{thread.get('summary') or '(none)'}\n\n"
                    f"New messages:\n{lines[:20000]}",
                },
            ]
            try:
                result = await self.model_client.complete(self.model, prompt)
                summary = " ".join(str(result.content or "").split())[:4000]
                if not summary:
                    continue
                self.store.set_thread_summary(thread_id, summary, str(to_summarize[-1]["id"]))
                self.store.record_decision(
                    actor="router",
                    action="summarize_thread",
                    args={"thread_id": thread_id, "upto": str(to_summarize[-1]["id"]), "count": len(to_summarize)},
                    result={"ok": True},
                )
            except Exception as exc:  # noqa: BLE001 - summary failure falls back to clipping
                log.warning("thread summary failed for %s: %s", thread_id, exc)
                self.store.record_decision(
                    actor="router",
                    action="summarize_thread",
                    args={"thread_id": thread_id},
                    result={"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                )

    async def _maybe_summarize_sessions(self, session_ids: set[str]) -> None:
        if self.thread_summary_after <= 0 or self.model_client is None:
            return
        threshold = max(8, min(20, self.thread_summary_after))
        for session_id in session_ids:
            session = self.store.get_project_session(session_id)
            if session is None:
                continue
            since = float(session.get("summary_upto_at") or 0.0) or float(
                session.get("created_at") or 0.0
            )
            works, decisions = self.store.session_activity_since(session_id, since)
            if len(works) + len(decisions) < threshold:
                continue
            now = time.time()
            work_lines = "\n".join(
                f"- {w['code']} [{w['status']}] {w['title']}" for w in works
            )[:6000]
            decision_lines = "\n".join(
                f"- {d.get('created_at')}: {d.get('actor')} {d.get('action')}"
                f" {str(d.get('result'))[:200]}"
                for d in decisions
            )[:6000]
            prompt = [
                {
                    "role": "system",
                    "content": (
                        "You maintain a compact summary of a project session (its goal, works,"
                        " decisions and open items) for a manager agent. Keep object codes"
                        " (S-XXXXXX, W-XXXXXX), decisions and next steps. Reply with a compact"
                        " plain-text summary only, no JSON."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Session {session['code']} {session['title']}\n"
                        f"Goal: {session.get('goal') or '(none)'}\n"
                        f"Previous summary:\n{session.get('summary') or '(none)'}\n\n"
                        f"Changed works:\n{work_lines or '(none)'}\n\n"
                        f"New decisions:\n{decision_lines or '(none)'}"
                    ),
                },
            ]
            try:
                result = await self.model_client.complete(self.model, prompt)
                summary = " ".join(str(result.content or "").split())[:4000]
                if not summary:
                    continue
                self.store.update_project_session_summary(session_id, summary, now)
                self.store.record_decision(
                    actor="router",
                    action="summarize_session",
                    args={
                        "session": str(session["code"]),
                        "works": len(works),
                        "decisions": len(decisions),
                    },
                    result={"ok": True, "session_code": str(session["code"])},
                )
            except Exception as exc:  # noqa: BLE001 - summary failure must not break the turn
                log.warning("session summary failed for %s: %s", session_id, exc)
                self.store.record_decision(
                    actor="router",
                    action="summarize_session",
                    args={"session": str(session["code"])},
                    result={"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                )

    # ---------------- Watchdog external control loop (Phase 3) ----------------

    def watchdog_brief(self) -> dict[str, Any]:
        """A redacted snapshot for the Watchdog: counts, stuck work and failures."""
        now = time.time()
        threshold = self.waiting_remind_after_s
        stalled: list[dict[str, Any]] = []
        for session_id, task in list(self._worker_tasks.items()):
            if task.done():
                continue
            session = self.store.get_session(session_id)
            if session is None or session["status"] != models.SESSION_ACTIVE:
                continue
            work = self.store.get_work(str(session["work_id"]))
            if work is None:
                continue
            last = max(
                float(session["updated_at"]),
                self.store.last_worker_activity(session_id, str(work["id"])),
            )
            if threshold and now - last >= threshold:
                stalled.append(
                    {
                        "session_id": session_id,
                        "work_code": work["code"],
                        "idle_seconds": int(now - last),
                    }
                )
        recent_failures = self.store.recent_decisions_since(now - 3600, action="worker_failed", limit=200)
        state = self.state()
        return {
            "generated_at": now,
            "state": state,
            "failed_events": [
                {
                    "id": e["id"],
                    "type": e["type"],
                    "attempts": e["attempts"],
                    "thread_id": e["thread_id"],
                }
                for e in self.store.recent_events(limit=50)
                if e["status"] == models.EVENT_FAILED
            ],
            "stalled_workers": stalled,
            "queued_works": [
                {"code": w["code"], "session_id": w["session_id"]}
                for w in self.store.queued_works(limit=50)
            ],
            "recent_worker_failures": [
                {
                    "work_id": d["work_id"],
                    "error": str(d["result"].get("error", ""))[:200],
                    "created_at": d["created_at"],
                }
                for d in recent_failures
            ],
            "open_findings": self.store.open_finding_count(),
        }

    async def run_watchdog_once(self, *, now: float | None = None) -> dict[str, Any]:
        """Deterministic liveness/anomaly checks + optional model triage."""
        brief = self.watchdog_brief()
        findings: dict[str, dict[str, Any]] = {}

        failed_events = brief["failed_events"]
        if failed_events:
            findings["failed_events"] = {
                "severity": "warning",
                "summary": f"{len(failed_events)} event(s) failed permanently and wait for retry",
                "detail": {"event_ids": [e["id"] for e in failed_events[:20]]},
            }
        if brief["stalled_workers"]:
            for item in brief["stalled_workers"]:
                key = f"stalled_worker:{item['session_id']}"
                findings[key] = {
                    "severity": "warning",
                    "summary": f"Worker for {item['work_code']} has been idle for {item['idle_seconds']}s",
                    "detail": item,
                }
        blocked_queued = [
            work for work in brief["queued_works"]
            if (rt := self.runtime_for_work(work)) is None or rt.driver is None
        ]
        if blocked_queued:
            findings["queued_without_driver"] = {
                "severity": "error",
                "summary": f"{len(blocked_queued)} queued work(s) have no worker driver configured",
                "detail": {"works": [w["code"] for w in blocked_queued[:20]]},
            }
        recent_failures = brief["recent_worker_failures"]
        if len(recent_failures) >= 3:
            findings["worker_failure_storm"] = {
                "severity": "warning",
                "summary": f"{len(recent_failures)} worker failure(s) in the last hour",
                "detail": {"count": len(recent_failures)},
            }
        attempts_rows = [
            e
            for e in self.store.recent_events(limit=200)
            if e["status"] == "pending" and int(e["attempts"]) >= 3
        ]
        if len(attempts_rows) >= 5:
            findings["event_retry_storm"] = {
                "severity": "warning",
                "summary": f"{len(attempts_rows)} events are retrying repeatedly (model gateway outage?)",
                "detail": {"event_ids": [e["id"] for e in attempts_rows[:20]]},
            }
        if getattr(self.store, "backend", "sqlite") == "sqlite":
            journal = ""
            try:
                row = self.store._conn.execute("PRAGMA journal_mode").fetchone()
                journal = str(row[0]).lower() if row is not None else ""
            except Exception:  # noqa: BLE001
                journal = ""
            if journal and journal != "wal":
                findings["sqlite_not_wal"] = {
                    "severity": "error",
                    "summary": f"SQLite journal_mode is {journal}, expected wal",
                    "detail": {},
                }

        existing_open = {f["key"]: f for f in self.store.list_findings(status="open", limit=200)}
        changed: list[str] = []
        for key, payload in findings.items():
            previous = existing_open.get(key)
            if previous is None or previous.get("summary") != payload["summary"]:
                self.store.upsert_finding(
                    key=key,
                    severity=payload["severity"],
                    summary=payload["summary"],
                    detail=payload["detail"],
                )
                changed.append(key)
        for key, old in existing_open.items():
            if key not in findings and key != "watchdog_summary":
                self.store.resolve_finding(str(old["id"]), resolved=True)

        model_note = ""
        if self.watchdog_model and self.model_client is not None and (changed or not existing_open):
            try:
                prompt = [
                    {
                        "role": "system",
                        "content": (
                            "You are Skein's Watchdog. Review the redacted brief and the open"
                            " findings. Reply with a short plain-text assessment and the single"
                            " most useful next step for the operator. Do not claim any action was"
                            " performed. No JSON."
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"Open findings: {sorted(findings)}\nBrief: "
                        + str(brief)[:6000],
                    },
                ]
                result = await self.model_client.complete(self.watchdog_model, prompt)
                model_note = " ".join(str(result.content or "").split())[:1000]
                if model_note:
                    self.store.upsert_finding(
                        key="watchdog_summary",
                        severity="info",
                        summary=model_note,
                        detail={"model": self.watchdog_model},
                    )
                    self.store.record_decision(
                        actor="watchdog",
                        action="watchdog_model",
                        args={"model": self.watchdog_model, "findings": sorted(findings)},
                        result={"ok": True},
                    )
            except Exception as exc:  # noqa: BLE001 - the optional model pass is best effort
                log.warning("watchdog model pass failed: %s", exc)
                self.store.record_decision(
                    actor="watchdog",
                    action="watchdog_model",
                    args={"model": self.watchdog_model},
                    result={"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                )
        return {"findings": sorted(findings), "changed": changed, "summary": model_note}

    async def run_watchdog_forever(self) -> None:
        interval = self.watchdog_interval_s
        if self.watchdog != "on" or interval <= 0:
            return
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                pass
            try:
                await self.run_watchdog_once()
            except Exception:
                log.warning("watchdog pass failed", exc_info=True)


__all__ = ["SuperAgent"]
