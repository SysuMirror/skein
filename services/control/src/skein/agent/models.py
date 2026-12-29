"""Minimal domain vocabulary for the Super Agent core.

Three session layers: a Conversation/Thread (person <-> Router), a Project Session
(Router <-> Workers, code ``S-XXXXXX``) and a Worker Session (one live per work item).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Any

from skein import redact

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
# These channels are populated through dedicated paths, never generic event intake.
FEEDBACK_SOURCE = "feedback:forum"
RESERVED_SOURCES = ("worker", FEEDBACK_SOURCE)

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


def goal_fields(work: dict[str, Any]) -> dict[str, str]:
    """Only immutable, redacted requirements. Never include messages or worker output."""
    fields = [work["title"], work["summary"], *work["acceptance"]]
    return {
        f"g{i}": redact.redact_text(" ".join(text.split()))
        for i, text in enumerate(fields) if text.strip()
    }


def goal_reason(work: dict[str, Any], peer: dict[str, Any], check: dict[str, str]) -> str:
    """Resolve references for the UI, keeping other conversations' text out of the ledger."""
    if check.get("kind") != "intent":
        return check.get("reason", "")

    def excerpt(text: str) -> str:
        return text if len(text) <= 72 else text[:45] + "…" + text[-26:]

    a = goal_fields(work).get(check["current"])
    b = goal_fields(peer).get(check["peer"])
    if not a or not b:
        return "两项要求可能无法同时满足。"
    return f"「{excerpt(a)}」与「{excerpt(b)}」可能无法同时满足。"


def coordination_note(overlaps: list[dict[str, Any]], *, evidence: bool = False) -> str:
    """Only a human reviewing the card gets excerpts from another work's goals."""
    notes = []
    for peer in overlaps:
        if peer.get("files"):
            notes.append(f"与 {peer['code']} 涉及同一文件 {peer['files'][0][:100]}。")
        elif peer.get("reason"):
            issue = "目标可能冲突" if peer["kind"] == "intent" else "目标待核对"
            notes.append(f"与 {peer['code']} {issue}。" + (peer["reason"] if evidence else ""))
    if not notes:
        return ""
    more = f"另有 {len(notes) - 2} 项待核对。" if len(notes) > 2 else ""
    advice = (
        "请先决定保留哪项要求，调整顺序无法解决行为矛盾。"
        if any(peer.get("kind") == "intent" for peer in overlaps)
        else "请先核对要求和实施顺序。"
    )
    return "".join(notes[:2]) + more + advice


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


def request_mode(event: dict[str, Any]) -> str:
    """A one-turn restriction set by the signed-in composer."""
    payload = event.get("payload") or {}
    if (
        event.get("type") == EVENT_MESSAGE and isinstance(payload, dict)
        and payload.get("chat_origin") == "message" and payload.get("request_mode") in ("investigate", "plan")
    ):
        return payload["request_mode"]
    return "auto"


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


def plan_scope_warning(proposal: dict[str, Any], scope: object) -> str:
    """Validate declared edits before approval. Older narrative plans omit files."""
    if proposal.get("revision_unresolved"):
        return "修订方案仍未满足退回意见。请核对最新要求并退回修改，或驳回任务。"
    files = proposal.get("files")
    if files is None or not clean_scope(scope if isinstance(scope, dict) else {}):
        return ""
    if not isinstance(files, list) or any(not isinstance(p, str) or not p.strip() for p in files):
        return "方案中的修改文件列表无效。请退回修改，要求列明文件路径。"
    outside = check_scope(files, scope)["violations"]
    if not outside:
        return ""
    paths = "、".join(redact.redact_text(" ".join(p.split()))[:65] for p in outside[:2])
    more = f" 等 {len(outside)} 个文件" if len(outside) > 2 else ""
    return f"方案超出修改范围，涉及 {paths}{more}。请退回修改，或修正规则后新建任务。"


def _scope_parts(scope: object, changed: list[str] | None) -> tuple[set[str], list[str], list[str]]:
    """Prefer concrete evidence when a pending submission already exists."""
    if changed:
        return {_norm_path(path) for path in changed if path}, [], []
    rules = clean_scope(scope)
    deny = rules.get("deny", [])
    files: set[str] = set()
    globs: list[str] = []
    for pattern in rules.get("allow") or ["**"]:
        path = _norm_path(pattern)
        if any(char in path for char in "*?["):
            globs.append(path)
        elif path and not any(_path_matches(path, rule) for rule in deny):
            files.add(path)
    return files, globs, deny


def _glob_prefix(pattern: str) -> str:
    return pattern.split("*", 1)[0].split("?", 1)[0].split("[", 1)[0]


def scope_intersection(
    first: object, second: object, *, changed_first: list[str] | None = None,
    changed_second: list[str] | None = None,
) -> list[str] | None:
    """Return shared files, [] for possible glob overlap, None for disjoint scopes."""
    a, patterns_a, deny_a = _scope_parts(first, changed_first)
    b, patterns_b, deny_b = _scope_parts(second, changed_second)
    if shared := a & b:
        return sorted(shared)
    for files, globs, deny in ((a, patterns_b, deny_b), (b, patterns_a, deny_a)):
        if globs and any(
            any(_path_matches(path, rule) for rule in globs)
            and not any(_path_matches(path, rule) for rule in deny)
            for path in files
        ):
            return []
    # Matching two arbitrary globs is uncertain. Only warn when their fixed
    # prefixes are compatible, including a leading wildcard such as **/*.py.
    for left in map(_glob_prefix, patterns_a):
        for right in map(_glob_prefix, patterns_b):
            if left.startswith(right) or right.startswith(left):
                return []
    return None


def scopes_overlap(first: object, second: object) -> bool:
    """A conservative hint that two works may touch the same files."""
    return scope_intersection(first, second) is not None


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
    corrections: tuple[str, ...] = ()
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
    corrections: tuple[str, ...] = (),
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
        corrections=corrections,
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
