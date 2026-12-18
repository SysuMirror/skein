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
import threading
import time
from dataclasses import dataclass

from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect

from skein import db, observations, scheduler, store, triggers
from skein import execution as change_execution
from skein import scope as change_scope
from skein.forge import PullRequestService
from skein.node_tokens import NodeTokenStore
from skein.notify import Notifier
from skein.verifier import VerificationResult, Verifier

log = logging.getLogger("skein.channel")

STEER_ACCEPTED_REASON = "steer_accepted"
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
        # (dispatch id, head sha) pairs currently being checked by the control plane.
        self._control_inflight: set[tuple[str, str]] = set()
        # Keep successful sends until the node acknowledges or this socket closes.
        self._steer_sends: dict[str, tuple[WebSocket, asyncio.Future[bool]]] = {}
        # PR creation is external and retried after restarts; never call it twice at once.
        self._pr_inflight: set[str] = set()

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
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            if not store.transition_ticket(self._conn, str(ticket["id"]), ("staged",), "assigned"):
                self._conn.execute("ROLLBACK")
                return {"ok": False, "reason": "not_staged"}
            self._conn.execute(
                "INSERT INTO workers"
                " (id, node_id, repo_target, ticket_id, thread_id, state, last_seen,"
                "  created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 'creating', ?, ?, ?)",
                (worker_id, node_id, target, ticket["id"], ticket["thread_id"], now, now, now),
            )
            self._conn.execute(
                "INSERT INTO dispatches"
                " (id, ticket_id, node_id, worker_id, repo_target, state, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)",
                (dispatch_id, ticket["id"], node_id, worker_id, target, now, now),
            )
            db.record_audit(
                self._conn,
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
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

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
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            if not store.transition_ticket(
                self._conn, str(ticket["id"]), ("review", "revising"), "revising"
            ):
                self._conn.execute("ROLLBACK")
                return {"ok": False, "reason": "not_reviewable"}
            # A resume replaces the ticket's writer: release the previous active write
            # subscription in this transaction, before the replacement worker exists,
            # so activating it cannot violate the v6 single-writer index.
            previous_workers = [
                str(row[0])
                for row in self._conn.execute(
                    "SELECT DISTINCT worker_id FROM subscriptions"
                    " WHERE ticket_id = ? AND state = 'active' AND mode = 'write'",
                    (ticket["id"],),
                ).fetchall()
                if str(row[0] or "")
            ]
            for previous in previous_workers:
                self._conn.execute(
                    "UPDATE subscriptions SET state = 'released', released_at = ?"
                    " WHERE worker_id = ? AND state = 'active'",
                    (now, previous),
                )
            self._conn.execute(
                "INSERT INTO workers"
                " (id, node_id, repo_target, ticket_id, thread_id, state, last_seen,"
                "  created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 'creating', ?, ?, ?)",
                (worker_id, node_id, target, ticket["id"], ticket["thread_id"], now, now, now),
            )
            self._conn.execute(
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
                self._conn,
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
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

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
        with db.write_connection(self._conn) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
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
            # One active writer per Thread and per Ticket (v6 partial unique indexes):
            # release any other worker's active write subscription before this worker's
            # row becomes active, in the same transaction.
            conn.execute(
                "UPDATE subscriptions SET state = 'released', released_at = ?"
                " WHERE state = 'active' AND mode = 'write' AND worker_id <> ?"
                " AND (thread_id = ? OR ticket_id = ?)",
                (now, worker["id"], ticket["thread_id"], ticket["id"]),
            )
            conn.execute(
                "INSERT INTO subscriptions (thread_id, worker_id, ticket_id, mode, state, created_at)"
                " VALUES (?, ?, ?, 'write', 'active', ?)"
                " ON CONFLICT(thread_id, worker_id) DO UPDATE SET"
                " ticket_id = excluded.ticket_id, state = 'active', released_at = NULL",
                (ticket["thread_id"], worker["id"], ticket["id"], now),
            )
            # A ticket that never passed ingest (console-filed, dispatched by hand) gets
            # its Thread binding here: the worker starting work is the strongest claim,
            # in the same transaction as the subscription it activates.
            store._bind_thread_rows(
                conn,
                str(ticket["thread_id"]),
                "ticket",
                str(ticket["id"]),
                actor="skein",
                demote_conflicts=True,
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
                    "observations": observations.for_context(
                        self._conn, str(ticket["id"]), limit=5
                    ),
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
        """Commit the receipt, ticket and worker together before acknowledging the frame."""
        with db.write_connection(self._conn) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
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
        self._record_verification(dispatch, result, conn=conn)
        store.transition_ticket(
            conn,
            str(dispatch["ticket_id"]),
            ("assigned", "running", "revising"),
            "review" if self._has_candidate(conn, dispatch) else "staged",
        )
        self._settle_worker(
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
        self._record_verification(dispatch, result, conn=conn)
        self._settle_worker(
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
            self._record_candidate(conn, dispatch, result)
        else:
            db.record_audit(
                conn,
                "node",
                "result.ignored_ticket_state",
                {"dispatch_id": dispatch["id"], "ticket_id": dispatch["ticket_id"]},
            )
        return moved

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
        if not self._retain:
            self._release_worker_rows(str(worker["id"]), released_reason, conn=conn)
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

    @staticmethod
    def _stored_result(dispatch: sqlite3.Row) -> dict:
        return db.json_object(dispatch["result"])

    def _has_candidate(self, conn: sqlite3.Connection, dispatch: sqlite3.Row) -> bool:
        row = conn.execute(
            "SELECT current_candidate_id FROM tickets WHERE id = ?",
            (dispatch["ticket_id"],),
        ).fetchone()
        return bool(row is not None and row["current_candidate_id"])

    def _record_candidate(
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

    def _notify_candidate(
        self, candidate: sqlite3.Row | None, verification: str = ""
    ) -> None:
        if self._notifier is None or candidate is None:
            return
        self._notifier.queue_ticket_reply(
            str(candidate["ticket_id"]),
            "candidate.ready",
            short_sha=str(candidate["head_sha"] or "")[:10],
            verification=verification,
        )
        previous = str(candidate["previous_head_sha"] or "")
        if not previous:
            return
        self._notifier.ticket_candidate(
            str(candidate["ticket_id"]),
            str(candidate["id"]),
            str(candidate["head_sha"]),
            previous,
        )

    def _pr_pending(self, dispatch: sqlite3.Row) -> bool:
        """True when a finished, pushed delivery still has no recorded draft PR."""
        if self._pr is None or str(dispatch["state"]) != "done":
            return False
        if not int(dispatch["pushed"] or 0) or str(dispatch["pr_url"] or ""):
            return False
        result = self._stored_result(dispatch)
        if not result.get("pushed") or not result.get("branch"):
            return False
        ticket = self._conn.execute(
            "SELECT status FROM tickets WHERE id = ?", (dispatch["ticket_id"],)
        ).fetchone()
        # Only a delivery waiting for a person is recoverable. A result ignored
        # because the ticket had already left assigned/running must stay undelivered.
        return ticket is not None and str(ticket["status"]) == "review"

    async def recover_pending_prs(self, limit: int = 50) -> int:
        """Retry draft-PR creation for deliveries committed without a recorded URL.

        Required after a crash between ``_commit_result`` and ``_open_pr``, and after a
        crash between the forge accepting the PR and the dispatch row storing its URL.
        ``PullRequestService.open_for`` looks up an existing open PR first, so every retry
        converges on the same PR. Retry attempts and backoff live on the dispatch row
        (``pr_retry_count`` / ``pr_next_attempt_at`` / ``pr_error``), so they survive a
        restart and are visible to operators.
        """
        if self._pr is None:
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
            result = self._stored_result(row)
            if not result.get("pushed") or not result.get("branch"):
                continue
            attempted += 1
            await self._open_pr(row, result)
        return attempted

    async def _open_pr(self, dispatch: sqlite3.Row, result: dict) -> None:
        if self._pr is None or not result.get("pushed") or not result.get("branch"):
            return
        dispatch_id = str(dispatch["id"])
        if dispatch_id in self._pr_inflight:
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
        self._pr_inflight.add(dispatch_id)
        try:
            pr = await asyncio.to_thread(
                self._pr.open_for,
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
                self._record_pr_failure(
                    current,
                    dispatch_id,
                    f"no forge mapping for repo target {repo_target!r};"
                    " add it to SKEIN_GITHUB_REPOS",
                    now,
                )
                return
            with db.write_connection(self._conn) as writer, writer:
                writer.execute("BEGIN IMMEDIATE")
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
                    writer.execute(
                        "INSERT INTO thread_links"
                        " (id, thread_id, source, repo, kind, number, url, audience,"
                        "  created_at, updated_at)"
                        " VALUES (?, ?, 'github', ?, 'pull_request', ?, ?, 'private', ?, ?)"
                        " ON CONFLICT(source, repo, kind, number) DO UPDATE SET"
                        " url = excluded.url, updated_at = excluded.updated_at",
                        (
                            f"gl-{pr_repo}-pull_request-{pr_number}",
                            pr_thread,
                            pr_repo,
                            pr_number,
                            pr.url,
                            time.time(),
                            time.time(),
                        ),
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
                self._notifier is not None
                and saved is not None
                and saved.rowcount == 1
            ):
                self._notifier.queue_ticket_reply(
                    str(current["ticket_id"]),
                    "pr.opened",
                    pr_url=pr.url,
                    short_sha=str(result.get("head_sha") or "")[:10],
                )
        except Exception as exc:  # noqa: BLE001
            self._record_pr_failure(current, dispatch_id, str(exc), now)
        finally:
            self._pr_inflight.discard(dispatch_id)

    def _record_pr_failure(
        self, current: sqlite3.Row, dispatch_id: str, error: str, now: float
    ) -> None:
        """Persist a failed PR attempt: visible on the receipt, audited, backed off."""
        attempts = int(current["pr_retry_count"] or 0) + 1
        delay = min(300.0, 15.0 * (2 ** min(attempts, 4)))
        self._conn.execute(
            "UPDATE dispatches SET pr_error = ?, pr_retry_count = ?,"
            " pr_next_attempt_at = ?, updated_at = ? WHERE id = ?",
            (error[:300], attempts, now + delay, time.time(), dispatch_id),
        )
        db.record_audit(
            self._conn,
            "skein",
            "pr_error",
            {
                "ticket_id": current["ticket_id"],
                "dispatch_id": dispatch_id,
                "attempts": attempts,
                "error": error[:300],
            },
        )

    def _record_verification(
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

    def _schedule_control_verification(self, dispatch_id: str, ticket_id: str) -> None:
        """Start one independent check per candidate head, off the event loop.

        The pending row is written before the thread starts so a second result cannot
        schedule a duplicate, and so a crashed check is visible instead of silently absent.
        """
        verifier = self._verifier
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
        if key in self._control_inflight:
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
        self._control_inflight.add(key)
        command = str(change_execution.load(row["execution"]).get("verify_command") or "")
        threading.Thread(
            target=self._run_control_verification,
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
        started = time.time()
        verifier = self._verifier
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
        conn: sqlite3.Connection | None = None
        try:
            with db.write_connection(self._conn) as conn:
                conn.execute("BEGIN IMMEDIATE")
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
                conn.execute("COMMIT")
        except Exception:  # keep the thread's failure out of the event loop
            if conn is not None:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            log.exception("could not persist control verification %s", verification_id)
        finally:
            self._control_inflight.discard(key)

    def recover_control_verifications(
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
        if self._verifier is None:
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
            self._control_inflight.discard((str(row["dispatch_id"]), str(row["head_sha"])))
        scheduled = 0
        for row in pending:
            self._schedule_control_verification(
                str(row["dispatch_id"]), str(row["ticket_id"])
            )
            scheduled += 1
        if retry_errors:
            errors = self._conn.execute(
                "SELECT c.dispatch_id, c.ticket_id FROM control_verifications AS c"
                " JOIN tickets AS t ON t.id = c.ticket_id"
                " WHERE c.state = 'error' AND t.status IN ('review', 'revising')"
                " AND NOT EXISTS (SELECT 1 FROM control_verifications AS n"
                "  WHERE n.dispatch_id = c.dispatch_id AND n.head_sha = c.head_sha"
                "  AND n.rowid > c.rowid)"
            ).fetchall()
            for row in errors:
                self._schedule_control_verification(
                    str(row["dispatch_id"]), str(row["ticket_id"])
                )
                scheduled += 1
        # The review anchor is the candidate: it can outlive a failed dispatch (a steer on
        # an in-flight dispatch, then a node loss). Do not require the dispatch to be done.
        missing = self._conn.execute(
            "SELECT c.dispatch_id, c.ticket_id FROM candidates AS c"
            " JOIN tickets AS t ON t.id = c.ticket_id"
            " WHERE c.state = 'ready' AND c.head_sha != ''"
            " AND t.status IN ('review', 'revising')"
            " AND NOT EXISTS (SELECT 1 FROM control_verifications AS v"
            "  WHERE v.dispatch_id = c.dispatch_id AND v.head_sha = c.head_sha)"
        ).fetchall()
        for row in missing:
            self._schedule_control_verification(
                str(row["dispatch_id"]), str(row["ticket_id"])
            )
            scheduled += 1
        # Legacy rows created before candidates existed still render from the dispatch.
        legacy = self._conn.execute(
            "SELECT d.id, d.ticket_id FROM dispatches AS d"
            " JOIN tickets AS t ON t.id = d.ticket_id"
            " WHERE d.state = 'done' AND d.head_sha != ''"
            " AND t.status IN ('review', 'revising')"
            " AND t.current_candidate_id IS NULL"
            " AND NOT EXISTS (SELECT 1 FROM control_verifications AS c"
            "  WHERE c.dispatch_id = d.id AND c.head_sha = d.head_sha)"
        ).fetchall()
        for row in legacy:
            self._schedule_control_verification(str(row["id"]), str(row["ticket_id"]))
            scheduled += 1
        return scheduled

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
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            attempts = int(
                self._conn.execute(
                    "SELECT resume_attempts FROM triggers WHERE id = ?", (trigger_id,)
                ).fetchone()[0]
                if trigger_id
                else 0
            )
            attempts += 1
            exhausted = attempts >= self.RESUME_ATTEMPT_CAP
            self._conn.execute(
                "UPDATE dispatches SET state = 'failed', detail = ?, updated_at = ?"
                " WHERE id = ? AND state NOT IN ('done', 'failed', 'cancelled')",
                (f"{reason} (attempt {attempts})", now, dispatch_id),
            )
            self._conn.execute(
                "UPDATE workers SET state = 'released', updated_at = ?"
                " WHERE id = ? AND state = 'creating'",
                (now, worker_id),
            )
            if trigger_id:
                self._conn.execute(
                    "UPDATE triggers SET resume_attempts = ?, updated_at = ? WHERE id = ?",
                    (attempts, now, trigger_id),
                )
            if exhausted:
                if trigger_id:
                    self._conn.execute(
                        "UPDATE triggers SET state = 'routed', reason = ?, updated_at = ?"
                        " WHERE id = ? AND state = 'resume'",
                        ("resume_unavailable", now, trigger_id),
                    )
                # The ticket goes back to the state a person can act on.
                store.transition_ticket(
                    self._conn, ticket_id, ("revising",), "review"
                )
            else:
                if trigger_id:
                    self._conn.execute(
                        "UPDATE triggers SET state = 'resume', reason = ?, updated_at = ?"
                        " WHERE id = ?",
                        (reason, now, trigger_id),
                    )
                store.transition_ticket(
                    self._conn, ticket_id, ("revising",), "review"
                )
            db.record_audit(
                self._conn,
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
            self._conn.execute("COMMIT")
        except Exception:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK")
            raise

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
            self._forget_steer(trigger_id)
            db.record_audit(
                self._conn,
                "node",
                "trigger.steer_accepted",
                {"trigger_id": trigger_id, "worker_id": worker_id},
            )

    def _apply_steer(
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
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            trigger = self._conn.execute(
                "SELECT state, worker_id FROM triggers WHERE id = ?", (trigger_id,)
            ).fetchone()
            if trigger is None:
                self._conn.execute("COMMIT")
                return "unknown", None
            if str(trigger["state"]) == "done":
                self._conn.execute("COMMIT")
                return "replay", None
            if (
                str(trigger["state"]) != "delivering"
                or str(trigger["worker_id"] or "") != worker_id
            ):
                self._conn.execute("COMMIT")
                return "ignored", None
            dispatch = self._eligible_steer_dispatch(worker_id, trigger_id)
            if dispatch is None:
                self._return_steer(trigger_id, worker_id, "steer_late", now)
                self._conn.execute("COMMIT")
                return "late", None
            if result.get("ok") is False or not str(result.get("head_sha") or ""):
                self._return_steer(
                    trigger_id,
                    worker_id,
                    "steer_failed",
                    now,
                    {"dispatch_id": str(dispatch["id"])},
                )
                self._conn.execute("COMMIT")
                return "failed", None
            # "Applied" is not "satisfied": record whether the follow-up actually moved
            # the candidate head, with the worker's own note beside the outcome.
            changed = str(result.get("head_sha") or "") != str(dispatch["head_sha"] or "")
            claimed = self._conn.execute(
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
                self._conn.execute("ROLLBACK")
                return "replay", None
            self._update_dispatch_result(dispatch, result, now)
            self._record_verification(dispatch, result)
            self._record_candidate(self._conn, dispatch, result)
            # A requested change has landed (with or without a new commit): the ticket
            # returns to review, where the new candidate head can be judged again.
            store.transition_ticket(
                self._conn, str(dispatch["ticket_id"]), ("revising",), "review"
            )
            self._conn.execute(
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
                self._conn,
                "node",
                "trigger.steer_applied",
                {
                    "trigger_id": trigger_id,
                    "worker_id": worker_id,
                    "dispatch_id": str(dispatch["id"]),
                    "outcome": "changed" if changed else "unchanged",
                },
            )
            self._conn.execute("COMMIT")
            candidate = store.current_candidate(self._conn, str(dispatch["ticket_id"]))
            self._notify_candidate(
                candidate,
                verification=str((result.get("verification") or {}).get("state") or ""),
            )
            self._schedule_control_verification(
                str(dispatch["id"]), str(dispatch["ticket_id"])
            )
            return "applied", dispatch
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def _eligible_steer_dispatch(
        self, worker_id: str, trigger_id: str
    ) -> sqlite3.Row | None:
        """The one dispatch this worker's delivering trigger may update, if any.

        Only the ticket's most recently created dispatch is authoritative: an older
        attempt's retained worker cannot revise the result of a newer attempt.
        """
        return self._conn.execute(
            "SELECT d.* FROM dispatches AS d"
            " JOIN tickets AS t ON t.id = d.ticket_id"
            " JOIN workers AS w ON w.id = d.worker_id"
            " JOIN triggers AS tr ON tr.id = ?"
            " JOIN subscriptions AS s"
            "  ON s.worker_id = w.id AND s.ticket_id = d.ticket_id"
            "  AND s.mode = 'write' AND s.state = 'active'"
            " WHERE d.worker_id = ?"
            "  AND tr.state = 'delivering' AND tr.worker_id = w.id"
            "  AND tr.ticket_id = d.ticket_id"
            "  AND w.state IN ('idle', 'busy')"
            "  AND w.ticket_id = d.ticket_id AND w.thread_id = t.thread_id"
            "  AND ("
            "       (d.state IN ('pending', 'created', 'dispatched')"
            "        AND t.status IN ('assigned', 'running', 'revising'))"
            "    OR (d.state = 'done' AND t.status IN ('review', 'revising'))"
            "  )"
            "  AND d.id = ("
            "       SELECT newer.id FROM dispatches AS newer"
            "        WHERE newer.ticket_id = d.ticket_id"
            "        ORDER BY newer.created_at DESC, newer.rowid DESC LIMIT 1"
            "  )"
            " ORDER BY d.created_at DESC, d.rowid DESC LIMIT 1",
            (trigger_id, worker_id),
        ).fetchone()

    def _return_steer(
        self,
        trigger_id: str,
        worker_id: str,
        reason: str,
        now: float,
        detail: dict | None = None,
    ) -> bool:
        """Return an owned still-delivering trigger; leave every other state untouched."""
        changed = self._conn.execute(
            "UPDATE triggers SET state = 'routed', reason = ?, updated_at = ?"
            " WHERE id = ? AND state = 'delivering' AND worker_id = ?",
            (reason, now, trigger_id, worker_id),
        ).rowcount
        if changed == 1:
            self._forget_steer(trigger_id)
            db.record_audit(
                self._conn,
                "node",
                f"trigger.{reason}",
                {"trigger_id": trigger_id, "worker_id": worker_id, **(detail or {})},
            )
        return changed == 1

    def _update_dispatch_result(
        self, dispatch: sqlite3.Row, result: dict, now: float
    ) -> None:
        # A follow-up that changed nothing reports pushed=False for its own turn, yet the
        # head it names is the one already on the origin: the delivery stays pushed.
        head_sha = str(result.get("head_sha") or "")
        pushed = bool(result.get("pushed")) or (
            int(dispatch["pushed"] or 0) == 1
            and bool(head_sha)
            and head_sha == str(dispatch["head_sha"] or "")
        )
        self._conn.execute(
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
        node_id = self._steer_route(worker_id, trigger_id)
        if node_id is None:
            return False
        ws = self._sockets.get(node_id)
        if ws is None:
            return False
        return await self._send_steer(ws, worker_id, trigger_id, text)

    async def _send_steer(
        self, ws: WebSocket, worker_id: str, trigger_id: str, text: str
    ) -> bool:
        """Send one steer frame unless the trigger is already accepted or in flight.

        Concurrent callers on the same socket await the first send's outcome instead of
        emitting a second frame. A failed send returns ``False`` without persisting a
        success fact, so a later submission can try again.
        """
        row = self._trigger(trigger_id)
        if row is None or str(row["state"]) != "delivering":
            return False
        if str(row["reason"]) == STEER_ACCEPTED_REASON:
            return True
        pending = self._steer_sends.get(trigger_id)
        if pending is not None and pending[0] is ws:
            # An HTTP caller disconnecting must not cancel another caller's send.
            return await asyncio.shield(pending[1])
        future = asyncio.get_running_loop().create_future()
        entry = (ws, future)
        self._steer_sends[trigger_id] = entry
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
            if not sent and self._steer_sends.get(trigger_id) is entry:
                self._forget_steer(trigger_id)
        if sent:
            db.record_audit(
                self._conn,
                "skein",
                "trigger.steer",
                {"trigger_id": trigger_id, "worker_id": worker_id},
            )
        return sent

    async def _resume_steers(self, node_id: str, ws: WebSocket) -> None:
        """Resend unaccepted deliveries for this node's live write subscriptions, once.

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

    def _steer_route(self, worker_id: str, trigger_id: str) -> str | None:
        dispatch = self._eligible_steer_dispatch(worker_id, trigger_id)
        if dispatch is None:
            return None
        node_id = str(dispatch["node_id"])
        node = self._conn.execute(
            "SELECT capabilities FROM nodes WHERE id = ?", (node_id,)
        ).fetchone()
        if node is not None and "steer" in json.loads(node["capabilities"] or "[]"):
            return node_id
        return None

    def _read_delivery(self, trigger_id: str, direct: bool = False) -> TriggerDelivery:
        row = self._trigger(trigger_id)
        if row is None:
            return TriggerDelivery("", "", direct)
        accepted = str(row["reason"]) == STEER_ACCEPTED_REASON
        return TriggerDelivery(
            str(row["state"]), str(row["reason"]), direct or accepted, False
        )

    def _forget_steer(self, trigger_id: str) -> None:
        self._steer_sends.pop(trigger_id, None)

    def _forget_worker_steers(
        self, worker_id: str, conn: sqlite3.Connection | None = None
    ) -> None:
        conn = conn if conn is not None else self._conn
        rows = conn.execute(
            "SELECT id FROM triggers WHERE worker_id = ? AND state = 'delivering'",
            (worker_id,),
        ).fetchall()
        for row in rows:
            self._forget_steer(str(row["id"]))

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
        conn = conn if conn is not None else self._conn
        now = time.time()
        self._forget_worker_steers(worker_id, conn)
        conn.execute(
            "UPDATE workers SET state = 'released', updated_at = ? WHERE id = ?",
            (now, worker_id),
        )
        conn.execute(
            "UPDATE subscriptions SET state = 'released', released_at = ?"
            " WHERE worker_id = ? AND state = 'active'",
            (now, worker_id),
        )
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
        """Fail one active dispatch and restage its ticket only if that change landed.

        A dispatch that is already terminal (a cancelled or finished attempt) must not
        restage the ticket: a replacement dispatch may own that ticket by now.
        """
        dispatch = self._dispatch(dispatch_id)
        if dispatch is None:
            return False
        with db.write_connection(self._conn) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if not scheduler.update_dispatch(
                conn, dispatch_id, state="failed", detail=reason[:500], keep_final=True
            ):
                return False
            ticket_id = str(dispatch["ticket_id"])
            candidate = store.current_candidate(conn, ticket_id)
            if str(dispatch["resume_head_sha"] or "") or candidate is not None:
                store.transition_ticket(
                    conn, ticket_id, ("assigned", "running", "revising"), "review"
                )
            else:
                store.transition_ticket(
                    conn, ticket_id, ("assigned", "running"), "staged"
                )
            # The failed worker must not keep the ticket's write subscription: a
            # replacement worker's activation would violate the v6 single-writer index.
            conn.execute(
                "UPDATE subscriptions SET state = 'released', released_at = ?"
                " WHERE worker_id = ? AND state = 'active'",
                (time.time(), dispatch["worker_id"]),
            )
        return True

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
