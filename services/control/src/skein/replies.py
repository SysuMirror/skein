"""Public reply texts and delivery bookkeeping for channel replies."""

from __future__ import annotations

from dataclasses import dataclass

MARKER_PREFIX = "<!-- skein-delivery:"

EVENTS = (
    "ticket.received",
    "candidate.ready",
    "pr.opened",
    "review.approved",
    "review.rejected",
    "review.changes_requested",
    "release.confirmed",
)


@dataclass(frozen=True)
class ReplyTarget:
    """Where a public reply is delivered."""

    provider: str  # "github" or "" (empty = connector callback)
    repo: str  # "owner/repo"
    number: int
    thread_id: str
    connector_id: str = ""  # non-empty: deliver through the connector callback instead


def delivery_marker(delivery_id: str) -> str:
    """HTML comment that identifies one delivery on a public thread."""
    return f"<!-- skein-delivery:{delivery_id} -->"


def dedup_key(source: str, thread_id: str, event: str, suffix: str = "") -> str:
    """Identity of one public reply so a repeated delivery can be skipped."""
    key = f"{source}:{thread_id}:{event}"
    if suffix:
        return f"{key}:{suffix}"
    return key


def compose(
    event: str,
    *,
    code: str,
    status: str = "",
    pr_url: str = "",
    short_sha: str = "",
    verification: str = "",
) -> str:
    """One or two short English sentences for the event, built ONLY from these fields.

    Raises ValueError for an event outside EVENTS or an empty code.
    """
    if event not in EVENTS:
        raise ValueError(f"unknown event: {event}")
    ticket = code.strip()
    if not ticket:
        raise ValueError("code is required")
    state = status.strip()
    url = pr_url.strip()
    head = short_sha.strip()
    verdict = verification.strip()

    if event == "ticket.received":
        text = f"Received {ticket}."
        if state:
            text += f" Status: {state}."
        return text
    if event == "candidate.ready":
        text = f"{ticket} is ready for review."
        if head:
            text += f" Head: {head}."
        if verdict:
            text += f" Verification: {verdict}."
        return text
    if event == "pr.opened":
        if url:
            return f"Draft pull request for {ticket}: {url}"
        return f"Draft pull request opened for {ticket}."
    if event == "review.approved":
        text = f"{ticket} was approved."
        if verdict:
            text += f" Verification: {verdict}."
        return text
    if event == "review.rejected":
        text = f"{ticket} was rejected in review."
        if verdict:
            text += f" Verification: {verdict}."
        return text
    if event == "review.changes_requested":
        text = f"{ticket} needs changes before it can be approved."
        if verdict:
            text += f" Verification: {verdict}."
        return text
    text = f"{ticket} was released."
    if state:
        text += f" Status: {state}."
    if verdict:
        text += f" Verification: {verdict}."
    return text
