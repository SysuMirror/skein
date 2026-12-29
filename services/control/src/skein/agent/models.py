"""Minimal domain vocabulary for the Super Agent core.

Three session layers: a Conversation/Thread (person <-> Router), a Project Session
(Router <-> Workers, code ``S-XXXXXX``) and a Worker Session (one live per work item).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Any

WORK_OPEN = "open"
WORK_QUEUED = "queued"
WORK_ACTIVE = "active"
WORK_WAITING = "waiting"
WORK_REVIEW = "review"
WORK_DONE = "done"
WORK_CANCELLED = "cancelled"
WORK_STATUSES = (
    WORK_OPEN,
    WORK_QUEUED,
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
REPORT_PROGRESS = "progress"
REPORT_CONCERN = "concern"
REPORT_PROPOSAL = "proposal"
REPORT_BLOCKER = "blocker"
REPORT_KINDS = (REPORT_PLAN, REPORT_PROGRESS, REPORT_CONCERN, REPORT_PROPOSAL, REPORT_BLOCKER)
NEEDS_DECISION_KINDS = (REPORT_PLAN, REPORT_BLOCKER, REPORT_PROPOSAL, REPORT_CONCERN)
REPORT_OPEN = "open"
REPORT_APPROVED = "approved"
REPORT_REJECTED = "rejected"
REPORT_REVISING = "revising"

# Labels are presentation only. The server binds each option to its decision.
PLAN_CHOICES = {
    "批准": ("approve", "按此方案开始实施"),
    "退回修改": ("request_changes", "填写修改意见，原执行者重新提交方案，仍需你批准"),
    "驳回": ("reject", "取消这条任务"),
}

SUBMISSION_REVISING = "revising"
SUBMISSION_APPROVED = "approved"
SUBMISSION_REJECTED = "rejected"

EVENT_MESSAGE = "message"
EVENT_TRIGGER = "trigger"
EVENT_SUBMISSION = "submission"
EVENT_WORKER_FAILED = "worker_failed"
EVENT_WORK_FILED = "work_filed"
EVENT_NOTICE = "notice"
EVENT_TICK = "tick"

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

MEMORY_SCOPES = ("global", "session", "work")

# One client request authorizes this many automatic worker launches.
MAX_AUTONOMOUS_LAUNCHES = 6
MAX_EVENT_ATTEMPTS = 5
MAX_ACCEPTANCE_ITEMS = 20
MAX_ACCEPTANCE_CHARS = 500
MAX_SUMMARY_CHARS = 4000
MAX_MEMORY_ITEMS_PER_SCOPE = 500
MAX_DECISION_ROWS = 500


def preview_expired(data: dict[str, Any]) -> bool:
    return "expires_at" in data and data["expires_at"] <= time.time()


def plan_question_id(report_id: str) -> str:
    """Stable across polls and Router turns, distinct for every revised plan."""
    return f"q_plan_{report_id}"


def plan_question(work_code: str, summary: str) -> dict[str, Any]:
    return {
        "header": "方案审批",
        "question": f"{work_code} · {summary}"[:500],
        "options": [
            {"label": label, "description": description, "decision": decision, "recommended": False}
            for label, (decision, description) in PLAN_CHOICES.items()
        ],
        "multi_select": False,
        "allow_text": True,
    }


def plan_answer(event: dict[str, Any]) -> dict[str, str] | None:
    """Only a structured console choice can supply an exact plan decision."""
    payload = event.get("payload")
    if (
        event.get("type") != EVENT_MESSAGE or event.get("source") != "console"
        or not isinstance(payload, dict) or payload.get("chat_origin") != "answer"
        or not payload.get("question_id")
    ):
        return None
    answer = payload.get("plan_answer")
    if (
        not isinstance(answer, dict)
        or not isinstance(answer.get("report"), str) or not answer["report"]
        or answer["report"] != payload.get("report_id")
        or answer.get("decision") not in ("approve", "reject", "request_changes")
        or not isinstance(answer.get("note"), str)
    ):
        return None
    return {key: answer[key] for key in ("report", "decision", "note")}


def action_kind(action: dict[str, Any]) -> str:
    """The action's type, accepting the older ``tool`` key."""
    return str(action.get("type") or action.get("tool") or "").strip().lower()


def is_worker_submission(event: dict[str, Any]) -> bool:
    return event.get("source") == "worker" and event.get("type") == EVENT_SUBMISSION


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


def _norm_path(value: object) -> str:
    text = str(value or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def _path_matches(path: str, pattern: str) -> bool:
    pat = _norm_path(pattern)
    if not pat:
        return False
    if fnmatchcase(path, pat):
        return True
    if pat.endswith("/**") and (path == pat[:-3] or path.startswith(pat[:-3] + "/")):
        return True
    return path == pat.rstrip("/")


def check_scope(changed_files: object, scope: object) -> dict[str, Any]:
    """Compare changed files with the work item's allow/deny glob rules."""
    clean = clean_scope(scope if isinstance(scope, dict) else {})
    allow = [str(p) for p in clean.get("allow", [])]
    deny = [str(p) for p in clean.get("deny", [])]
    files = [_norm_path(item) for item in (changed_files or []) if str(item).strip()]
    if not allow and not deny:
        return {"state": "skipped", "violations": []}
    violations: list[str] = []
    for path in files:
        if any(_path_matches(path, pattern) for pattern in deny):
            violations.append(path)
            continue
        if allow and not any(_path_matches(path, pattern) for pattern in allow):
            violations.append(path)
    return {"state": "violated" if violations else "passed", "violations": violations[:100]}


def _prefix(regex_pattern: str) -> str:
    return regex_pattern.split("*", 1)[0]


def scopes_overlap(first: object, second: object) -> bool:
    """A conservative hint that two works may touch the same files."""
    a = clean_scope(first if isinstance(first, dict) else {})
    b = clean_scope(second if isinstance(second, dict) else {})
    allow_a = [str(p) for p in a.get("allow", [])]
    allow_b = [str(p) for p in b.get("allow", [])]
    if not allow_a or not allow_b:
        return True
    for left in allow_a:
        for right in allow_b:
            if left == right:
                return True
            pl, pr = _prefix(left), _prefix(right)
            short, long_ = (pl, pr) if len(pl) <= len(pr) else (pr, pl)
            if short and long_.startswith(short):
                return True
    return False


def effective_verification(submission: dict[str, Any]) -> dict[str, Any]:
    """The verification a reviewer should trust: the latest rerun when present."""
    verification = submission.get("verification") or {}
    if not isinstance(verification, dict):
        return {"state": "skipped"}
    rerun = verification.get("rerun")
    if isinstance(rerun, dict) and rerun.get("state"):
        return rerun
    return verification


def effective_scope(submission: dict[str, Any]) -> dict[str, Any]:
    scope_check = submission.get("scope_check") or {}
    if not isinstance(scope_check, dict) or not scope_check:
        return {"state": "skipped", "violations": []}
    return scope_check


@dataclass(frozen=True)
class WorkSnapshot:
    id: str
    code: str
    session_id: str
    thread_id: str
    title: str
    summary: str
    status: str
    acceptance: list[str] = field(default_factory=list)
    scope: dict[str, Any] = field(default_factory=dict)
    plan_first: bool = False
    origin_event_id: str = ""
    session_memory: tuple[str, ...] = ()
    architecture: dict[str, Any] = field(default_factory=dict)
    runtime_note: str = ""
    project: str = ""
    repository: str = ""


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
    status: str = REPORT_OPEN


def work_snapshot(
    work: dict[str, Any],
    *,
    session_memory: list[str] | tuple[str, ...] = (),
    architecture: dict[str, Any] | None = None,
    runtime_note: str = "",
) -> WorkSnapshot:
    return WorkSnapshot(
        id=str(work["id"]),
        code=str(work["code"]),
        session_id=str(work.get("session_id") or ""),
        thread_id=str(work.get("thread_id") or ""),
        title=str(work["title"]),
        summary=str(work.get("summary") or ""),
        status=str(work["status"]),
        acceptance=list(work.get("acceptance") or []),
        scope=dict(work.get("scope") or {}),
        plan_first=bool(work.get("plan_first")),
        origin_event_id=str(work.get("origin_event_id") or ""),
        session_memory=tuple(session_memory),
        architecture=dict(architecture or {}),
        runtime_note=str(runtime_note or ""),
        project=str(work.get("project") or ""),
        repository=str(work.get("repository") or ""),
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
        status=str(report["status"]),
    )
