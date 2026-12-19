"""Offline tests for the example forum connector.

Transform and callback handling only. No poll loop, no listening socket, no network.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib
import json
import logging
import sys
import time
from pathlib import Path

import pytest

from skein.notify import TIMESTAMP_TOLERANCE_S
from skein.notify import sign as notify_sign

SECRET = "test-callback-secret"
_NOW = 1_800_000_000


def _load_forum():
    """The example package lives outside the control-plane ``src`` tree."""
    root = str(Path(__file__).resolve().parents[2] / "connectors")
    if root not in sys.path:
        sys.path.insert(0, root)
    return (
        importlib.import_module("forum.connector"),
        importlib.import_module("forum.transform"),
        importlib.import_module("forum.forum_client"),
    )


_connector, _transform, _client = _load_forum()
CallbackHandler = _connector.CallbackHandler
Poller = _connector.Poller
already_delivered = _transform.already_delivered
callback_to_reply = _transform.callback_to_reply
post_to_trigger = _transform.post_to_trigger
status_note = _transform.status_note
ExampleForumClient = _client.ExampleForumClient
ForumClientError = _client.ForumClientError


def _post(**overrides: object) -> dict:
    post: dict = {
        "id": "p-42",
        "thread_id": "t-7",
        "author": "alice",
        "title": "登录按钮错位",
        "body": "手机上按钮超出屏幕",
        "url": "https://forum.example.com/t/7#p-42",
        "tags": ["bug"],
        "mentions": [],
    }
    post.update(overrides)
    return post


def _callback(**reply_overrides: object) -> dict:
    reply: dict = {
        "text": "Received SK-1.\n\n<!-- skein-delivery:deliv-1 -->",
        "audience": "public",
        "delivery_id": "deliv-1",
        "dedup_key": "forum:t-7:ticket.received",
        "event": "ticket.received",
        "target": {
            "provider": "",
            "repo": "",
            "number": 0,
            "thread_id": "t-7",
            "connector_id": "forum-1",
        },
    }
    reply.update(reply_overrides)
    return {"event": "thread.reply", "connector_id": "forum-1", "reply": reply}


def _sign(timestamp: int, body: bytes, secret: str = SECRET) -> str:
    """Same construction as ``skein.notify.sign``."""
    message = f"{timestamp}.".encode() + body
    signed = "v1=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    assert signed == notify_sign(timestamp, body, secret)
    return signed


def _headers(
    body: bytes,
    *,
    timestamp: int | None = None,
    secret: str = SECRET,
    signature: str | None = None,
) -> dict[str, str]:
    stamp = int(time.time()) if timestamp is None else timestamp
    return {
        "Content-Type": "application/json",
        "X-Skein-Event": "thread.reply",
        "X-Skein-Webhook-Timestamp": str(stamp),
        "X-Skein-Webhook-Signature": (
            _sign(stamp, body, secret) if signature is None else signature
        ),
    }


class _Poster:
    def __init__(self, exc: BaseException | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.exc = exc

    def __call__(self, thread_id: str, text: str) -> None:
        self.calls.append((thread_id, text))
        if self.exc is not None:
            raise self.exc


class _FlakyPoster:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, thread_id: str, text: str) -> None:
        self.calls.append((thread_id, text))
        if len(self.calls) == 1:
            raise RuntimeError("forum down")


class _Forum:
    def __init__(self, posts: list[dict]) -> None:
        self.posts = posts
        self.replies: list[tuple[str, str]] = []

    def new_posts(self, since: str | None) -> list[dict]:
        return list(self.posts)

    def post_reply(self, thread_id: str, text: str) -> None:
        self.replies.append((thread_id, text))


class _Resp:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self.status = status

    def read(self) -> bytes:
        return self._body


def test_post_to_trigger_maps_fields() -> None:
    body = post_to_trigger(_post())
    assert body["source"] == "forum"
    assert body["external_id"] == "p-42"
    assert body["thread_key"] == "t-7"
    assert body["requester"] == "alice"
    assert body["title"] == "登录按钮错位"
    assert body["text"] == "手机上按钮超出屏幕"
    assert body["links"] == ["https://forum.example.com/t/7#p-42"]
    assert body["source_url"] == "https://forum.example.com/t/7#p-42"
    assert body["channel_message_id"] == "p-42"
    assert body["audience"] == "public"
    assert body["severity"] == "normal"
    assert body["mentioned"] is False
    assert body["category"] == ""
    assert body["labels"] == []
    assert body["event_type"] == ""


@pytest.mark.parametrize(
    ("tags", "severity"),
    [
        (None, "normal"),
        ([], "normal"),
        (["bug"], "normal"),
        (["low"], "low"),
        (["high"], "high"),
        (["critical"], "critical"),
        (["HIGH"], "high"),
        (["low", "critical"], "critical"),
        (["critical-bug"], "normal"),
    ],
)
def test_post_to_trigger_severity(tags: object, severity: str) -> None:
    assert post_to_trigger(_post(tags=tags))["severity"] == severity


def test_mentioned_when_body_contains_skein() -> None:
    body = post_to_trigger(_post(body="请看一下 @Skein"))
    assert body["mentioned"] is True


def test_mentioned_when_list_contains_skein() -> None:
    body = post_to_trigger(_post(mentions=["@skein"]))
    assert body["mentioned"] is True


def test_not_mentioned_without_at_skein() -> None:
    body = post_to_trigger(_post(body="skein 这个词", mentions=["bob", "skein"]))
    assert body["mentioned"] is False


def test_callback_marker_is_parsed_from_the_tail() -> None:
    text = "Received SK-1.\n\n<!--  skein-delivery:deliv-9  -->\n"
    reply = callback_to_reply(_callback(text=text, delivery_id="deliv-9"))
    assert reply["marker"] == "<!-- skein-delivery:deliv-9 -->"
    assert reply["thread_id"] == "t-7"
    assert reply["delivery_id"] == "deliv-9"
    assert reply["dedup_key"] == "forum:t-7:ticket.received"
    assert reply["event"] == "ticket.received"
    assert reply["text"] == text
    assert set(reply) == {
        "thread_id",
        "text",
        "marker",
        "delivery_id",
        "dedup_key",
        "event",
    }


def test_callback_marker_absent_when_comment_is_not_at_the_tail() -> None:
    text = "see <!-- skein-delivery:nope --> then more"
    reply = callback_to_reply(_callback(text=text))
    assert reply["marker"] == ""


def _drop_event(payload: dict) -> None:
    del payload["event"]


def _wrong_event(payload: dict) -> None:
    payload["event"] = "ticket.status"


def _drop_reply(payload: dict) -> None:
    del payload["reply"]


def _drop_text(payload: dict) -> None:
    del payload["reply"]["text"]


def _drop_delivery(payload: dict) -> None:
    del payload["reply"]["delivery_id"]


def _drop_dedup(payload: dict) -> None:
    del payload["reply"]["dedup_key"]


def _drop_reply_event(payload: dict) -> None:
    del payload["reply"]["event"]


def _drop_target(payload: dict) -> None:
    del payload["reply"]["target"]


def _blank_thread(payload: dict) -> None:
    payload["reply"]["target"]["thread_id"] = "  "


@pytest.mark.parametrize(
    "mutate",
    [
        _drop_event,
        _wrong_event,
        _drop_reply,
        _drop_text,
        _drop_delivery,
        _drop_dedup,
        _drop_reply_event,
        _drop_target,
        _blank_thread,
    ],
)
def test_callback_missing_fields_raise(mutate) -> None:
    payload = _callback()
    mutate(payload)
    with pytest.raises(ValueError):
        callback_to_reply(payload)


def test_already_delivered_same_delivery_id_is_true_on_the_second_check() -> None:
    reply = {"delivery_id": "d1", "dedup_key": "forum:t:ticket.received"}
    seen: set[str] = set()
    assert already_delivered(seen, reply) is False
    seen.add("d1")
    assert already_delivered(seen, reply) is True
    assert already_delivered({"forum:t:ticket.received"}, reply) is False


def test_already_delivered_empty_delivery_id_uses_dedup_key() -> None:
    reply = {"delivery_id": "", "dedup_key": "forum:t:ticket.received"}
    assert already_delivered(set(), reply) is False
    assert already_delivered({"forum:t:ticket.received"}, reply) is True
    blank = {"delivery_id": "  ", "dedup_key": "forum:t:ticket.received"}
    assert already_delivered({"forum:t:ticket.received"}, blank) is True


def test_signed_callback_posts_once_with_marker() -> None:
    payload = _callback()
    raw = json.dumps(payload).encode()
    poster = _Poster()
    seen: set[str] = set()
    handler = CallbackHandler(SECRET, poster, seen=seen)
    status, body = handler(raw, _headers(raw))
    assert status == 200
    assert body["ok"] is True
    assert poster.calls == [("t-7", payload["reply"]["text"])]
    assert "<!-- skein-delivery:deliv-1 -->" in poster.calls[0][1]
    assert seen == {"deliv-1"}


def test_bad_signature_is_401_and_does_not_post() -> None:
    raw = b"{"
    poster = _Poster()
    headers = _headers(raw, signature="v1=" + "ab" * 32)
    status, _body = CallbackHandler(SECRET, poster, seen=set())(raw, headers)
    assert status == 401
    assert poster.calls == []


def test_duplicate_delivery_returns_200_without_posting_again() -> None:
    raw = json.dumps(_callback()).encode()
    poster = _Poster()
    handler = CallbackHandler(SECRET, poster, seen=set())
    headers = _headers(raw)
    first, _ = handler(raw, headers)
    second, second_body = handler(raw, headers)
    assert first == 200
    assert second == 200
    assert second_body["duplicate"] is True
    assert len(poster.calls) == 1


def test_json_array_is_400() -> None:
    raw = b"[]"
    poster = _Poster()
    status, body = CallbackHandler(SECRET, poster, seen=set())(raw, _headers(raw))
    assert status == 400
    assert body["error"] == "bad_callback"
    assert poster.calls == []


def test_bad_json_is_400() -> None:
    raw = b"{"
    poster = _Poster()
    status, body = CallbackHandler(SECRET, poster, seen=set())(raw, _headers(raw))
    assert status == 400
    assert body["error"] == "bad_json"
    assert poster.calls == []


def test_reply_poster_error_is_500_and_can_be_retried() -> None:
    raw = json.dumps(_callback()).encode()
    poster = _FlakyPoster()
    seen: set[str] = set()
    handler = CallbackHandler(SECRET, poster, seen=seen)
    headers = _headers(raw)
    failed, failed_body = handler(raw, headers)
    assert failed == 500
    assert failed_body["error"] == "reply_failed"
    assert seen == set()
    retried, _ = handler(raw, headers)
    assert retried == 200
    assert len(poster.calls) == 2
    assert seen == {"deliv-1"}
    again, again_body = handler(raw, headers)
    assert again == 200
    assert again_body["duplicate"] is True
    assert len(poster.calls) == 2


def test_marker_is_appended_when_the_text_omits_it() -> None:
    payload = _callback(text="Received SK-1.")
    raw = json.dumps(payload).encode()
    poster = _Poster()
    status, _ = CallbackHandler(SECRET, poster, seen=set())(raw, _headers(raw))
    assert status == 200
    assert poster.calls == [("t-7", "Received SK-1.\n\n<!-- skein-delivery:deliv-1 -->")]


def test_empty_secret_skips_signature_and_warns(caplog: pytest.LogCaptureFixture) -> None:
    raw = json.dumps(_callback()).encode()
    poster = _Poster()
    caplog.set_level(logging.WARNING, logger="forum.connector")
    handler = CallbackHandler("", poster, seen=set())
    status, _ = handler(raw, {})
    assert status == 200
    assert len(poster.calls) == 1
    assert "FORUM_CALLBACK_SECRET" in caplog.text


def test_tolerance_matches_control_plane() -> None:
    assert _connector.TIMESTAMP_TOLERANCE_S == TIMESTAMP_TOLERANCE_S == 300


def test_stale_timestamp_is_rejected() -> None:
    raw = json.dumps(_callback()).encode()
    stale = _NOW - (TIMESTAMP_TOLERANCE_S + 1)
    poster = _Poster()
    status, _ = CallbackHandler(SECRET, poster, seen=set())(
        raw,
        _headers(raw, timestamp=stale),
        now=float(_NOW),
    )
    assert status == 401
    assert poster.calls == []


def test_timestamp_on_the_tolerance_boundary_is_accepted() -> None:
    raw = json.dumps(_callback()).encode()
    stamp = _NOW - TIMESTAMP_TOLERANCE_S
    poster = _Poster()
    status, _ = CallbackHandler(SECRET, poster, seen=set())(
        raw,
        _headers(raw, timestamp=stamp),
        now=float(_NOW),
    )
    assert status == 200
    assert len(poster.calls) == 1


def test_status_note_has_no_internal_evidence() -> None:
    assert status_note("ticket.received") == "已收到，排队处理"
    assert status_note("review.approved") == "已通过验收"
    samples = []
    events = (
        "ticket.received",
        "candidate.ready",
        "pr.opened",
        "review.approved",
        "review.rejected",
        "review.changes_requested",
        "unknown.event",
    )
    codes = (None, "deadbeefsha", "feature/branch-name", "log_tail", "日志摘录", "分支名")
    for event in events:
        for code in codes:
            samples.append(status_note(event, code))
    blob = "\n".join(samples).lower()
    assert "sha" not in blob
    assert "分支" not in blob
    assert "日志" not in blob
    assert "branch" not in blob
    assert "log" not in blob
    assert "deadbeef" not in blob


@pytest.mark.parametrize("status_code", [201, 409, 503])
def test_poller_settled_status_is_not_submitted_again(status_code: int) -> None:
    calls: list[str] = []

    def submit(payload: dict) -> int:
        calls.append(payload["external_id"])
        assert payload["source"] == "forum"
        return status_code

    seen: set[str] = set()
    poller = Poller(_Forum([_post()]), submit, seen=seen)
    poller.tick()
    poller.tick()
    assert calls == ["p-42"]
    assert seen == {"p-42"}


def test_poller_retries_the_same_external_id_after_a_server_error() -> None:
    calls: list[str] = []

    def submit(payload: dict) -> int:
        calls.append(payload["external_id"])
        return 500

    seen: set[str] = set()
    poller = Poller(_Forum([_post()]), submit, seen=seen)
    poller.tick()
    poller.tick()
    assert calls == ["p-42", "p-42"]
    assert seen == set()


def test_example_client_uses_injected_urlopen() -> None:
    seen: list[tuple[object, float]] = []

    def urlopen(request: object, timeout: float) -> _Resp:
        seen.append((request, timeout))
        method = getattr(request, "method", "")
        if method == "GET":
            body = b'{"posts": [{"id": "p-1", "thread_id": "t-1"}]}'
            return _Resp(body)
        return _Resp(b"{}", 201)

    client = ExampleForumClient("https://forum.example.com/api/", urlopen=urlopen)
    assert client.new_posts("p-0") == [{"id": "p-1", "thread_id": "t-1"}]
    first = seen[0][0]
    assert str(getattr(first, "full_url", "")).startswith("https://forum.example.com/api/posts?")
    assert "since=p-0" in str(getattr(first, "full_url", ""))
    assert seen[0][1] == 10.0
    client.post_reply("t 1", "你好 <!-- skein-delivery:d1 -->")
    posted = seen[1][0]
    assert getattr(posted, "method", "") == "POST"
    assert getattr(posted, "full_url", "") == (
        "https://forum.example.com/api/threads/t%201/replies"
    )
    data = getattr(posted, "data", b"")
    assert "你好" in data.decode()
    assert "skein-delivery:d1" in data.decode()


def test_example_client_turns_http_status_into_an_error() -> None:
    def urlopen(request: object, timeout: float) -> _Resp:
        return _Resp(b"no", 503)

    client = ExampleForumClient("https://forum.example.com/api", urlopen=urlopen)
    with pytest.raises(ForumClientError) as caught:
        client.new_posts(None)
    assert caught.value.status == 503
