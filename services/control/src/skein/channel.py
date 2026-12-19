"""Node channel: a node dials in, registers, receives dispatches, reports results.

Wire rules:
- No business frame is accepted before ``node.register``.
- After registration, every worker-scoped frame must name a worker that belongs to this node.
- A dispatch is persisted before ``worker.create`` is sent; the in-memory map is gone.
- A late result cannot move a terminal ticket; ticket transitions are guarded.
- A retained worker's follow-up result may update its last completed dispatch once; replays
  are acknowledged without writing.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from dataclasses import dataclass

from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect

from skein import context, db, dispatch_lifecycle, observations, routing, scheduler, store, triggers
from skein import execution as change_execution
from skein import scope as change_scope
from skein.control_verification import ControlVerificationService
from skein.forge import PullRequestService
from skein.node_tokens import NodeTokenStore
from skein.notify import Notifier
from skein.pull_requests import PullRequestFlow
from skein.result_flow import ResultFlow
from skein.steer_flow import STEER_ACCEPTED_REASON, SteerFlow
from skein.verifier import Verifier

log = logging.getLogger("skein.channel")

_BASELINE_STATES = frozenset({"passed", "failed", "timeout", "error", "skipped"})

# Every frame below names one worker; an empty id would bypass the node/worker binding.
_WORKER_FRAMES = frozenset(
    {
        "worker.created",
        "worker.create_failed",
        "ack",
        "progress",
        "result",
        "nack",
        "steer_accepted",
        "steer_applied",
        "worker.out_of_scope",
        "worker.released",
        "worker.report",
    }
)


@dataclass(frozen=True)
class TriggerDelivery:
    """The HTTP-visible outcome of delivering one ingested trigger to its worker.

    ``direct`` means the follow-up is on its way to (or already held by) the worker.
    ``retryable`` means a live worker exists but its transport is temporarily unavailable;
    the trigger stays ``delivering`` and a later submission may deliver it.
    """

    state: str
    reason: str
    direct: bool = False
    retryable: bool = False


def _baseline_part(raw: object) -> tuple[str, str, int | None, str, int]:
    data = raw if isinstance(raw, dict) else {}
    state = str(data.get("state") or "skipped")
    if state not in _BASELINE_STATES:
        state = "error"
    exit_code = data.get("exit_code")
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        exit_code = None
    duration = data.get("duration_ms")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        duration = 0
    return (
        state,
        str(data.get("command") or "")[:500],
        exit_code,
        str(data.get("log_tail") or "")[-2000:],
        max(0, int(duration)),
    )


class ChannelHub:
    def __init__(
        self,
        conn: sqlite3.Connection,
        node_tokens: NodeTokenStore,
        repo_targets: dict[str, str] | None = None,
        pr_service: PullRequestService | None = None,
        retain_workers: bool = True,
        notifier: Notifier | None = None,
        verifier: Verifier | None = None,
        require_control_verification: bool = False,
        resume_context_items: int = 5,
    ) -> None:
        self._conn = conn
        self._node_tokens = node_tokens
        self._repos = repo_targets or {}
        self._pr = pr_service
        self._retain = retain_workers
        self._notifier = notifier
        self._verifier = verifier
        self._require_control_verification = require_control_verification
        self._resume_context_items = max(1, min(int(resume_context_items or 5), 20))
        self._sockets: dict[str, WebSocket] = {}
        self._credentials: dict[str, str] = {}
        self._control_verifier = ControlVerificationService(conn, lambda: self._verifier)
        # Kept as an alias; the service owns the in-flight set.
        self._control_inflight = self._control_verifier.inflight
        self._results = ResultFlow(
            conn, lambda: self._notifier, retain_workers, self._release_worker_rows
        )
        self._steer = SteerFlow(
            conn, lambda: self._sockets, self._results, self._control_verifier
        )
        # Kept as an alias; the steering service owns the sends map.
        self._steer_sends = self._steer.sends
        self._pull_requests = PullRequestFlow(
            conn, lambda: self._pr, lambda: self._notifier
        )
        self._pr_inflight = self._pull_requests.inflight

    # ---------------- connection ----------------

    async def serve(self, ws: WebSocket) -> None:
        await ws.accept()
        node_id: str | None = None
        registered = False
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if not registered:
                    if msg.get("t") != "node.register":
                        await ws.send_json({"t": "error", "reason": "register_required"})
                        await ws.close()
                        return
                    node_id = await self._register(msg, ws)
                    registered = node_id is not None
                    if not registered:
                        await ws.close()
                        return
                else:
                    await self._handle(msg, node_id, ws)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            for trigger_id, (socket, _) in list(self._steer_sends.items()):
                if socket is ws:
                    self._forget_steer(trigger_id)
            if node_id and self._sockets.get(node_id) is ws:
                self._sockets.pop(node_id, None)
                self._credentials.pop(node_id, None)
                scheduler.set_status(self._conn, node_id, "offline")

    async def _register(self, msg: dict, ws: WebSocket) -> str | None:
        token_node = self._node_tokens.authenticate(msg.get("token"))
        if token_node is None:
            await ws.send_json({"t": "error", "reason": "unauthorized"})
            return None
        node_id = str(msg.get("node_id") or "")
        if not node_id:
            await ws.send_json({"t": "error", "reason": "missing node_id"})
            return None
        if node_id != token_node:
            await ws.send_json({"t": "error", "reason": "token_node_mismatch"})
            return None
        if msg.get("push_branch") in (True, 1, "1", "true", "yes", "on") and (
            self._verifier is None or not self._require_control_verification
        ):
            reason = "push_requires_independent_verification"
            await ws.send_json({"t": "error", "reason": reason})
            db.record_audit(
                self._conn,
                "node",
                "node.rejected",
                {"node_id": node_id, "reason": reason, "push_branch": True},
            )
            log.warning(
                "rejected node %s: PUSH_BRANCH=1 requires independent verification",
                node_id,
            )
            return None
        existing = self._sockets.get(node_id)
        if existing is not None and existing is not ws:
            last_seen = self._conn.execute(
                "SELECT last_seen FROM nodes WHERE id = ?", (node_id,)
            ).fetchone()
            stale = last_seen is None or float(last_seen["last_seen"]) < time.time() - 60
            if not stale:
                await ws.send_json({"t": "error", "reason": "node_already_connected"})
                return None
            try:
                await existing.close()
            except Exception as exc:  # noqa: BLE001
                log.debug("closing stale node socket failed: %s", exc)
        repo_targets = [str(item) for item in (msg.get("repo_targets") or []) if item]
        capabilities = [str(item) for item in (msg.get("capabilities") or []) if item]
        scheduler.upsert_node(
            self._conn,
            node_id,
            name=str(msg.get("name") or node_id),
            host=str(msg.get("host") or ""),
            repo_targets=repo_targets,
            capabilities=capabilities,
            max_workers=int(msg.get("max_workers") or 3),
        )
        self._sockets[node_id] = ws
        self._credentials[node_id] = str(msg.get("token") or "")
        unknown, replay = await asyncio.to_thread(
            self._reconcile_workers, node_id, msg.get("workers") or []
        )
        for worker_id in unknown:
            await ws.send_json(
                {"t": "worker.release", "worker_id": worker_id, "reason": "unknown_worker"}
            )
        for worker_id, dispatch_id in replay:
            await self._send_dispatch(worker_id, dispatch_id, ws)
        db.record_audit(
            self._conn,
            "node",
            "node.register",
            {"node_id": node_id, "repo_targets": repo_targets, "capabilities": capabilities},
        )
        await ws.send_json({"t": "node.registered", "node_id": node_id})
        # A reconnect may follow a crash before the first send. Recover unaccepted
        # deliveries and resume requests from the database; the node's ACK is the only
        # success fact.
        await self._resume_steers(node_id, ws)
        await self._resume_pending_triggers(node_id, ws)
        return node_id

    def _reconcile_workers(
        self, node_id: str, reported: list
    ) -> tuple[list[str], list[tuple[str, str]]]:
        unknown: list[str] = []
        replay: list[tuple[str, str]] = []
        seen = {
            str(item.get("worker_id"))
            for item in reported
            if isinstance(item, dict) and item.get("worker_id")
        }
        rows = self._conn.execute(
            "SELECT id, state FROM workers WHERE node_id = ? AND state != 'released'",
            (node_id,),
        ).fetchall()
        for row in rows:
            if str(row["id"]) not in seen:
                self._orphan_worker(str(row["id"]), "node_reconnected_without_worker")
        for item in reported:
            if not isinstance(item, dict):
                continue
            worker_id = str(item.get("worker_id") or "")
            if not worker_id:
                continue
            row = self._conn.execute(
                "SELECT id, state FROM workers WHERE id = ? AND node_id = ?",
                (worker_id, node_id),
            ).fetchone()
            if row is None or str(row["state"]) == "released":
                # A released worker stays released; tell the node to drop it too.
                unknown.append(worker_id)
                continue
            state = "busy" if item.get("busy") else "idle"
            session_id = str(item.get("session_id") or "")
            self._conn.execute(
                "UPDATE workers SET state = ?, agent_session_id = COALESCE(NULLIF(?, ''),"
                " agent_session_id), last_seen = ?, updated_at = ? WHERE id = ?",
                (state, session_id, time.time(), time.time(), worker_id),
            )
            if not item.get("busy"):
                dispatch = self._conn.execute(
                    "SELECT id FROM dispatches WHERE worker_id = ?"
                    " AND state IN ('pending', 'created', 'dispatched')"
                    " ORDER BY updated_at DESC LIMIT 1",
                    (worker_id,),
                ).fetchone()
                if dispatch is not None:
                    replay.append((worker_id, str(dispatch["id"])))
        self._conn.execute(
            "UPDATE nodes SET last_seen = ?, status = 'online' WHERE id = ?",
            (time.time(), node_id),
        )
        return unknown, replay

    # ---------------- frames ----------------

    async def _handle(self, msg: dict, node_id: str, ws: WebSocket) -> None:
        if self._node_tokens.authenticate(self._credentials.get(node_id)) is None:
            await ws.send_json({"t": "error", "reason": "node_token_revoked"})
            await ws.close()
            return
        kind = msg.get("t")
        if kind == "node.heartbeat":
            scheduler.touch(self._conn, node_id)
            return
        worker_id = str(msg.get("worker_id") or "")
        if kind in _WORKER_FRAMES and not worker_id:
            db.record_audit(
                self._conn,
                "node",
                "channel.reject",
                {"node_id": node_id, "t": kind, "reason": "missing_worker_id"},
            )
            return
        worker = self._worker(node_id, worker_id) if worker_id else None
        if worker_id and worker is None:
            db.record_audit(
                self._conn,
                "node",
                "channel.reject",
                {"node_id": node_id, "t": kind, "worker_id": worker_id},
            )
            if kind == "result":
                await ws.send_json(
                    {
                        "t": "result.ack",
                        "worker_id": worker_id,
                        "dispatch_id": str(msg.get("dispatch_id") or ""),
                    }
                )
            elif kind == "steer_applied":
                await ws.send_json(
                    {
                        "t": "steer.ack",
                        "worker_id": worker_id,
                        "trigger_id": str(msg.get("trigger_id") or ""),
                    }
                )
            return
        if kind == "worker.created":
            await self._on_worker_created(msg, node_id, worker, ws)
        elif kind == "worker.create_failed":
            self._on_worker_create_failed(msg, worker)
        elif kind == "ack":
            self._on_ack(msg, worker)
        elif kind == "progress":
            self._on_progress(msg, worker)
        elif kind == "result":
            await self._on_result(msg, worker)
        elif kind == "nack":
            self._on_nack(msg, worker)
        elif kind in ("steer_accepted", "steer_applied"):
            await self._on_steer(msg, kind)
        elif kind == "baseline":
            self._on_baseline(msg, node_id)
        elif kind == "worker.out_of_scope":
            self._on_out_of_scope(msg, worker)
        elif kind == "worker.released":
            self._on_released(msg, worker)
        elif kind == "worker.report":
            self._on_report(msg, worker)
        else:
            log.debug("unknown node frame t=%s node=%s", kind, node_id)

    def _worker(self, node_id: str, worker_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM workers WHERE id = ? AND node_id = ?",
            (worker_id, node_id),
        ).fetchone()

    def _on_baseline(self, msg: dict, node_id: str) -> None:
        """Store one repository baseline report from a node that serves the target."""
        target = str(msg.get("repo_target") or "").strip()[:64]
        node = self._conn.execute(
            "SELECT repo_targets FROM nodes WHERE id = ?", (node_id,)
        ).fetchone()
        targets = set(db.json_list(node["repo_targets"])) if node is not None else set()
        if not target or target not in targets:
            db.record_audit(
                self._conn,
                "node",
                "channel.reject",
                {"node_id": node_id, "t": "baseline", "repo_target": target},
            )
            return
        base_commit = str(msg.get("base_commit") or "")
        if re.fullmatch(r"[0-9a-fA-F]{4,64}", base_commit) is None:
            base_commit = ""
        v_state, v_command, v_exit, v_log, v_ms = _baseline_part(msg.get("verify"))
        f_state, f_command, f_exit, f_log, f_ms = _baseline_part(msg.get("full"))
        now = time.time()
        self._conn.execute(
            "INSERT INTO repo_baselines"
            " (repo_target, node_id, base_commit, verify_state, verify_command,"
            "  verify_exit_code, verify_log_tail, verify_duration_ms, full_state,"
            "  full_command, full_exit_code, full_log_tail, full_duration_ms, probed_at,"
            "  created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(repo_target) DO UPDATE SET"
            "  node_id = excluded.node_id, base_commit = excluded.base_commit,"
            "  verify_state = excluded.verify_state,"
            "  verify_command = excluded.verify_command,"
            "  verify_exit_code = excluded.verify_exit_code,"
            "  verify_log_tail = excluded.verify_log_tail,"
            "  verify_duration_ms = excluded.verify_duration_ms,"
            "  full_state = excluded.full_state, full_command = excluded.full_command,"
            "  full_exit_code = excluded.full_exit_code,"
            "  full_log_tail = excluded.full_log_tail,"
            "  full_duration_ms = excluded.full_duration_ms,"
            "  probed_at = excluded.probed_at, updated_at = excluded.updated_at",
            (
                target,
                node_id,
                base_commit,
                v_state,
                v_command,
                v_exit,
                v_log,
                v_ms,
                f_state,
                f_command,
                f_exit,
                f_log,
                f_ms,
                now,
                now,
                now,
            ),
        )
        db.record_audit(
            self._conn,
            "node",
            "baseline.report",
            {
                "repo_target": target,
                "node_id": node_id,
                "base_commit": base_commit,
                "verify_state": v_state,
                "full_state": f_state,
            },
        )

    async def request_baseline_probe(self, repo_target: str) -> dict:
        """Ask one connected node that advertises the capability to re-probe a target."""
        target = (repo_target or "").strip()
        if not target or len(target) > 64:
            return {"ok": False, "reason": "repo_target_required"}
        node_id = ""
        for row in scheduler.online(self._conn):
            if "baseline" not in db.json_list(row["capabilities"]):
                continue
            targets = db.json_list(row["repo_targets"])
            if targets and "*" not in targets and target not in targets:
                continue
            if str(row["id"]) in self._sockets:
                node_id = str(row["id"])
                break
        if not node_id:
            return {"ok": False, "reason": "no_node", "repo_target": target}
        try:
            await self._sockets[node_id].send_json(
                {"t": "baseline.probe", "repo_target": target}
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": "send_failed", "detail": str(exc)}
        return {"ok": True, "node_id": node_id, "repo_target": target}

    # ---------------- dispatch ----------------

    async def dispatch_ticket(self, ticket_id: str, repo_target: str | None = None) -> dict:
        ticket = store.ticket_ref(self._conn, ticket_id)
        if ticket is None:
            return {"ok": False, "reason": "ticket_not_found", "ticket_id": ticket_id}
        active = self.active_dispatch(str(ticket["id"]))
        if active is not None:
            return {
                "ok": False,
                "reason": "already_dispatched",
                "dispatch_id": active["id"],
                "state": active["state"],
            }
        if str(ticket["status"]) != "staged":
            return {"ok": False, "reason": "not_staged", "status": ticket["status"]}
        # The target is checked after the ticket itself: a missing parameter must not
        # hide that the ticket is unknown, already being worked on or past staging.
        target = (repo_target or "").strip()
        if not target:
            return {
                "ok": False,
                "reason": "repo_target_required",
                "repo_targets": self.available_repo_targets(),
            }
        required = (
            change_execution.load(ticket["execution"]).get("required_capabilities") or []
        )
        node_id = scheduler.pick_node(
            self._conn, target, required_capabilities=required
        )
        if node_id is None:
            if scheduler.missing_capabilities(self._conn, target, required):
                return {
                    "ok": False,
                    "reason": "no_capable_node",
                    "repo_target": target,
                    "required_capabilities": required,
                }
            return {"ok": False, "reason": "no_node", "repo_target": target}
        ws = self._sockets.get(node_id)
        if ws is None:
            return {"ok": False, "reason": "node_not_connected", "repo_target": target}

        worker_id = "w-" + db.new_id()[:8]
        dispatch_id = "d-" + db.new_id()[:8]
        now = time.time()
        with db.write_transaction(self._conn) as tx:
            if not store.transition_ticket(tx, str(ticket["id"]), ("staged",), "assigned"):
                return {"ok": False, "reason": "not_staged"}
            tx.execute(
                "INSERT INTO workers"
                " (id, node_id, repo_target, ticket_id, thread_id, state, last_seen,"
                "  created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 'creating', ?, ?, ?)",
                (worker_id, node_id, target, ticket["id"], ticket["thread_id"], now, now, now),
            )
            tx.execute(
                "INSERT INTO dispatches"
                " (id, ticket_id, node_id, worker_id, repo_target, state, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
                (dispatch_id, ticket["id"], node_id, worker_id, target, now, now),
            )
            db.record_audit(
                tx,
                "dispatch",
                "dispatch.open",
                {
                    "ticket_id": ticket["id"],
                    "dispatch_id": dispatch_id,
                    "worker_id": worker_id,
                    "node_id": node_id,
                    "repo_target": target,
                },
            )

        try:
            await ws.send_json(
                {
                    "t": "worker.create",
                    "worker_id": worker_id,
                    "dispatch_id": dispatch_id,
                    "repo_target": target,
                    "repo": self._repos.get(target, ""),
                }
            )
        except Exception as exc:  # noqa: BLE001
            self._fail_dispatch(dispatch_id, f"send failed: {exc}")
            return {"ok": False, "reason": "send_failed", "detail": str(exc)}
        return {
            "ok": True,
            "dispatch_id": dispatch_id,
            "worker_id": worker_id,
            "node_id": node_id,
        }

    async def resume_ticket(
        self,
        ticket_id: str,
        repo_target: str | None = None,
        *,
        trigger_id: str = "",
    ) -> dict:
        """Start a new worker from the ticket's current candidate.

        This is the durable "change your mind" path: the previous worker is gone, but the
        ticket still owns a ready candidate. The new worker checks out that exact head
        before it runs, so a follow-up never silently starts from the repository's default
        HEAD. A pushed candidate with a branch is available to any node (the new node
        fetches it); an unpushed one exists only on the node that built it, and anywhere
        else the resume is refused with ``candidate_unavailable``.
        """
        ticket = store.ticket_ref(self._conn, ticket_id)
        if ticket is None:
            return {"ok": False, "reason": "ticket_not_found", "ticket_id": ticket_id}
        if str(ticket["status"]) not in ("review", "revising"):
            return {"ok": False, "reason": "not_reviewable", "status": ticket["status"]}
        active = self.active_dispatch(str(ticket["id"]))
        if active is not None:
            return {
                "ok": False,
                "reason": "already_dispatched",
                "dispatch_id": active["id"],
                "state": active["state"],
            }
        candidate = store.current_candidate(self._conn, str(ticket["id"]))
        if candidate is None or not str(candidate["head_sha"] or ""):
            return {"ok": False, "reason": "no_candidate"}
        target = (repo_target or str(candidate["repo_target"] or "")).strip()
        if not target:
            return {
                "ok": False,
                "reason": "repo_target_required",
                "repo_targets": self.available_repo_targets(),
            }
        candidate_dispatch = self._conn.execute(
            "SELECT node_id, pushed FROM dispatches WHERE id = ?",
            (str(candidate["dispatch_id"]),),
        ).fetchone()
        pushed = bool(candidate_dispatch and int(candidate_dispatch["pushed"] or 0))
        has_branch = bool(str(candidate["branch"] or "").strip())
        original_node = str(candidate_dispatch["node_id"]) if candidate_dispatch else ""
        # Candidate availability: a head that reached the origin is fetchable by any
        # node; one that never left its worker's machine cannot cross nodes.
        only_node = "" if (pushed and has_branch) else original_node
        required = (
            change_execution.load(ticket["execution"]).get("required_capabilities") or []
        )
        node_id = scheduler.pick_node(
            self._conn,
            target,
            only_node=only_node,
            required_capabilities=required,
        )
        if node_id is None:
            if scheduler.missing_capabilities(
                self._conn, target, required, only_node=only_node
            ):
                return {
                    "ok": False,
                    "reason": "no_capable_node",
                    "repo_target": target,
                    "required_capabilities": required,
                }
            if only_node:
                return {
                    "ok": False,
                    "reason": "candidate_unavailable",
                    "node_id": only_node,
                    "pushed": pushed,
                }
            return {"ok": False, "reason": "no_node", "repo_target": target}
        ws = self._sockets.get(node_id)
        if ws is None:
            return {"ok": False, "reason": "node_not_connected", "repo_target": target}

        worker_id = "w-" + db.new_id()[:8]
        dispatch_id = "d-" + db.new_id()[:8]
        now = time.time()
        resume = {
            "head_sha": str(candidate["head_sha"]),
            "branch": str(candidate["branch"] or ""),
        }
        # The latest authorization decisions travel with the resume: ids for the
        # ledger join, human-readable context lines for display and prompt hints.
        decisions = store.decisions_for_work(
            self._conn, "ticket", str(ticket["id"]), limit=self._resume_context_items
        )
        resume["decision_ids"] = [str(row["id"]) for row in decisions]
        resume["context"] = [
            f"{row['decision']} at head {str(row['head_sha'])[:10] or '-'}"
            f" by {row['actor'] or row['actor_kind']}"
            for row in decisions
        ][: self._resume_context_items]
        latest_decision_id = str(decisions[0]["id"]) if decisions else ""
        resume_context = {
            "lines": resume["context"],
            "decision_ids": resume["decision_ids"],
        }
        with db.write_transaction(self._conn) as tx:
            if not store.transition_ticket(
                tx, str(ticket["id"]), ("review", "revising"), "revising"
            ):
                return {"ok": False, "reason": "not_reviewable"}
            # A resume replaces the ticket's writer: detach the previous worker from the
            # ticket's active write binding before the replacement exists, so activating
            # the replacement cannot violate the single-writer invariant.
            previous_workers = store.active_writer_ids(tx, str(ticket["id"]))
            store.release_writer(tx, ticket_id=str(ticket["id"]))
            tx.execute(
                "INSERT INTO workers"
                " (id, node_id, repo_target, ticket_id, thread_id, state, last_seen,"
                "  created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 'creating', ?, ?, ?)",
                (worker_id, node_id, target, ticket["id"], ticket["thread_id"], now, now, now),
            )
            tx.execute(
                "INSERT INTO dispatches"
                " (id, ticket_id, node_id, worker_id, repo_target, state, resume_head_sha,"
                "  resume_branch, resume_decision_id, resume_trigger_id, resume_context,"
                "  created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?)",
                (
                    dispatch_id,
                    ticket["id"],
                    node_id,
                    worker_id,
                    target,
                    resume["head_sha"],
                    resume["branch"],
                    latest_decision_id,
                    trigger_id,
                    json.dumps(resume_context, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            db.record_audit(
                tx,
                "dispatch",
                "dispatch.resume",
                {
                    "ticket_id": ticket["id"],
                    "dispatch_id": dispatch_id,
                    "worker_id": worker_id,
                    "node_id": node_id,
                    "repo_target": target,
                    "candidate_id": candidate["id"],
                    "resume_head_sha": resume["head_sha"],
                    "resume_decision_id": latest_decision_id,
                },
            )

        # Tell each displaced worker's node to drop its worktree. The rows are already
        # released; without the frame a retained worker would keep its branch checked out
        # and the replacement (same fix/<code>) could not create it.
        for previous in previous_workers:
            await self.release_worker(previous, "resume")

        try:
            await ws.send_json(
                {
                    "t": "worker.create",
                    "worker_id": worker_id,
                    "dispatch_id": dispatch_id,
                    "repo_target": target,
                    "repo": self._repos.get(target, ""),
                    "resume": resume,
                }
            )
        except Exception as exc:  # noqa: BLE001
            self._fail_dispatch(dispatch_id, f"send failed: {exc}")
            return {"ok": False, "reason": "send_failed", "detail": str(exc)}
        return {
            "ok": True,
            "dispatch_id": dispatch_id,
            "worker_id": worker_id,
            "node_id": node_id,
            "candidate_id": candidate["id"],
        }

    async def _on_worker_created(
        self, msg: dict, node_id: str, worker: sqlite3.Row, ws: WebSocket
    ) -> None:
        dispatch_id = str(msg.get("dispatch_id") or "")
        dispatch = self._dispatch(dispatch_id) if dispatch_id else self._latest_dispatch(
            str(worker["id"])
        )
        if dispatch is None:
            return
        if str(dispatch["state"]) in scheduler.FINAL_STATES:
            db.record_audit(
                self._conn,
                "node",
                "worker.created_after_final",
                {"dispatch_id": dispatch["id"], "worker_id": worker["id"]},
            )
            return
        session_id = str(msg.get("session_id") or "")
        now = time.time()
        with db.write_transaction(self._conn) as conn:
            conn.execute(
                "UPDATE workers SET agent_session_id = ?, state = 'busy', last_seen = ?,"
                " updated_at = ? WHERE id = ?",
                (session_id, now, now, worker["id"]),
            )
            conn.execute(
                "UPDATE dispatches SET state = 'created', session_id = ?, updated_at = ?"
                " WHERE id = ?",
                (session_id, now, dispatch["id"]),
            )
            ticket = conn.execute(
                "SELECT * FROM tickets WHERE id = ?", (dispatch["ticket_id"],)
            ).fetchone()
            if ticket is None:
                return
            # One active writer per Thread and per Ticket: the ticket owns its Thread's
            # write binding and the live worker is attached to that same row.
            store._bind_thread_rows(
                conn,
                str(ticket["thread_id"]),
                "ticket",
                str(ticket["id"]),
                actor="skein",
                demote_conflicts=True,
            )
            store.claim_writer(
                conn,
                thread_id=str(ticket["thread_id"]),
                ticket_id=str(ticket["id"]),
                worker_id=str(worker["id"]),
            )
        await self._send_dispatch(str(worker["id"]), str(dispatch["id"]), ws)

    async def _send_dispatch(
        self, worker_id: str, dispatch_id: str, ws: WebSocket
    ) -> None:
        dispatch = self._dispatch(dispatch_id)
        if dispatch is None:
            return
        ticket = self._conn.execute(
            "SELECT * FROM tickets WHERE id = ?", (dispatch["ticket_id"],)
        ).fetchone()
        if ticket is None:
            return
        resume = {}
        if str(dispatch["resume_head_sha"] or ""):
            resume = {
                "head_sha": str(dispatch["resume_head_sha"]),
                "branch": str(dispatch["resume_branch"] or ""),
            }
        baseline_row = self._conn.execute(
            "SELECT base_sha FROM candidates WHERE ticket_id = ?"
            " ORDER BY created_at ASC, rowid ASC LIMIT 1",
            (str(ticket["id"]),),
        ).fetchone()
        baseline = str(baseline_row["base_sha"] or "") if baseline_row is not None else ""
        bundle = context.build_ticket_context(
            self._conn, str(ticket["id"]), max_items=24, max_chars=6000
        )
        company_lines = [
            f"[{item['kind']}] {item['text']}"
            for item in (bundle or {}).get("slices", [])
            if item.get("kind") in ("memory", "report", "decision", "routing")
        ]
        company_context = "\n".join(company_lines)[:2400]
        await ws.send_json(
            {
                "t": "dispatch",
                "worker_id": worker_id,
                "dispatch_id": dispatch["id"],
                "ticket": {
                    "id": ticket["id"],
                    "code": ticket["code"],
                    "title": ticket["title"],
                    "summary": ticket["summary"] or "",
                    "source": ticket["source"] or "",
                    "thread_id": ticket["thread_id"],
                    "repo_target": dispatch["repo_target"],
                    "reproduction": ticket["reproduction"] or "",
                    "baseline": baseline,
                    "scope": change_scope.load(ticket["scope"]),
                    "execution": change_execution.load(ticket["execution"]),
                    "acceptance": [
                        item for item in db.json_list(ticket["acceptance"]) if str(item).strip()
                    ],
                    "observations": observations.list_observations(
                        self._conn, str(ticket["id"]), limit=5
                    ),
                    "company_context": company_context,
                    "resume": resume,
                },
            }
        )
        scheduler.update_dispatch(self._conn, str(dispatch["id"]), state="dispatched")

    def _on_ack(self, msg: dict, worker: sqlite3.Row) -> None:
        dispatch = self._latest_dispatch(str(worker["id"]))
        if dispatch is None or str(dispatch["state"]) in scheduler.FINAL_STATES:
            return
        scheduler.update_dispatch(self._conn, str(dispatch["id"]), state="dispatched", keep_final=True)
        store.transition_ticket(
            self._conn, str(dispatch["ticket_id"]), ("assigned",), "running"
        )
        self._conn.execute(
            "UPDATE workers SET state = 'busy', updated_at = ? WHERE id = ?",
            (time.time(), worker["id"]),
        )

    def _on_progress(self, msg: dict, worker: sqlite3.Row) -> None:
        dispatch = self._latest_dispatch(str(worker["id"]))
        if dispatch is None:
            return
        progress = {
            "step": str(msg.get("step") or ""),
            "message": str(msg.get("message") or ""),
            "pct": int(msg.get("pct") or 0),
            "at": time.time(),
        }
        self._conn.execute(
            "UPDATE dispatches SET progress = ?, updated_at = ? WHERE id = ?"
            " AND state NOT IN ('done', 'failed', 'cancelled')",
            (json.dumps(progress, ensure_ascii=False), time.time(), dispatch["id"]),
        )
        store.transition_ticket(
            self._conn, str(dispatch["ticket_id"]), ("assigned",), "running"
        )
        self._conn.execute(
            "UPDATE workers SET state = 'busy', last_seen = ?, updated_at = ? WHERE id = ?",
            (time.time(), time.time(), worker["id"]),
        )

    async def _on_result(self, msg: dict, worker: sqlite3.Row) -> None:
        result = msg.get("result") if isinstance(msg.get("result"), dict) else {}
        claimed_id = str(msg.get("dispatch_id") or "")
        if claimed_id:
            prior = self._conn.execute(
                "SELECT * FROM dispatches WHERE id = ?", (claimed_id,)
            ).fetchone()
        else:
            prior = self._latest_dispatch(str(worker["id"]))
        replayed = prior is not None and str(prior["state"]) in scheduler.FINAL_STATES
        dispatch, moved = self._commit_result(worker, result, claimed_id)
        if moved:
            if dispatch is not None:
                self._notify_candidate(
                    store.current_candidate(self._conn, str(dispatch["ticket_id"])),
                    verification=str(
                        (result.get("verification") or {}).get("state") or ""
                    ),
                )
            await self._open_pr(dispatch, result)
        elif dispatch is not None and replayed:
            # A crash after the receipt transaction but before the forge call leaves a
            # done, pushed dispatch without a PR. A replayed result must finish that
            # external step instead of only acknowledging the frame. A result that was
            # ignored because the ticket left ``assigned``/``running`` is not a replay
            # and must not open a PR for work the control plane already discarded.
            fresh = self._conn.execute(
                "SELECT * FROM dispatches WHERE id = ?", (dispatch["id"],)
            ).fetchone()
            if fresh is not None and self._pr_pending(fresh):
                await self._open_pr(fresh, self._stored_result(fresh))
        # ACK the frame's own outbox key. Older nodes omitted the dispatch ID.
        ack_id = claimed_id or (str(dispatch["id"]) if dispatch is not None else "")
        if ack_id:
            await self._ack_worker(str(worker["id"]), "result.ack", dispatch_id=ack_id)
        if not self._retain and dispatch is not None:
            # Retention off: the worker is done once its receipt is durable, so the node
            # must drop the worktree too. Without this the ticket's branch stays checked
            # out in a stale worktree and a later resume of the same ticket cannot
            # create that branch again.
            await self.release_worker(str(worker["id"]), "result")
        # Schedule after the receipt is durable and acknowledged: a crash before this line
        # leaves no pending row, and startup recovery can schedule the missing check.
        if dispatch is not None:
            self._schedule_control_verification(
                str(dispatch["id"]), str(dispatch["ticket_id"])
            )

    def _commit_result(
        self, worker: sqlite3.Row, result: dict, claimed_id: str
    ) -> tuple[sqlite3.Row | None, bool]:
        return self._results.commit_result(worker, result, claimed_id)

    def _settle_worker(
        self,
        conn: sqlite3.Connection,
        worker: sqlite3.Row,
        result: dict,
        now: float,
        *,
        released_reason: str,
        keep_branch: bool,
    ) -> None:
        self._results.settle_worker(
            conn, worker, result, now,
            released_reason=released_reason, keep_branch=keep_branch,
        )

    @staticmethod
    def _stored_result(dispatch: sqlite3.Row) -> dict:
        return db.json_object(dispatch["result"])

    def _has_candidate(self, conn: sqlite3.Connection, dispatch: sqlite3.Row) -> bool:
        return self._results.has_candidate(conn, dispatch)

    def _record_candidate(
        self, conn: sqlite3.Connection, dispatch: sqlite3.Row, result: dict
    ) -> sqlite3.Row | None:
        return self._results.record_candidate(conn, dispatch, result)

    def _notify_candidate(
        self, candidate: sqlite3.Row | None, verification: str = ""
    ) -> None:
        self._results.notify_candidate(candidate, verification)

    def _pr_pending(self, dispatch: sqlite3.Row) -> bool:
        return self._pull_requests.pending(dispatch)

    async def recover_pending_prs(self, limit: int = 50) -> int:
        return await self._pull_requests.recover_pending(limit)

    async def _open_pr(self, dispatch: sqlite3.Row, result: dict) -> None:
        await self._pull_requests.open_pr(dispatch, result)

    def _record_pr_failure(
        self, current: sqlite3.Row, dispatch_id: str, error: str, now: float
    ) -> None:
        self._pull_requests.record_failure(current, dispatch_id, error, now)

    def _record_verification(
        self, dispatch: sqlite3.Row, result: dict, conn: sqlite3.Connection | None = None
    ) -> None:
        self._results.record_verification(dispatch, result, conn=conn)

    def _schedule_control_verification(self, dispatch_id: str, ticket_id: str) -> None:
        self._control_verifier.schedule(dispatch_id, ticket_id)

    def _run_control_verification(
        self,
        verification_id: str,
        key: tuple[str, str],
        ticket_id: str,
        repo_target: str,
        head_sha: str,
        node_state: str,
        command: str = "",
    ) -> None:
        self._control_verifier.run(
            verification_id,
            key,
            ticket_id,
            repo_target,
            head_sha,
            node_state,
            command,
        )

    def recover_control_verifications(
        self, *, stale_after_s: float = 0.0, retry_errors: bool = False
    ) -> int:
        return self._control_verifier.recover(
            stale_after_s=stale_after_s, retry_errors=retry_errors
        )

    def _on_nack(self, msg: dict, worker: sqlite3.Row) -> None:
        dispatch = self._latest_dispatch(str(worker["id"]))
        if dispatch is None:
            return
        reason = str(msg.get("reason") or "nack")
        if not self._fail_dispatch(str(dispatch["id"]), reason):
            return
        self._conn.execute(
            "UPDATE workers SET state = 'idle', updated_at = ?"
            " WHERE id = ? AND state != 'released'",
            (time.time(), worker["id"]),
        )

    RESUME_ATTEMPT_CAP = 5
    RESUME_FAILURE_REASONS = frozenset(
        {"resume_sha_unavailable", "resume_checkout_failed"}
    )

    def _on_worker_create_failed(self, msg: dict, worker: sqlite3.Row | None) -> None:
        worker_id = str(msg.get("worker_id") or "")
        dispatch = self._latest_dispatch(worker_id)
        if dispatch is None:
            return
        reason = str(msg.get("reason") or "worker create failed")
        is_resume = bool(str(dispatch["resume_head_sha"] or "")) and (
            reason in self.RESUME_FAILURE_REASONS
        )
        if is_resume:
            # The candidate head could not be materialized on that node. The trigger
            # goes back to resume (a later delivery may land on a node that has the
            # objects); after the cap the ticket returns to review for a person.
            self._retry_failed_resume(dispatch, worker_id, reason)
            return
        self._fail_dispatch(str(dispatch["id"]), reason)

    def _retry_failed_resume(
        self, dispatch: sqlite3.Row, worker_id: str, reason: str
    ) -> None:
        dispatch_id = str(dispatch["id"])
        ticket_id = str(dispatch["ticket_id"])
        trigger_id = str(dispatch["resume_trigger_id"] or "")
        now = time.time()
        with db.write_transaction(self._conn) as tx:
            attempts = int(
                tx.execute(
                    "SELECT resume_attempts FROM triggers WHERE id = ?", (trigger_id,)
                ).fetchone()[0]
                if trigger_id
                else 0
            )
            attempts += 1
            exhausted = attempts >= self.RESUME_ATTEMPT_CAP
            tx.execute(
                "UPDATE dispatches SET state = 'failed', detail = ?, updated_at = ?"
                " WHERE id = ? AND state NOT IN ('done', 'failed', 'cancelled')",
                (f"{reason} (attempt {attempts})", now, dispatch_id),
            )
            tx.execute(
                "UPDATE workers SET state = 'released', updated_at = ?"
                " WHERE id = ? AND state = 'creating'",
                (now, worker_id),
            )
            if trigger_id:
                tx.execute(
                    "UPDATE triggers SET resume_attempts = ?, updated_at = ? WHERE id = ?",
                    (attempts, now, trigger_id),
                )
            if exhausted:
                if trigger_id:
                    tx.execute(
                        "UPDATE triggers SET state = 'routed', reason = ?, updated_at = ?"
                        " WHERE id = ? AND state = 'resume'",
                        ("resume_unavailable", now, trigger_id),
                    )
                # The ticket goes back to the state a person can act on.
                store.transition_ticket(
                    tx, ticket_id, ("revising",), "review"
                )
            else:
                if trigger_id:
                    tx.execute(
                        "UPDATE triggers SET state = 'resume', reason = ?, updated_at = ?"
                        " WHERE id = ?",
                        (reason, now, trigger_id),
                    )
                store.transition_ticket(
                    tx, ticket_id, ("revising",), "review"
                )
            db.record_audit(
                tx,
                "node",
                "dispatch.resume_failed",
                {
                    "dispatch_id": dispatch_id,
                    "ticket_id": ticket_id,
                    "worker_id": worker_id,
                    "trigger_id": trigger_id,
                    "reason": reason,
                    "attempts": attempts,
                    "exhausted": exhausted,
                },
            )

    async def _on_steer(self, msg: dict, kind: str) -> None:
        trigger_id = str(msg.get("trigger_id") or "")
        worker_id = str(msg.get("worker_id") or "")
        if not trigger_id:
            return
        if kind == "steer_accepted":
            self._mark_steer_accepted(worker_id, trigger_id)
            return
        result = msg.get("result") if isinstance(msg.get("result"), dict) else {}
        outcome, dispatch = self._apply_steer(worker_id, trigger_id, result)
        trigger = self._trigger(trigger_id)
        if trigger is not None and str(trigger["worker_id"] or "") == worker_id:
            self._forget_steer(trigger_id)
        if outcome == "applied" and not dispatch["pr_url"]:
            await self._open_pr(dispatch, result)
        await self._ack_worker(worker_id, "steer.ack", trigger_id=trigger_id)

    def _mark_steer_accepted(self, worker_id: str, trigger_id: str) -> None:
        self._steer.mark_accepted(worker_id, trigger_id)

    def _apply_steer(
        self, worker_id: str, trigger_id: str, result: dict
    ) -> tuple[str, sqlite3.Row | None]:
        return self._steer.apply(worker_id, trigger_id, result)

    def _eligible_steer_dispatch(
        self, worker_id: str, trigger_id: str, *, conn: sqlite3.Connection | None = None
    ) -> sqlite3.Row | None:
        return self._steer.eligible(worker_id, trigger_id, conn=conn)

    def _return_steer(
        self,
        trigger_id: str,
        worker_id: str,
        reason: str,
        now: float,
        detail: dict | None = None,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> bool:
        return self._steer.return_steer(
            trigger_id, worker_id, reason, now, detail, conn=conn
        )

    def _update_dispatch_result(
        self,
        dispatch: sqlite3.Row,
        result: dict,
        now: float,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        self._steer.update_dispatch_result(dispatch, result, now, conn=conn)

    def _on_out_of_scope(self, msg: dict, worker: sqlite3.Row | None) -> None:
        trigger_id = str(msg.get("trigger_id") or "")
        if worker is None or not trigger_id:
            return
        changed = self._conn.execute(
            "UPDATE triggers SET state = 'routed', reason = ?, updated_at = ?"
            " WHERE id = ? AND state = 'delivering' AND worker_id = ?",
            ("worker_out_of_scope", time.time(), trigger_id, worker["id"]),
        ).rowcount
        if changed == 1:
            self._forget_steer(trigger_id)
            db.record_audit(
                self._conn,
                "node",
                "trigger.out_of_scope",
                {"trigger_id": trigger_id, "worker_id": worker["id"]},
            )

    def _on_report(self, msg: dict, worker: sqlite3.Row | None) -> None:
        if worker is None:
            return
        ticket_id = str(worker["ticket_id"] or "")
        reported_ticket = str(msg.get("ticket_id") or "")
        if reported_ticket and ticket_id and reported_ticket != ticket_id:
            db.record_audit(
                self._conn,
                "node",
                "channel.reject",
                {"t": "worker.report", "worker_id": worker["id"], "ticket_id": reported_ticket},
            )
            return
        dispatch_id = str(msg.get("dispatch_id") or "")
        recorded = routing.record_worker_report(
            self._conn,
            ticket_id=ticket_id,
            worker_id=str(worker["id"]),
            dispatch_id=dispatch_id,
            report=msg.get("report"),
        )
        if recorded is None:
            return
        args = recorded["decision"].get("args") or {}
        db.record_audit(
            self._conn,
            "node",
            "worker.report",
            {
                "worker_id": worker["id"],
                "ticket_id": ticket_id,
                "dispatch_id": dispatch_id,
                "kind": args.get("kind") if isinstance(args, dict) else "",
                "needs_decision": bool(args.get("needs_decision")) if isinstance(args, dict) else False,
            },
        )

    def _on_released(self, msg: dict, worker: sqlite3.Row | None) -> None:
        if worker is None:
            return
        self._release_worker_rows(str(worker["id"]), "released")

    # ---------------- steering and release ----------------

    async def deliver(self, trigger_id: str) -> TriggerDelivery:
        """Route one ingested trigger to its worker, idempotently.

        Both HTTP submission routes call this instead of re-implementing the direct-through
        decision. The trigger row is the durable record: an accepted delivery is never sent
        again, a transport failure leaves the row ``delivering`` for a later retry, and a
        worker that can no longer take steering falls back to a ticket follow-up.
        """
        row = self._trigger(trigger_id)
        if row is None:
            return TriggerDelivery("", "")
        state, reason = str(row["state"]), str(row["reason"])
        if state == "resume":
            return await self._deliver_resume(row)
        if state != "delivering":
            return TriggerDelivery(state, reason)
        if reason == STEER_ACCEPTED_REASON:
            self._forget_steer(trigger_id)
            return TriggerDelivery(state, reason, direct=True)
        worker_id = str(row["worker_id"] or "")
        node_id = self._steer_route(worker_id, trigger_id)
        if node_id is None:
            triggers.fallback_followup(self._conn, trigger_id, str(row["text"]))
            fresh = self._read_delivery(trigger_id)
            if fresh.state == "resume":
                resume_row = self._trigger(trigger_id)
                if resume_row is not None:
                    return await self._deliver_resume(resume_row)
            return fresh
        ws = self._sockets.get(node_id)
        if ws is None:
            return TriggerDelivery(state, reason, retryable=True)
        if await self._send_steer(ws, worker_id, trigger_id, str(row["text"])):
            return self._read_delivery(trigger_id, direct=True)
        fresh = self._read_delivery(trigger_id)
        if fresh.state != "delivering" or fresh.direct:
            return fresh
        if self._steer_route(worker_id, trigger_id) is None:
            triggers.fallback_followup(self._conn, trigger_id, str(row["text"]))
            fresh = self._read_delivery(trigger_id)
            if fresh.state == "resume":
                resume_row = self._trigger(trigger_id)
                if resume_row is not None:
                    return await self._deliver_resume(resume_row)
            return fresh
        return TriggerDelivery(fresh.state, fresh.reason, retryable=True)

    async def _deliver_resume(self, row: sqlite3.Row) -> TriggerDelivery:
        ticket_id = str(row["ticket_id"] or "")
        if not ticket_id:
            return TriggerDelivery("routed", "resume_ticket_missing")
        result = await self.resume_ticket(ticket_id, trigger_id=str(row["id"]))
        now = time.time()
        if result.get("ok"):
            self._conn.execute(
                "UPDATE triggers SET state = 'routed', reason = 'resume_dispatched',"
                " worker_id = ?, updated_at = ? WHERE id = ? AND state = 'resume'",
                (result.get("worker_id") or None, now, row["id"]),
            )
            db.record_audit(
                self._conn,
                "skein",
                "trigger.resume_dispatched",
                {
                    "trigger_id": row["id"],
                    "ticket_id": ticket_id,
                    "dispatch_id": result.get("dispatch_id"),
                    "worker_id": result.get("worker_id"),
                },
            )
            return TriggerDelivery("routed", "resume_dispatched")
        reason = str(result.get("reason") or "resume_failed")
        if reason in ("no_node", "node_not_connected", "candidate_unavailable"):
            return TriggerDelivery("resume", reason, retryable=True)
        self._conn.execute(
            "UPDATE triggers SET state = 'routed', reason = ?, updated_at = ?"
            " WHERE id = ? AND state = 'resume'",
            (reason, now, row["id"]),
        )
        return TriggerDelivery("routed", reason)

    async def steer(self, worker_id: str, trigger_id: str, text: str) -> bool:
        return await self._steer.steer(worker_id, trigger_id, text)

    async def _send_steer(
        self, ws: WebSocket, worker_id: str, trigger_id: str, text: str
    ) -> bool:
        return await self._steer.send_steer(ws, worker_id, trigger_id, text)

    async def _resume_steers(self, node_id: str, ws: WebSocket) -> None:
        """Resend unaccepted deliveries for this node's live write bindings, once.

        This is the crash recovery path: a trigger may be committed but never sent, and a
        reconnect must not depend on another HTTP submission. Accepted and terminal rows
        are excluded; the trigger's own text is canonical.
        """
        rows = self._conn.execute(
            "SELECT tr.id FROM triggers AS tr JOIN workers AS w ON w.id = tr.worker_id"
            " WHERE tr.state = 'delivering' AND tr.reason != ? AND w.node_id = ?"
            " ORDER BY tr.created_at, tr.rowid",
            (STEER_ACCEPTED_REASON, node_id),
        ).fetchall()
        for row in rows:
            if self._sockets.get(node_id) is not ws:
                return
            await self.deliver(str(row["id"]))

    async def _resume_pending_triggers(self, node_id: str, ws: WebSocket) -> None:
        """Retry candidate resumes that were waiting for a capable node."""
        rows = self._conn.execute(
            "SELECT * FROM triggers WHERE state = 'resume'"
            " ORDER BY created_at, rowid LIMIT 50"
        ).fetchall()
        for row in rows:
            if self._sockets.get(node_id) is not ws:
                return
            await self._deliver_resume(row)

    def _trigger(self, trigger_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM triggers WHERE id = ?", (trigger_id,)
        ).fetchone()

    def _read_delivery(self, trigger_id: str, direct: bool = False) -> TriggerDelivery:
        row = self._trigger(trigger_id)
        if row is None:
            return TriggerDelivery("", "", direct)
        accepted = str(row["reason"]) == STEER_ACCEPTED_REASON
        return TriggerDelivery(
            str(row["state"]), str(row["reason"]), direct or accepted, False
        )

    def _steer_route(self, worker_id: str, trigger_id: str) -> str | None:
        return self._steer.steer_route(worker_id, trigger_id)

    def _forget_steer(self, trigger_id: str) -> None:
        self._steer.forget(trigger_id)

    def _forget_worker_steers(
        self, worker_id: str, conn: sqlite3.Connection | None = None
    ) -> None:
        self._steer.forget_worker_steers(worker_id, conn=conn)

    async def release_worker(self, worker_id: str, reason: str = "human") -> None:
        worker = self._conn.execute(
            "SELECT * FROM workers WHERE id = ?", (worker_id,)
        ).fetchone()
        if worker is None:
            return
        ws = self._sockets.get(str(worker["node_id"]))
        if ws is not None:
            try:
                await ws.send_json({"t": "worker.release", "worker_id": worker_id, "reason": reason})
            except Exception as exc:  # noqa: BLE001
                log.debug("worker.release send failed: %s", exc)
        self._release_worker_rows(worker_id, reason)

    def _release_worker_rows(
        self,
        worker_id: str,
        reason: str,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        if conn is None:
            with db.write_transaction(self._conn) as tx:
                self._release_worker_rows(worker_id, reason, conn=tx)
            return
        now = time.time()
        self._forget_worker_steers(worker_id, conn)
        conn.execute(
            "UPDATE workers SET state = 'released', updated_at = ? WHERE id = ?",
            (now, worker_id),
        )
        store.release_writer(conn, worker_id=worker_id)
        db.record_audit(
            conn,
            "skein",
            "worker.release",
            {"worker_id": worker_id, "reason": reason},
        )

    def _orphan_worker(self, worker_id: str, reason: str) -> None:
        dispatch = self._conn.execute(
            "SELECT id FROM dispatches WHERE worker_id = ?"
            " AND state IN ('pending', 'created', 'dispatched')"
            " ORDER BY updated_at DESC LIMIT 1",
            (worker_id,),
        ).fetchone()
        if dispatch is not None:
            self._fail_dispatch(str(dispatch["id"]), reason)
        self._release_worker_rows(worker_id, reason)

    async def _ack_worker(self, worker_id: str, kind: str, **fields: object) -> None:
        row = self._conn.execute(
            "SELECT node_id FROM workers WHERE id = ?", (worker_id,)
        ).fetchone()
        if row is None:
            return
        ws = self._sockets.get(str(row["node_id"]))
        if ws is None:
            return
        try:
            await ws.send_json({"t": kind, "worker_id": worker_id, **fields})
        except Exception as exc:  # noqa: BLE001
            log.debug("ack %s send failed: %s", kind, exc)

    # ---------------- cancel and helpers ----------------

    async def cancel_ticket(self, ticket_id: str) -> bool:
        row = self._conn.execute(
            "SELECT id, node_id, worker_id FROM dispatches"
            " WHERE ticket_id = ? AND state IN ('dispatched', 'created', 'pending')"
            " ORDER BY updated_at DESC LIMIT 1",
            (ticket_id,),
        ).fetchone()
        if row is None:
            return False
        ws = self._sockets.get(str(row["node_id"]))
        if ws is not None:
            try:
                await ws.send_json(
                    {"t": "cancel", "ticket_id": ticket_id, "worker_id": row["worker_id"]}
                )
            except Exception as exc:  # noqa: BLE001
                log.debug("cancel send failed: %s", exc)
        self._fail_dispatch(str(row["id"]), "cancelled")
        await self.release_worker(str(row["worker_id"]), "cancelled")
        db.record_audit(
            self._conn,
            "human",
            "cancel",
            {"ticket_id": ticket_id, "worker_id": row["worker_id"]},
        )
        return True

    def _fail_dispatch(self, dispatch_id: str, reason: str) -> bool:
        """Fail one active dispatch and restage/review its ticket only if that landed."""
        with db.write_transaction(self._conn) as tx:
            return (
                dispatch_lifecycle.fail_active_dispatch(tx, dispatch_id, reason=reason)
                is not None
            )

    def _dispatch(self, dispatch_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM dispatches WHERE id = ?", (dispatch_id,)
        ).fetchone()

    def _latest_dispatch(self, worker_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM dispatches WHERE worker_id = ? ORDER BY updated_at DESC LIMIT 1",
            (worker_id,),
        ).fetchone()

    def available_repo_targets(self) -> list[str]:
        return sorted(set(self._repos) | set(scheduler.online_repo_targets(self._conn)))

    def active_dispatch(self, ticket_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM dispatches WHERE ticket_id = ?"
            " AND state IN ('pending', 'created', 'dispatched')"
            " ORDER BY updated_at DESC LIMIT 1",
            (ticket_id,),
        ).fetchone()
