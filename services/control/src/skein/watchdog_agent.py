"""External Watchdog control loop.

The watchdog never opens the domain database. It polls facts over HTTP, files tickets for
new deterministic signals when enabled, and — with ``SKEIN_WATCHDOG_AGENT=1`` — asks a model
to review the bounded brief (signals, active dispatches, recent failures, open findings)
and reports durable findings through the control plane. Model-proposed actions are limited
to recording a finding or opening a watchdog ticket; the control plane validates and audits
each one.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import urllib.error
import urllib.request

from skein.config import Config
from skein.llm import ChatModel, ModelError, OpenAICompatModel, parse_json_object

log = logging.getLogger("skein.watchdog")

AGENT_SYSTEM = """You are Skein's independent Watchdog agent. You monitor active work and
report concrete problems that need attention; you do not edit code or operate the domain
database. Use only the facts in the brief (signals, active dispatches, recent failures,
open worker reports/escalations and open findings). Worker reports are upward feedback from
employees or verification: treat unresolved escalations as important context and do not
repeat an already open finding with the same dedup_key.

Reply with one JSON object:
{"reply": "short internal note", "findings": [{"dedup_key": "...", "severity": "info|warning|critical", "target_kind": "dispatch|ticket|node|signal|thread|service", "target_id": "...", "ticket_id": "...", "dispatch_id": "...", "node_id": "...", "signal_kind": "...", "summary": "...", "detail": "...", "action": "note|file_ticket", "title": "...", "text": "..."}]}
Rules:
- Report a finding only when the brief supports it; return an empty findings list when
  everything looks healthy or you cannot tell.
- "note" records the finding for an operator. "file_ticket" also opens a watchdog ticket;
  use it for actionable problems such as a stalled or failed dispatch, a missing worker
  result, or a loop that is clearly going nowhere.
- Never invent ids or claim work was changed. Keep summaries concrete and under 200 chars.
"""

MAX_FINDINGS = 10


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

    def brief(self, limit: int = 20) -> dict:
        return self._call("GET", f"/internal/watchdog/brief?limit={int(limit)}")

    def findings(self, state: str = "open", limit: int = 50) -> list[dict]:
        path = f"/internal/watchdog/findings?state={state}&limit={int(limit)}"
        return list(self._call("GET", path).get("findings") or [])

    def report_finding(self, finding: dict) -> dict:
        body = {
            "summary": str(finding.get("summary") or ""),
            "detail": finding.get("detail") if isinstance(finding.get("detail"), dict) else {},
            "severity": str(finding.get("severity") or "info"),
            "target_kind": str(finding.get("target_kind") or "dispatch"),
            "target_id": str(finding.get("target_id") or ""),
            "ticket_id": str(finding.get("ticket_id") or ""),
            "dispatch_id": str(finding.get("dispatch_id") or ""),
            "node_id": str(finding.get("node_id") or ""),
            "signal_kind": str(finding.get("signal_kind") or ""),
            "source": str(finding.get("source") or "model"),
            "action": str(finding.get("action") or "note"),
            "model": str(finding.get("model") or ""),
            "dedup_key": str(finding.get("dedup_key") or ""),
            "run_id": str(finding.get("run_id") or ""),
        }
        return self._call("POST", "/internal/watchdog/findings", body)

    def resolve_finding(
        self, finding_id: str, *, state: str = "resolved", note: str = ""
    ) -> dict:
        return self._call(
            "POST",
            f"/internal/watchdog/findings/{finding_id}/resolve",
            {"state": state, "note": note},
        )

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

    def file_model_finding(self, finding: dict) -> dict:
        key = str(finding.get("dedup_key") or "")
        summary = str(finding.get("summary") or "Watchdog finding")
        title = str(finding.get("title") or f"Watchdog: {summary}")[:200]
        detail = finding.get("detail")
        text = str(finding.get("text") or "").strip()
        if not text:
            text = summary
            if detail:
                text += "\n" + json.dumps(detail, ensure_ascii=False)
        return self._call(
            "POST",
            "/internal/triggers",
            {
                "source": "watchdog",
                "external_id": f"model:{key}",
                "thread_key": "watchdog:model",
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


def _dedup_key(item: dict) -> str:
    given = str(item.get("dedup_key") or "").strip()
    if given:
        return given[:200]
    parts = [
        str(item.get("target_kind") or "dispatch"),
        str(item.get("target_id") or ""),
        str(item.get("signal_kind") or ""),
        str(item.get("summary") or "").strip().lower(),
    ]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:24]


def normalise_findings(raw: object, *, model: str = "", run_id: str = "") -> list[dict]:
    """Validate and bound model-proposed findings before they reach the control plane."""
    if not isinstance(raw, list):
        return []
    findings: list[dict] = []
    for item in raw[:MAX_FINDINGS]:
        if not isinstance(item, dict):
            continue
        summary = " ".join(str(item.get("summary") or "").split())[:400]
        if not summary:
            continue
        severity = str(item.get("severity") or "info").strip().lower()
        if severity not in ("info", "warning", "critical"):
            severity = "info"
        target_kind = str(item.get("target_kind") or "dispatch").strip().lower()
        if target_kind not in ("dispatch", "ticket", "node", "signal", "thread", "service"):
            target_kind = "dispatch"
        action = str(item.get("action") or "note").strip().lower()
        if action not in ("note", "file_ticket"):
            action = "note"
        finding = {
            "dedup_key": _dedup_key(item),
            "severity": severity,
            "target_kind": target_kind,
            "target_id": str(item.get("target_id") or "")[:64],
            "ticket_id": str(item.get("ticket_id") or "")[:64],
            "dispatch_id": str(item.get("dispatch_id") or "")[:64],
            "node_id": str(item.get("node_id") or "")[:64],
            "signal_kind": str(item.get("signal_kind") or "")[:64],
            "summary": summary,
            "detail": item.get("detail") if isinstance(item.get("detail"), dict) else {},
            "source": "model",
            "action": action,
            "model": model[:80],
            "run_id": run_id[:64],
        }
        if action == "file_ticket":
            finding["title"] = str(item.get("title") or "")[:200]
            finding["text"] = str(item.get("text") or "")[:4000]
        findings.append(finding)
    return findings


async def _complete(
    llm: ChatModel, model: str, brief: dict
) -> str:
    messages = [
        {"role": "system", "content": AGENT_SYSTEM},
        {
            "role": "user",
            "content": "Watchdog brief:\n" + json.dumps(brief, ensure_ascii=False),
        },
    ]
    result = await llm.complete(model, messages)
    return str(result.content or "")


def analyse_brief(
    brief: dict, llm: ChatModel, model: str, *, run_id: str = ""
) -> list[dict]:
    """Ask the model for findings against one brief; raises ModelError on gateway failure."""
    content = asyncio.run(_complete(llm, model, brief))
    parsed = parse_json_object(content) or {}
    if not parsed and content.strip():
        try:
            loaded = json.loads(content)
            if isinstance(loaded, dict):
                parsed = loaded
        except ValueError:
            parsed = {}
    return normalise_findings(parsed.get("findings"), model=model, run_id=run_id)


def apply_findings(
    client: ControlClient, findings: list[dict], *, file_tickets: bool = True
) -> list[dict]:
    """Report findings and open watchdog tickets for new actionable ones."""
    reported: list[dict] = []
    for finding in findings:
        try:
            response = client.report_finding(finding)
        except (urllib.error.URLError, OSError, ValueError):
            log.exception("failed to report a watchdog finding")
            continue
        created = bool(response.get("created"))
        stored = response.get("finding") if isinstance(response.get("finding"), dict) else {}
        entry = {"finding": stored or finding, "created": created, "ticket_filed": False}
        if (
            created
            and file_tickets
            and str(finding.get("action") or "") == "file_ticket"
        ):
            try:
                client.file_model_finding({**finding, "dedup_key": finding["dedup_key"]})
                entry["ticket_filed"] = True
            except (urllib.error.URLError, OSError, ValueError):
                log.exception("failed to file a watchdog finding ticket")
        reported.append(entry)
    return reported


def analyse_once(
    client: ControlClient,
    llm: ChatModel,
    model: str,
    *,
    file_tickets: bool = True,
    run_id: str = "",
) -> list[dict]:
    """One Watchdog agent pass: read brief, ask the model, report bounded findings."""
    brief = client.brief()
    if not (
        brief.get("signals")
        or brief.get("active_dispatches")
        or brief.get("recent_failed")
        or brief.get("open_findings")
    ):
        return []
    findings = analyse_brief(brief, llm, model, run_id=run_id)
    return apply_findings(client, findings, file_tickets=file_tickets)


def run_forever(
    client: ControlClient,
    *,
    interval: int,
    tickets: bool,
    llm: ChatModel | None = None,
    model: str = "",
    agent: bool = False,
) -> None:
    seen: set[str] = set()
    log.info(
        "watchdog started: interval=%ss tickets=%s agent=%s", interval, tickets, agent
    )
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
            if agent and llm is not None and model:
                try:
                    reported = analyse_once(client, llm, model, file_tickets=tickets)
                    if reported:
                        log.info("watchdog findings reported: %s", len(reported))
                except (ModelError, urllib.error.URLError, OSError, ValueError):
                    log.exception("watchdog agent pass failed")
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
    llm: ChatModel | None = None
    model = cfg.watchdog_model or cfg.router_model
    if cfg.watchdog_agent:
        if cfg.llm_base and cfg.llm_key and model:
            llm = OpenAICompatModel(
                cfg.llm_base,
                cfg.llm_key,
                max_tokens=cfg.llm_max_tokens,
                extra_body=cfg.llm_extra_body,
            )
        else:
            log.warning(
                "SKEIN_WATCHDOG_AGENT needs SKEIN_LLM_BASE, SKEIN_LLM_KEY and a model"
            )
    run_forever(
        client,
        interval=cfg.watchdog_interval,
        tickets=cfg.watchdog_tickets,
        llm=llm,
        model=model,
        agent=bool(cfg.watchdog_agent and llm is not None and model),
    )


if __name__ == "__main__":
    main()
