"""GitHub webhook payloads -> normalized trigger facts (pure functions)."""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass

__all__ = [
    "Ignored",
    "WebhookEvent",
    "external_pr_snapshot",
    "normalize",
    "resolve_thread_key",
    "verify_signature",
]

_TITLE_LIMIT = 200
_TEXT_LIMIT = 20_000
_URL_LIMIT = 512
_ACTOR_LIMIT = 256
_ECHO_MARKER = "<!-- skein-delivery:"

_ISSUE_ACTIONS = frozenset(("opened", "reopened", "edited"))
_COMMENT_ACTIONS = frozenset(("created", "edited"))
_LIFECYCLE_ACTIONS = frozenset(("synchronize", "closed"))

# Conjugated keywords (fixes, closes, resolved, ...) bind anywhere. Bare
# close/fix/resolve bind only at the start of a clause, so "great fix #12"
# stays on the pull request's own thread.
_CLAUSE_REF = re.compile(
    r"(?:^|(?<=[\n\r.!?(\[;:,*-]))\s*"
    r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)"
    r":?[ \t]+#(\d+)\b",
    re.IGNORECASE | re.MULTILINE,
)
_INLINE_REF = re.compile(
    r"\b(?:closes|closed|fixes|fixed|resolves|resolved):?[ \t]+#(\d+)\b",
    re.IGNORECASE,
)
_MARKUP_PREFIX = re.compile(r"^(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)+")
_MENTION_PREFIX = re.compile(r"^(?:@[A-Za-z0-9][A-Za-z0-9_.-]*\s*)+")


def _comment_title(text: str) -> str:
    """The first meaningful line of a comment, as the ticket title.

    A comment on an issue or pull request is the request itself; the issue title is
    context, not the demand. Leading @mentions and Markdown markers are stripped and
    an empty body returns '' so the caller keeps the issue or PR title.
    """
    for raw in (text or "").splitlines():
        line = raw.strip()
        while line:
            cleaned = _MENTION_PREFIX.sub("", line).strip()
            cleaned = _MARKUP_PREFIX.sub("", cleaned).strip()
            if cleaned == line:
                break
            line = cleaned
        if line:
            return " ".join(line.split())[:_TITLE_LIMIT]
    return ""


@dataclass(frozen=True)
class Ignored:
    reason: str


@dataclass(frozen=True)
class WebhookEvent:
    external_id: str
    thread_key: str
    kind: str
    repo: str
    number: int
    title: str
    actor: str
    text: str
    mentioned: bool
    event_type: str
    audience: str
    source_url: str
    channel_message_id: str
    record_only: bool
    url: str


@dataclass(frozen=True)
class _Extracted:
    external_id: str
    kind: str
    repo: str
    number: int
    title: str
    actor: str
    user_type: str | None
    text: str
    audience: str
    source_url: str
    channel_message_id: str
    url: str
    association: str | None
    force_record_only: bool


def verify_signature(secret: str, body: bytes, header: str) -> bool:
    """True when ``header`` is ``sha256=`` plus the HMAC-SHA256 hex digest of ``body``."""
    if (
        not isinstance(secret, str)
        or not isinstance(body, bytes)
        or not isinstance(header, str)
    ):
        return False
    prefix = "sha256="
    if not header.startswith(prefix):
        return False
    signature = header[len(prefix) :].lower()
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    if len(signature) != len(expected):
        return False
    return hmac.compare_digest(expected, signature)


def normalize(
    event: str,
    action: str,
    payload: dict,
    *,
    bot_login: str = "",
    trusted_associations: tuple[str, ...] = ("OWNER", "MEMBER", "COLLABORATOR"),
) -> WebhookEvent | Ignored:
    """Map one GitHub event into a trigger fact, or an ignore reason."""
    if not _supported(event, action):
        return Ignored("unsupported_event")
    if not isinstance(payload, dict):
        return Ignored("malformed_payload")
    extracted = _extract(event, action, payload)
    if extracted is None:
        return Ignored("malformed_payload")
    if _is_bot(extracted.actor, extracted.user_type):
        return Ignored("bot_author")
    if bot_login and extracted.actor.lower() == bot_login.lower():
        return Ignored("self_echo")
    if _ECHO_MARKER in extracted.text:
        return Ignored("echo_marker")
    return _event_from(extracted, event, action, bot_login, trusted_associations)


def resolve_thread_key(repo: str, pr_number: int, pr_body: str, known_keys: set[str]) -> str:
    """Return an existing issue thread when the PR body closes it, else the PR key."""
    fallback = f"{repo}#{pr_number}"
    if not isinstance(pr_body, str) or not pr_body:
        return fallback
    found: list[tuple[int, str]] = []
    for pattern in (_CLAUSE_REF, _INLINE_REF):
        found.extend((match.start(1), match.group(1)) for match in pattern.finditer(pr_body))
    seen: set[int] = set()
    for start, number in sorted(found):
        if start in seen:
            continue
        seen.add(start)
        key = f"{repo}#{number}"
        if key in known_keys:
            return key
    return fallback


def _supported(event: str, action: str) -> bool:
    if event == "issues":
        return action in _ISSUE_ACTIONS
    if event == "issue_comment":
        return action in _COMMENT_ACTIONS
    if event == "pull_request_review_comment":
        return action in _COMMENT_ACTIONS
    if event == "pull_request_review":
        return action == "submitted"
    if event == "pull_request":
        return action in _LIFECYCLE_ACTIONS
    return False


def _extract(event: str, action: str, payload: dict) -> _Extracted | None:
    located = _repo(payload)
    if located is None:
        return None
    repo, audience = located
    if event == "issues":
        return _from_issue(payload, repo, audience)
    if event == "issue_comment":
        return _from_issue_comment(payload, repo, audience)
    if event == "pull_request_review_comment":
        return _from_review_comment(payload, repo, audience)
    if event == "pull_request_review":
        return _from_review(payload, repo, audience)
    if event == "pull_request":
        return _from_pull_request(payload, action, repo, audience)
    return None


def _from_issue(payload: dict, repo: str, audience: str) -> _Extracted | None:
    issue = _req_dict(payload, "issue")
    if issue is None:
        return None
    author = _author(issue)
    issue_id = _req_int(issue, "id")
    number = _req_int(issue, "number")
    title = _req_str(issue, "title")
    updated_at = _req_str(issue, "updated_at")
    html_url = _req_str(issue, "html_url")
    body = _text_body(issue)
    if author is None or _any_none(issue_id, number, title, updated_at, html_url, body):
        return None
    assert issue_id is not None and number is not None
    assert title is not None and updated_at is not None and html_url is not None
    assert body is not None
    actor, user_type, association = author
    ident = str(issue_id)
    return _Extracted(
        external_id=f"issue-{ident}-{updated_at}",
        kind="issue",
        repo=repo,
        number=number,
        title=title,
        actor=actor,
        user_type=user_type,
        text=f"{title}\n\n{body}",
        audience=audience,
        source_url=html_url,
        channel_message_id=ident,
        url=html_url,
        association=association,
        force_record_only=False,
    )


def _from_issue_comment(payload: dict, repo: str, audience: str) -> _Extracted | None:
    comment = _req_dict(payload, "comment")
    issue = _req_dict(payload, "issue")
    if comment is None or issue is None:
        return None
    author = _author(comment)
    comment_id = _req_int(comment, "id")
    updated_at = _req_str(comment, "updated_at")
    source_url = _req_str(comment, "html_url")
    body = _text_body(comment)
    number = _req_int(issue, "number")
    issue_title = _req_str(issue, "title")
    url = _req_str(issue, "html_url")
    if author is None or _any_none(
        comment_id, updated_at, source_url, body, number, issue_title, url
    ):
        return None
    assert comment_id is not None and number is not None
    assert updated_at is not None and source_url is not None and body is not None
    assert issue_title is not None and url is not None
    actor, user_type, association = author
    ident = str(comment_id)
    kind = "pull_request" if issue.get("pull_request") else "issue"
    demand = _comment_title(body)
    return _Extracted(
        external_id=f"issuecomment-{ident}-{updated_at}",
        kind=kind,
        repo=repo,
        number=number,
        title=demand or issue_title,
        actor=actor,
        user_type=user_type,
        text=f"{issue_title}\n\n{body}" if demand else body,
        audience=audience,
        source_url=source_url,
        channel_message_id=ident,
        url=url,
        association=association,
        force_record_only=False,
    )


def _from_review_comment(payload: dict, repo: str, audience: str) -> _Extracted | None:
    comment = _req_dict(payload, "comment")
    pull_request = _req_dict(payload, "pull_request")
    if comment is None or pull_request is None:
        return None
    author = _author(comment)
    comment_id = _req_int(comment, "id")
    updated_at = _req_str(comment, "updated_at")
    source_url = _req_str(comment, "html_url")
    body = _text_body(comment)
    number = _req_int(pull_request, "number")
    pr_title = _req_str(pull_request, "title")
    url = _req_str(pull_request, "html_url")
    if author is None or _any_none(
        comment_id, updated_at, source_url, body, number, pr_title, url
    ):
        return None
    assert comment_id is not None and number is not None
    assert updated_at is not None and source_url is not None and body is not None
    assert pr_title is not None and url is not None
    actor, user_type, association = author
    ident = str(comment_id)
    demand = _comment_title(body)
    return _Extracted(
        external_id=f"prcomment-{ident}-{updated_at}",
        kind="pull_request",
        repo=repo,
        number=number,
        title=demand or pr_title,
        actor=actor,
        user_type=user_type,
        text=f"{pr_title}\n\n{body}" if demand else body,
        audience=audience,
        source_url=source_url,
        channel_message_id=ident,
        url=url,
        association=association,
        force_record_only=False,
    )


def _from_review(payload: dict, repo: str, audience: str) -> _Extracted | None:
    review = _req_dict(payload, "review")
    pull_request = _req_dict(payload, "pull_request")
    if review is None or pull_request is None:
        return None
    author = _author(review)
    review_id = _req_int(review, "id")
    submitted_at = _req_str(review, "submitted_at")
    source_url = _req_str(review, "html_url")
    text = _review_text(review)
    number = _req_int(pull_request, "number")
    pr_title = _req_str(pull_request, "title")
    url = _req_str(pull_request, "html_url")
    if author is None or _any_none(
        review_id, submitted_at, source_url, text, number, pr_title, url
    ):
        return None
    assert review_id is not None and number is not None
    assert submitted_at is not None and source_url is not None and text is not None
    assert pr_title is not None and url is not None
    actor, user_type, association = author
    ident = str(review_id)
    body = review.get("body") if isinstance(review.get("body"), str) else ""
    demand = _comment_title(body)
    return _Extracted(
        external_id=f"prreview-{ident}-{submitted_at}",
        kind="pull_request",
        repo=repo,
        number=number,
        title=demand or pr_title,
        actor=actor,
        user_type=user_type,
        text=f"{pr_title}\n\n{text}" if demand else text,
        audience=audience,
        source_url=source_url,
        channel_message_id=ident,
        url=url,
        association=association,
        force_record_only=False,
    )


def external_pr_snapshot(payload: dict) -> dict | None:
    """Fields for an ``external_prs`` row, or None when the payload is not a pull request.

    Pure: no database and no forge calls. ``repo_slug`` is ``repository.full_name``.
    The caller decides whether that slug is mapped and whether review mode is on.
    """
    if not isinstance(payload, dict):
        return None
    repository = payload.get("repository")
    pull = payload.get("pull_request")
    if not isinstance(repository, dict) or not isinstance(pull, dict):
        return None
    full_name = repository.get("full_name")
    number = pull.get("number")
    if not isinstance(full_name, str) or "/" not in full_name.strip():
        return None
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        return None
    head = pull.get("head")
    sha = ""
    if isinstance(head, dict) and isinstance(head.get("sha"), str):
        sha = head["sha"].strip()
    title = pull.get("title") if isinstance(pull.get("title"), str) else ""
    state = pull.get("state") if isinstance(pull.get("state"), str) else ""
    return {
        "repo_slug": full_name.strip(),
        "number": number,
        "head_sha": sha[:64],
        "state": (state.strip() or "open")[:32],
        "title": title.strip()[:_TITLE_LIMIT],
    }


def _from_pull_request(payload: dict, action: str, repo: str, audience: str) -> _Extracted | None:
    pull_request = _req_dict(payload, "pull_request")
    if pull_request is None:
        return None
    author = _author(pull_request)
    pr_id = _req_int(pull_request, "id")
    number = _req_int(pull_request, "number")
    title = _req_str(pull_request, "title")
    updated_at = _req_str(pull_request, "updated_at")
    html_url = _req_str(pull_request, "html_url")
    if author is None or _any_none(pr_id, number, title, updated_at, html_url):
        return None
    assert pr_id is not None and number is not None
    assert title is not None and updated_at is not None and html_url is not None
    actor, user_type, association = author
    ident = str(pr_id)
    return _Extracted(
        external_id=f"pullrequest-{ident}-{action}-{updated_at}",
        kind="pull_request",
        repo=repo,
        number=number,
        title=title,
        actor=actor,
        user_type=user_type,
        text=f"pull request {action}: {title}",
        audience=audience,
        source_url=html_url,
        channel_message_id=ident,
        url=html_url,
        association=association,
        force_record_only=True,
    )


def _event_from(
    extracted: _Extracted,
    event: str,
    action: str,
    bot_login: str,
    trusted: tuple[str, ...],
) -> WebhookEvent:
    return WebhookEvent(
        external_id=extracted.external_id,
        thread_key=f"{extracted.repo}#{extracted.number}",
        kind=extracted.kind,
        repo=extracted.repo,
        number=extracted.number,
        title=extracted.title[:_TITLE_LIMIT],
        actor=extracted.actor[:_ACTOR_LIMIT],
        text=extracted.text[:_TEXT_LIMIT],
        mentioned=_mentioned(bot_login, extracted.text),
        event_type=f"{event}.{action}",
        audience=extracted.audience,
        source_url=extracted.source_url[:_URL_LIMIT],
        channel_message_id=extracted.channel_message_id,
        record_only=_record_only(extracted.association, trusted, extracted.force_record_only),
        url=extracted.url[:_URL_LIMIT],
    )


def _repo(payload: dict) -> tuple[str, str] | None:
    repository = payload.get("repository")
    if not isinstance(repository, dict):
        return None
    full_name = repository.get("full_name")
    if not isinstance(full_name, str):
        return None
    audience = "public" if repository.get("private") is False else "private"
    return full_name, audience


def _author(parent: dict) -> tuple[str, str | None, str | None] | None:
    user = parent.get("user")
    if not isinstance(user, dict):
        return None
    login = user.get("login")
    if not isinstance(login, str):
        return None
    user_type = user.get("type")
    if user_type is not None and not isinstance(user_type, str):
        return None
    association = parent.get("author_association")
    if association is not None and not isinstance(association, str):
        return None
    typed = user_type if isinstance(user_type, str) else None
    associated = association if isinstance(association, str) else None
    return login, typed, associated


def _review_text(review: dict) -> str | None:
    body = review.get("body") if "body" in review else None
    if isinstance(body, str) and body:
        return body
    if "body" in review and body is not None and not isinstance(body, str):
        return None
    state = _req_str(review, "state")
    if state is None:
        return None
    return f"review {state}"


def _req_dict(parent: dict, key: str) -> dict | None:
    value = parent.get(key)
    if not isinstance(value, dict):
        return None
    return value


def _req_str(parent: dict, key: str) -> str | None:
    value = parent.get(key)
    if not isinstance(value, str):
        return None
    return value


def _req_int(parent: dict, key: str) -> int | None:
    value = parent.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _text_body(parent: dict, key: str = "body") -> str | None:
    if key not in parent:
        return None
    value = parent[key]
    if value is None:
        return ""
    if not isinstance(value, str):
        return None
    return value


def _any_none(*values: object) -> bool:
    return any(value is None for value in values)


def _is_bot(actor: str, user_type: str | None) -> bool:
    return user_type == "Bot" or actor.endswith("[bot]")


def _mentioned(bot_login: str, text: str) -> bool:
    if not bot_login:
        return False
    return re.search(rf"@{re.escape(bot_login)}\b", text, re.IGNORECASE) is not None


def _record_only(association: str | None, trusted: tuple[str, ...], force: bool) -> bool:
    if force:
        return True
    if not association:
        return True
    allowed = {name.upper() for name in trusted}
    return association.upper() not in allowed
