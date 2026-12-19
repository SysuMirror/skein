"""External pull-request review.

A signed GitHub ``pull_request`` webhook records the PR. Humans with ``pr.review``
record a verdict against the current head. Diff and CI are read through an injected
forge client (HTTP only). Public comments, when enabled, go through the outbox as
``thread.reply`` and never through a direct forge call from this module.

``SKEIN_PR_REVIEW=off`` does not mount the router, so the paths answer 404.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import Field

from skein import access, db, github_webhook
from skein.schemas import StrictModel

_VERDICTS = frozenset({"approve", "reject"})
_NOTE_LIMIT = 4000
_PATCH_LIMIT = 500


class ReviewError(Exception):
    """A review the route should turn into an HTTP error. Not an auth decision."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class ExternalReviewIn(StrictModel):
    verdict: str
    note: str = ""
    # The head the operator looked at. Omitted means the PR's current head.
    head_sha: str = Field(default="", max_length=64)


def record_webhook_pull_request(
    conn: sqlite3.Connection, payload: dict, allowed_repos: set[str]
) -> str | None:
    """Upsert one mapped pull request. A new head marks every existing review stale.

    Unmapped repositories and payloads that are not pull requests are ignored.
    Comment events are not accepted here.
    """
    snapshot = github_webhook.external_pr_snapshot(payload)
    if snapshot is None:
        return None
    if snapshot["repo_slug"].lower() not in allowed_repos:
        return None
    return upsert_external_pr(conn, snapshot)


def upsert_external_pr(conn: sqlite3.Connection, snapshot: dict) -> str:
    """Insert or update ``external_prs``. Returns the row id."""
    now = time.time()
    repo_slug = str(snapshot["repo_slug"])
    number = int(snapshot["number"])
    head_sha = str(snapshot.get("head_sha") or "")
    state = str(snapshot.get("state") or "open")
    title = str(snapshot.get("title") or "")
    with db.write_transaction(conn) as writer:
        existing = writer.execute(
            "SELECT id, head_sha FROM external_prs WHERE repo_slug = ? AND number = ?",
            (repo_slug, number),
        ).fetchone()
        if existing is None:
            pr_id = db.new_id()
            writer.execute(
                "INSERT INTO external_prs"
                " (id, repo_slug, number, head_sha, state, title, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (pr_id, repo_slug, number, head_sha, state, title, now, now),
            )
            return pr_id
        pr_id = str(existing["id"])
        if str(existing["head_sha"]) != head_sha:
            writer.execute(
                "UPDATE pr_reviews SET stale = 1 WHERE external_pr_id = ?",
                (pr_id,),
            )
        writer.execute(
            "UPDATE external_prs"
            " SET head_sha = ?, state = ?, title = ?, updated_at = ? WHERE id = ?",
            (head_sha, state, title, now, pr_id),
        )
        return pr_id


def list_external_prs(
    conn: sqlite3.Connection, *, repo: str = "", state: str = ""
) -> list[dict]:
    clauses = ["1 = 1"]
    params: list[Any] = []
    if repo:
        clauses.append("repo_slug = ?")
        params.append(repo)
    if state:
        clauses.append("state = ?")
        params.append(state)
    rows = conn.execute(
        "SELECT * FROM external_prs WHERE "
        + " AND ".join(clauses)
        + " ORDER BY updated_at DESC, number ASC",
        params,
    ).fetchall()
    return [_pr_view(conn, row) for row in rows]


def get_external_pr(conn: sqlite3.Connection, pr_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM external_prs WHERE id = ?", (pr_id,)).fetchone()
    if row is None:
        return None
    return _pr_view(conn, row)


def read_diff_and_checks(reader: Any, repo_slug: str, number: int) -> dict:
    """File-count, changed-line and check summary. A failed read degrades to empty."""
    empty = {
        "diff": {"file_count": 0, "changed_lines": 0, "files": []},
        "checks": [],
        "read_error": "",
    }
    if reader is None:
        empty["read_error"] = "forge_unavailable"
        return empty
    try:
        files = reader.pull_files(repo_slug, number)
        checks = reader.pull_checks(repo_slug, number)
    except Exception:  # noqa: BLE001 - a forge read must degrade, not 500
        empty["read_error"] = "forge_read_failed"
        return empty
    if not isinstance(files, list) or not isinstance(checks, list):
        empty["read_error"] = "forge_read_failed"
        return empty
    summarized = []
    changed = 0
    for item in files:
        if not isinstance(item, dict):
            continue
        line_count = _changed_lines(item)
        changed += line_count
        summarized.append(
            {
                "filename": str(item.get("filename") or ""),
                "additions": db.safe_int(item.get("additions")),
                "deletions": db.safe_int(item.get("deletions")),
                "patch": str(item.get("patch") or "")[:_PATCH_LIMIT],
            }
        )
    check_rows = []
    for item in checks:
        if not isinstance(item, dict):
            continue
        state = str(item.get("state") or item.get("status") or "")
        check_rows.append(
            {
                "name": str(item.get("name") or ""),
                "state": state,
                "conclusion": str(item.get("conclusion") or ""),
                "url": str(item.get("url") or item.get("html_url") or ""),
            }
        )
    return {
        "diff": {
            "file_count": len(summarized),
            "changed_lines": changed,
            "files": summarized,
        },
        "checks": check_rows,
        "read_error": "",
    }


def submit_review(
    conn: sqlite3.Connection,
    pr_id: str,
    *,
    verdict: str,
    note: str,
    actor: str,
    head_sha: str,
) -> dict:
    """Record a verdict for the PR's current head.

    A second verdict for the same head is ``409 review_exists`` (the unique key is
    ``(external_pr_id, head_sha)``; the route does not replay the first row).
    A head that is no longer current, or a row already marked stale, is
    ``409 stale_head``.
    """
    decision = verdict.strip().lower()
    if decision not in _VERDICTS:
        raise ReviewError(422, "verdict must be approve or reject")
    text = note.strip()
    if len(text) > _NOTE_LIMIT:
        raise ReviewError(422, "note is too long")
    supplied = head_sha.strip()
    if len(supplied) > 64:
        raise ReviewError(422, "head_sha is too long")
    now = time.time()
    with db.write_transaction(conn) as writer:
        row = writer.execute(
            "SELECT * FROM external_prs WHERE id = ?", (pr_id,)
        ).fetchone()
        if row is None:
            raise ReviewError(404, "external_pr_not_found")
        current = str(row["head_sha"])
        target = supplied or current
        if target != current:
            raise ReviewError(409, "stale_head")
        existing = writer.execute(
            "SELECT stale FROM pr_reviews WHERE external_pr_id = ? AND head_sha = ?",
            (pr_id, current),
        ).fetchone()
        if existing is not None and int(existing["stale"]):
            raise ReviewError(409, "stale_head")
        if existing is not None:
            raise ReviewError(409, "review_exists")
        review_id = db.new_id()
        try:
            writer.execute(
                "INSERT INTO pr_reviews"
                " (id, external_pr_id, head_sha, verdict, actor, note, stale, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                (review_id, pr_id, current, decision, actor, text, now),
            )
        except sqlite3.IntegrityError as exc:
            raise ReviewError(409, "review_exists") from exc
    return {
        "id": review_id,
        "external_pr_id": pr_id,
        "head_sha": current,
        "verdict": decision,
        "actor": actor,
        "note": text,
        "stale": False,
        "created_at": now,
    }


def create_pr_review_router(
    conn: sqlite3.Connection,
    notifier: Any,
    forge_reader: Any,
    require: Any,
    *,
    mode: str,
    allow_comment: bool,
) -> APIRouter:
    """Routes for external PR review. Mount only when ``mode`` is ``read``."""
    router = APIRouter()
    if mode != "read":
        return router
    view = require(access.READ)
    # human=True: a machine token is 403 sign_in_required. The body does not check roles.
    decide = require(access.PR_REVIEW, human=True)

    @router.get("/internal/external-prs")
    async def list_prs(
        repo: str = "", state: str = "", detail: bool = False, _: Any = view
    ) -> dict:
        prs = list_external_prs(conn, repo=repo.strip(), state=state.strip())
        if detail and prs:
            readings = await asyncio.gather(
                *(
                    asyncio.to_thread(
                        read_diff_and_checks,
                        forge_reader,
                        str(pr["repo_slug"]),
                        int(pr["number"]),
                    )
                    for pr in prs
                )
            )
            prs = [{**pr, **reading} for pr, reading in zip(prs, readings)]
        return {"prs": prs}

    @router.get("/internal/external-prs/{pr_id}")
    def pr_detail(pr_id: str, _: Any = view) -> dict:
        found = get_external_pr(conn, pr_id)
        if found is None:
            raise HTTPException(status_code=404, detail="external_pr_not_found")
        reading = read_diff_and_checks(
            forge_reader, str(found["repo_slug"]), int(found["number"])
        )
        return {**found, **reading}

    @router.post("/internal/external-prs/{pr_id}/reviews")
    def post_review(pr_id: str, body: ExternalReviewIn, principal: Any = decide) -> dict:
        try:
            review = submit_review(
                conn,
                pr_id,
                verdict=body.verdict,
                note=body.note,
                actor=str(getattr(principal, "label", "") or ""),
                head_sha=body.head_sha,
            )
        except ReviewError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
        event = "review.approved" if review["verdict"] == "approve" else "review.rejected"
        if notifier is not None:
            notifier.queue_external_pr_comment(
                pr_id,
                event,
                verdict=review["verdict"],
                allow_comment=allow_comment,
            )
        return {"ok": True, "review": review}

    return router


def _pr_view(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    review = conn.execute(
        "SELECT * FROM pr_reviews WHERE external_pr_id = ?"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (row["id"],),
    ).fetchone()
    review_view = _review_view(review) if review is not None else None
    stale = False
    if review_view is not None and (
        review_view["stale"] or review_view["head_sha"] != str(row["head_sha"])
    ):
        stale = True
    return {
        "id": str(row["id"]),
        "repo_slug": str(row["repo_slug"]),
        "number": int(row["number"]),
        "head_sha": str(row["head_sha"]),
        "state": str(row["state"]),
        "title": str(row["title"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "stale": stale,
        "review": review_view,
    }


def _review_view(row: sqlite3.Row) -> dict:
    return {
        "id": str(row["id"]),
        "verdict": str(row["verdict"]),
        "actor": str(row["actor"]),
        "note": str(row["note"]),
        "head_sha": str(row["head_sha"]),
        "stale": bool(int(row["stale"])),
        "created_at": row["created_at"],
    }


def _changed_lines(item: dict) -> int:
    additions = item.get("additions")
    deletions = item.get("deletions")
    if isinstance(additions, int) and not isinstance(additions, bool):
        deleted = db.safe_int(deletions)
        return additions + deleted
    if isinstance(deletions, int) and not isinstance(deletions, bool):
        return deletions
    count = 0
    for line in str(item.get("patch") or "").splitlines():
        if line.startswith(("+++", "---")):
            continue
        if line.startswith(("+", "-")):
            count += 1
    return count


__all__ = [
    "ExternalReviewIn",
    "ReviewError",
    "create_pr_review_router",
    "get_external_pr",
    "list_external_prs",
    "read_diff_and_checks",
    "record_webhook_pull_request",
    "submit_review",
    "upsert_external_pr",
]
