"""Optional delivery boundary. Only a trusted operator chooses the executable."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import signal
from functools import wraps
from urllib.parse import urlsplit

from skein.agent import models
from skein.agent.store import AgentStore, ConflictError

_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_WAITING = {"preview": "preparing", "integrate": "integrating", "release": "releasing",
            "close": "closing"}


def serialized(method):
    """Exclude concurrent cancellation, recheck and verdicts on one work item."""
    @wraps(method)
    async def run(core, work_ref, *args, **kwargs):
        delivery = core.delivery
        work = delivery and core.store.get_work(work_ref)
        if not work:
            return await method(core, work_ref, *args, **kwargs)
        key = work["id"]
        if key in delivery.busy:
            raise ConflictError("delivery_busy")
        delivery.busy.add(key)
        try:
            return await method(core, work_ref, *args, **kwargs)
        finally:
            delivery.busy.remove(key)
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
    def __init__(self, store: AgentStore, command: list[str]):
        self.store = store
        self.command = command
        self.busy: set[str] = set()
        self.queue = asyncio.Lock()

    def current(self, sub: dict) -> dict:
        return self.store.delivery_state(sub["id"]) or {
            "state": "waiting", "head_sha": sub["head_sha"], "submission_id": sub["id"],
        }

    def check(self, sub: dict, head: str, sid: str) -> None:
        if not sid or sid != sub["id"] or not head or head != sub["head_sha"]:
            raise ConflictError("delivery_stale")

    def eligible(self, sub: dict) -> bool:
        result = models.effective_verification(sub)
        return (
            all(_SHA.fullmatch(sub[k]) for k in ("base_sha", "head_sha"))
            and sub["base_sha"] != sub["head_sha"]
            and result.get("state") == "passed"
            and (result.get("acceptance") or {}).get("state") == "passed"
            and models.effective_scope(sub).get("state") != "violated"
            and not self.store.pending_inbox(sub["session_id"])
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
        if action == "preview" and state == "ready" and result.get("smoke") is True:
            return {"state": state, "preview_url": _link(result["preview_url"]),
                    "pr_url": _link(result["pr_url"])}
        if action == "integrate" and state == "preview_failed":
            # Explicit confirmation that the provider has not attempted a push.
            return {"state": state}
        if action == "integrate" and state in ("conflict", "stale"):
            target = result["target_sha"]
            if _SHA.fullmatch(target) and target not in (sub["base_sha"], sub["head_sha"]):
                return {"state": state, "target_sha": target}
        if (action, state) in (("close", "closed"), ("integrate", "integrated"),
                               ("release", "released")):
            return {"state": state}
        raise ValueError

    async def execute(self, action: str, sub: dict, actor: str) -> dict:
        old = self.current(sub)
        data = {k: old[k] for k in ("submission_id", "head_sha", "pr_url") if k in old}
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
        if not self.eligible(sub):
            raise ConflictError("delivery_gate_blocked")
        if self.current(sub)["state"] not in ("waiting", "preparing", "preview_failed", "ready"):
            raise ConflictError("delivery_busy")
        return await self.execute("preview", sub, actor)

    async def integrate(self, sub: dict, actor: str) -> dict:
        async with self.queue:
            state = self.current(sub)["state"]
            if state in ("integrated", "stale", "conflict"):
                return self.current(sub)
            if state not in ("ready", "integrate_failed", "integrating") or not self.eligible(sub):
                raise ConflictError("delivery_gate_blocked")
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
