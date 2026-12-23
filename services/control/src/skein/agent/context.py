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
MAX_EVENT_PAYLOAD = 600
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


def _clip_payload_value(value: Any, *, text_limit: int) -> Any:
    if isinstance(value, str):
        return _clip(value, text_limit)
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if isinstance(value, list):
        out = [
            _clip(item, 60)
            if isinstance(item, str)
            else _clip(json.dumps(item, ensure_ascii=False), 60)
            for item in value[:3]
        ]
        if len(value) > 3:
            out.append(f"…+{len(value) - 3}")
        return out
    if isinstance(value, dict):
        nested = json.dumps(value, ensure_ascii=False)
        if len(nested) <= 160:
            return value
        return {"preview": _clip(nested, 120)}
    return _clip(value, 60)


def _clip_payload(payload: object, limit: int = MAX_EVENT_PAYLOAD) -> dict[str, Any]:
    """Bound one event payload's JSON size while keeping small keys whenever possible."""
    if not isinstance(payload, dict) or not payload:
        return {}
    text = json.dumps(payload, ensure_ascii=False)
    if len(text) <= limit:
        return payload
    text_limit = max(24, min(160, limit // 6))
    rendered: list[tuple[str, Any]] = []
    truncated = False
    for raw_key, value in payload.items():
        clipped_value = _clip_payload_value(value, text_limit=text_limit)
        if clipped_value != value:
            truncated = True
        rendered.append((str(raw_key)[:80], clipped_value))
    kept: dict[str, Any] = {}
    # Small fields (ids, counts, flags) are added first so a large field cannot crowd
    # them out; keys dropped for room set `truncated` explicitly.
    ordered = sorted(
        rendered, key=lambda item: len(json.dumps(item[1], ensure_ascii=False))
    )
    for key, value in ordered:
        if _size({**kept, key: value}) > limit - 24:
            truncated = True
            continue
        kept[key] = value
    clipped = {key: kept[key] for key, _ in rendered if key in kept}
    if truncated:
        clipped["truncated"] = True
    if _size(clipped) > limit:
        return {"preview": _clip(text, max(1, limit - 30)), "truncated": True}
    return clipped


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
            "payload": _clip_payload(event.get("payload") or {}),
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
    # Drop the lowest-priority detail first until the bundle fits. Recent decisions,
    # memories, messages and open reports are oldest-first (drop the front); works are
    # newest-first (drop the back), so the newest work items survive. Events are the
    # current activation and are never dropped (their text and payload are bounded).
    shrink_order = (
        ("recent_decisions", "front"),
        ("memories", "front"),
        ("messages", "front"),
        ("works", "back"),
        ("open_reports", "front"),
    )
    while _size(bundle) > budget:
        changed = False
        for key, side in shrink_order:
            if len(bundle[key]) > 0:
                bundle[key].pop(0 if side == "front" else -1)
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
