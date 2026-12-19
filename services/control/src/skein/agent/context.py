"""Bounded, read-only context assembly for the Super Agent Router.

The bundle is built on demand from durable tables; it never copies transcripts into a
second store. Events in the current batch are always included; supporting state (works,
open reports, recent messages, memories, recent decisions) is clipped and dropped from
the lowest-priority end to fit a fixed character budget.
"""

from __future__ import annotations

import json
from typing import Any

from skein.agent.store import AgentStore

DEFAULT_MAX_CHARS = 12_000
MAX_EVENT_TEXT = 1_500
MAX_WORK_SUMMARY = 400
MAX_REPORT_PROPOSAL = 700
MAX_MESSAGE_CHARS = 400
MAX_MEMORY_CHARS = 400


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


def build_router_context(
    store: AgentStore,
    events: list[dict[str, Any]],
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    max_works: int = 12,
    max_reports: int = 8,
    max_messages: int = 12,
    max_memories: int = 8,
    max_decisions: int = 6,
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
            "payload": event.get("payload") or {},
            "created_at": event["created_at"],
        }
        for event in events
    ]
    works = [
        {
            "id": work["id"],
            "code": work["code"],
            "thread_id": work["thread_id"],
            "title": work["title"],
            "status": work["status"],
            "plan_first": work["plan_first"],
            "summary": _clip(work["summary"], MAX_WORK_SUMMARY),
            "acceptance": work["acceptance"][:10],
            "scope": work["scope"],
        }
        for work in store.list_works(limit=max_works)
    ]
    reports = [
        {
            "id": report["id"],
            "work_id": report["work_id"],
            "work_code": report.get("work_code", ""),
            "session_id": report["session_id"],
            "kind": report["kind"],
            "summary": _clip(report["summary"], MAX_REPORT_PROPOSAL),
            "proposal": _clip_proposal(report["proposal"], MAX_REPORT_PROPOSAL),
            "needs_decision": report["needs_decision"],
            "created_at": report["created_at"],
        }
        for report in store.list_open_reports(limit=max_reports)
    ]
    messages = [
        {
            "role": message["role"],
            "thread_id": message["thread_id"],
            "event_id": message["event_id"],
            "content": _clip(message["content"], MAX_MESSAGE_CHARS),
        }
        for message in store.recent_messages(limit=max_messages)
    ]
    memories = [
        {
            "id": memory["id"],
            "scope": memory["scope"],
            "scope_id": memory["scope_id"],
            "content": _clip(memory["content"], MAX_MEMORY_CHARS),
            "tags": memory["tags"],
        }
        for memory in store.list_memories(limit=max_memories)
    ]
    decisions = [
        {
            "actor": decision["actor"],
            "action": decision["action"],
            "work_id": decision["work_id"],
            "summary": _clip(
                json.dumps(decision["result"], ensure_ascii=False), 240
            ),
        }
        for decision in store.recent_decisions(limit=max_decisions)
    ]
    bundle: dict[str, Any] = {
        "events": event_items,
        "works": works,
        "open_reports": reports,
        "messages": messages,
        "memories": memories,
        "recent_decisions": decisions,
        "budget": {"max_chars": budget},
        "truncated": False,
    }
    # Drop low-priority detail from the end until the bundle fits. Events are the
    # current activation and are never dropped (their text is already bounded).
    shrink_order = (
        ("recent_decisions", 0),
        ("memories", 0),
        ("messages", 0),
        ("works", 0),
        ("open_reports", 0),
    )
    while _size(bundle) > budget:
        changed = False
        for key, minimum in shrink_order:
            if len(bundle[key]) > minimum:
                bundle[key].pop(0)
                bundle["truncated"] = True
                changed = True
                break
        if not changed:
            # Last resort: trim proposal/summary text in reports/works.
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
                break
    bundle["budget"]["actual_chars"] = _size(bundle)
    return bundle


def render_for_prompt(context: dict[str, Any]) -> str:
    """Compact JSON rendering placed in the Router user message."""
    return json.dumps(context, ensure_ascii=False, separators=(",", ":"))


__all__ = ["DEFAULT_MAX_CHARS", "build_router_context", "render_for_prompt"]
