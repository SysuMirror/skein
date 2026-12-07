"""Pure mappings between a forum post, a trigger, and a callback reply.

No I/O. The connector process imports these; tests call them directly.
"""

from __future__ import annotations

import re

_SEVERITY_RANK = ("critical", "high", "low")
_MENTION = "@skein"
_MARKER_TAIL = re.compile(r"<!--\s*skein-delivery:([^<>\s]+)\s*-->\s*\Z")

# Public sentences for forum readers. Keys are event names, never evidence.
_NOTES = {
    "ticket.received": "已收到，排队处理",
    "candidate.ready": "已有修复提案，等待审阅",
    "pr.opened": "已提交修复草稿",
    "review.approved": "修复已合并",
    "release.confirmed": "发布已确认",
    "proposed_fix": "已有修复提案，等待审阅",
    "merged": "修复已合并",
}


def post_to_trigger(post: dict) -> dict:
    """Map one forum post into the public ``POST /api/v1/triggers`` body.

    ``severity`` is ``critical``, ``high``, or ``low`` when that tag is present
    (critical wins over high over low). Anything else is ``normal``.
    ``mentioned`` is true when ``@skein`` appears in the body or in ``mentions``.
    """
    if not isinstance(post, dict):
        raise TypeError("post must be an object")
    post_id = _required_text(post.get("id"), "id")
    thread_raw = post.get("thread_id")
    thread_id = _text(thread_raw) or post_id
    url = _text(post.get("url"))
    body = _text(post.get("body"))
    return {
        "title": _text(post.get("title")),
        "description": body,
        "source": "forum",
        "external_id": post_id,
        "thread_key": thread_id,
        "requester": _text(post.get("author")),
        "mentioned": _mentioned(body, post.get("mentions")),
        "severity": _severity(post.get("tags")),
        "category": "",
        "labels": [],
        "links": [url] if url else [],
        "event_type": "",
        "audience": "public",
        "source_url": url,
        "channel_message_id": post_id,
    }


def callback_to_reply(callback: dict) -> dict:
    """Pull the fields needed to post one ``thread.reply`` back to the forum.

    The marker is the ``<!-- skein-delivery:<id> -->`` comment at the end of
    ``reply.text``, or ``""`` when the text does not end with one. A callback
    missing ``event``, ``reply``, ``text``, ``delivery_id``, ``dedup_key``,
    ``reply.event``, or ``target.thread_id`` raises ``ValueError``. A value of
    the wrong type raises ``TypeError``.
    """
    if not isinstance(callback, dict):
        raise TypeError("callback must be an object")
    if callback.get("event") != "thread.reply":
        raise ValueError("missing event")
    if "reply" not in callback:
        raise ValueError("missing reply")
    reply = callback["reply"]
    if not isinstance(reply, dict):
        raise TypeError("reply must be an object")
    if "target" not in reply:
        raise ValueError("missing target")
    target = reply["target"]
    if not isinstance(target, dict):
        raise TypeError("target must be an object")
    thread_id = _text(target.get("thread_id"))
    if not thread_id:
        raise ValueError("missing thread_id")
    if "text" not in reply or not isinstance(reply.get("text"), str):
        raise ValueError("missing text")
    if "delivery_id" not in reply:
        raise ValueError("missing delivery_id")
    if "dedup_key" not in reply:
        raise ValueError("missing dedup_key")
    event = _text(reply.get("event"))
    if not event:
        raise ValueError("missing event")
    text = reply["text"]
    return {
        "thread_id": thread_id,
        "text": text,
        "marker": _marker_from_text(text),
        "delivery_id": _text(reply.get("delivery_id")),
        "dedup_key": _text(reply.get("dedup_key")),
        "event": event,
    }


def already_delivered(seen: set[str], reply: dict) -> bool:
    """Whether this reply was already posted.

    The key is ``delivery_id`` when it is non-empty, otherwise ``dedup_key``.
    Does not modify ``seen``; the caller records the key after a successful post
    so a failed post can be retried.
    """
    key = delivery_key(reply)
    return bool(key) and key in seen


def delivery_key(reply: dict) -> str:
    """Identity used to drop a replayed forum callback."""
    delivery_id = _text(reply.get("delivery_id"))
    if delivery_id:
        return delivery_id
    return _text(reply.get("dedup_key"))


def status_note(event: str, payload_code: str | None = None) -> str:
    """One short Chinese sentence for forum readers.

    ``payload_code`` selects a note only when it is itself a known event name.
    Unknown codes are ignored so branch names, SHAs, and logs cannot leak.
    """
    if event in _NOTES:
        return _NOTES[event]
    if payload_code and payload_code in _NOTES:
        return _NOTES[payload_code]
    return "进展已更新"


def _marker_from_text(text: str) -> str:
    match = _MARKER_TAIL.search(text)
    if match is None:
        return ""
    return f"<!-- skein-delivery:{match.group(1)} -->"


def _severity(tags: object) -> str:
    if not isinstance(tags, list):
        return "normal"
    found: set[str] = set()
    for tag in tags:
        name = _text(tag).lower()
        if name in _SEVERITY_RANK:
            found.add(name)
    for level in _SEVERITY_RANK:
        if level in found:
            return level
    return "normal"


def _mentioned(body: str, mentions: object) -> bool:
    if _MENTION in body.lower():
        return True
    if not isinstance(mentions, list):
        return False
    return any(_MENTION in _text(item).lower() for item in mentions)


def _required_text(value: object, field: str) -> str:
    text = _text(value)
    if not text:
        raise ValueError(f"missing {field}")
    return text


def _text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()
