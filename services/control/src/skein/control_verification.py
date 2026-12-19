"""Control-plane verification of candidate heads.

Schedules one independent check per candidate head off the event loop, persists its
result separately from the node's report and recovers interrupted or missing checks.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time

from skein import db, routing, states, store
from skein import execution as change_execution
from skein.verifier import VerificationResult

log = logging.getLogger("skein.channel")


class ControlVerificationService:
    def __init__(self, conn: sqlite3.Connection, verifier_getter) -> None:
        self._conn = conn
        self._verifier = verifier_getter
        # (dispatch id, head sha) pairs currently being checked by the control plane.
        self.inflight: set[tuple[str, str]] = set()

    def schedule(self, dispatch_id: str, ticket_id: str) -> None:
        """Start one independent check per candidate head, off the event loop.

        The pending row is written before the thread starts so a second result cannot
        schedule a duplicate, and so a crashed check is visible instead of silently absent.
        """
        verifier = self._verifier()
        if verifier is None:
            return
        row = self._conn.execute(
            "SELECT d.repo_target, d.head_sha, d.state, t.status, t.execution"
            " FROM dispatches AS d JOIN tickets AS t ON t.id = d.ticket_id"
            " WHERE d.id = ? AND d.ticket_id = ?",
            (dispatch_id, ticket_id),
        ).fetchone()
        if row is None:
            return
        if str(row["status"]) not in ("review", "revising"):
            return
        candidate = store.current_candidate(self._conn, ticket_id)
        if candidate is not None:
            # The candidate is the review anchor and can outlive a failed dispatch.
            if str(candidate["dispatch_id"]) != dispatch_id:
                return
            head_sha = str(candidate["head_sha"] or "")
            repo_target = str(candidate["repo_target"] or row["repo_target"] or "")
        else:
            if str(row["state"]) != "done":
                return
            head_sha = str(row["head_sha"] or "")
            repo_target = str(row["repo_target"] or "")
        if not head_sha:
            return
        key = (dispatch_id, head_sha)
        if key in self.inflight:
            return
        existing = self._conn.execute(
            "SELECT state FROM control_verifications"
            " WHERE dispatch_id = ? AND head_sha = ?"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            key,
        ).fetchone()
        if existing is not None and str(existing["state"]) in (
            "pending",
            "passed",
            "failed",
        ):
            return
        node = self._conn.execute(
            "SELECT state FROM verifications WHERE dispatch_id = ? AND head_sha = ?"
            " ORDER BY created_at DESC, rowid DESC LIMIT 1",
            key,
        ).fetchone()
        node_state = str(node["state"]) if node is not None else ""
        verification_id = db.new_id()
        try:
            self._conn.execute(
                "INSERT INTO control_verifications"
                " (id, ticket_id, dispatch_id, repo_target, head_sha, node_state, state,"
                "  created_at) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)",
                (
                    verification_id,
                    ticket_id,
                    dispatch_id,
                    repo_target,
                    head_sha,
                    node_state,
                    time.time(),
                ),
            )
        except sqlite3.Error:
            log.exception("could not record a control verification for %s", dispatch_id)
            return
        self.inflight.add(key)
        command = str(change_execution.load(row["execution"]).get("verify_command") or "")
        threading.Thread(
            target=self.run,
            args=(
                verification_id,
                key,
                ticket_id,
                repo_target,
                head_sha,
                node_state,
                command,
            ),
            name=f"skein-verify-{dispatch_id[:8]}",
            daemon=True,
        ).start()

    def run(
        self,
        verification_id: str,
        key: tuple[str, str],
        ticket_id: str,
        repo_target: str,
        head_sha: str,
        node_state: str,
        command: str = "",
    ) -> None:
        started = time.time()
        verifier = self._verifier()
        try:
            if verifier is None:
                result = VerificationResult(
                    state="error",
                    head_sha=head_sha,
                    reason="verifier_off",
                    started_at=started,
                    finished_at=time.time(),
                )
            else:
                result = verifier.verify(
                    repo_target=repo_target, head_sha=head_sha, command=command
                )
        except Exception as exc:  # a backend bug must not kill the review path
            log.exception("control verification crashed for %s", head_sha)
            result = VerificationResult(
                state="error",
                head_sha=head_sha,
                reason="verifier_exception",
                log_tail=str(exc)[:4000],
                started_at=started,
                finished_at=time.time(),
            )
        state = result.state if result.state in ("passed", "failed", "error") else "error"
        mismatch = 1 if node_state == "passed" and state != "passed" else 0
        try:
            with db.write_transaction(self._conn) as conn:
                changed = conn.execute(
                    "UPDATE control_verifications SET state = ?, command = ?,"
                    " exit_code = ?, log_tail = ?, reason = ?, mismatch = ?, started_at = ?,"
                    " finished_at = ? WHERE id = ? AND state = 'pending'",
                    (
                        state,
                        str(result.command or "")[:1000],
                        result.exit_code,
                        str(result.log_tail or "")[:4000],
                        str(result.reason or "")[:500],
                        mismatch,
                        result.started_at,
                        result.finished_at,
                        verification_id,
                    ),
                ).rowcount
                if changed:
                    detail = {
                        "ticket_id": ticket_id,
                        "dispatch_id": key[0],
                        "head_sha": head_sha,
                        "state": state,
                        "node_state": node_state,
                        "reason": str(result.reason or ""),
                    }
                    db.record_audit(conn, "control", "verification.control", detail)
                    if mismatch:
                        db.record_audit(conn, "control", "verification.mismatch", detail)
                    if state != "passed" or mismatch:
                        if mismatch:
                            summary = (
                                f"Control verification mismatch for head {head_sha[:12]}: "
                                f"node=passed but control={state} ({str(result.reason or '')[:200]})"
                            )
                        else:
                            summary = (
                                f"Control verification {state} for head {head_sha[:12]}: "
                                f"{str(result.reason or '')[:200]} "
                                f"{str(result.log_tail or '')[-300:]}"
                            )
                        routing.record_worker_report(
                            conn,
                            ticket_id=ticket_id,
                            worker_id="control",
                            dispatch_id=key[0],
                            report={
                                "kind": "blocker",
                                "severity": "critical",
                                "summary": summary[:1000],
                                "proposal": {
                                    "summary": "Inspect the independent verification result and decide whether to request changes or rerun the verifier."
                                },
                                "needs_decision": True,
                            },
                        )
        except Exception:  # keep the thread's failure out of the event loop
            log.exception("could not persist control verification %s", verification_id)
        finally:
            self.inflight.discard(key)

    def recover(
        self, *, stale_after_s: float = 0.0, retry_errors: bool = False
    ) -> int:
        """Recover interrupted checks and schedule candidate heads that never had one.

        Startup calls this with ``stale_after_s=0`` because no check can still be running
        in a new process; the periodic loop passes a cutoff longer than the verifier
        timeout. ``retry_errors`` is startup-only: it gives a check that failed for a
        fixable reason (missing repo mapping, stale clone) one more run after the operator
        changes the configuration. It is not used periodically, so a persistent error does
        not create a new row every minute.
        """
        if self._verifier() is None:
            return 0
        cutoff = time.time() - max(0.0, stale_after_s)
        pending = self._conn.execute(
            "SELECT id, dispatch_id, ticket_id, head_sha FROM control_verifications"
            " WHERE state = 'pending' AND created_at <= ?",
            (cutoff,),
        ).fetchall()
        for row in pending:
            self._conn.execute(
                "UPDATE control_verifications SET state = 'error', reason = 'interrupted',"
                " finished_at = ? WHERE id = ? AND state = 'pending'",
                (time.time(), row["id"]),
            )
            self.inflight.discard((str(row["dispatch_id"]), str(row["head_sha"])))
        scheduled = 0
        for row in pending:
            self.schedule(
                str(row["dispatch_id"]), str(row["ticket_id"])
            )
            scheduled += 1
        if retry_errors:
            errors = self._conn.execute(
                "SELECT c.dispatch_id, c.ticket_id FROM control_verifications AS c"
                " JOIN tickets AS t ON t.id = c.ticket_id"
                f" WHERE c.state = 'error' AND t.status IN {states.sql_in(states.RESUMABLE_TICKET_STATES)}"
                " AND NOT EXISTS (SELECT 1 FROM control_verifications AS n"
                "  WHERE n.dispatch_id = c.dispatch_id AND n.head_sha = c.head_sha"
                "  AND n.rowid > c.rowid)"
            ).fetchall()
            for row in errors:
                self.schedule(
                    str(row["dispatch_id"]), str(row["ticket_id"])
                )
                scheduled += 1
        # The review anchor is the candidate: it can outlive a failed dispatch (a steer on
        # an in-flight dispatch, then a node loss). Do not require the dispatch to be done.
        missing = self._conn.execute(
            "SELECT c.dispatch_id, c.ticket_id FROM candidates AS c"
            " JOIN tickets AS t ON t.id = c.ticket_id"
            " WHERE c.state = 'ready' AND c.head_sha != ''"
            f" AND t.status IN {states.sql_in(states.RESUMABLE_TICKET_STATES)}"
            " AND NOT EXISTS (SELECT 1 FROM control_verifications AS v"
            "  WHERE v.dispatch_id = c.dispatch_id AND v.head_sha = c.head_sha)"
        ).fetchall()
        for row in missing:
            self.schedule(
                str(row["dispatch_id"]), str(row["ticket_id"])
            )
            scheduled += 1
        return scheduled


__all__ = ["ControlVerificationService"]
