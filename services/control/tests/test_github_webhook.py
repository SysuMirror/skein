"""Offline tests for GitHub webhook normalization."""

import hashlib
import hmac

import pytest

from skein.github_webhook import (
    Ignored,
    WebhookEvent,
    normalize,
    resolve_thread_key,
    verify_signature,
)

REPO = "acme-corp/app"
ISSUE_URL = "https://github.example.com/acme-corp/app/issues/7"
PR_URL = "https://github.example.com/acme-corp/app/pull/7"
COMMENT_URL = "https://github.example.com/acme-corp/app/issues/7#issuecomment-42"
REVIEW_COMMENT_URL = "https://github.example.com/acme-corp/app/pull/7#discussion_r77"
REVIEW_URL = "https://github.example.com/acme-corp/app/pull/7#pullrequestreview-9"
UPDATED = "2026-01-02T03:04:05Z"


def _signature(secret: str, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return "sha256=" + digest


def _repository(private: bool | None = False) -> dict:
    repository: dict = {"full_name": REPO}
    if private is not None:
        repository["private"] = private
    return repository


def _user(login: str = "octocat", user_type: str = "User") -> dict:
    return {"login": login, "type": user_type}


def _issue_obj(
    *,
    number: int = 7,
    issue_id: int = 1001,
    title: str = "Widget breaks",
    body: str | None = "Please look at this.",
    login: str = "octocat",
    user_type: str = "User",
    association: str | None = "OWNER",
    updated_at: str = UPDATED,
    html_url: str = ISSUE_URL,
    pull_request: bool = False,
    include_body: bool = True,
) -> dict:
    issue: dict = {
        "id": issue_id,
        "number": number,
        "title": title,
        "updated_at": updated_at,
        "html_url": html_url,
        "user": _user(login, user_type),
    }
    if include_body:
        issue["body"] = body
    if association is not None:
        issue["author_association"] = association
    if pull_request:
        issue["pull_request"] = {"url": "https://example.com/api/pulls/7"}
    return issue


def _issue_payload(**kwargs: object) -> dict:
    private = kwargs.pop("private", False)
    include_repository = kwargs.pop("include_repository", True)
    payload: dict = {"issue": _issue_obj(**kwargs)}  # type: ignore[arg-type]
    if include_repository:
        payload["repository"] = _repository(private)  # type: ignore[arg-type]
    return payload


def _comment_payload(
    *,
    body: str | None = "Looks good.",
    comment_id: int = 42,
    updated_at: str = "2026-01-03T00:00:00Z",
    html_url: str = COMMENT_URL,
    login: str = "octocat",
    user_type: str = "User",
    association: str | None = "MEMBER",
    number: int = 7,
    title: str = "Widget breaks",
    issue_url: str = ISSUE_URL,
    pull_request: bool = False,
    private: bool | None = False,
) -> dict:
    comment: dict = {
        "id": comment_id,
        "body": body,
        "updated_at": updated_at,
        "html_url": html_url,
        "user": _user(login, user_type),
    }
    if association is not None:
        comment["author_association"] = association
    return {
        "repository": _repository(private),
        "issue": _issue_obj(
            number=number,
            title=title,
            html_url=issue_url,
            pull_request=pull_request,
            association=None,
        ),
        "comment": comment,
    }


def _pr_obj(
    *,
    number: int = 7,
    pr_id: int = 55,
    title: str = "Widget breaks",
    login: str = "octocat",
    user_type: str = "User",
    association: str | None = "OWNER",
    updated_at: str = "2026-04-05T00:00:00Z",
    html_url: str = PR_URL,
) -> dict:
    pull_request: dict = {
        "id": pr_id,
        "number": number,
        "title": title,
        "updated_at": updated_at,
        "html_url": html_url,
        "user": _user(login, user_type),
    }
    if association is not None:
        pull_request["author_association"] = association
    return pull_request


def test_verify_signature_accepts_valid_digest():
    body = b'{"zen":"placeholders only"}'
    header = _signature("test-secret", body)
    assert verify_signature("test-secret", body, header) is True
    assert verify_signature("test-secret", body, "sha256=" + header.split("=", 1)[1].upper()) is True


def test_verify_signature_rejects_wrong_or_missing_header():
    body = b'{"zen":"placeholders only"}'
    header = _signature("test-secret", body)
    assert verify_signature("other-secret", body, header) is False
    assert verify_signature("test-secret", body + b" ", header) is False
    assert verify_signature("test-secret", body, "") is False
    assert verify_signature("test-secret", body, "sha256=") is False
    assert verify_signature("test-secret", body, "sha1=" + header.split("=", 1)[1]) is False
    assert verify_signature("test-secret", body, header[:-1]) is False
    assert verify_signature("test-secret", body, None) is False  # type: ignore[arg-type]
    assert verify_signature("test-secret", body, "sha256=" + ("I" * 64)) is False
    odd = "sha256=" + ("İ" * 64)
    assert verify_signature("test-secret", body, odd) is False


@pytest.mark.parametrize("action", ["opened", "reopened", "edited"])
def test_issue_events(action: str):
    event = normalize("issues", action, _issue_payload())
    assert event == WebhookEvent(
        external_id=f"issue-1001-{UPDATED}",
        thread_key=f"{REPO}#7",
        kind="issue",
        repo=REPO,
        number=7,
        title="Widget breaks",
        actor="octocat",
        text="Widget breaks\n\nPlease look at this.",
        mentioned=False,
        event_type=f"issues.{action}",
        audience="public",
        source_url=ISSUE_URL,
        channel_message_id="1001",
        record_only=False,
        url=ISSUE_URL,
    )


@pytest.mark.parametrize("action", ["created", "edited"])
def test_issue_comment_events(action: str):
    event = normalize("issue_comment", action, _comment_payload())
    assert isinstance(event, WebhookEvent)
    assert event.external_id == "issuecomment-42-2026-01-03T00:00:00Z"
    assert event.kind == "issue"
    assert event.thread_key == f"{REPO}#7"
    assert event.title == "Looks good."
    assert event.text == "Widget breaks\n\nLooks good."
    assert event.actor == "octocat"
    assert event.source_url == COMMENT_URL
    assert event.url == ISSUE_URL
    assert event.channel_message_id == "42"
    assert event.event_type == f"issue_comment.{action}"
    assert event.record_only is False


def test_issue_comment_on_pull_request_shares_thread_key():
    issue = normalize("issues", "opened", _issue_payload(number=7))
    comment = normalize(
        "issue_comment",
        "created",
        _comment_payload(number=7, pull_request=True, issue_url=PR_URL),
    )
    assert isinstance(issue, WebhookEvent)
    assert isinstance(comment, WebhookEvent)
    assert comment.kind == "pull_request"
    assert issue.kind == "issue"
    assert comment.thread_key == issue.thread_key == f"{REPO}#7"
    assert comment.external_id.startswith("issuecomment-")
    assert comment.url == PR_URL


def test_pull_request_review_comment():
    payload = {
        "repository": _repository(),
        "pull_request": _pr_obj(),
        "comment": {
            "id": 77,
            "body": "On line 4.",
            "updated_at": "2026-04-05T01:02:03Z",
            "html_url": REVIEW_COMMENT_URL,
            "user": _user("reviewer"),
            "author_association": "COLLABORATOR",
        },
    }
    event = normalize("pull_request_review_comment", "created", payload)
    assert isinstance(event, WebhookEvent)
    assert event.external_id == "prcomment-77-2026-04-05T01:02:03Z"
    assert event.kind == "pull_request"
    assert event.thread_key == f"{REPO}#7"
    assert event.title == "On line 4."
    assert event.text == "Widget breaks\n\nOn line 4."
    assert event.actor == "reviewer"
    assert event.source_url == REVIEW_COMMENT_URL
    assert event.url == PR_URL
    assert event.channel_message_id == "77"
    assert event.event_type == "pull_request_review_comment.created"
    assert event.record_only is False


def test_pull_request_review_comment_edited():
    payload = {
        "repository": _repository(),
        "pull_request": _pr_obj(),
        "comment": {
            "id": 77,
            "body": "Edited.",
            "updated_at": "2026-04-06T00:00:00Z",
            "html_url": REVIEW_COMMENT_URL,
            "user": _user(),
            "author_association": "OWNER",
        },
    }
    event = normalize("pull_request_review_comment", "edited", payload)
    assert isinstance(event, WebhookEvent)
    assert event.external_id.startswith("prcomment-")
    assert event.event_type == "pull_request_review_comment.edited"
    assert event.kind == "pull_request"


def test_issue_comment_title_is_the_request_not_the_issue_title():
    payload = _comment_payload(
        body="## Fix the dosing\n\n- the timer fires twice\n- see the logs"
    )
    event = normalize("issue_comment", "created", payload)
    assert isinstance(event, WebhookEvent)
    assert event.title == "Fix the dosing"
    assert event.text == "Widget breaks\n\n## Fix the dosing\n\n- the timer fires twice\n- see the logs"
    blank = normalize("issue_comment", "created", _comment_payload(body="   \n  "))
    assert isinstance(blank, WebhookEvent)
    assert blank.title == "Widget breaks"
    assert blank.text == "   \n  "
    mentioned = normalize(
        "issue_comment",
        "created",
        _comment_payload(body="@widget-bot ## Fix the dosing\n\n- timer fires twice"),
    )
    assert isinstance(mentioned, WebhookEvent)
    assert mentioned.title == "Fix the dosing"
    mention_only = normalize(
        "issue_comment",
        "created",
        _comment_payload(body="@widget-bot\n### Fix the dosing"),
    )
    assert isinstance(mention_only, WebhookEvent)
    assert mention_only.title == "Fix the dosing"


def test_pull_request_review_submitted_uses_body():
    payload = {
        "repository": _repository(),
        "pull_request": _pr_obj(),
        "review": {
            "id": 9,
            "body": "Ship it.",
            "state": "approved",
            "submitted_at": "2026-04-05T01:02:03Z",
            "html_url": REVIEW_URL,
            "user": _user("reviewer"),
            "author_association": "OWNER",
        },
    }
    event = normalize("pull_request_review", "submitted", payload)
    assert isinstance(event, WebhookEvent)
    assert event.external_id == "prreview-9-2026-04-05T01:02:03Z"
    assert event.kind == "pull_request"
    assert event.thread_key == f"{REPO}#7"
    assert event.title == "Ship it."
    assert event.text == "Widget breaks\n\nShip it."
    assert event.source_url == REVIEW_URL
    assert event.url == PR_URL
    assert event.channel_message_id == "9"
    assert event.event_type == "pull_request_review.submitted"


def test_pull_request_review_empty_body_uses_state():
    payload = {
        "repository": _repository(),
        "pull_request": _pr_obj(title="Add valve"),
        "review": {
            "id": 9,
            "body": None,
            "state": "approved",
            "submitted_at": "2026-04-05T01:02:03Z",
            "html_url": REVIEW_URL,
            "user": _user("reviewer"),
            "author_association": "MEMBER",
        },
    }
    event = normalize("pull_request_review", "submitted", payload)
    assert isinstance(event, WebhookEvent)
    assert event.text == "review approved"
    assert event.title == "Add valve"
    missing = dict(payload)
    missing["review"] = dict(payload["review"])
    del missing["review"]["body"]
    fallback = normalize("pull_request_review", "submitted", missing)
    assert isinstance(fallback, WebhookEvent)
    assert fallback.text == "review approved"


@pytest.mark.parametrize("action", ["synchronize", "closed"])
def test_pull_request_lifecycle_is_record_only(action: str):
    payload = {
        "repository": _repository(),
        "pull_request": _pr_obj(title="Please @acmebot"),
    }
    event = normalize("pull_request", action, payload, bot_login="acmebot")
    assert isinstance(event, WebhookEvent)
    assert event.kind == "pull_request"
    assert event.record_only is True
    assert event.external_id == f"pullrequest-55-{action}-2026-04-05T00:00:00Z"
    assert event.text == f"pull request {action}: Please @acmebot"
    assert event.mentioned is True
    assert event.thread_key == f"{REPO}#7"
    assert event.event_type == f"pull_request.{action}"
    assert event.actor == "octocat"
    assert event.channel_message_id == "55"
    assert event.url == PR_URL
    assert event.source_url == PR_URL


@pytest.mark.parametrize(
    ("event", "action"),
    [
        ("push", "opened"),
        ("issues", "deleted"),
        ("issue_comment", "deleted"),
        ("pull_request", "opened"),
        ("pull_request_review", "edited"),
        ("watch", ""),
    ],
)
def test_unknown_event_or_action_is_ignored(event: str, action: str):
    assert normalize(event, action, {"repository": {"full_name": REPO}}) == Ignored(
        "unsupported_event"
    )


def test_malformed_payload_is_ignored():
    assert normalize("issues", "opened", {}) == Ignored("malformed_payload")
    assert normalize("issues", "opened", []) == Ignored("malformed_payload")  # type: ignore[arg-type]
    assert normalize("issues", "opened", _issue_payload(include_repository=False)) == Ignored(
        "malformed_payload"
    )
    payload = _issue_payload()
    payload["issue"]["number"] = "7"
    assert normalize("issues", "opened", payload) == Ignored("malformed_payload")
    payload = _issue_payload()
    del payload["issue"]["user"]
    assert normalize("issues", "opened", payload) == Ignored("malformed_payload")
    payload = _issue_payload(include_body=False)
    assert normalize("issues", "opened", payload) == Ignored("malformed_payload")


@pytest.mark.parametrize(
    ("login", "user_type"),
    [
        ("dependabot[bot]", "Bot"),
        ("renovate[bot]", "User"),
        ("helper", "Bot"),
    ],
)
def test_bot_author_is_filtered(login: str, user_type: str):
    payload = _issue_payload(login=login, user_type=user_type)
    assert normalize("issues", "opened", payload) == Ignored("bot_author")


def test_self_echo_is_filtered_case_insensitively():
    payload = _issue_payload(login="Skein")
    assert normalize("issues", "opened", payload, bot_login="skein") == Ignored("self_echo")
    kept = normalize("issues", "opened", payload, bot_login="")
    assert isinstance(kept, WebhookEvent)
    assert kept.actor == "Skein"


def test_echo_marker_is_filtered_and_case_sensitive():
    marked = _issue_payload(body="thanks <!-- skein-delivery:abc -->")
    assert normalize("issues", "opened", marked) == Ignored("echo_marker")
    other = _issue_payload(body="<!-- Skein-delivery:abc -->")
    assert isinstance(normalize("issues", "opened", other), WebhookEvent)


def test_filters_return_the_first_hit():
    bot = _issue_payload(login="helper[bot]", body="<!-- skein-delivery:1 -->")
    assert normalize("issues", "opened", bot, bot_login="helper[bot]") == Ignored("bot_author")
    echo = _issue_payload(login="skein", body="<!-- skein-delivery:1 -->")
    assert normalize("issues", "opened", echo, bot_login="skein") == Ignored("self_echo")
    assert normalize("push", "created", {}) == Ignored("unsupported_event")


@pytest.mark.parametrize(
    ("association", "record_only"),
    [
        ("OWNER", False),
        ("MEMBER", False),
        ("COLLABORATOR", False),
        ("owner", False),
        ("CONTRIBUTOR", True),
        ("NONE", True),
        (None, True),
        ("", True),
    ],
)
def test_record_only_follows_trusted_associations(association: str | None, record_only: bool):
    event = normalize("issues", "opened", _issue_payload(association=association))
    assert isinstance(event, WebhookEvent)
    assert event.record_only is record_only


def test_audience_is_private_unless_repository_is_explicitly_public():
    private = normalize("issues", "opened", _issue_payload(private=True))
    missing = normalize("issues", "opened", _issue_payload(private=None))
    public = normalize("issues", "opened", _issue_payload(private=False))
    assert isinstance(private, WebhookEvent)
    assert isinstance(missing, WebhookEvent)
    assert isinstance(public, WebhookEvent)
    assert private.audience == "private"
    assert missing.audience == "private"
    assert public.audience == "public"


def test_mention_is_case_insensitive_and_off_without_bot_login():
    mentioned = normalize(
        "issue_comment",
        "created",
        _comment_payload(body="Hey @AcmeBot, take a look"),
        bot_login="acmebot",
    )
    assert isinstance(mentioned, WebhookEvent)
    assert mentioned.mentioned is True
    silent = normalize(
        "issue_comment",
        "created",
        _comment_payload(body="Hey @acmebot, take a look"),
        bot_login="",
    )
    assert isinstance(silent, WebhookEvent)
    assert silent.mentioned is False
    inside = normalize(
        "issue_comment",
        "created",
        _comment_payload(body="Hey @acmebotextra please"),
        bot_login="acmebot",
    )
    assert isinstance(inside, WebhookEvent)
    assert inside.mentioned is False


def test_null_issue_body_becomes_empty_text():
    event = normalize("issues", "opened", _issue_payload(body=None))
    assert isinstance(event, WebhookEvent)
    assert event.text == "Widget breaks\n\n"


def test_long_fields_are_truncated():
    title = "T" * 250
    body = "B" * 25_000
    actor = "a" * 300
    url = "https://example.com/" + ("u" * 600)
    event = normalize(
        "issues",
        "opened",
        _issue_payload(title=title, body=body, login=actor, html_url=url),
    )
    assert isinstance(event, WebhookEvent)
    assert event.title == "T" * 200
    assert len(event.text) == 20_000
    assert event.text.startswith(title + "\n\n")
    assert event.actor == "a" * 256
    assert len(event.url) == 512
    assert len(event.source_url) == 512


@pytest.mark.parametrize(
    "body",
    [
        "close #12",
        "closes #12",
        "closed #12",
        "fix #12",
        "Fixes #12",
        "fixed #12",
        "resolve #12",
        "resolves #12",
        "Resolved #12",
        "Fixes: #12",
        "  Fixes #12",
        "Done. Fixes #12",
        "Ship it\n\nFixes #12",
        "This fixes #12",
        "This closes #12",
    ],
)
def test_resolve_thread_key_binds_known_closing_reference(body: str):
    known = {f"{REPO}#12"}
    assert resolve_thread_key(REPO, 40, body, known) == f"{REPO}#12"


def test_resolve_thread_key_falls_back_without_a_known_closing_reference():
    known = {f"{REPO}#12"}
    assert resolve_thread_key(REPO, 40, "Fixes #12", set()) == f"{REPO}#40"
    assert resolve_thread_key(REPO, 40, "Fixes #99", known) == f"{REPO}#40"
    assert resolve_thread_key(REPO, 40, "great fix #12", known) == f"{REPO}#40"
    assert resolve_thread_key(REPO, 40, "See #12", known) == f"{REPO}#40"
    assert resolve_thread_key(REPO, 40, "Fixes #99\nCloses #12", known) == f"{REPO}#12"
    both = {f"{REPO}#12", f"{REPO}#3"}
    assert resolve_thread_key(REPO, 40, "Fixes #3\nCloses #12", both) == f"{REPO}#3"
