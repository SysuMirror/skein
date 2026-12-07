"""Route-level tests for the signed GitHub ingress (WP-2).

The pure normalization is covered in ``test_github_webhook.py``; these tests exercise the
HTTP wiring: HMAC rejection, repo allowlist, thread links, admission outcomes and the
rate limit. Everything runs offline against a local database.
"""

from __future__ import annotations

import hashlib
import hmac
import json

from fastapi.testclient import TestClient
from helpers import TOKEN, machine, make_app

from skein import db
from skein.api import create_app
from skein.connectors import ConnectorStore

SECRET = "0123456789abcdef"
BOT = "skein-bot"
REPOS = {"app": "acme-corp/app"}


def _post(client, payload: dict, *, event: str, secret: str = SECRET) -> object:
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post(
        "/api/v1/github/webhook",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": signature,
            "X-GitHub-Event": event,
        },
    )


def _repo(private: bool = False) -> dict:
    return {
        "full_name": "acme-corp/app",
        "private": private,
        "html_url": "https://example.com/acme-corp/app",
    }


def _user(login: str, kind: str = "User") -> dict:
    return {"login": login, "type": kind}


def _issue(number: int, body: str, association: str = "OWNER", user: str = "alice") -> dict:
    return {
        "id": 1000 + number,
        "number": number,
        "title": f"Issue {number}",
        "body": body,
        "updated_at": "2026-12-07T10:00:00Z",
        "html_url": f"https://example.com/acme-corp/app/issues/{number}",
        "author_association": association,
        "user": _user(user),
    }


def issues_payload(**overrides) -> dict:
    payload = {
        "action": "opened",
        "repository": _repo(),
        "issue": _issue(1, f"@{BOT} please fix the login page"),
    }
    payload.update(overrides)
    return payload


def comment_payload(
    *,
    number: int = 1,
    body: str = "still broken",
    association: str = "MEMBER",
    user: str = "bob",
    user_kind: str = "User",
    on_pr: bool = False,
) -> dict:
    issue = _issue(number, "original report", "OWNER", "alice")
    if on_pr:
        issue["pull_request"] = {"html_url": f"https://example.com/acme-corp/app/pull/{number}"}
    return {
        "action": "created",
        "repository": _repo(),
        "issue": issue,
        "comment": {
            "id": 5001,
            "body": body,
            "updated_at": "2026-12-07T10:05:00Z",
            "html_url": f"https://example.com/acme-corp/app/issues/{number}#issuecomment-5001",
            "author_association": association,
            "user": _user(user, user_kind),
        },
    }


def _trigger_rows(conn) -> list:
    return conn.execute("SELECT * FROM triggers WHERE source = 'github'").fetchall()


def _rig(tmp_path, **overrides):
    kwargs = {
        "github_webhook_secret": SECRET,
        "github_bot_login": BOT,
        "github_repos": REPOS,
    }
    kwargs.update(overrides)
    return make_app(tmp_path, **kwargs)


def test_the_webhook_is_404_without_a_configured_secret(tmp_path):
    rig = make_app(tmp_path)
    response = rig.client.post("/api/v1/github/webhook", content=b"{}")
    assert response.status_code == 404


def test_a_bad_signature_is_401_and_nothing_is_persisted(tmp_path):
    rig = _rig(tmp_path)
    payload = issues_payload()
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(b"wrong-secret", body, hashlib.sha256).hexdigest()
    response = rig.client.post(
        "/api/v1/github/webhook",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": signature,
            "X-GitHub-Event": "issues",
        },
    )
    assert response.status_code == 401
    assert _trigger_rows(rig.conn) == []
    assert rig.audit("trigger.accept") == []


def test_a_trusted_mention_opens_a_ticket_with_links_and_metadata(tmp_path):
    rig = _rig(tmp_path)
    response = _post(rig.client, issues_payload(), event="issues")
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["ignored"] is None and body["created"] is True

    rows = _trigger_rows(rig.conn)
    assert len(rows) == 1
    row = rows[0]
    assert row["state"] == "routed"
    assert row["event_type"] == "issues.opened"
    assert row["audience"] == "public"
    assert row["verified_by"] == "hmac"
    assert row["channel_message_id"] == "1001"
    assert row["work_kind"] == "ticket" and row["work_id"] == row["ticket_id"]

    thread = rig.conn.execute("SELECT * FROM threads WHERE id = ?", (row["thread_id"],)).fetchone()
    assert thread["thread_key"] == "acme-corp/app#1"
    link = rig.conn.execute("SELECT * FROM thread_links WHERE thread_id = ?", (row["thread_id"],)).fetchone()
    assert (link["source"], link["repo"], link["kind"], link["number"]) == (
        "github",
        "acme-corp/app",
        "issue",
        1,
    )

    detail = rig.client.get(f"/internal/tickets/{row['ticket_id']}", headers=machine()).json()
    assert detail["links"][0]["kind"] == "issue"
    thread_view = rig.client.get(f"/internal/threads/{row['thread_id']}", headers=machine()).json()
    assert [item["kind"] for item in thread_view["links"]] == ["issue"]
    listed = rig.client.get("/internal/triggers", headers=machine()).json()["triggers"]
    assert listed[0]["event_type"] == "issues.opened"


def test_a_redelivery_is_one_trigger(tmp_path):
    rig = _rig(tmp_path)
    payload = issues_payload()
    first = _post(rig.client, payload, event="issues")
    second = _post(rig.client, payload, event="issues")
    assert first.status_code == second.status_code == 202
    assert first.json()["created"] is True
    assert second.json()["created"] is False
    assert len(_trigger_rows(rig.conn)) == 1


def test_an_edit_is_a_new_trigger(tmp_path):
    rig = _rig(tmp_path)
    _post(rig.client, issues_payload(), event="issues")
    edited = issues_payload()
    edited["action"] = "edited"
    edited["issue"]["updated_at"] = "2026-12-07T11:00:00Z"
    response = _post(rig.client, edited, event="issues")
    assert response.json()["created"] is True
    assert len(_trigger_rows(rig.conn)) == 2


def test_an_untrusted_author_is_evidence_only(tmp_path):
    rig = _rig(tmp_path)
    payload = comment_payload(body=f"@{BOT} hijack the thread please", association="NONE")
    response = _post(rig.client, payload, event="issue_comment")
    assert response.status_code == 202
    row = _trigger_rows(rig.conn)[0]
    assert row["state"] == "recorded"
    assert row["reason"] == "evidence_only"
    assert row["ticket_id"] is None


def test_bot_self_and_echo_comments_are_dropped(tmp_path):
    rig = _rig(tmp_path)
    _post(rig.client, comment_payload(user="ci-bot", user_kind="Bot"), event="issue_comment")
    _post(rig.client, comment_payload(user=BOT, body="I posted this"), event="issue_comment")
    _post(
        rig.client,
        comment_payload(body="<!-- skein-delivery:abc --> done"),
        event="issue_comment",
    )
    assert _trigger_rows(rig.conn) == []


def test_a_repository_outside_the_mapping_is_ignored(tmp_path):
    rig = _rig(tmp_path)
    payload = issues_payload()
    payload["repository"]["full_name"] = "other-org/other"
    response = _post(rig.client, payload, event="issues")
    assert response.status_code == 202
    assert response.json()["ignored"] == "repo_not_mapped"
    assert _trigger_rows(rig.conn) == []
    assert rig.audit("github.webhook")[0]["detail"]["reason"] == "repo_not_mapped"


def test_a_pr_comment_lands_on_the_issues_thread(tmp_path):
    rig = _rig(tmp_path)
    _post(rig.client, issues_payload(), event="issues")
    response = _post(
        rig.client,
        comment_payload(body=f"@{BOT} also the redirect is broken", on_pr=True),
        event="issue_comment",
    )
    assert response.status_code == 202
    rows = _trigger_rows(rig.conn)
    assert len(rows) == 2
    assert rows[0]["thread_id"] == rows[1]["thread_id"]
    kinds = {
        row["kind"]
        for row in rig.conn.execute(
            "SELECT kind FROM thread_links WHERE thread_id = ?", (rows[0]["thread_id"],)
        ).fetchall()
    }
    assert kinds == {"issue", "pull_request"}


def test_a_review_comment_lazily_binds_to_the_referenced_issue(tmp_path):
    rig = _rig(tmp_path)
    # An unmentioned issue event is only recorded, but it still creates the thread.
    _post(
        rig.client,
        issues_payload(issue=_issue(12, "deployment fails", "OWNER", "carol")),
        event="issues",
    )
    payload = {
        "action": "created",
        "repository": _repo(),
        "pull_request": {
            "id": 9001,
            "number": 30,
            "title": "Fix deployment",
            "body": "Fixes #12",
            "updated_at": "2026-12-07T12:00:00Z",
            "html_url": "https://example.com/acme-corp/app/pull/30",
            "author_association": "OWNER",
            "user": _user("dave"),
        },
        "comment": {
            "id": 7001,
            "body": f"@{BOT} the flaky test is here",
            "updated_at": "2026-12-07T12:01:00Z",
            "html_url": "https://example.com/acme-corp/app/pull/30#discussion_r7001",
            "author_association": "MEMBER",
            "user": _user("erin"),
        },
    }
    response = _post(rig.client, payload, event="pull_request_review_comment")
    assert response.status_code == 202
    rows = _trigger_rows(rig.conn)
    issue_thread = rows[0]["thread_id"]
    assert rows[1]["thread_id"] == issue_thread


def test_the_webhook_is_rate_limited_per_ip(tmp_path):
    rig = _rig(tmp_path, github_webhook_rate_limit=2)
    payload = issues_payload()
    assert _post(rig.client, payload, event="issues").status_code == 202
    assert _post(rig.client, payload, event="issues").status_code == 202
    throttled = _post(rig.client, payload, event="issues")
    assert throttled.status_code == 429
    assert throttled.headers["Retry-After"]


def _connector_client(tmp_path, name: str, source: str):
    conn = db.connect(tmp_path / name)
    db.migrate(conn)
    connectors = ConnectorStore(conn)
    issued = connectors.issue("inbox", purpose="test", source=source)
    app = create_app(conn, str(tmp_path / f"{name}.blobs"), TOKEN, connectors=connectors)
    return TestClient(app), conn, issued.key


def test_the_public_api_rejects_the_reserved_github_source(tmp_path):
    client, conn, key = _connector_client(tmp_path, "pub.db", "*")
    response = client.post(
        "/api/v1/triggers",
        json={"source": "github", "external_id": "x-1", "title": "t", "description": "d"},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert response.status_code == 422
    conn.close()


def test_the_machine_token_can_submit_github_for_compensation(tmp_path):
    rig = make_app(tmp_path)
    response = rig.client.post(
        "/internal/triggers",
        json={
            "source": "github",
            "external_id": "issue-1-2026",
            "thread_key": "acme-corp/app#1",
            "title": "compensated",
            "text": "manual compensation",
            "event_type": "issues.opened",
            "audience": "private",
            "verified_by": "operator",
        },
        headers=machine(),
    )
    assert response.status_code == 200, response.text
    row = rig.conn.execute(
        "SELECT * FROM triggers WHERE external_id = 'issue-1-2026'"
    ).fetchone()
    assert row["verified_by"] == "operator" and row["audience"] == "private"


def test_the_public_api_accepts_the_optional_metadata(tmp_path):
    client, conn, key = _connector_client(tmp_path, "pub3.db", "community")
    response = client.post(
        "/api/v1/triggers",
        json={
            "source": "community",
            "external_id": "post-9",
            "title": "title",
            "description": "body",
            "event_type": "forum.post.created",
            "audience": "public",
            "source_url": "https://example.com/forum/post/9",
            "channel_message_id": "post-9",
        },
        headers={"Authorization": f"Bearer {key}"},
    )
    assert response.status_code == 201, response.text
    row = conn.execute("SELECT * FROM triggers WHERE external_id = 'post-9'").fetchone()
    assert row["event_type"] == "forum.post.created"
    assert row["verified_by"] == ""
    conn.close()


def test_a_private_repository_is_never_public_audience(tmp_path):
    rig = _rig(tmp_path)
    payload = issues_payload()
    payload["repository"]["private"] = True
    _post(rig.client, payload, event="issues")
    assert _trigger_rows(rig.conn)[0]["audience"] == "private"

    rig2 = _rig(tmp_path, name="missing.db")
    payload2 = issues_payload()
    payload2["repository"].pop("private")
    _post(rig2.client, payload2, event="issues")
    assert _trigger_rows(rig2.conn)[0]["audience"] == "private"
