"""Bounded, read-only context assembly for the Super Agent Router.

The bundle is built on demand from durable tables. Events in the current batch are always
included; supporting state (threads and their messages, attached project sessions, works, open
reports, visible memories, recent decisions) is clipped and dropped from the lowest-priority end
to fit a fixed character budget. Only the focus project sessions (explicitly mentioned, referenced
by the batch, or carrying pending decisions; at most three) are expanded.
"""

from __future__ import annotations

import json
import re
from typing import Any

from skein.agent import models
from skein.agent.store import AgentStore

DEFAULT_MAX_CHARS = 12_000
MAX_EVENT_TEXT = 1_500
MAX_EVENT_PAYLOAD = 600
MAX_WORK_SUMMARY = 400
MAX_REPORT_SUMMARY = 500
MAX_REPORT_PROPOSAL = 700
MAX_MESSAGE_CHARS = 400
MAX_MEMORY_CHARS = 400
MAX_THREADS_IN_CONTEXT = 6
MAX_FOCUS_SESSIONS = 3

_SESSION_CODE = re.compile(r"\bS-[A-Za-z0-9]{6}\b")


def _clip(text: object, limit: int) -> str:
    value = " ".join(str(text or "").split())
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    return value[: max(1, limit - 1)] + "…"


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False))


def _clip_proposal(proposal: dict[str, Any], limit: int) -> dict[str, Any]:
    if not proposal:
        return {}
    text = json.dumps(proposal, ensure_ascii=False)
    if len(text) <= limit:
        return proposal
    summary = proposal.get("summary") or text
    return {"summary": _clip(summary, max(1, limit - 20))}


def _clip_answer(value: object, limit: int) -> dict[str, Any] | None:
    """Keep a structured clarification answer readable when the payload is clipped."""
    if not isinstance(value, dict):
        return None
    out: dict[str, Any] = {}
    for key in ("question_id", "header", "question", "text"):
        if isinstance(value.get(key), str) and value[key]:
            out[key] = _clip(value[key], max(1, limit // 3 if key == "question" else 120))
    for key in ("options", "answers"):
        items = value.get(key)
        if isinstance(items, list):
            out[key] = [str(item)[:120] for item in items[:8] if str(item).strip()]
    return out or None


def _clip_payload(payload: object, limit: int = MAX_EVENT_PAYLOAD) -> dict[str, Any]:
    if not isinstance(payload, dict) or not payload:
        return {}
    if _size(payload) <= limit:
        return payload
    out: dict[str, Any] = {}
    used = 2
    for key, value in payload.items():
        if len(out) >= 12:
            break
        if isinstance(value, str):
            item: Any = value[:150]
        elif isinstance(value, (int, float, bool)) or value is None:
            item = value
        elif key in ("question_answer", "plan_answer"):
            item = _clip_answer(value, limit)
            if item is None:
                continue
        else:
            continue
        cost = _size(key) + _size(item) + 2
        if used + cost > limit - 20:
            continue
        out[str(key)] = item
        used += cost
    out["_truncated"] = True
    return out


def focus_session_ids(
    store: AgentStore,
    events: list[dict[str, Any]],
    *,
    limit: int = MAX_FOCUS_SESSIONS,
) -> list[str]:
    """Resolve the project sessions worth expanding for this batch, in priority order."""
    ordered: list[str] = []

    def add(session_id: str) -> None:
        if session_id and session_id not in ordered:
            ordered.append(session_id)

    threads: list[str] = []
    for event in events:
        thread_id = str(event.get("thread_id") or "")
        if thread_id and thread_id not in threads:
            threads.append(thread_id)

    # 1) Explicitly mentioned codes in the event text/payload.
    mentioned: list[str] = []
    for event in events:
        blob = str(event.get("text") or "") + " " + json.dumps(event.get("payload") or {})
        for code in _SESSION_CODE.findall(blob):
            mentioned.append(code.upper())
    for code in mentioned:
        session = store.get_project_session(code)
        if session is not None:
            add(str(session["id"]))

    # 2) Referenced by payload (work/report/submission/worker session).
    for event in events:
        payload = event.get("payload") or {}
        if not isinstance(payload, dict):
            continue
        work = None
        if payload.get("work_id"):
            work = store.get_work(str(payload["work_id"]))
        elif payload.get("report_id"):
            report = store.get_report(str(payload["report_id"]))
            work = store.get_work(str(report["work_id"])) if report else None
        elif payload.get("submission_id"):
            submission = store.get_submission(str(payload["submission_id"]))
            work = store.get_work(str(submission["work_id"])) if submission else None
        elif payload.get("session_id"):
            worker_session = store.get_session(str(payload["session_id"]))
            work = store.get_work(str(worker_session["work_id"])) if worker_session else None
        if work is not None and work.get("session_id"):
            add(str(work["session_id"]))

    # 3) Sessions attached to the involved conversations, preferring those with pending work.
    attached: list[dict[str, Any]] = []
    seen: set[str] = set()
    for thread_id in threads:
        for session in store.list_project_sessions_for_thread(thread_id):
            if session["id"] not in seen:
                seen.add(session["id"])
                attached.append(session)

    def has_pending(session_id: str) -> bool:
        works = store.works_in_session(session_id, active_only=True, limit=20)
        return any(w["status"] in (models.WORK_WAITING, models.WORK_REVIEW) for w in works)

    for session in sorted(attached, key=lambda s: (not has_pending(s["id"]), -s["last_active_at"])):
        if len(ordered) >= limit:
            break
        add(str(session["id"]))
    return ordered[:limit]


def _visible_memory_scopes(
    store: AgentStore,
    events: list[dict[str, Any]],
    focus_ids: list[str],
) -> list[tuple[str, str]]:
    visible: list[tuple[str, str]] = [("global", "")]
    for session_id in focus_ids:
        visible.append(("session", session_id))
    seen_works: set[str] = set()
    for event in events:
        payload = event.get("payload") or {}
        if not isinstance(payload, dict):
            continue
        work_id = str(payload.get("work_id") or "")
        if not work_id:
            continue
        work = store.get_work(work_id)
        if work is not None and str(work["session_id"]) in focus_ids and work_id not in seen_works:
            seen_works.add(work_id)
            visible.append(("work", str(work["id"])))
    return visible


def _scoped_decisions(
    store: AgentStore,
    thread_ids: list[str],
    focus_ids: list[str],
    limit: int,
) -> list[dict[str, Any]]:
    """Recent ledger rows related to the current conversation/focus sessions only."""
    focus_works = {
        str(work["id"])
        for session_id in focus_ids
        for work in store.works_in_session(session_id, limit=200)
    }
    focus_codes = {
        str(session["code"])
        for session_id in focus_ids
        if (session := store.get_project_session(session_id)) is not None
    }
    out: list[dict[str, Any]] = []
    for decision in reversed(store.list_decisions(limit=200)):
        work_id = str(decision.get("work_id") or "")
        if work_id and work_id not in focus_works:
            continue
        args = decision.get("args") or {}
        if not isinstance(args, dict):
            args = {}
        event_id = str(decision.get("event_id") or "")
        if event_id:
            event = store.get_event(event_id)
            if event is not None and event.get("thread_id") and event["thread_id"] not in thread_ids:
                continue
        arg_thread = str(args.get("thread_id") or "")
        if arg_thread and arg_thread not in thread_ids:
            continue
        arg_session = str(args.get("session") or "")
        if arg_session and arg_session not in focus_codes:
            continue
        memory_scope = str(args.get("scope") or "")
        if memory_scope == "session":
            ref = str(args.get("scope_id") or args.get("session") or "")
            if ref and ref not in focus_ids and ref not in focus_codes:
                continue
        if memory_scope == "work":
            ref = str(args.get("scope_id") or args.get("work") or "")
            if ref and ref not in focus_works:
                work = store.get_work(ref) if ref else None
                if work is None or str(work["id"]) not in focus_works:
                    continue
        out.append({
            "actor": decision["actor"],
            "action": decision["action"],
            "work_id": decision["work_id"],
            "summary": _clip(json.dumps(decision["result"], ensure_ascii=False), 240),
        })
        if len(out) >= limit:
            break
    out.reverse()
    return out


def build_plan_context(
    store: AgentStore, event: dict, projects: list[dict], *, thread_messages: int = 12,
) -> dict[str, Any]:
    """Planning needs the user's request, earlier conversation and project directory.

    Do not load ambient work, architecture or future instructions. The assigned
    worker inspects its own repository and checks peers after the target is bound.
    """
    payload = event["payload"]
    anchor = payload.get("message_id")
    history = store.model_history(
        event["thread_id"], before=anchor, limit=min(thread_messages, 12),
    ) if anchor else []
    return {
        "events": [{
            "id": event["id"], "text": event["text"],
            "payload": {"target_project": payload.get("target_project", "")},
        }],
        "messages": [
            {"role": m["role"], "content": _clip(m["content"], MAX_MESSAGE_CHARS)}
            for m in history if m["role"] in ("user", "assistant")
        ],
        "projects": projects,
    }


def build_router_context(
    store: AgentStore,
    events: list[dict[str, Any]],
    *,
    thread_messages: int = 12,
    memory_inline: int = 12,
    max_chars: int = DEFAULT_MAX_CHARS,
    max_works: int = 12,
    max_reports: int = 8,
    max_decisions: int = 6,
    architecture: dict[str, Any] | None = None,
    workspace: dict[str, Any] | None = None,
    projects: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assemble the Router's current workspace context within a character budget."""
    budget = max(1_000, int(max_chars))
    event_items = [
        {
            "id": event["id"],
            "source": event["source"],
            "type": event["type"],
            "thread_id": event["thread_id"],
            "actor": event["actor"],
            "text": _clip(event["text"], MAX_EVENT_TEXT),
            "payload": _clip_payload(event.get("payload") or {}),
            "created_at": event["created_at"],
        }
        for event in events
    ]

    thread_ids: list[str] = []
    for event in events:
        thread_id = str(event.get("thread_id") or "")
        if thread_id and thread_id not in thread_ids:
            thread_ids.append(thread_id)
    thread_ids = thread_ids[:MAX_THREADS_IN_CONTEXT]

    focus_ids = focus_session_ids(store, events)

    thread_items: list[dict[str, Any]] = []
    message_items: list[dict[str, Any]] = []
    attached_sessions: dict[str, dict[str, Any]] = {}
    for thread_id in thread_ids:
        thread = store.get_thread(thread_id)
        if thread is None:
            continue
        sessions = store.list_project_sessions_for_thread(thread_id)
        for session in sessions:
            attached_sessions[str(session["id"])] = session
        thread_items.append(
            {
                "id": thread["id"],
                "channel": thread["channel"],
                "title": _clip(thread["title"], 120),
                "summary": _clip(thread["summary"], 600),
                "session_codes": [s["code"] for s in sessions],
                "assigned_workers": [
                    {"work": sub["work_code"], "status": sub["session_status"]}
                    for sub in store.active_subscriptions_for_thread(thread_id)[:12]
                ],
                "archived": bool(thread.get("archived_at")),
                "pending_events": store.thread_pending_count(thread_id),
            }
        )
        messages = store.model_history(
            thread_id, after=str(thread.get("summary_upto_message_id") or ""), limit=thread_messages,
        )
        for message in messages:
            message_items.append(
                {
                    "id": message["id"],
                    "thread_id": message["thread_id"],
                    "role": message["role"],
                    "author": message["author"],
                    "content": _clip(message["content"], MAX_MESSAGE_CHARS),
                    "created_at": message["created_at"],
                }
            )

    for session_id in focus_ids:
        attached_sessions.setdefault(session_id, store.get_project_session(session_id) or {})
    session_items: list[dict[str, Any]] = []
    for session_id, session in attached_sessions.items():
        if not session:
            continue
        focus = session_id in focus_ids
        session_items.append(
            {
                "id": session.get("id", session_id),
                "code": session.get("code", ""),
                "title": _clip(session.get("title", ""), 120),
                "focus": focus,
                "goal": _clip(session.get("goal", ""), 400) if focus else "",
                "summary": _clip(session.get("summary", ""), 600) if focus else "",
                "works": (
                    [w["code"] for w in store.works_in_session(session_id, limit=6)]
                    if focus
                    else []
                ),
            }
        )

    focus_work_ids = {
        str(work["id"])
        for session_id in focus_ids
        for work in store.works_in_session(session_id, limit=200)
    }
    visible_work_rows = [
        work for work in store.list_works(limit=max(50, max_works * 4))
        if str(work["session_id"]) in focus_ids
        or (work.get("thread_id") and str(work["thread_id"]) in thread_ids)
        or str(work["id"]) in focus_work_ids
    ][:max_works]
    focus_work_ids.update(str(work["id"]) for work in visible_work_rows)
    works = [
        {
            "id": work["id"],
            "code": work["code"],
            "session_id": work["session_id"],
            "thread_id": work["thread_id"],
            "title": _clip(work["title"], 160),
            "status": work["status"],
            "plan_first": work["plan_first"],
            "plan_approval": str(work.get("plan_approval") or "router"),
            "summary": _clip(work["summary"], MAX_WORK_SUMMARY),
            "acceptance": work["acceptance"][:6],
            "scope": work["scope"],
            "project": work.get("project", ""),
            "repository": work.get("repository", ""),
            **({"followups": receipt} if (receipt := store.followups_for_work(work["id"])) else {}),
        }
        for work in visible_work_rows
    ]
    store.attach_previews(works)
    reports = []
    for report in store.list_open_reports(limit=200):
        if str(report["work_id"]) not in focus_work_ids:
            continue
        if len(reports) >= max_reports:
            break
        report_work = store.get_work(str(report["work_id"]))
        reports.append({
            "id": report["id"],
            "work_id": report["work_id"],
            "work_code": report.get("work_code", ""),
            "session_id": report["session_id"],
            "kind": report["kind"],
            "plan_approval": str((report_work or {}).get("plan_approval") or "router"),
            "summary": _clip(report["summary"], MAX_REPORT_SUMMARY),
            "proposal": _clip_proposal(report["proposal"], MAX_REPORT_PROPOSAL),
            "created_at": report["created_at"],
        })
    visible = _visible_memory_scopes(store, events, focus_ids)
    memories = [
        {
            "id": memory["id"],
            "scope": memory["scope"],
            "scope_id": memory["scope_id"],
            "content": _clip(memory["content"], MAX_MEMORY_CHARS),
            "tags": memory["tags"],
            "pinned": memory["pinned"],
        }
        for memory in store.recall_memories("", visible=visible, limit=memory_inline)
    ]
    decisions = _scoped_decisions(store, thread_ids, focus_ids, max_decisions)

    bundle: dict[str, Any] = {
        **({"workspace": workspace} if workspace else {}),
        **({"architecture": architecture} if architecture else {}),
        **({"projects": projects} if projects else {}),
        "events": event_items,
        "threads": thread_items,
        "messages": message_items,
        "sessions": session_items,
        "focus_sessions": focus_ids,
        "works": works,
        "open_reports": reports,
        "memories": memories,
        "recent_decisions": decisions,
        "refs": {
            "thread_ids": thread_ids,
            "session_codes": [s["code"] for s in session_items if s.get("code")],
            "work_codes": [w["code"] for w in works],
            "report_ids": [r["id"] for r in reports],
        },
        "budget": {"max_chars": budget},
        "truncated": False,
    }

    shrink_order = (
        ("recent_decisions", 0),
        ("memories", 0),
        ("messages", 0),
        ("works", 0),
        ("open_reports", 0),
        ("sessions", 0),
    )
    while _size(bundle) > budget:
        changed = False
        for key, minimum in shrink_order:
            items = bundle[key]
            if len(items) <= minimum:
                continue
            drop_index = 0
            if key == "memories":
                drop_index = next((i for i, m in enumerate(items) if not m.get("pinned")), -1)
                if drop_index < 0:
                    continue
            items.pop(drop_index)
            bundle["truncated"] = True
            changed = True
            break
        if not changed:
            for item in bundle.get("projects", []):
                arch = item.get("architecture")
                if isinstance(arch, dict):
                    diagrams = arch.get("diagrams")
                    if isinstance(diagrams, list) and len(diagrams) > 3:
                        arch["diagrams"] = diagrams[:3]
                        arch["diagrams_truncated"] = len(diagrams)
                        bundle["truncated"] = True
                        changed = True
                        break
                    if arch.get("summary") or arch.get("source"):
                        item["architecture"] = {"status": arch.get("status", "ready")}
                        bundle["truncated"] = True
                        changed = True
                        break
            if not changed:
                for item in bundle["open_reports"]:
                    if isinstance(item.get("proposal"), dict) and item["proposal"]:
                        item["proposal"] = {}
                        bundle["truncated"] = True
                        changed = True
                        break
            if not changed:
                for item in bundle["works"]:
                    if item["summary"]:
                        item["summary"] = ""
                        bundle["truncated"] = True
                        changed = True
                        break
            if not changed:
                for item in bundle["threads"]:
                    if item["summary"]:
                        item["summary"] = ""
                        bundle["truncated"] = True
                        changed = True
                        break
            if not changed:
                for item in bundle["sessions"]:
                    if item.get("summary") or item.get("goal"):
                        item["summary"] = ""
                        item["goal"] = ""
                        bundle["truncated"] = True
                        changed = True
                        break
            if not changed:
                break
    bundle["budget"]["actual_chars"] = _size(bundle)
    return bundle


def render_for_prompt(context: dict[str, Any]) -> str:
    """Compact JSON rendering placed in the Router user message."""
    return json.dumps(context, ensure_ascii=False, separators=(",", ":"))


__all__ = ["DEFAULT_MAX_CHARS", "build_plan_context", "build_router_context", "focus_session_ids", "render_for_prompt"]
