"""Public reply texts stay limited to ticket code, status, URL, sha, and verdict."""

from __future__ import annotations

import dataclasses

import pytest

from skein.replies import (
    EVENTS,
    MARKER_PREFIX,
    ReplyTarget,
    compose,
    dedup_key,
    delivery_marker,
)

_CODE = "SK-1234"
_URL = "https://example.invalid/acme/widgets/pull/9"
_SHA = "abc1234deadbeef"
_VERDICT = "pass"
_LONG_STATUS = "internal-evidence-" + ("abcdefghij" * 30)
_LEAKS = ("summary", "log", "dispatch_id", "worker_id")
_STATUS_EVENTS = frozenset({"ticket.received", "release.confirmed"})


@pytest.mark.parametrize(
    ("event", "extra", "expected"),
    [
        ("ticket.received", {}, "Received SK-1234."),
        ("ticket.received", {"status": "open"}, "Received SK-1234. Status: open."),
        ("candidate.ready", {}, "SK-1234 is ready for review."),
        (
            "candidate.ready",
            {"short_sha": _SHA},
            "SK-1234 is ready for review. Head: abc1234deadbeef.",
        ),
        (
            "candidate.ready",
            {"verification": _VERDICT},
            "SK-1234 is ready for review. Verification: pass.",
        ),
        (
            "candidate.ready",
            {"short_sha": _SHA, "verification": _VERDICT},
            "SK-1234 is ready for review. Head: abc1234deadbeef. Verification: pass.",
        ),
        (
            "pr.opened",
            {"pr_url": _URL},
            "Draft pull request for SK-1234: https://example.invalid/acme/widgets/pull/9",
        ),
        ("pr.opened", {}, "Draft pull request opened for SK-1234."),
        ("review.approved", {}, "SK-1234 was approved."),
        (
            "review.approved",
            {"verification": _VERDICT},
            "SK-1234 was approved. Verification: pass.",
        ),
        ("review.rejected", {}, "SK-1234 was rejected in review."),
        (
            "review.rejected",
            {"verification": _VERDICT},
            "SK-1234 was rejected in review. Verification: pass.",
        ),
        ("release.confirmed", {}, "SK-1234 was released."),
        (
            "release.confirmed",
            {"status": "live"},
            "SK-1234 was released. Status: live.",
        ),
        (
            "release.confirmed",
            {"verification": _VERDICT},
            "SK-1234 was released. Verification: pass.",
        ),
        (
            "release.confirmed",
            {"status": "live", "verification": _VERDICT},
            "SK-1234 was released. Status: live. Verification: pass.",
        ),
    ],
)
def test_compose_each_event(event: str, extra: dict[str, str], expected: str) -> None:
    text = compose(event, code=_CODE, **extra)
    assert text == expected
    assert not text.endswith("\n")


def test_events_are_the_public_set() -> None:
    assert EVENTS == (
        "ticket.received",
        "candidate.ready",
        "pr.opened",
        "review.approved",
        "review.rejected",
        "review.changes_requested",
        "release.confirmed",
    )


def test_compose_keeps_only_fields_that_belong_to_the_event() -> None:
    common = {
        "code": _CODE,
        "status": "QUEUED",
        "pr_url": _URL,
        "short_sha": _SHA,
        "verification": _VERDICT,
    }
    assert compose("ticket.received", **common) == "Received SK-1234. Status: QUEUED."
    assert (
        compose("candidate.ready", **common)
        == "SK-1234 is ready for review. Head: abc1234deadbeef. Verification: pass."
    )
    assert (
        compose("pr.opened", **common)
        == "Draft pull request for SK-1234: https://example.invalid/acme/widgets/pull/9"
    )
    assert compose("review.approved", **common) == "SK-1234 was approved. Verification: pass."
    assert (
        compose("review.rejected", **common)
        == "SK-1234 was rejected in review. Verification: pass."
    )
    assert (
        compose("release.confirmed", **common)
        == "SK-1234 was released. Status: QUEUED. Verification: pass."
    )


def test_compose_strips_edges_and_does_not_rewrite_the_value() -> None:
    status = "  in review  "
    text = compose("ticket.received", code="  SK-1234  ", status=status)
    assert text == "Received SK-1234. Status: in review."
    long_sha = "a" * 80
    ready = compose("candidate.ready", code=_CODE, short_sha=f"  {long_sha}  ")
    assert ready == f"SK-1234 is ready for review. Head: {long_sha}."


def test_blank_optional_fields_are_omitted() -> None:
    assert compose("ticket.received", code=_CODE, status="   ") == "Received SK-1234."
    assert (
        compose("candidate.ready", code=_CODE, short_sha="  ", verification="\n")
        == "SK-1234 is ready for review."
    )
    assert compose("pr.opened", code=_CODE, pr_url="  ") == "Draft pull request opened for SK-1234."
    assert compose("review.approved", code=_CODE, verification=" ") == "SK-1234 was approved."
    assert (
        compose("release.confirmed", code=_CODE, status="\t", verification=" ")
        == "SK-1234 was released."
    )


@pytest.mark.parametrize("event", ["", "nope", "ticket.closed", "Ticket.received"])
def test_unknown_event_raises(event: str) -> None:
    with pytest.raises(ValueError):
        compose(event, code=_CODE)


@pytest.mark.parametrize("event", EVENTS)
def test_empty_code_raises(event: str) -> None:
    with pytest.raises(ValueError):
        compose(event, code="")
    with pytest.raises(ValueError):
        compose(event, code="   ")


def test_compose_rejects_unknown_keyword() -> None:
    with pytest.raises(TypeError):
        compose("ticket.received", code=_CODE, summary="secret title")  # type: ignore[call-arg]


def test_delivery_marker_format() -> None:
    marker = delivery_marker("abc-123")
    assert marker == "<!-- skein-delivery:abc-123 -->"
    assert marker == f"{MARKER_PREFIX}abc-123 -->"
    assert MARKER_PREFIX == "<!-- skein-delivery:"


def test_dedup_key_format() -> None:
    assert dedup_key("github", "issue-9", "ticket.received") == "github:issue-9:ticket.received"
    assert dedup_key("github", "issue-9", "pr.opened", "") == "github:issue-9:pr.opened"
    assert dedup_key("github", "issue-9", "pr.opened", "abc1234") == "github:issue-9:pr.opened:abc1234"
    assert (
        dedup_key("github", "issue-9", "review.approved", suffix="pass")
        == "github:issue-9:review.approved:pass"
    )


def test_reply_target_defaults() -> None:
    target = ReplyTarget(provider="github", repo="acme/widgets", number=9, thread_id="issue-9")
    assert target.provider == "github"
    assert target.repo == "acme/widgets"
    assert target.number == 9
    assert target.thread_id == "issue-9"
    assert target.connector_id == ""
    callback = ReplyTarget(
        provider="",
        repo="acme/widgets",
        number=9,
        thread_id="issue-9",
        connector_id="conn-1",
    )
    assert callback.provider == ""
    assert callback.connector_id == "conn-1"
    with pytest.raises(dataclasses.FrozenInstanceError):
        target.thread_id = "other"  # type: ignore[misc]


@pytest.mark.parametrize("event", EVENTS)
def test_leak_guard(event: str) -> None:
    bare = compose(event, code=_CODE)
    shown = compose(
        event,
        code=_CODE,
        status=_LONG_STATUS,
        pr_url=_URL,
        short_sha=_SHA,
        verification=_VERDICT,
    )
    for text in (bare, shown):
        folded = text.lower()
        for leak in _LEAKS:
            assert leak not in text
            assert leak not in folded
        assert "<!--" not in text
        assert not text.endswith("\n")
    assert _LONG_STATUS not in bare
    if event in _STATUS_EVENTS:
        assert f"Status: {_LONG_STATUS}." in shown
    else:
        assert _LONG_STATUS not in shown
