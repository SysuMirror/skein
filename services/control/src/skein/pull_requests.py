"""Draft pull-request opening, retry and failure bookkeeping.

Runs the forge call off the event loop, records the PR and its thread binding in one
transaction, and leaves retry/backoff state on the dispatch row so it survives restarts.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time

from skein import db, store

log = logging.getLogger("skein.channel")


class PullRequestFlow:
    def __init__(self, conn: sqlite3.Connection, pr_getter, notifier_getter) -> None:
        self._conn = conn
        self._pr = pr_getter
        self._notifier = notifier_getter
        # PR creation is external and retried after restarts; never call it twice at once.
        self.inflight: set[str] = set()

    @staticmethod
    def stored_result(dispatch: sqlite3.Row) -> dict:
        return db.json_object(dispatch["result"])

    def pending(self, dispatch: sqlite3.Row) -> bool:
        """True when a finished, pushed delivery still has no recorded draft PR."""
        if self._pr() is None or str(dispatch["state"]) != "done":
            return False
        if not int(dispatch["pushed"] or 0) or str(dispatch["pr_url"] or ""):
            return False
        result = self.stored_result(dispatch)
        if not result.get("pushed") or not result.get("branch"):
            return False
        ticket = self._conn.execute(
            "SELECT status FROM tickets WHERE id = ?", (dispatch["ticket_id"],)
        ).fetchone()
        # Only a delivery waiting for a person is recoverable. A result ignored
        # because the ticket had already left assigned/running must stay undelivered.
        return ticket is not None and str(ticket["status"]) == "review"

    async def recover_pending(self, limit: int = 50) -> int:
        """Retry draft-PR creation for deliveries committed without a recorded URL.

        Required after a crash between ``_commit_result`` and ``_open_pr``, and after a
        crash between the forge accepting the PR and the dispatch row storing its URL.
        ``PullRequestService.open_for`` looks up an existing open PR first, so every retry
        converges on the same PR. Retry attempts and backoff live on the dispatch row
        (``pr_retry_count`` / ``pr_next_attempt_at`` / ``pr_error``), so they survive a
        restart and are visible to operators.
        """
        if self._pr() is None:
            return 0
        now = time.time()
        rows = self._conn.execute(
            "SELECT d.* FROM dispatches AS d JOIN tickets AS t ON t.id = d.ticket_id"
            " WHERE d.state = 'done' AND d.pushed = 1 AND d.pr_url = ''"
            " AND t.status = 'review' AND d.pr_next_attempt_at <= ?"
            " ORDER BY d.pr_next_attempt_at LIMIT ?",
            (now, limit),
        ).fetchall()
        attempted = 0
        for row in rows:
            result = self.stored_result(row)
            if not result.get("pushed") or not result.get("branch"):
                continue
            attempted += 1
            await self.open_pr(row, result)
        return attempted

    async def open_pr(self, dispatch: sqlite3.Row, result: dict) -> None:
        if self._pr() is None or not result.get("pushed") or not result.get("branch"):
            return
        dispatch_id = str(dispatch["id"])
        if dispatch_id in self.inflight:
            return
        current = self._conn.execute(
            "SELECT * FROM dispatches WHERE id = ?", (dispatch_id,)
        ).fetchone()
        if current is None:
            return
        if str(current["state"]) in ("failed", "cancelled"):
            return
        if str(current["pr_url"] or ""):
            return
        now = time.time()
        if float(current["pr_next_attempt_at"] or 0) > now:
            return
        ticket = self._conn.execute(
            "SELECT code, title, summary FROM tickets WHERE id = ?",
            (current["ticket_id"],),
        ).fetchone()
        if ticket is None:
            return
        self.inflight.add(dispatch_id)
        try:
            pr = await asyncio.to_thread(
                self._pr().open_for,
                {
                    "code": ticket["code"],
                    "title": ticket["title"],
                    "summary": ticket["summary"] or "",
                },
                result,
            )
            if pr is None:
                # open_for has no forge for this delivery's repository (no remote
                # match and no SKEIN_GITHUB_REPOS mapping). Left as a bare return
                # this state is permanent and invisible: the receipt claims the PR
                # is still being created, review answers pr_required forever, and
                # nothing tells an operator what to configure.
                repo_target = str(result.get("repo_target") or current["repo_target"] or "")
                self.record_failure(
                    current,
                    dispatch_id,
                    f"no forge mapping for repo target {repo_target!r};"
                    " add it to SKEIN_GITHUB_REPOS",
                    now,
                )
                return
            with db.write_transaction(self._conn) as writer:
                saved = writer.execute(
                    "UPDATE dispatches SET pr_url = ?, pr_base = ?, pr_error = '',"
                    " pr_retry_count = 0, pr_next_attempt_at = 0, updated_at = ?"
                    " WHERE id = ? AND pr_url = ''",
                    (pr.url, pr.base, time.time(), dispatch_id),
                )
                # The PR becomes part of the discussion in the same transaction: its
                # thread (owner/repo#N shared with the issue number space), a
                # pull_request identity link, and a binding of that thread to this
                # ticket. A thread already owned by other work is a recorded conflict,
                # never preempted.
                pr_repo = str(getattr(pr, "repo", "") or "")
                pr_number = int(getattr(pr, "number", 0) or 0)
                if saved.rowcount == 1 and pr_repo and "/" in pr_repo and pr_number > 0:
                    pr_thread = store.ensure_thread(writer, "github", f"{pr_repo}#{pr_number}")
                    store.upsert_thread_link(
                        writer,
                        thread_id=pr_thread,
                        source="github",
                        repo=pr_repo,
                        kind="pull_request",
                        number=pr_number,
                        url=pr.url,
                        audience="private",
                        update_audience=False,
                    )
                    binding = store._bind_thread_rows(
                        writer,
                        pr_thread,
                        "ticket",
                        str(current["ticket_id"]),
                        actor="skein",
                        demote_conflicts=False,
                    )
                    pr_conflict = not binding["ok"]
                else:
                    pr_conflict = False
                db.record_audit(
                    writer,
                    "skein",
                    "pr",
                    {
                        "ticket_id": current["ticket_id"],
                        "dispatch_id": dispatch_id,
                        "branch": str(result.get("branch") or ""),
                        "base": pr.base,
                        "url": pr.url,
                        "repo": pr_repo,
                        "binding_conflict": pr_conflict,
                    },
                )
            if (
                self._notifier() is not None
                and saved is not None
                and saved.rowcount == 1
            ):
                self._notifier().queue_ticket_reply(
                    str(current["ticket_id"]),
                    "pr.opened",
                    pr_url=pr.url,
                    short_sha=str(result.get("head_sha") or "")[:10],
                )
        except Exception as exc:  # noqa: BLE001
            self.record_failure(current, dispatch_id, str(exc), now)
        finally:
            self.inflight.discard(dispatch_id)

    def record_failure(
        self, current: sqlite3.Row, dispatch_id: str, error: str, now: float
    ) -> None:
        """Persist a failed PR attempt: visible on the receipt, audited, backed off."""
        attempts = int(current["pr_retry_count"] or 0) + 1
        delay = min(300.0, 15.0 * (2 ** min(attempts, 4)))
        with db.write_transaction(self._conn) as tx:
            tx.execute(
                "UPDATE dispatches SET pr_error = ?, pr_retry_count = ?,"
                " pr_next_attempt_at = ?, updated_at = ? WHERE id = ?",
                (error[:300], attempts, now + delay, time.time(), dispatch_id),
            )
            db.record_audit(
                tx,
                "skein",
                "pr_error",
                {
                    "ticket_id": current["ticket_id"],
                    "dispatch_id": dispatch_id,
                    "attempts": attempts,
                    "error": error[:300],
                },
            )



__all__ = ["PullRequestFlow"]
