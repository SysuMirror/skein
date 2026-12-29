"""A collector can leave evidence for a person, never instructions for a worker."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field

from skein import redact
from skein.agent import models
from skein.schemas import StrictModel

if TYPE_CHECKING:
    from skein.agent.service import SuperAgent
    from skein.agent.store import AgentStore

_ItemID = Annotated[str, Field(strict=True, pattern=r"^[1-9][0-9]{0,63}$")]


class FeedbackIn(StrictModel):
    project: str = Field(strict=True, pattern=r"^[a-z][a-z0-9_-]{0,47}$")
    kind: Literal["post", "comment", "reply"]
    item_id: _ItemID
    post_id: _ItemID
    summary: str = Field(strict=True, min_length=1, max_length=500)


def projects(core: SuperAgent) -> list[dict[str, str]]:
    """Expose named, executable targets and no checkout, command or runtime details."""
    return [
        {"id": item["id"], "title": item["title"], "repository": item["repository"]}
        for item in core.list_projects()
        if (runtime := core.runtime_for(item["id"])) and runtime.driver is not None
    ]


def _summary(text: str) -> str:
    # Drop the rest of a credential-bearing line, including JSON quotes and spaces.
    text = re.sub(
        r"""(?i)\b(?:cookie|authorization|api[_-]?key|(?:(?:auth|access|refresh)[_-]?)?token|"""
        r"""secret|password|passwd|pwd)["']?\s*[:=][^\r\n]*""",
        "[redacted]", text,
    )
    text = redact.redact_text(" ".join(text.split()))
    text = re.sub(r"(?i)https?://\S+", "[link]", text)
    text = re.sub(r"[\w.+-]+@[\w.-]+\.\w+", "[email]", text)
    text = re.sub(r"(?<!\d)\+?\d(?:[ -]?\d){9,}(?!\d)", "[number]", text)
    if not text:
        raise ValueError("feedback_summary_required")
    return text[:500]


def accept(core: SuperAgent, body: FeedbackIn, *, actor: str) -> dict[str, Any]:
    if body.kind == "post" and body.item_id != body.post_id:
        raise ValueError("feedback_post_mismatch")
    runtime = core.runtime_for(body.project)
    if runtime is None or runtime.driver is None:
        raise ValueError("project_not_found")
    evidence = body.model_dump()
    evidence["summary"] = _summary(body.summary)
    project_title = runtime.title or runtime.key
    evidence["project_title"] = project_title
    external_id = f"{body.kind}:{body.item_id}"
    if not core.store.event_exists(models.FEEDBACK_SOURCE, external_id):
        core._check_intake_rate(models.FEEDBACK_SOURCE)
    location = f"帖子 #{body.post_id}"
    if body.kind != "post":
        label = "评论" if body.kind == "comment" else "回复"
        location += f" · {label} #{body.item_id}"
    thread_id, event_id, created = core.store.record_feedback(
        external_id=external_id, thread_key=f"{body.project}:{body.post_id}",
        title=f"反馈 · {project_title} · 帖子 #{body.post_id}", actor=actor,
        notice=f"{project_title} · {location}。已记录反馈，等待人工研判，尚未派工。",
        evidence=evidence,
    )
    return {"accepted": True, "duplicate": not created, "thread_id": thread_id, "event_id": event_id}


def feedback_data(event: dict[str, Any] | None) -> dict[str, str] | None:
    if (
        not event or event.get("source") != models.FEEDBACK_SOURCE
        or event.get("type") != models.EVENT_TRIGGER or event.get("status") != models.EVENT_DONE
    ):
        return None
    data = event["payload"].get("feedback")
    return data if isinstance(data, dict) else None


def present_messages(
    store: AgentStore, thread_id: str, messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Only the console sees the summary. Router history contains the receipt alone."""
    receipts = [
        item for item in messages
        if item["channel"] == models.FEEDBACK_SOURCE and item["role"] == "system"
    ]
    events = store.feedback_events(thread_id, [item["event_id"] for item in receipts])
    for item in receipts:
        if data := feedback_data(events.get(item["event_id"])):
            item["feedback"] = data
    return messages
