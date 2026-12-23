"""Minimal domain vocabulary for the Super Agent core.

The core keeps only the objects the paper needs: events, threads, work, worker
sessions, upward reports/plans, submissions, memories and decision/turn logs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

WORK_OPEN = "open"
WORK_ACTIVE = "active"
WORK_WAITING = "waiting"
WORK_REVIEW = "review"
WORK_DONE = "done"
WORK_CANCELLED = "cancelled"
WORK_STATUSES = (
    WORK_OPEN,
    WORK_ACTIVE,
    WORK_WAITING,
    WORK_REVIEW,
    WORK_DONE,
    WORK_CANCELLED,
)

SESSION_ACTIVE = "active"
SESSION_WAITING = "waiting"
SESSION_SUBMITTED = "submitted"
SESSION_RELEASED = "released"
SESSION_FAILED = "failed"
SESSION_STATUSES = (
    SESSION_ACTIVE,
    SESSION_WAITING,
    SESSION_SUBMITTED,
    SESSION_RELEASED,
    SESSION_FAILED,
)
LIVE_SESSION_STATUSES = (SESSION_ACTIVE, SESSION_WAITING, SESSION_SUBMITTED)

REPORT_PLAN = "plan"
REPORT_CONCERN = "concern"
REPORT_PROPOSAL = "proposal"
REPORT_BLOCKER = "blocker"
REPORT_KINDS = (REPORT_PLAN, REPORT_CONCERN, REPORT_PROPOSAL, REPORT_BLOCKER)
REPORT_OPEN = "open"
REPORT_APPROVED = "approved"
REPORT_REJECTED = "rejected"
REPORT_REVISING = "revising"

SUBMISSION_REVISING = "revising"
SUBMISSION_APPROVED = "approved"
SUBMISSION_REJECTED = "rejected"

EVENT_MESSAGE = "message"
# The core's own event types: a submission awaiting human review, a worker run that died,
# work a person filed without the Router, and a system notice (for example a refused
# action or an exhausted autonomy budget).
EVENT_SUBMISSION = "submission"
EVENT_WORKER_FAILED = "worker_failed"
EVENT_WORK_FILED = "work_filed"
EVENT_NOTICE = "notice"

EVENT_PENDING = "pending"
EVENT_PROCESSING = "processing"
EVENT_DONE = "done"
EVENT_IGNORED = "ignored"
EVENT_FAILED = "failed"
EVENT_STATUSES = (
    EVENT_PENDING,
    EVENT_PROCESSING,
    EVENT_DONE,
    EVENT_IGNORED,
    EVENT_FAILED,
)
# The core files worker outcomes under this source; an external caller must not forge them.
RESERVED_SOURCES = ("worker",)

MEMORY_SCOPES = ("global", "thread", "work")

# One client request (a message or filed work in a thread) authorizes this many automatic
# worker launches — create-and-dispatch, dispatch, plan approval/request_changes and
# steer. Past it the core refuses further launches and the Router must ask the client.
MAX_AUTONOMOUS_LAUNCHES = 6

# A Router turn that fails returns its events to the queue with backoff; after this many
# failed attempts an event becomes `failed` and the core posts one notice for the Router.
# System notices keep retrying so a model outage does not swallow the explanation.
MAX_EVENT_ATTEMPTS = 5

MAX_ACCEPTANCE_ITEMS = 20
MAX_ACCEPTANCE_CHARS = 500
MAX_SUMMARY_CHARS = 4000


@dataclass(frozen=True)
class WorkSnapshot:
    id: str
    code: str
    thread_id: str
    title: str
    summary: str
    status: str
    acceptance: list[str] = field(default_factory=list)
    scope: dict[str, Any] = field(default_factory=dict)
    plan_first: bool = False
    origin_event_id: str = ""


@dataclass(frozen=True)
class SessionSnapshot:
    id: str
    work_id: str
    status: str
    branch: str = ""
    head_sha: str = ""
    summary: str = ""


@dataclass(frozen=True)
class ReportSnapshot:
    id: str
    work_id: str
    work_code: str
    session_id: str
    kind: str
    summary: str
    proposal: dict[str, Any] = field(default_factory=dict)
    needs_decision: bool = False
    status: str = REPORT_OPEN


def action_kind(action: dict[str, Any]) -> str:
    """The action's type, accepting the older ``tool`` key."""
    return str(action.get("type") or action.get("tool") or "").strip().lower()


def bounded_limit(raw: object, default: int, maximum: int) -> int:
    try:
        value = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        value = default
    return max(1, min(value, maximum))


def clean_acceptance(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        text = " ".join(item.split())[:MAX_ACCEPTANCE_CHARS]
        if text and text not in out:
            out.append(text)
        if len(out) >= MAX_ACCEPTANCE_ITEMS:
            break
    return out


def clean_scope(raw: object) -> dict[str, list[str]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, list[str]] = {}
    for key in ("allow", "deny"):
        value = raw.get(key)
        if not isinstance(value, list):
            continue
        patterns: list[str] = []
        for item in value:
            if isinstance(item, str) and item.strip():
                pattern = item.strip()[:200]
                if pattern not in patterns:
                    patterns.append(pattern)
        if patterns:
            out[key] = patterns[:50]
    return out


def work_snapshot(work: dict[str, Any]) -> WorkSnapshot:
    return WorkSnapshot(
        id=str(work["id"]),
        code=str(work["code"]),
        thread_id=str(work["thread_id"]),
        title=str(work["title"]),
        summary=str(work.get("summary") or ""),
        status=str(work["status"]),
        acceptance=list(work.get("acceptance") or []),
        scope=dict(work.get("scope") or {}),
        plan_first=bool(work.get("plan_first")),
        origin_event_id=str(work.get("origin_event_id") or ""),
    )


def session_snapshot(session: dict[str, Any]) -> SessionSnapshot:
    return SessionSnapshot(
        id=str(session["id"]),
        work_id=str(session["work_id"]),
        status=str(session["status"]),
        branch=str(session.get("branch") or ""),
        head_sha=str(session.get("head_sha") or ""),
        summary=str(session.get("summary") or ""),
    )


def report_snapshot(report: dict[str, Any]) -> ReportSnapshot:
    return ReportSnapshot(
        id=str(report["id"]),
        work_id=str(report["work_id"]),
        work_code=str(report.get("work_code") or ""),
        session_id=str(report["session_id"]),
        kind=str(report["kind"]),
        summary=str(report["summary"]),
        proposal=dict(report.get("proposal") or {}),
        needs_decision=bool(report.get("needs_decision")),
        status=str(report["status"]),
    )
