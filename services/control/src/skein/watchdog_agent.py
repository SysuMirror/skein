"""External watchdog: fetch facts over HTTP and optionally file tickets.

The watchdog never opens the domain database and never edits prompts. The control plane
computes the signals; this process only polls them and, when enabled, submits a trigger for
each new one. Trigger idempotency makes repeated submissions harmless.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request

from skein.config import Config

log = logging.getLogger("skein.watchdog")


class ControlClient:
    def __init__(self, base: str, token: str, timeout: float = 8.0) -> None:
        self._base = base.rstrip("/")
        self._token = token
        self._timeout = timeout

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        request = urllib.request.Request(
            self._base + path,
            data=data,
            method=method,
            headers={
                "Content-Type": "application/json",
                "X-Skein-Token": self._token,
                "User-Agent": "skein-watchdog",
            },
        )
        with urllib.request.urlopen(request, timeout=self._timeout) as response:
            return json.loads(response.read() or b"{}")

    def signals(self) -> list[dict]:
        return list(self._call("GET", "/internal/signals").get("signals") or [])

    def file_trigger(self, signal: dict) -> dict:
        kind = str(signal.get("kind") or "unknown")
        title = _title(signal)
        text = json.dumps(signal, ensure_ascii=False)
        return self._call(
            "POST",
            "/internal/triggers",
            {
                "source": "watchdog",
                "external_id": f"{kind}:{signal.get('id')}",
                "thread_key": f"watchdog:{kind}",
                "title": title,
                "text": text,
                "mentioned": True,
                "actor": "watchdog",
            },
        )


def _title(signal: dict) -> str:
    kind = str(signal.get("kind") or "unknown")
    if kind == "dispatch_timeout":
        return f"Dispatch timeout: ticket {signal.get('ticket_id')} on node {signal.get('node_id')}"
    if kind == "dispatch_failed":
        return f"Dispatch failed: ticket {signal.get('ticket_id')} on node {signal.get('node_id')}"
    if kind == "node_offline_with_work":
        return f"Node offline with work: {signal.get('node_id')} / {signal.get('ticket_id')}"
    return f"Watchdog signal: {kind}"


def observe(client: ControlClient, seen: set[str]) -> list[dict]:
    fresh: list[dict] = []
    for signal in client.signals():
        key = f"{signal.get('kind')}:{signal.get('id')}"
        if key in seen:
            continue
        seen.add(key)
        fresh.append(signal)
    return fresh


def run_forever(client: ControlClient, *, interval: int, tickets: bool) -> None:
    seen: set[str] = set()
    log.info("watchdog started: interval=%ss tickets=%s", interval, tickets)
    while True:
        try:
            fresh = observe(client, seen)
            if fresh:
                log.info("watchdog fresh signals: %s", len(fresh))
            if tickets:
                for signal in fresh:
                    try:
                        client.file_trigger(signal)
                    except (urllib.error.URLError, OSError, ValueError):
                        log.exception("failed to file a watchdog trigger")
        except (urllib.error.URLError, OSError, ValueError):
            log.exception("watchdog poll failed")
        time.sleep(max(10, interval))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = Config.from_env()
    if not cfg.watchdog:
        log.info("SKEIN_WATCHDOG is off")
        return
    if not cfg.control_url or not cfg.token:
        log.warning("SKEIN_CONTROL_URL or SKEIN_TOKEN is missing; watchdog cannot poll")
        return
    client = ControlClient(cfg.control_url, cfg.token)
    run_forever(client, interval=cfg.watchdog_interval, tickets=cfg.watchdog_tickets)


if __name__ == "__main__":
    main()
