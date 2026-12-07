"""Bounded recovery executor.

Modes are ``off`` (no routes, no loop), ``observe`` (record eligibility, never run) and
``execute`` (run the configured adapter; test-environment drills only). An action moves
``authorized → executing → succeeded|failed``, or ``unknown`` when the attempt does not
finish. ``unknown`` stays put until ``reconcile``. One unsettled action per target.

The command adapter's child environment is an allowlist. Control-plane credentials are
not copied in.
"""

from __future__ import annotations

import importlib
import json
import os
import signal
import sqlite3
import subprocess
import time
from typing import Any

from skein import db, store

MODES = ("off", "observe", "execute")
ACTION_KINDS = ("execute", "rollback")
UNSETTLED = ("authorized", "executing", "unknown")
_ATTEMPT_STATES = ("succeeded", "failed", "timeout", "unknown")
_ENV_ALLOW = frozenset(
    {"PATH", "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "TMP", "TEMP", "HOME"}
)
_SCOPE = "recovery.operate"
_WORK = "recovery"


class CommandAdapter:
    """Run a configured command template. ``{target}`` and ``{action}`` are replaced."""

    def __init__(self, command: str, timeout: float) -> None:
        self._command = command
        self._timeout = timeout

    def run(self, target: str, action: str) -> tuple[str, str]:
        return self._exec(target, action)

    def observe(self, target: str, check: str) -> tuple[str, str]:
        return self._exec(target, check)

    def _exec(self, target: str, action: str) -> tuple[str, str]:
        if not str(self._command or "").strip():
            return "unknown", "recovery adapter command is required"
        rendered = self._command.replace("{target}", target).replace("{action}", action)
        options: dict[str, Any] = {}
        if os.name != "nt":
            options["start_new_session"] = True
        try:
            proc = subprocess.Popen(
                rendered,
                shell=True,
                env=_child_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                **options,
            )
        except Exception as exc:  # noqa: BLE001 - a spawn failure is an unknown attempt
            return "unknown", str(exc)
        try:
            output, _ = proc.communicate(timeout=self._timeout)
        except subprocess.TimeoutExpired:
            _kill(proc)
            try:
                output, _ = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                output = ""
            return "timeout", output or ""
        except Exception as exc:  # noqa: BLE001 - a failed command is an unknown attempt
            _kill(proc)
            return "unknown", str(exc)
        text = output or ""
        if proc.returncode == 0:
            return "succeeded", text
        return "failed", text


def build_adapter(cfg: Any) -> Any:
    """Build the configured adapter.

    ``command`` uses ``recovery_command`` and ``recovery_timeout``. ``module:<m>:<f>``
    calls ``f(cfg)`` and requires the result to expose ``run`` and ``observe``.
    """
    kind = str(getattr(cfg, "recovery_adapter", "") or "").strip()
    if kind == "command":
        command = str(getattr(cfg, "recovery_command", "") or "")
        if not command.strip():
            raise ValueError("recovery adapter command is required")
        timeout = float(getattr(cfg, "recovery_timeout", 300.0) or 0)
        return CommandAdapter(command, timeout)
    if kind.startswith("module:"):
        return _load_module(kind[len("module:") :], cfg)
    raise ValueError(
        "SKEIN_RECOVERY_ADAPTER must be 'command' or 'module:<module>:<factory>'"
    )


def create_action(
    conn: sqlite3.Connection,
    *,
    incident_id: str,
    runbook_id: str,
    version: int,
    action_kind: str,
    action_name: str,
    target: str,
    idempotency_key: str,
    actor: str,
    mode: str,
    targets: dict[str, str],
) -> dict:
    """Authorize one action. Observe mode stops at ``authorized`` and never runs."""
    if mode == "off":
        return _fail("recovery_disabled")
    if mode not in MODES:
        return _fail("mode_invalid")
    if action_kind not in ACTION_KINDS:
        return _fail("action_kind_invalid")
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = _action_by_key(conn, idempotency_key)
        if existing is not None:
            conn.execute("ROLLBACK")
            return {"ok": True, "action": existing, "created": False}
        reason = _validate_new(
            conn,
            incident_id=incident_id,
            runbook_id=runbook_id,
            version=version,
            action_kind=action_kind,
            action_name=action_name,
            target=target,
            targets=targets,
        )
        if reason:
            conn.execute("ROLLBACK")
            return _fail(reason)
        action_id = db.new_id()
        now = time.time()
        conn.execute(
            "INSERT INTO recovery_actions"
            " (id, incident_id, runbook_id, runbook_version, action_kind, action_name,"
            "  target, mode, state, idempotency_key, actor, attempts, observation_state,"
            "  created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'authorized', ?, ?, 0, '', ?, ?)",
            (
                action_id,
                incident_id,
                runbook_id,
                version,
                action_kind,
                action_name,
                target,
                mode,
                idempotency_key,
                actor,
                now,
                now,
            ),
        )
        _ledger(
            conn,
            action_id,
            kind="authorize",
            decision=action_kind,
            actor=actor,
            evidence={
                "action_kind": action_kind,
                "action_name": action_name,
                "target": target,
                "runbook_id": runbook_id,
                "version": version,
                "mode": mode,
            },
        )
        action = _action(conn, action_id)
        conn.execute("COMMIT")
    except sqlite3.IntegrityError as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        existing = _action_by_key(conn, idempotency_key)
        if existing is not None:
            return {"ok": True, "action": existing, "created": False}
        message = str(exc)
        if "FOREIGN KEY" in message:
            raise
        return _fail("target_busy")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return {"ok": True, "action": action, "created": True}


def advance(conn: sqlite3.Connection, action_id: str, adapter: Any, *, now: float) -> dict:
    """Run one attempt of an ``execute``-mode action that is still ``authorized``."""
    claimed = _claim(conn, action_id, now)
    if not claimed.get("run"):
        return claimed
    action = claimed["action"]
    try:
        state, output = adapter.run(action["target"], action["action_name"])
    except Exception as exc:  # noqa: BLE001 - adapter bugs must not leave the action executing
        state, output = "unknown", str(exc)
    return _finish_attempt(
        conn,
        action,
        claimed["attempt_id"],
        int(claimed["max_attempts"]),
        state,
        output,
        now,
    )


def reconcile(
    conn: sqlite3.Connection,
    action_id: str,
    adapter: Any,
    *,
    actor: str,
    now: float,
) -> dict:
    """Settle ``unknown`` as failed. Under the attempt cap the action returns to ``authorized``.

    The adapter argument is part of the call shape. Reconcile does not probe the target:
    an unknown attempt is recorded as failed, then re-authorized or escalated.
    """
    del adapter
    conn.execute("BEGIN IMMEDIATE")
    try:
        action = _action(conn, action_id)
        if action is None:
            conn.execute("ROLLBACK")
            return _fail("action_not_found")
        if action["state"] != "unknown":
            conn.execute("ROLLBACK")
            return _fail("not_unknown")
        _mark_attempts_failed(conn, action_id, now)
        version = _version(conn, action["runbook_id"], int(action["runbook_version"]))
        max_attempts = int(version["max_attempts"]) if version else 3
        _ledger(
            conn,
            action_id,
            kind="reconcile",
            decision="failed",
            actor=actor,
            reason="unknown",
            evidence={"attempts": int(action["attempts"]), "max_attempts": max_attempts},
        )
        if int(action["attempts"]) >= max_attempts:
            _escalate_locked(
                conn,
                action,
                actor=actor,
                reason="max_attempts",
                now=now,
                actor_kind="human",
            )
        else:
            conn.execute(
                "UPDATE recovery_actions SET state = 'authorized', updated_at = ? WHERE id = ?",
                (now, action_id),
            )
        updated = _action(conn, action_id)
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return _ok(updated)


def escalate(
    conn: sqlite3.Connection,
    action_id: str,
    *,
    actor: str,
    reason: str,
    now: float,
    actor_kind: str = "human",
) -> dict:
    conn.execute("BEGIN IMMEDIATE")
    try:
        action = _action(conn, action_id)
        if action is None:
            conn.execute("ROLLBACK")
            return _fail("action_not_found")
        _escalate_locked(
            conn,
            action,
            actor=actor,
            reason=reason,
            now=now,
            actor_kind=actor_kind,
        )
        updated = _action(conn, action_id)
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return _ok(updated)


def restart_sweep(conn: sqlite3.Connection, *, now: float) -> int:
    """An attempt left ``executing`` by a crash is ``unknown`` until someone reconciles it."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        cursor = conn.execute(
            "UPDATE recovery_actions SET state = 'unknown', updated_at = ? WHERE state = 'executing'",
            (now,),
        )
        count = int(cursor.rowcount)
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return count


def observation_tick(conn: sqlite3.Connection, adapter: Any, *, now: float) -> dict:
    """Advance observing actions. A missing observe action counts as a pass."""
    rows = conn.execute(
        "SELECT id FROM recovery_actions WHERE observation_state = 'observing'"
        " ORDER BY created_at, id"
    ).fetchall()
    stats = {"checked": 0, "recovered": 0, "reset": 0, "escalated": 0}
    for row in rows:
        outcome = _observe_one(conn, row["id"], adapter, now)
        if outcome is None:
            continue
        stats["checked"] += 1
        if outcome in stats:
            stats[outcome] += 1
    return stats


def sweep_attempts(conn: sqlite3.Connection, adapter: Any, *, now: float) -> dict:
    """One step for each authorized execute-mode action that is still under the cap.

    Observe-mode actions are eligibility records. This sweep does not run them.
    """
    rows = conn.execute(
        "SELECT id FROM recovery_actions WHERE state = 'authorized' ORDER BY created_at, id"
    ).fetchall()
    advanced = 0
    escalated = 0
    for row in rows:
        action = _action(conn, row["id"])
        if action is None or action["state"] != "authorized" or action["mode"] != "execute":
            continue
        version = _version(conn, action["runbook_id"], int(action["runbook_version"]))
        max_attempts = int(version["max_attempts"]) if version else 3
        if int(action["attempts"]) >= max_attempts:
            result = escalate(
                conn,
                action["id"],
                actor="recovery",
                reason="max_attempts",
                now=now,
                actor_kind="system",
            )
            if result["ok"] and result["action"]["state"] == "escalated":
                escalated += 1
            continue
        result = advance(conn, action["id"], adapter, now=now)
        if not result["ok"]:
            continue
        advanced += 1
        if result["action"]["state"] == "escalated":
            escalated += 1
    return {"advanced": advanced, "escalated": escalated}


def list_actions(conn: sqlite3.Connection, incident_id: str) -> dict | None:
    """Actions for one incident, or ``None`` when the incident does not exist."""
    found = conn.execute("SELECT 1 FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    if found is None:
        return None
    actions = []
    for row in conn.execute(
        "SELECT * FROM recovery_actions WHERE incident_id = ? ORDER BY created_at, id",
        (incident_id,),
    ):
        item = dict(row)
        attempts = [
            dict(attempt)
            for attempt in conn.execute(
                "SELECT id, attempt, state, output, started_at, finished_at"
                " FROM recovery_attempts WHERE action_id = ? ORDER BY attempt",
                (row["id"],),
            )
        ]
        for attempt in attempts:
            attempt["output"] = _clip(str(attempt.get("output") or ""), 2000)
        item["attempts"] = attempts
        item["attempt_count"] = len(attempts)
        actions.append(item)
    return {"actions": actions}


def _claim(conn: sqlite3.Connection, action_id: str, now: float) -> dict:
    conn.execute("BEGIN IMMEDIATE")
    try:
        action = _action(conn, action_id)
        if action is None:
            conn.execute("ROLLBACK")
            return _fail("action_not_found")
        if action["mode"] != "execute":
            conn.execute("ROLLBACK")
            return _fail("mode_not_execute")
        if action["state"] == "unknown":
            conn.execute("ROLLBACK")
            return _fail("must_reconcile")
        if action["state"] != "authorized":
            conn.execute("ROLLBACK")
            return _fail("not_authorized")
        version = _version(conn, action["runbook_id"], int(action["runbook_version"]))
        max_attempts = int(version["max_attempts"]) if version else 3
        if int(action["attempts"]) >= max_attempts:
            _escalate_locked(
                conn,
                action,
                actor="recovery",
                reason="max_attempts",
                now=now,
                actor_kind="system",
            )
            updated = _action(conn, action_id)
            conn.execute("COMMIT")
            return _ok(updated)
        attempt_n = int(action["attempts"]) + 1
        cursor = conn.execute(
            "UPDATE recovery_actions SET state = 'executing', attempts = ?, updated_at = ?"
            " WHERE id = ? AND state = 'authorized'",
            (attempt_n, now, action_id),
        )
        if cursor.rowcount != 1:
            current = _action(conn, action_id)
            conn.execute("ROLLBACK")
            if current and current["state"] == "unknown":
                return _fail("must_reconcile")
            return _fail("not_authorized")
        attempt_id = db.new_id()
        conn.execute(
            "INSERT INTO recovery_attempts"
            " (id, action_id, attempt, state, output, started_at, finished_at)"
            " VALUES (?, ?, ?, 'executing', '', ?, NULL)",
            (attempt_id, action_id, attempt_n, now),
        )
        claimed = _action(conn, action_id)
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return {
        "ok": True,
        "run": True,
        "action": claimed,
        "attempt_id": attempt_id,
        "max_attempts": max_attempts,
    }


def _finish_attempt(
    conn: sqlite3.Connection,
    action: dict,
    attempt_id: str,
    max_attempts: int,
    state: str,
    output: str,
    now: float,
) -> dict:
    outcome = (state or "").strip().lower()
    if outcome not in _ATTEMPT_STATES:
        outcome = "unknown"
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "UPDATE recovery_attempts SET state = ?, output = ?, finished_at = ? WHERE id = ?",
            (outcome, _clip(output), now, attempt_id),
        )
        current = _action(conn, action["id"])
        if current is None:
            conn.execute("COMMIT")
            return _fail("action_not_found")
        if current["state"] != "executing":
            conn.execute("COMMIT")
            return _ok(current)
        if outcome == "succeeded":
            _succeed_locked(conn, current, now)
        elif outcome == "failed":
            if int(current["attempts"]) >= max_attempts:
                _escalate_locked(
                    conn,
                    current,
                    actor="recovery",
                    reason="max_attempts",
                    now=now,
                    actor_kind="system",
                )
            else:
                conn.execute(
                    "UPDATE recovery_actions SET state = 'authorized', updated_at = ?"
                    " WHERE id = ? AND state = 'executing'",
                    (now, current["id"]),
                )
        else:
            conn.execute(
                "UPDATE recovery_actions SET state = 'unknown', updated_at = ?"
                " WHERE id = ? AND state = 'executing'",
                (now, current["id"]),
            )
        updated = _action(conn, current["id"])
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return _ok(updated)


def _succeed_locked(conn: sqlite3.Connection, action: dict, now: float) -> None:
    detail = {
        "action_id": action["id"],
        "action_kind": action["action_kind"],
        "action_name": action["action_name"],
        "target": action["target"],
    }
    if action["action_kind"] == "rollback":
        conn.execute(
            "UPDATE recovery_actions"
            " SET state = 'succeeded', observation_state = '', observe_started_at = NULL,"
            " updated_at = ? WHERE id = ? AND state = 'executing'",
            (now, action["id"]),
        )
        _move_incident(
            conn,
            action["incident_id"],
            "open",
            now=now,
            kind="recovery.rolled_back",
            action_id=action["id"],
            detail=detail,
        )
        return
    conn.execute(
        "UPDATE recovery_actions"
        " SET state = 'succeeded', observation_state = 'observing', observe_started_at = ?,"
        " updated_at = ? WHERE id = ? AND state = 'executing'",
        (now, now, action["id"]),
    )
    _move_incident(
        conn,
        action["incident_id"],
        "recovering",
        now=now,
        kind="recovery.execute",
        action_id=action["id"],
        detail=detail,
    )


def _observe_one(conn: sqlite3.Connection, action_id: str, adapter: Any, now: float) -> str | None:
    action = _action(conn, action_id)
    if action is None or action["observation_state"] != "observing":
        return None
    version = _version(conn, action["runbook_id"], int(action["runbook_version"]))
    check = _observe_name(_loads(version["actions"]) if version else "[]")
    output = ""
    if check:
        try:
            state, output = adapter.observe(action["target"], check)
        except Exception as exc:  # noqa: BLE001 - a probe that crashes counts as a failed check
            state, output = "unknown", str(exc)
        passed = (state or "").strip().lower() == "succeeded"
    else:
        passed = True
    conn.execute("BEGIN IMMEDIATE")
    try:
        current = _action(conn, action_id)
        if current is None or current["observation_state"] != "observing":
            conn.execute("ROLLBACK")
            return None
        started = current["observe_started_at"]
        if started is None:
            started = now
            conn.execute(
                "UPDATE recovery_actions SET observe_started_at = ? WHERE id = ?",
                (now, action_id),
            )
        window = int(version["observe_window_s"]) if version else 300
        elapsed = float(now) - float(started)
        detail = {
            "action_id": action_id,
            "check": check,
            "output": _clip(output, 500),
        }
        if passed and elapsed >= window:
            conn.execute(
                "UPDATE recovery_actions SET observation_state = 'recovered', updated_at = ?"
                " WHERE id = ?",
                (now, action_id),
            )
            _move_incident(
                conn,
                current["incident_id"],
                "recovered",
                now=now,
                kind="recovery.recovered",
                action_id=action_id,
                detail=detail,
            )
            outcome = "recovered"
        elif not passed and elapsed >= window:
            _escalate_locked(
                conn,
                current,
                actor="recovery",
                reason="observation_failed",
                now=now,
                actor_kind="system",
            )
            outcome = "escalated"
        elif not passed:
            conn.execute(
                "UPDATE recovery_actions SET observe_started_at = ?, updated_at = ? WHERE id = ?",
                (now, now, action_id),
            )
            outcome = "reset"
        else:
            outcome = "pending"
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return outcome


def _escalate_locked(
    conn: sqlite3.Connection,
    action: dict,
    *,
    actor: str,
    reason: str,
    now: float,
    actor_kind: str,
) -> None:
    observation = (
        "escalated" if action["observation_state"] == "observing" else action["observation_state"]
    )
    conn.execute(
        "UPDATE recovery_actions SET state = 'escalated', observation_state = ?, updated_at = ?"
        " WHERE id = ?",
        (observation, now, action["id"]),
    )
    _move_incident(
        conn,
        action["incident_id"],
        "escalated",
        now=now,
        kind="recovery.escalated",
        action_id=action["id"],
        detail={
            "action_id": action["id"],
            "action_name": action["action_name"],
            "reason": reason,
        },
    )
    _ledger(
        conn,
        action["id"],
        kind="escalate",
        decision="escalated",
        actor=actor,
        reason=reason,
        actor_kind=actor_kind,
        evidence={"reason": reason},
    )


def _validate_new(
    conn: sqlite3.Connection,
    *,
    incident_id: str,
    runbook_id: str,
    version: int,
    action_kind: str,
    action_name: str,
    target: str,
    targets: dict[str, str],
) -> str:
    incident = conn.execute("SELECT 1 FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    if incident is None:
        return "incident_not_found"
    row = conn.execute(
        "SELECT actions, rollback FROM runbook_versions"
        " WHERE runbook_id = ? AND version = ? AND state = 'enabled'",
        (runbook_id, version),
    ).fetchone()
    if row is None:
        return "runbook_version_not_enabled"
    catalog = row["actions"] if action_kind == "execute" else row["rollback"]
    names = [
        str(item.get("name"))
        for item in _loads(catalog)
        if isinstance(item, dict) and str(item.get("name") or "").strip()
    ]
    if action_name not in names:
        return "action_not_in_runbook"
    if target not in targets:
        return "target_not_configured"
    return ""


def _move_incident(
    conn: sqlite3.Connection,
    incident_id: str,
    state: str,
    *,
    now: float,
    kind: str,
    action_id: str,
    detail: dict,
) -> None:
    if state == "recovered":
        conn.execute(
            "UPDATE incidents SET state = ?, updated_at = ?, recovered_at = ? WHERE id = ?",
            (state, now, now, incident_id),
        )
    else:
        conn.execute(
            "UPDATE incidents SET state = ?, updated_at = ? WHERE id = ?",
            (state, now, incident_id),
        )
    exists = conn.execute(
        "SELECT 1 FROM incident_events"
        " WHERE incident_id = ? AND kind = ? AND source = 'recovery' AND external_id = ?",
        (incident_id, kind, action_id),
    ).fetchone()
    if exists is None:
        conn.execute(
            "INSERT INTO incident_events"
            " (id, incident_id, kind, source, external_id, detail, created_at)"
            " VALUES (?, ?, ?, 'recovery', ?, ?, ?)",
            (
                db.new_id(),
                incident_id,
                kind,
                action_id,
                json.dumps(detail, ensure_ascii=False),
                now,
            ),
        )


def _mark_attempts_failed(conn: sqlite3.Connection, action_id: str, now: float) -> None:
    rows = conn.execute(
        "SELECT id, state, output FROM recovery_attempts"
        " WHERE action_id = ? AND state IN ('unknown', 'timeout', 'executing')",
        (action_id,),
    ).fetchall()
    for row in rows:
        output = f"[{row['state']}] {row['output'] or ''}".strip()
        conn.execute(
            "UPDATE recovery_attempts SET state = 'failed', output = ?, finished_at = ?"
            " WHERE id = ?",
            (_clip(output), now, row["id"]),
        )


def _ledger(
    conn: sqlite3.Connection,
    action_id: str,
    *,
    kind: str,
    decision: str,
    actor: str,
    reason: str = "",
    actor_kind: str = "human",
    evidence: dict | None = None,
) -> dict:
    return store.record_authorization(
        conn,
        work_kind=_WORK,
        work_id=action_id,
        kind=kind,
        decision=decision,
        actor=actor,
        actor_kind=actor_kind,
        source=_WORK,
        scope=_SCOPE,
        reason=reason,
        evidence=evidence,
        decision_id=f"{action_id}:{kind}",
    )


def _action(conn: sqlite3.Connection, action_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM recovery_actions WHERE id = ?", (action_id,)).fetchone()
    return dict(row) if row is not None else None


def _action_by_key(conn: sqlite3.Connection, idempotency_key: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM recovery_actions WHERE idempotency_key = ?",
        (idempotency_key,),
    ).fetchone()
    return dict(row) if row is not None else None


def _version(conn: sqlite3.Connection, runbook_id: str, version: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM runbook_versions WHERE runbook_id = ? AND version = ?",
        (runbook_id, version),
    ).fetchone()
    return dict(row) if row is not None else None


def _observe_name(actions: list) -> str:
    for item in actions:
        if (
            isinstance(item, dict)
            and item.get("kind") == "observe"
            and str(item.get("name") or "").strip()
        ):
            return str(item["name"])
    return ""


def _loads(value: object) -> list:
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    return parsed if isinstance(parsed, list) else []


def _ok(action: dict | None) -> dict:
    return {"ok": True, "action": action}


def _fail(reason: str) -> dict:
    return {"ok": False, "reason": reason}


def _clip(text: str, limit: int = 8000) -> str:
    if len(text) <= limit:
        return text
    return text[-limit:]


def _child_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key.upper() in _ENV_ALLOW}


def _kill(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        proc.kill()


def _load_module(spec: str, cfg: Any) -> Any:
    module_name, sep, factory_name = spec.rpartition(":")
    if not sep or not module_name or not factory_name:
        raise ValueError("recovery adapter plugin form is module:<module>:<factory>")
    try:
        module = importlib.import_module(module_name)
        factory = getattr(module, factory_name)
    except ImportError as exc:
        raise ValueError(f"cannot import recovery adapter {module_name!r}: {exc}") from exc
    except AttributeError as exc:
        raise ValueError(
            f"recovery adapter {module_name!r} has no factory {factory_name!r}"
        ) from exc
    adapter = factory(cfg)
    run = getattr(adapter, "run", None)
    observe = getattr(adapter, "observe", None)
    if not callable(run) or not callable(observe):
        raise TypeError(
            f"recovery adapter {module_name}:{factory_name} must provide run() and observe()"
        )
    return adapter


__all__ = [
    "ACTION_KINDS",
    "MODES",
    "UNSETTLED",
    "CommandAdapter",
    "advance",
    "build_adapter",
    "create_action",
    "escalate",
    "list_actions",
    "observation_tick",
    "reconcile",
    "restart_sweep",
    "sweep_attempts",
]
