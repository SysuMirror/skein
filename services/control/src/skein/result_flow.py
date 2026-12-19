"""Result persistence and candidate evidence for node channel results.

Commits a node result, its verification receipt, candidate and worker settlement in one
transaction, and composes optional candidate notifications.
"""

from __future__ import annotations

import json
import sqlite3
import time

from skein import db, routing, scheduler, store
from skein import scope as change_scope


class ResultFlow:
    def __init__(self, conn: sqlite3.Connection, notifier_getter, retain: bool, release_rows) -> None:
        self._conn = conn
        self._notifier = notifier_getter
        self._retain = retain
        self._release_rows = release_rows

    def commit_result(
        self, worker: sqlite3.Row, result: dict, claimed_id: str
    ) -> tuple[sqlite3.Row | None, bool]:
        """Commit the receipt, ticket and worker together before acknowledging the frame."""
        with db.write_transaction(self._conn) as conn:
            dispatch = conn.execute(
                "SELECT * FROM dispatches WHERE worker_id = ? AND node_id = ?"
                " ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (worker["id"], worker["node_id"]),
            ).fetchone()
            if dispatch is None or (claimed_id and claimed_id != dispatch["id"]):
                db.record_audit(
                    conn, "node", "channel.reject",
                    {"t": "result", "worker_id": worker["id"], "dispatch_id": claimed_id},
                )
                return None, False
            if str(dispatch["state"]) in scheduler.FINAL_STATES:
                db.record_audit(
                    conn, "node", "result.late",
                    {"dispatch_id": dispatch["id"], "ticket_id": dispatch["ticket_id"]},
                )
                return dispatch, False
            now = time.time()
            if not result.get("ok"):
                self._persist_failed_result(conn, worker, dispatch, result, now)
                return dispatch, False
            return dispatch, self._persist_done_result(conn, worker, dispatch, result, now)

    def _persist_failed_result(
        self,
        conn: sqlite3.Connection,
        worker: sqlite3.Row,
        dispatch: sqlite3.Row,
        result: dict,
        now: float,
    ) -> None:
        conn.execute(
            "UPDATE dispatches SET state = 'failed', result = ?, detail = ?, updated_at = ?"
            " WHERE id = ?",
            (
                json.dumps(result, ensure_ascii=False),
                str(result.get("summary") or "worker failed")[:500],
                now,
                dispatch["id"],
            ),
        )
        self.record_verification(dispatch, result, conn=conn)
        store.transition_ticket(
            conn,
            str(dispatch["ticket_id"]),
            ("assigned", "running", "revising"),
            "review" if self.has_candidate(conn, dispatch) else "staged",
        )
        self.settle_worker(
            conn,
            worker,
            result,
            now,
            released_reason="result_failed",
            keep_branch=False,
        )
        db.record_audit(
            conn,
            "node",
            "result.failed",
            {"dispatch_id": dispatch["id"], "ticket_id": dispatch["ticket_id"]},
        )

    def _persist_done_result(
        self,
        conn: sqlite3.Connection,
        worker: sqlite3.Row,
        dispatch: sqlite3.Row,
        result: dict,
        now: float,
    ) -> bool:
        conn.execute(
            "UPDATE dispatches SET state = 'done', result = ?, session_id = ?, head_sha = ?,"
            " pushed = ?, push_error = ?, updated_at = ? WHERE id = ?",
            (
                json.dumps(result, ensure_ascii=False),
                str(result.get("session_id") or worker["agent_session_id"] or ""),
                str(result.get("head_sha") or ""),
                1 if result.get("pushed") else 0,
                str(result.get("push_error") or ""),
                now,
                dispatch["id"],
            ),
        )
        self.record_verification(dispatch, result, conn=conn)
        self.settle_worker(
            conn,
            worker,
            result,
            now,
            released_reason="result",
            keep_branch=True,
        )
        moved = store.transition_ticket(
            conn,
            str(dispatch["ticket_id"]),
            ("assigned", "running", "revising"),
            "review",
        )
        if moved:
            self.record_candidate(conn, dispatch, result)
            self._report_scope_problem(conn, dispatch, result)
            self._report_candidate_overlaps(conn, dispatch, result)
        else:
            db.record_audit(
                conn,
                "node",
                "result.ignored_ticket_state",
                {"dispatch_id": dispatch["id"], "ticket_id": dispatch["ticket_id"]},
            )
        return moved

    def settle_worker(
        self,
        conn: sqlite3.Connection,
        worker: sqlite3.Row,
        result: dict,
        now: float,
        *,
        released_reason: str,
        keep_branch: bool,
    ) -> None:
        if not self._retain:
            self._release_rows(str(worker["id"]), released_reason, conn=conn)
            return
        if not keep_branch:
            conn.execute(
                "UPDATE workers SET state = 'idle', last_seen = ?, updated_at = ? WHERE id = ?",
                (now, now, worker["id"]),
            )
            return
        conn.execute(
            "UPDATE workers SET state = 'idle', branch = ?, head_sha = ?, last_seen = ?,"
            " updated_at = ? WHERE id = ?",
            (
                str(result.get("branch") or ""),
                str(result.get("head_sha") or ""),
                now,
                now,
                worker["id"],
            ),
        )


    def has_candidate(self, conn: sqlite3.Connection, dispatch: sqlite3.Row) -> bool:
        row = conn.execute(
            "SELECT current_candidate_id FROM tickets WHERE id = ?",
            (dispatch["ticket_id"],),
        ).fetchone()
        return bool(row is not None and row["current_candidate_id"])


    def _report_scope_problem(
        self,
        conn: sqlite3.Connection,
        dispatch: sqlite3.Row,
        result: dict,
    ) -> None:
        changed_raw = result.get("changed_files")
        if not isinstance(changed_raw, list) or not changed_raw:
            return
        ticket = conn.execute(
            "SELECT scope FROM tickets WHERE id = ?", (dispatch["ticket_id"],)
        ).fetchone()
        if ticket is None:
            return
        view = change_scope.evaluate(ticket["scope"], changed_raw)
        if not view["restricted"] or (view["ok"] and not view["unverified"]):
            return
        summary = (
            "Candidate changes exceed the ticket scope: "
            + ", ".join(str(item) for item in view.get("violations", [])[:8])
            if view.get("violations")
            else "Candidate changed files could not be verified against the ticket scope"
        )
        routing.record_worker_report(
            conn,
            ticket_id=str(dispatch["ticket_id"]),
            worker_id=str(dispatch["worker_id"] or "skein"),
            dispatch_id=str(dispatch["id"]),
            report={
                "kind": "concern",
                "severity": "critical",
                "summary": summary[:1000],
                "proposal": {
                    "summary": "Ask the worker to revert out-of-scope changes or get explicit scope approval."
                },
                "needs_decision": True,
            },
        )

    def _report_candidate_overlaps(
        self,
        conn: sqlite3.Connection,
        dispatch: sqlite3.Row,
        result: dict,
    ) -> None:
        raw_files = result.get("changed_files")
        if not isinstance(raw_files, list):
            return
        own = {str(item).strip() for item in raw_files if str(item).strip()}
        if not own:
            return
        overlaps: list[dict] = []
        rows = conn.execute(
            "SELECT t.id, t.code, t.status, d.result"
            " FROM tickets AS t"
            " JOIN candidates AS c ON c.id = t.current_candidate_id"
            " JOIN dispatches AS d ON d.id = c.dispatch_id AND d.ticket_id = t.id"
            " WHERE t.id != ? AND t.status IN ('staged', 'assigned', 'running', 'review', 'revising')"
            " ORDER BY t.updated_at DESC, t.rowid DESC LIMIT 20",
            (dispatch["ticket_id"],),
        ).fetchall()
        for row in rows:
            other_result = db.json_object(row["result"])
            other_files = {
                str(item).strip()
                for item in (other_result.get("changed_files") or [])
                if str(item).strip()
            }
            shared = sorted(own & other_files)
            if not shared:
                continue
            overlaps.append(
                {
                    "ticket_id": str(row["id"]),
                    "ticket_code": str(row["code"] or ""),
                    "ticket_status": str(row["status"] or ""),
                    "files": shared[:20],
                }
            )
        if not overlaps:
            return
        codes = ", ".join(item["ticket_code"] or item["ticket_id"][:8] for item in overlaps)
        shared_files = sorted(
            {path for item in overlaps for path in item["files"]}
        )
        summary = (
            f"Candidate changes overlap with {codes}: "
            + ", ".join(shared_files[:12])
        )
        routing.record_worker_report(
            conn,
            ticket_id=str(dispatch["ticket_id"]),
            worker_id=str(dispatch["worker_id"] or "skein"),
            dispatch_id=str(dispatch["id"]),
            report={
                "kind": "concern",
                "severity": "warning",
                "summary": summary[:1000],
                "proposal": {
                    "summary": "Review candidate overlap/integration conflict before merging.",
                    "overlaps": overlaps,
                },
                "needs_decision": False,
            },
        )

    def record_candidate(
        self, conn: sqlite3.Connection, dispatch: sqlite3.Row, result: dict
    ) -> sqlite3.Row | None:
        candidate_id, _ = store.create_candidate(
            conn,
            ticket_id=str(dispatch["ticket_id"]),
            dispatch_id=str(dispatch["id"]),
            worker_id=str(dispatch["worker_id"]),
            repo_target=str(dispatch["repo_target"]),
            base_sha=str(result.get("base_sha") or result.get("base_commit") or ""),
            head_sha=str(result.get("head_sha") or ""),
            branch=str(result.get("branch") or ""),
        )
        if not candidate_id:
            return None
        return conn.execute(
            "SELECT * FROM candidates WHERE id = ?", (candidate_id,)
        ).fetchone()


    def notify_candidate(
        self, candidate: sqlite3.Row | None, verification: str = ""
    ) -> None:
        if self._notifier() is None or candidate is None:
            return
        self._notifier().queue_ticket_reply(
            str(candidate["ticket_id"]),
            "candidate.ready",
            short_sha=str(candidate["head_sha"] or "")[:10],
            verification=verification,
        )
        previous = str(candidate["previous_head_sha"] or "")
        if not previous:
            return
        self._notifier().ticket_candidate(
            str(candidate["ticket_id"]),
            str(candidate["id"]),
            str(candidate["head_sha"]),
            previous,
        )


    def record_verification(
        self,
        dispatch: sqlite3.Row,
        result: dict,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        conn = conn if conn is not None else self._conn
        verification = result.get("verification")
        if not isinstance(verification, dict):
            return
        state = str(verification.get("state") or "error")
        if state not in ("passed", "failed", "error"):
            state = "error"
        now = time.time()
        conn.execute(
            "INSERT INTO verifications"
            " (id, ticket_id, dispatch_id, head_sha, state, command, exit_code, log_tail,"
            "  started_at, finished_at, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                db.new_id(),
                dispatch["ticket_id"],
                dispatch["id"],
                str(verification.get("head_sha") or result.get("head_sha") or ""),
                state,
                str(verification.get("command") or "")[:1000],
                verification.get("exit_code"),
                str(verification.get("log_tail") or "")[:4000],
                verification.get("started_at"),
                verification.get("finished_at"),
                now,
            ),
        )
        db.record_audit(
            conn,
            "node",
            "verification",
            {
                "ticket_id": dispatch["ticket_id"],
                "dispatch_id": dispatch["id"],
                "state": state,
            },
        )
        if state != "passed":
            summary = (
                f"Node verification {state} for head {str(verification.get('head_sha') or result.get('head_sha') or '')[:12]}: "
                f"command={str(verification.get('command') or '')[:160]} "
                f"exit_code={verification.get('exit_code')} "
                f"log={str(verification.get('log_tail') or '')[-300:]}"
            )
            routing.record_worker_report(
                conn,
                ticket_id=str(dispatch["ticket_id"]),
                worker_id=str(dispatch["worker_id"] or "skein"),
                dispatch_id=str(dispatch["id"]),
                report={
                    "kind": "blocker",
                    "severity": "critical",
                    "summary": summary[:1000],
                    "proposal": {
                        "summary": "Inspect the failed verification output and steer the worker to fix it or rerun verification."
                    },
                    "needs_decision": True,
                },
            )



__all__ = ["ResultFlow"]
