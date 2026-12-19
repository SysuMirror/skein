"""Steering state machine for follow-up deliveries to a live worker.

Owns the eligible-dispatch check, accepted/applied transitions, steer transport and
candidate/verification hand-off after a steer result.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time

from fastapi import WebSocket

from skein import db, states, store

log = logging.getLogger("skein.channel")
STEER_ACCEPTED_REASON = "steer_accepted"


class SteerFlow:
    def __init__(self, conn: sqlite3.Connection, sockets_getter, results, verification) -> None:
        self._conn = conn
        self._sockets = sockets_getter
        self._results = results
        self._verification = verification
        # Keep successful sends until the node acknowledges or this socket closes.
        self.sends: dict[str, tuple[WebSocket, asyncio.Future[bool]]] = {}

    def _trigger_row(self, trigger_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM triggers WHERE id = ?", (trigger_id,)
        ).fetchone()

    def mark_accepted(self, worker_id: str, trigger_id: str) -> None:
        """Record durable acceptance of the worker's own still-delivering trigger.

        The state stays ``delivering`` so existing readers see an in-flight follow-up;
        the reason becomes the stable accepted fact that stops every later resend, even
        on a new connection. Late replays of other workers' deliveries change nothing.
        """
        changed = self._conn.execute(
            "UPDATE triggers SET reason = ?, updated_at = ?"
            " WHERE id = ? AND state = 'delivering' AND worker_id = ? AND reason != ?",
            (STEER_ACCEPTED_REASON, time.time(), trigger_id, worker_id, STEER_ACCEPTED_REASON),
        ).rowcount
        if changed == 1:
            self.forget(trigger_id)
            db.record_audit(
                self._conn,
                "node",
                "trigger.steer_accepted",
                {"trigger_id": trigger_id, "worker_id": worker_id},
            )

    def apply(
        self, worker_id: str, trigger_id: str, result: dict
    ) -> tuple[str, sqlite3.Row | None]:
        """Claim and apply one ``steer_applied`` frame without awaiting.

        A frame may only touch a delivering trigger owned by this worker and the single
        eligible dispatch: in flight with an assigned/running/revising ticket, or done
        with its ticket in review or revising. Replays, unknown ids and other workers'
        deliveries change nothing; a late owned delivery becomes ``steer_late`` and a
        failed turn ``steer_failed``.
        """
        now = time.time()
        with db.write_transaction(self._conn) as tx:
            trigger = tx.execute(
                "SELECT state, worker_id FROM triggers WHERE id = ?", (trigger_id,)
            ).fetchone()
            if trigger is None:
                return "unknown", None
            if str(trigger["state"]) == "done":
                return "replay", None
            if (
                str(trigger["state"]) != "delivering"
                or str(trigger["worker_id"] or "") != worker_id
            ):
                return "ignored", None
            dispatch = self.eligible(worker_id, trigger_id, conn=tx)
            if dispatch is None:
                self.return_steer(trigger_id, worker_id, "steer_late", now, conn=tx)
                return "late", None
            if result.get("ok") is False or not str(result.get("head_sha") or ""):
                self.return_steer(
                    trigger_id,
                    worker_id,
                    "steer_failed",
                    now,
                    {"dispatch_id": str(dispatch["id"])},
                    conn=tx,
                )
                return "failed", None
            # "Applied" is not "satisfied": record whether the follow-up actually moved
            # the candidate head, with the worker's own note beside the outcome.
            changed = str(result.get("head_sha") or "") != str(dispatch["head_sha"] or "")
            claimed = tx.execute(
                "UPDATE triggers SET state = 'done', outcome = ?, outcome_note = ?,"
                " updated_at = ? WHERE id = ? AND state = 'delivering' AND worker_id = ?",
                (
                    "changed" if changed else "unchanged",
                    str(result.get("summary") or "")[:500],
                    now,
                    trigger_id,
                    worker_id,
                ),
            )
            if claimed.rowcount != 1:
                return "replay", None
            self.update_dispatch_result(dispatch, result, now, conn=tx)
            self._results.record_verification(dispatch, result, conn=tx)
            self._results.record_candidate(tx, dispatch, result)
            # A requested change has landed (with or without a new commit): the ticket
            # returns to review, where the new candidate head can be judged again.
            store.transition_ticket(
                tx, str(dispatch["ticket_id"]), ("revising",), "review"
            )
            tx.execute(
                "UPDATE workers SET branch = ?, head_sha = ?, last_seen = ?, updated_at = ?"
                " WHERE id = ? AND state IN ('idle', 'busy')",
                (
                    str(result.get("branch") or ""),
                    str(result.get("head_sha") or ""),
                    now,
                    now,
                    worker_id,
                ),
            )
            db.record_audit(
                tx,
                "node",
                "trigger.steer_applied",
                {
                    "trigger_id": trigger_id,
                    "worker_id": worker_id,
                    "dispatch_id": str(dispatch["id"]),
                    "outcome": "changed" if changed else "unchanged",
                },
            )
        candidate = store.current_candidate(self._conn, str(dispatch["ticket_id"]))
        self._results.notify_candidate(
            candidate,
            verification=str((result.get("verification") or {}).get("state") or ""),
        )
        self._verification.schedule(
            str(dispatch["id"]), str(dispatch["ticket_id"])
        )
        return "applied", dispatch

    def eligible(
        self, worker_id: str, trigger_id: str, *, conn: sqlite3.Connection | None = None
    ) -> sqlite3.Row | None:
        """The one dispatch this worker's delivering trigger may update, if any.

        Only the ticket's most recently created dispatch is authoritative: an older
        attempt's retained worker cannot revise the result of a newer attempt.
        """
        db_conn = conn if conn is not None else self._conn
        return db_conn.execute(
            "SELECT d.* FROM dispatches AS d"
            " JOIN tickets AS t ON t.id = d.ticket_id"
            " JOIN workers AS w ON w.id = d.worker_id"
            " JOIN triggers AS tr ON tr.id = ?"
            " JOIN thread_bindings AS b"
            "  ON b.work_kind = 'ticket' AND b.work_id = d.ticket_id"
            "  AND b.mode = 'write' AND b.state = 'active' AND b.worker_id = w.id"
            " WHERE d.worker_id = ?"
            "  AND tr.state = 'delivering' AND tr.worker_id = w.id"
            "  AND tr.ticket_id = d.ticket_id"
            f"  AND w.state IN {states.LIVE_WORKER_SQL}"
            "  AND w.ticket_id = d.ticket_id AND w.thread_id = t.thread_id"
            "  AND ("
            f"       (d.state IN {states.ACTIVE_DISPATCH_SQL}"
            f"        AND t.status IN {states.sql_in(states.WORKER_RUNNING_TICKET_STATES)})"
            f"    OR (d.state = 'done' AND t.status IN {states.sql_in(states.RESUMABLE_TICKET_STATES)})"
            "  )"
            "  AND d.id = ("
            "       SELECT newer.id FROM dispatches AS newer"
            "        WHERE newer.ticket_id = d.ticket_id"
            "        ORDER BY newer.created_at DESC, newer.rowid DESC LIMIT 1"
            "  )"
            " ORDER BY d.created_at DESC, d.rowid DESC LIMIT 1",
            (trigger_id, worker_id),
        ).fetchone()

    def return_steer(
        self,
        trigger_id: str,
        worker_id: str,
        reason: str,
        now: float,
        detail: dict | None = None,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> bool:
        """Return an owned still-delivering trigger; leave every other state untouched."""
        db_conn = conn if conn is not None else self._conn
        changed = db_conn.execute(
            "UPDATE triggers SET state = 'routed', reason = ?, updated_at = ?"
            " WHERE id = ? AND state = 'delivering' AND worker_id = ?",
            (reason, now, trigger_id, worker_id),
        ).rowcount
        if changed == 1:
            self.forget(trigger_id)
            db.record_audit(
                db_conn,
                "node",
                f"trigger.{reason}",
                {"trigger_id": trigger_id, "worker_id": worker_id, **(detail or {})},
            )
        return changed == 1

    def update_dispatch_result(
        self,
        dispatch: sqlite3.Row,
        result: dict,
        now: float,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        # A follow-up that changed nothing reports pushed=False for its own turn, yet the
        # head it names is the one already on the origin: the delivery stays pushed.
        head_sha = str(result.get("head_sha") or "")
        pushed = bool(result.get("pushed")) or (
            int(dispatch["pushed"] or 0) == 1
            and bool(head_sha)
            and head_sha == str(dispatch["head_sha"] or "")
        )
        db_conn = conn if conn is not None else self._conn
        db_conn.execute(
            "UPDATE dispatches SET result = ?, head_sha = ?, pushed = ?, push_error = ?,"
            " updated_at = ? WHERE id = ? AND state = ?",
            (
                json.dumps(result, ensure_ascii=False),
                head_sha,
                1 if pushed else 0,
                str(result.get("push_error") or ""),
                now,
                dispatch["id"],
                dispatch["state"],
            ),
        )


    async def steer(self, worker_id: str, trigger_id: str, text: str) -> bool:
        node_id = self.steer_route(worker_id, trigger_id)
        if node_id is None:
            return False
        ws = self._sockets().get(node_id)
        if ws is None:
            return False
        return await self.send_steer(ws, worker_id, trigger_id, text)

    async def send_steer(
        self, ws: WebSocket, worker_id: str, trigger_id: str, text: str
    ) -> bool:
        """Send one steer frame unless the trigger is already accepted or in flight.

        Concurrent callers on the same socket await the first send's outcome instead of
        emitting a second frame. A failed send returns ``False`` without persisting a
        success fact, so a later submission can try again.
        """
        row = self._trigger_row(trigger_id)
        if row is None or str(row["state"]) != "delivering":
            return False
        if str(row["reason"]) == STEER_ACCEPTED_REASON:
            return True
        pending = self.sends.get(trigger_id)
        if pending is not None and pending[0] is ws:
            # An HTTP caller disconnecting must not cancel another caller's send.
            return await asyncio.shield(pending[1])
        future = asyncio.get_running_loop().create_future()
        entry = (ws, future)
        self.sends[trigger_id] = entry
        sent = False
        try:
            await ws.send_json(
                {
                    "t": "worker.steer",
                    "worker_id": worker_id,
                    "trigger_id": trigger_id,
                    "text": text[:4000],
                }
            )
            sent = True
        except Exception as exc:  # noqa: BLE001
            log.debug("worker.steer send failed: %s", exc)
        finally:
            future.set_result(sent)
            # A newer connection may already be retrying the same trigger.
            if not sent and self.sends.get(trigger_id) is entry:
                self.forget(trigger_id)
        if sent:
            db.record_audit(
                self._conn,
                "skein",
                "trigger.steer",
                {"trigger_id": trigger_id, "worker_id": worker_id},
            )
        return sent


    def steer_route(self, worker_id: str, trigger_id: str) -> str | None:
        dispatch = self.eligible(worker_id, trigger_id)
        if dispatch is None:
            return None
        node_id = str(dispatch["node_id"])
        node = self._conn.execute(
            "SELECT capabilities FROM nodes WHERE id = ?", (node_id,)
        ).fetchone()
        if node is not None and "steer" in json.loads(node["capabilities"] or "[]"):
            return node_id
        return None

    def forget(self, trigger_id: str) -> None:
        self.sends.pop(trigger_id, None)

    def forget_worker_steers(
        self, worker_id: str, conn: sqlite3.Connection | None = None
    ) -> None:
        conn = conn if conn is not None else self._conn
        rows = conn.execute(
            "SELECT id FROM triggers WHERE worker_id = ? AND state = 'delivering'",
            (worker_id,),
        ).fetchall()
        for row in rows:
            self.forget(str(row["id"]))


__all__ = ["STEER_ACCEPTED_REASON", "SteerFlow"]
