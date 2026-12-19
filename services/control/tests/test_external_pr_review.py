"""External PR review (WP-10). Offline: fake forge, no clone, no network.

A second verdict for the same head is HTTP 409 ``review_exists``. The unique key
``(external_pr_id, head_sha)`` is not replayed as a second 200.
"""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient
from helpers import TOKEN, default_authenticator, machine, make_app, signed_in

from skein import db
from skein.api import create_app
from skein.config import Config
from skein.forge import ForgeError, GitHubClient
from skein.node_tokens import NodeTokenStore
from skein.notify import Notifier
from skein.replies import EVENTS, compose

SECRET = "0123456789abcdef"
REPOS = {"app": "acme/app"}
HEAD_A = "a" * 40
HEAD_B = "b" * 40
_UNSET = object()


class FakeForge:
    def __init__(self, files=None, checks=None, error: str = "") -> None:
        self.files = list(files or [])
        self.checks = list(checks or [])
        self.error = error
        self.calls: list[tuple[str, str, int]] = []

    def pull_files(self, repo: str, number: int) -> list[dict]:
        self.calls.append(("files", repo, number))
        if self.error:
            raise ForgeError(self.error)
        return self.files

    def pull_checks(self, repo: str, number: int) -> list[dict]:
        self.calls.append(("checks", repo, number))
        if self.error:
            raise ForgeError(self.error)
        return self.checks


def _files() -> list[dict]:
    return [
        {
            "filename": "a.py",
            "additions": 3,
            "deletions": 1,
            "patch": "@@\n+a\n+b\n+c\n-d\n",
        },
        {"filename": "b.py", "additions": 2, "deletions": 0, "patch": "+x\n+y\n"},
    ]


def _checks() -> list[dict]:
    return [
        {
            "name": "ci",
            "state": "completed",
            "conclusion": "success",
            "url": "https://example.com/ci",
        }
    ]


def _open(
    tmp_path,
    *,
    name: str = "app.db",
    mode: str = "read",
    comment: bool = False,
    github_reply: bool = False,
    reader=_UNSET,
    secret: str = "",
    repos: dict | None = None,
):
    conn = db.connect(tmp_path / name)
    db.migrate(conn)
    tokens = NodeTokenStore(conn)
    tokens.declare("n1", "unit-node-token")
    notifier = Notifier(conn, lambda _connector: None, github_reply=github_reply)
    forge = FakeForge(_files(), _checks()) if reader is _UNSET else reader
    app = create_app(
        conn,
        str(tmp_path / "blobs"),
        TOKEN,
        node_tokens=tokens,
        authenticator=default_authenticator(),
        notifier=notifier,
        pr_review_mode=mode,
        pr_review_comment=comment,
        forge_reader=forge,
        github_webhook_secret=secret,
        github_repos=repos,
    )
    return TestClient(app), conn, notifier, forge


def _sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _post_webhook(client: TestClient, payload: dict, *, event: str) -> object:
    body = json.dumps(payload).encode()
    return client.post(
        "/api/v1/github/webhook",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": _sign(body),
            "X-GitHub-Event": event,
        },
    )


def _pull(number: int = 12, sha: str = HEAD_A, action: str = "opened", title: str = "Fix login") -> dict:
    return {
        "action": action,
        "repository": {"full_name": "acme/app", "private": False},
        "pull_request": {
            "id": 90 + number,
            "number": number,
            "title": title,
            "state": "open",
            "updated_at": "2026-12-08T00:00:00Z",
            "html_url": f"https://github.example.com/acme/app/pull/{number}",
            "user": {"login": "octocat", "type": "User"},
            "author_association": "OWNER",
            "head": {"sha": sha},
        },
    }


def _comment() -> dict:
    return {
        "action": "created",
        "repository": {"full_name": "acme/app", "private": False},
        "issue": {
            "id": 1001,
            "number": 12,
            "title": "Fix login",
            "body": "still broken",
            "updated_at": "2026-12-08T00:00:00Z",
            "html_url": "https://github.example.com/acme/app/issues/12",
            "author_association": "OWNER",
            "user": {"login": "octocat", "type": "User"},
        },
        "comment": {
            "id": 5001,
            "body": "please look",
            "updated_at": "2026-12-08T00:05:00Z",
            "html_url": "https://github.example.com/acme/app/issues/12#issuecomment-5001",
            "author_association": "MEMBER",
            "user": {"login": "bob", "type": "User"},
        },
    }


def _rows(conn, table: str) -> list:
    return conn.execute(f"SELECT * FROM {table}").fetchall()


def test_off_mode_does_not_register_routes(tmp_path):
    rig = make_app(tmp_path)
    assert rig.client.get("/internal/external-prs", headers=machine()).status_code == 404
    assert rig.client.get("/internal/external-prs/missing", headers=machine()).status_code == 404
    denied = rig.client.post(
        "/internal/external-prs/missing/reviews",
        headers=signed_in("u9", "owner"),
        json={"verdict": "approve"},
    )
    assert denied.status_code == 404


def test_webhook_upserts_and_a_new_head_stales_reviews(tmp_path):
    client, conn, _notifier, _forge = _open(tmp_path, secret=SECRET, repos=REPOS)
    opened = _post_webhook(client, _pull(sha=HEAD_A, action="opened"), event="pull_request")
    assert opened.status_code == 202
    rows = _rows(conn, "external_prs")
    assert len(rows) == 1
    assert rows[0]["repo_slug"] == "acme/app"
    assert rows[0]["number"] == 12
    assert rows[0]["head_sha"] == HEAD_A
    assert rows[0]["title"] == "Fix login"
    pr_id = str(rows[0]["id"])

    # Same delivery does not insert a second row.
    again = _post_webhook(client, _pull(sha=HEAD_A, action="opened"), event="pull_request")
    assert again.status_code == 202
    assert len(_rows(conn, "external_prs")) == 1

    owner = signed_in("u9", "owner")
    created = client.post(
        f"/internal/external-prs/{pr_id}/reviews",
        headers=owner,
        json={"verdict": "approve", "note": "looks fine"},
    )
    assert created.status_code == 200
    assert len(_rows(conn, "pr_reviews")) == 1

    moved = _post_webhook(
        client,
        _pull(sha=HEAD_B, action="synchronize", title="Fix login again"),
        event="pull_request",
    )
    assert moved.status_code == 202
    current = conn.execute("SELECT head_sha, title FROM external_prs WHERE id = ?", (pr_id,)).fetchone()
    assert current["head_sha"] == HEAD_B
    assert current["title"] == "Fix login again"
    reviews = _rows(conn, "pr_reviews")
    assert len(reviews) == 1
    assert int(reviews[0]["stale"]) == 1
    assert reviews[0]["head_sha"] == HEAD_A


def test_unmapped_repo_and_comments_do_not_enter_the_table(tmp_path):
    client, conn, _notifier, _forge = _open(tmp_path, secret=SECRET, repos=REPOS)
    other = _pull()
    other["repository"] = {"full_name": "other/app", "private": False}
    ignored = _post_webhook(client, other, event="pull_request")
    assert ignored.status_code == 202
    comment = _post_webhook(client, _comment(), event="issue_comment")
    assert comment.status_code == 202
    assert _rows(conn, "external_prs") == []
    assert _rows(conn, "pr_reviews") == []


def test_off_mode_webhook_does_not_record_a_pull_request(tmp_path):
    client, conn, _notifier, _forge = _open(
        tmp_path, mode="off", secret=SECRET, repos=REPOS
    )
    response = _post_webhook(client, _pull(), event="pull_request")
    assert response.status_code == 202
    assert _rows(conn, "external_prs") == []


def test_list_detail_summary_and_read_error(tmp_path):
    client, conn, _notifier, forge = _open(tmp_path, secret=SECRET, repos=REPOS)
    _post_webhook(client, _pull(number=12, sha=HEAD_A), event="pull_request")
    _post_webhook(
        client,
        _pull(number=13, sha=HEAD_B, title="Closed one"),
        event="pull_request",
    )
    conn.execute("UPDATE external_prs SET state = 'closed' WHERE number = 13")

    listed = client.get("/internal/external-prs", headers=machine())
    assert listed.status_code == 200
    body = listed.json()
    assert {item["number"] for item in body["prs"]} == {12, 13}
    assert all("review" in item and "stale" in item for item in body["prs"])
    open_only = client.get(
        "/internal/external-prs", headers=machine(), params={"repo": "acme/app", "state": "open"}
    )
    assert [item["number"] for item in open_only.json()["prs"]] == [12]
    other = client.get(
        "/internal/external-prs", headers=machine(), params={"repo": "no/such"}
    )
    assert other.json()["prs"] == []

    pr_id = next(item["id"] for item in body["prs"] if item["number"] == 12)
    detail = client.get(f"/internal/external-prs/{pr_id}", headers=machine())
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["diff"]["file_count"] == 2
    assert payload["diff"]["changed_lines"] == 6
    assert payload["diff"]["files"][0]["filename"] == "a.py"
    assert payload["checks"] == _checks()
    assert payload["read_error"] == ""
    assert forge.calls[0] == ("files", "acme/app", 12)
    assert ("checks", "acme/app", 12) in forge.calls

    forge.calls.clear()
    detailed = client.get(
        "/internal/external-prs", headers=machine(), params={"detail": "1"}
    )
    assert detailed.status_code == 200
    detailed_prs = detailed.json()["prs"]
    assert {item["number"] for item in detailed_prs} == {12, 13}
    for item in detailed_prs:
        assert item["diff"]["file_count"] == 2
        assert item["checks"] == _checks()
        assert item["read_error"] == ""
    assert {call[0] for call in forge.calls} == {"files", "checks"}
    assert len(forge.calls) == 4

    missing = client.get("/internal/external-prs/missing", headers=machine())
    assert missing.status_code == 404


def test_detail_degrades_when_the_forge_read_fails(tmp_path):
    broken = FakeForge(error="network down")
    client, _conn, _notifier, _forge = _open(
        tmp_path, secret=SECRET, repos=REPOS, reader=broken
    )
    _post_webhook(client, _pull(), event="pull_request")
    pr_id = client.get("/internal/external-prs", headers=machine()).json()["prs"][0]["id"]
    detail = client.get(f"/internal/external-prs/{pr_id}", headers=machine())
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["read_error"] == "forge_read_failed"
    assert payload["checks"] == []
    assert payload["diff"] == {"file_count": 0, "changed_lines": 0, "files": []}

    bare, _conn2, _notifier2, _forge2 = _open(
        tmp_path, name="bare.db", secret=SECRET, repos=REPOS, reader=None
    )
    # The second app has its own database; record the PR there too.
    _post_webhook(bare, _pull(), event="pull_request")
    pr_id = bare.get("/internal/external-prs", headers=machine()).json()["prs"][0]["id"]
    unavailable = bare.get(f"/internal/external-prs/{pr_id}", headers=machine())
    assert unavailable.status_code == 200
    assert unavailable.json()["read_error"] == "forge_unavailable"
    assert unavailable.json()["checks"] == []


def test_review_permissions_stale_head_and_duplicate(tmp_path):
    client, conn, _notifier, _forge = _open(tmp_path, secret=SECRET, repos=REPOS)
    _post_webhook(client, _pull(sha=HEAD_A), event="pull_request")
    pr_id = conn.execute("SELECT id FROM external_prs").fetchone()["id"]
    path = f"/internal/external-prs/{pr_id}/reviews"

    member = client.post(path, headers=signed_in("u2", "member"), json={"verdict": "approve"})
    assert member.status_code == 403
    assert member.json()["detail"] == "forbidden"

    machine_call = client.post(path, headers=machine(), json={"verdict": "approve"})
    assert machine_call.status_code == 403
    assert machine_call.json()["detail"] == "sign_in_required"

    owner = signed_in("u9", "owner")
    bad = client.post(path, headers=owner, json={"verdict": "comment"})
    assert bad.status_code == 422

    created = client.post(
        path, headers=owner, json={"verdict": "approve", "note": "ship it"}
    )
    assert created.status_code == 200
    review = created.json()["review"]
    assert review["verdict"] == "approve"
    assert review["actor"] == "u9"
    assert review["head_sha"] == HEAD_A
    assert review["stale"] is False
    assert review["note"] == "ship it"

    # Same head again is a conflict, not a second row.
    duplicate = client.post(path, headers=owner, json={"verdict": "reject"})
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "review_exists"
    assert len(_rows(conn, "pr_reviews")) == 1

    _post_webhook(client, _pull(sha=HEAD_B, action="synchronize"), event="pull_request")
    stale = client.post(path, headers=owner, json={"verdict": "approve", "head_sha": HEAD_A})
    assert stale.status_code == 409
    assert stale.json()["detail"] == "stale_head"

    fresh = client.post(path, headers=owner, json={"verdict": "reject", "note": "needs work"})
    assert fresh.status_code == 200
    assert fresh.json()["review"]["head_sha"] == HEAD_B
    assert fresh.json()["review"]["verdict"] == "reject"
    stored = conn.execute(
        "SELECT head_sha, stale FROM pr_reviews ORDER BY created_at"
    ).fetchall()
    assert [(row["head_sha"], int(row["stale"])) for row in stored] == [
        (HEAD_A, 1),
        (HEAD_B, 0),
    ]

    missing = client.post(
        "/internal/external-prs/missing/reviews",
        headers=owner,
        json={"verdict": "approve"},
    )
    assert missing.status_code == 404


def test_public_comment_is_queued_once_and_only_when_both_flags_are_on(tmp_path):
    silent, conn, notifier, _forge = _open(
        tmp_path,
        name="silent.db",
        secret=SECRET,
        repos=REPOS,
        comment=False,
        github_reply=True,
    )
    _post_webhook(silent, _pull(), event="pull_request")
    pr_id = conn.execute("SELECT id FROM external_prs").fetchone()["id"]
    assert notifier.queue_external_pr_comment(pr_id, "review.approved", allow_comment=False) is None
    assert notifier.queue_external_pr_comment("missing", "review.approved", allow_comment=True) is None
    posted = silent.post(
        f"/internal/external-prs/{pr_id}/reviews",
        headers=signed_in("u9", "owner"),
        json={"verdict": "approve", "note": "internal note must stay inside"},
    )
    assert posted.status_code == 200
    assert _rows(conn, "outbox") == []

    # GitHub replies off: the method sees the row and still queues nothing.
    closed, conn2, notifier2, _forge2 = _open(
        tmp_path,
        name="closed.db",
        secret=SECRET,
        repos=REPOS,
        comment=True,
        github_reply=False,
    )
    _post_webhook(closed, _pull(number=4), event="pull_request")
    other_id = conn2.execute("SELECT id FROM external_prs").fetchone()["id"]
    assert (
        notifier2.queue_external_pr_comment(
            other_id, "review.approved", verdict="approve", allow_comment=True
        )
        is None
    )
    assert _rows(conn2, "outbox") == []

    live, conn3, _notifier3, _forge3 = _open(
        tmp_path,
        name="live.db",
        secret=SECRET,
        repos=REPOS,
        comment=True,
        github_reply=True,
    )
    _post_webhook(live, _pull(number=8), event="pull_request")
    live_id = conn3.execute("SELECT id FROM external_prs WHERE number = 8").fetchone()["id"]
    approved = live.post(
        f"/internal/external-prs/{live_id}/reviews",
        headers=signed_in("u9", "owner"),
        json={"verdict": "approve", "note": "do not publish this note"},
    )
    assert approved.status_code == 200
    rows = _rows(conn3, "outbox")
    assert len(rows) == 1
    assert rows[0]["kind"] == "thread.reply"
    payload = json.loads(rows[0]["payload"])
    assert rows[0]["dedup_key"] == f"external-pr:{live_id}:review.approved"
    assert payload["audience"] == "public"
    assert payload["dedup_key"] == f"external-pr:{live_id}:review.approved"
    assert payload["event"] == "review.approved"
    assert payload["target"] == {
        "provider": "github",
        "repo": "acme/app",
        "number": 8,
        "thread_id": "pr:acme/app:8",
        "connector_id": "",
    }
    assert payload["text"] == "PR #8(acme/app) was approved. Verification: approve."
    assert "do not publish" not in payload["text"]

    # The duplicate verdict is 409 and does not add a second outbox row.
    again = live.post(
        f"/internal/external-prs/{live_id}/reviews",
        headers=signed_in("u9", "owner"),
        json={"verdict": "approve"},
    )
    assert again.status_code == 409
    assert len(_rows(conn3, "outbox")) == 1

    _post_webhook(live, _pull(number=9, sha=HEAD_B), event="pull_request")
    rejected_id = conn3.execute(
        "SELECT id FROM external_prs WHERE number = 9"
    ).fetchone()["id"]
    rejected = live.post(
        f"/internal/external-prs/{rejected_id}/reviews",
        headers=signed_in("u9", "owner"),
        json={"verdict": "reject"},
    )
    assert rejected.status_code == 200
    queued = conn3.execute(
        "SELECT kind, dedup_key, payload FROM outbox WHERE dedup_key = ?",
        (f"external-pr:{rejected_id}:review.rejected",),
    ).fetchone()
    assert queued["kind"] == "thread.reply"
    body = json.loads(queued["payload"])
    assert body["audience"] == "public"
    assert body["text"] == "PR #9(acme/app) was rejected in review. Verification: reject."
    assert body["target"]["thread_id"] == "pr:acme/app:9"
    assert len(_rows(conn3, "outbox")) == 2


def test_review_rejected_compose():
    assert "review.rejected" in EVENTS
    assert compose("review.rejected", code="PR #12(repo)") == (
        "PR #12(repo) was rejected in review."
    )
    assert compose("review.rejected", code="PR #12(repo)", verification="reject") == (
        "PR #12(repo) was rejected in review. Verification: reject."
    )


def test_read_mode_requires_a_configured_forge():
    with pytest.raises(ValueError, match="SKEIN_PR_REVIEW=read"):
        Config.from_env({"SKEIN_PR_REVIEW": "read"})
    with pytest.raises(ValueError, match="SKEIN_PR_REVIEW"):
        Config.from_env({"SKEIN_PR_REVIEW": "on"})

    off = Config.from_env({})
    assert off.pr_review_mode == "off"
    assert off.pr_review_comment is False
    assert Config.from_env({"SKEIN_PR_REVIEW": "off"}).pr_review_mode == "off"

    ready = Config.from_env(
        {
            "SKEIN_PR_REVIEW": "read",
            "SKEIN_FORGE": "github",
            "SKEIN_GITHUB_TOKEN": "tok",
            "SKEIN_PR_REVIEW_COMMENT": "1",
        }
    )
    assert ready.pr_review_mode == "read"
    assert ready.pr_review_comment is True


def test_github_client_reads_files_and_checks_without_cloning():
    calls = []

    def http(method, url, payload):
        calls.append((method, url, payload))
        if url.endswith("/pulls/7/files?per_page=100"):
            return 200, [
                {
                    "filename": "a.py",
                    "status": "modified",
                    "additions": 2,
                    "deletions": 1,
                    "patch": "+one\n+two\n-old\n",
                },
                "skip",
            ]
        if url.endswith("/pulls/7"):
            return 200, {"head": {"sha": "abc123"}}
        if url.endswith("/commits/abc123/check-runs?per_page=100"):
            return 200, {
                "check_runs": [
                    {
                        "name": "test",
                        "status": "completed",
                        "conclusion": "success",
                        "html_url": "https://example.com/run",
                    }
                ]
            }
        if url.endswith("/commits/abc123/status"):
            return 200, {
                "statuses": [
                    {
                        "context": "ci/example",
                        "state": "pending",
                        "target_url": "https://example.com/status",
                    }
                ]
            }
        raise AssertionError(url)

    client = GitHubClient("tok", http=http)
    files = client.pull_files("o/r", 7)
    checks = client.pull_checks("o/r", 7)
    assert files == [
        {
            "filename": "a.py",
            "status": "modified",
            "additions": 2,
            "deletions": 1,
            "patch": "+one\n+two\n-old\n",
        }
    ]
    assert checks == [
        {
            "name": "test",
            "state": "completed",
            "conclusion": "success",
            "url": "https://example.com/run",
        },
        {
            "name": "ci/example",
            "state": "pending",
            "conclusion": "pending",
            "url": "https://example.com/status",
        },
    ]
    assert all(method == "GET" for method, _url, payload in calls)
    assert all(payload is None for _method, _url, payload in calls)
    joined = " ".join(url for _method, url, _payload in calls)
    assert "/git/" not in joined
    assert "clone" not in joined
    assert "/pulls/7/files" in joined
    assert "/commits/abc123/check-runs" in joined

    failed = GitHubClient("tok", http=lambda *_args: (500, {"message": "boom"}))
    with pytest.raises(ForgeError):
        failed.pull_files("o/r", 7)
