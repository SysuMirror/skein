"""Optional delivery boundary. Only a trusted operator chooses the executable."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
import time
from functools import wraps
from typing import Any
from urllib.parse import urlsplit

from skein.agent import models
from skein.agent.store import AgentStore, ConflictError

_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_WAITING = {"preview": "preparing", "integrate": "integrating", "release": "releasing",
            "close": "closing", "expire": "expiring"}
PREVIEW_TTL = 7 * 86400
MAX_READY_PREVIEWS = 3
log = logging.getLogger(__name__)


def serialized(method):
    """Exclude concurrent cancellation, recheck, follow-ups and verdicts on one work item."""
    @wraps(method)
    async def run(core, work_ref, *args, **kwargs):
        work = core.store.get_work(work_ref)
        if not work:
            return await method(core, work_ref, *args, **kwargs)
        key = work["id"]
        delivery = core.delivery_for_work(work)
        busy = getattr(core, "_busy_works", None)
        if busy is not None and key in busy:
            raise ConflictError("delivery_busy")
        if delivery is not None and key in delivery.busy:
            raise ConflictError("delivery_busy")
        if busy is not None:
            busy.add(key)
        if delivery is not None:
            delivery.busy.add(key)
        try:
            return await method(core, work_ref, *args, **kwargs)
        finally:
            if busy is not None:
                busy.discard(key)
            if delivery is not None:
                delivery.busy.discard(key)
    return run


def _link(value: str) -> str:
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\s\\\x00-\x1f]", value):
        raise ValueError
    url = urlsplit(value)
    if not url.hostname or url.username is not None or url.query or url.fragment:
        raise ValueError
    if url.scheme != "https" and not (
        url.scheme == "http" and url.hostname in {"127.0.0.1", "::1", "localhost"}
    ):
        raise ValueError
    return value


class Delivery:
    def __init__(
        self, store: AgentStore, command: list[str], project: str = "", *, queue: asyncio.Lock | None = None,
    ):
        self.store = store
        self.command = command
        self.project = str(project or "")
        self.busy: set[str] = set()
        self.queue = queue or asyncio.Lock()
        # Set only by a trusted host embedding the control plane. No arbitrary upstream URLs.
        self.preview_handler = None

    def current(self, sub: dict) -> dict:
        data = self.store.delivery_state(sub["id"]) or {
            "state": "waiting", "head_sha": sub["head_sha"], "submission_id": sub["id"],
        }

        if data["state"] == "ready" and models.preview_expired(data):
            data.pop("preview_url", None)
            data["state"] = "expired"
        return data

    def public(self, sub: dict) -> dict:
        data = self.current(sub)
        data.pop("preview_url", None)
        return data

    def open_preview(self, work_ref: str, sid: str, head: str, actor: str, *, audit: bool) -> dict:
        del actor, audit
        work = self.store.get_work(work_ref)
        if not work:
            raise ValueError("work_not_found")
        sub = self.store.pending_submission_for_work(work["id"])
        if not sub or work["status"] != models.WORK_REVIEW:
            raise ConflictError("no_pending_submission")
        self.check(sub, head, sid)
        current = self.current(sub)
        if current["state"] != "ready" or not self.preview_eligible(sub):
            raise ConflictError("delivery_gate_blocked")
        return current

    def mark_opened(self, work_ref: str, sid: str, head: str, actor: str) -> dict:
        """Record that a reviewer actually opened this exact preview revision."""
        work = self.store.get_work(work_ref)
        if not work:
            raise ValueError("work_not_found")
        sub = self.store.pending_submission_for_work(work["id"])
        if not sub or work["status"] != models.WORK_REVIEW:
            raise ConflictError("no_pending_submission")
        self.check(sub, head, sid)
        current = self.current(sub)
        if current["state"] != "ready" or not self.preview_eligible(sub):
            raise ConflictError("delivery_gate_blocked")
        updated = {
            **current,
            "preview_opened_at": int(time.time()),
            "preview_opened_by": actor,
            "preview_opened_sha": sub["head_sha"],
            "preview_opened_submission": sub["id"],
        }
        self.store.save_delivery(sub, actor, updated)
        self.store.record_decision(
            actor=actor, action="preview_open", work_id=work["id"],
            session_id=sub["session_id"], args={"submission_id": sid, "head_sha": head},
            result={"ok": True},
        )
        return updated

    @staticmethod
    def preview_verified(sub: dict, state: dict) -> bool:
        return (
            str(state.get("state") or "") == "ready"
            and str(state.get("preview_opened_sha") or "") == str(sub.get("head_sha") or "")
            and str(state.get("preview_opened_submission") or "") == str(sub.get("id") or "")
            and bool(state.get("preview_opened_at"))
        )

    async def reap(self) -> None:
        for sid in self.store.due_previews(time.time()):
            sub = self.store.get_submission(sid)
            if not sub or sub["work_id"] in self.busy:
                continue
            work = self.store.get_work(str(sub["work_id"]))
            if work is None or str(work.get("project") or "") != self.project:
                continue
            if self.current(sub)["state"] not in ("expired", "expiring", "expire_failed"):
                continue
            self.busy.add(sub["work_id"])
            try:
                await self.execute("expire", sub, "system")
            except ConflictError:
                log.warning("Preview cleanup failed for %s", sid)
            finally:
                self.busy.discard(sub["work_id"])
        await self._enforce_preview_limit()

    async def run_reaper(self) -> None:
        while True:
            try:
                await self.reap()
            except Exception:
                logging.getLogger(__name__).exception("Preview cleanup failed")
            await asyncio.sleep(30)

    def check(self, sub: dict, head: str, sid: str) -> None:
        if not sid or sid != sub["id"] or not head or head != sub["head_sha"]:
            raise ConflictError("delivery_stale")

    def preview_eligible(self, sub: dict) -> bool:
        """Code, scope and test checks passed; acceptance review may still be pending."""
        result = models.effective_verification(sub)
        acceptance = result.get("acceptance") if isinstance(result.get("acceptance"), dict) else {}
        tests_state = str(acceptance.get("tests_state") or result.get("state") or "skipped")
        return (
            all(_SHA.fullmatch(sub[k]) for k in ("base_sha", "head_sha"))
            and sub["base_sha"] != sub["head_sha"]
            and tests_state == "passed"
            and models.effective_scope(sub).get("state") != "violated"
            and not self.store.pending_inbox(sub["session_id"])
        )

    def eligible(self, sub: dict) -> bool:
        result = models.effective_verification(sub)
        return (
            self.preview_eligible(sub)
            and result.get("state") == "passed"
            and (result.get("acceptance") or {}).get("state") == "passed"
        )

    async def _call(self, action: str, sub: dict) -> dict:
        payload = {"action": action, "submission_id": sub["id"], "work_id": sub["work_id"],
                   "base_sha": sub["base_sha"], "head_sha": sub["head_sha"]}
        proc = await asyncio.create_subprocess_exec(
            *self.command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=os.name == "posix",
            env={k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG") if k in os.environ},
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(json.dumps(payload).encode()), 180)
        except (TimeoutError, asyncio.CancelledError):
            with contextlib.suppress(OSError):
                if os.name == "posix":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            await proc.wait()
            raise
        if proc.returncode or len(out) > 8192:
            raise ValueError
        result = json.loads(out)
        if not isinstance(result, dict) or result.get("head_sha") != sub["head_sha"]:
            raise ValueError
        state = result.get("state")
        if action == "preview" and state == "preview_failed":
            reason = str(result.get("reason") or "").strip()[:300]
            return {"state": state, **({"reason": reason} if reason else {})}
        if action == "preview" and state == "ready" and result.get("smoke") is True:
            now = time.time()
            ready = {"state": state, "ready_at": int(now)}
            if result.get("embedded") is True:
                if not self.preview_handler or "expires_at" not in result:
                    raise ValueError
                ready["embedded"] = True
            else:
                ready["preview_url"] = _link(result["preview_url"])
            if result.get("preview_only") is True:
                ready["preview_only"] = True
            if "pr_url" in result or not ready.get("preview_only"):
                ready["pr_url"] = _link(result["pr_url"])
            expiry = int(now) + PREVIEW_TTL
            if "expires_at" in result:
                value = result["expires_at"]
                if type(value) is not int or not now < value <= now + 31 * 86400:
                    raise ValueError
                # An adapter may stop a preview earlier, never later than the core TTL.
                expiry = min(value, expiry)
            ready["expires_at"] = expiry
            return ready
        if action == "integrate" and state == "preview_failed":
            # Explicit confirmation that the provider has not attempted a push.
            return {"state": state}
        if action == "integrate" and state in ("conflict", "stale"):
            target = result["target_sha"]
            if _SHA.fullmatch(target) and target not in (sub["base_sha"], sub["head_sha"]):
                return {"state": state, "target_sha": target}
        if (action, state) in (("close", "closed"), ("integrate", "integrated"),
                               ("release", "released"), ("expire", "expired")):
            return {"state": state}
        raise ValueError

    async def execute(self, action: str, sub: dict, actor: str) -> dict:
        old = self.current(sub)
        data = {k: old[k] for k in ("submission_id", "head_sha", "pr_url", "preview_only") if k in old}
        if action == "expire" and "expires_at" in old:
            data["expires_at"] = old["expires_at"]
        self.store.save_delivery(sub, actor, {**data, "state": _WAITING[action]})
        try:
            result = await self._call(action, sub)
        except (OSError, ValueError, TypeError, KeyError, TimeoutError, RecursionError):
            result = {"state": action + "_failed"}
        self.store.save_delivery(sub, actor, {**data, **result})
        if result["state"].endswith("_failed"):
            raise ConflictError("delivery_" + result["state"])
        return {**data, **result}

    async def preview(self, sub: dict, actor: str) -> dict:
        if not self.preview_eligible(sub):
            raise ConflictError("delivery_gate_blocked")
        if self.current(sub)["state"] not in (
            "waiting", "preparing", "preview_failed", "ready", "expired", "expiring", "expire_failed",
        ):
            raise ConflictError("delivery_busy")
        result = await self.execute("preview", sub, actor)
        if result.get("state") == "ready":
            await self._enforce_preview_limit(keep=str(sub["id"]))
        return result

    def _live_previews(self) -> list[dict[str, Any]]:
        """Ready previews of this project, least recently used first."""
        live = []
        for data in self.store.delivery_records():
            if str(data.get("state") or "") != "ready" or models.preview_expired(data):
                continue
            sid = str(data.get("submission_id") or "")
            sub = self.store.get_submission(sid)
            if not sub:
                continue
            work = self.store.get_work(str(sub["work_id"]))
            if not work or str(work.get("project") or "") != self.project:
                continue
            used = max(float(data.get("preview_opened_at") or 0), float(data.get("ready_at") or 0))
            live.append({"submission_id": sid, "sub": sub, "used": used})
        live.sort(key=lambda item: (item["used"], item["submission_id"]))
        return live

    async def _enforce_preview_limit(self, keep: str = "") -> None:
        live = self._live_previews()
        excess = len(live) - MAX_READY_PREVIEWS
        for item in live:
            if excess <= 0:
                break
            sid, sub = item["submission_id"], item["sub"]
            work_id = str(sub["work_id"])
            if sid == keep or work_id in self.busy:
                continue
            self.busy.add(work_id)
            try:
                await self.execute("expire", sub, "system")
                excess -= 1
            except ConflictError:
                log.warning("Preview eviction failed for %s", sid)
            finally:
                self.busy.discard(work_id)

    async def integrate(self, sub: dict, actor: str) -> dict:
        async with self.queue:
            state = self.current(sub)["state"]
            if state in ("integrated", "stale", "conflict"):
                return self.current(sub)
            if state not in ("ready", "integrate_failed", "integrating") or not self.eligible(sub):
                raise ConflictError("delivery_gate_blocked")
            if self.current(sub).get("preview_only"):
                return await self.execute("close", sub, actor)
            return await self.execute("integrate", sub, actor)

    async def close(self, sub: dict, actor: str) -> None:
        state = self.current(sub)["state"]
        if state in ("integrating", "integrate_failed", "integrated"):
            raise ConflictError("delivery_reconcile_required")
        if state not in ("waiting", "closed"):
            await self.execute("close", sub, actor)

    async def release(self, sub: dict, actor: str) -> dict:
        async with self.queue:
            if sub["status"] != models.SUBMISSION_APPROVED or self.current(sub)["state"] not in (
                "integrated", "releasing", "release_failed",
            ):
                raise ConflictError("delivery_not_integrated")
            return await self.execute("release", sub, actor)
