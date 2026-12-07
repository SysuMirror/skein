#!/usr/bin/env python3
"""Pilot acceptance driver: structured evidence for the P0 delivery walkthrough.

Standard library only. Talks to a *real* pilot control plane (never fakes): the
commands are the seven sections of docs/pilot-acceptance.md. Evidence is JSON on
stdout; progress and failures go to stderr. The master token is read from the
environment (``--token-env``, default ``SKEIN_TOKEN``) and is never printed.

Commands:

  preflight                 ready check, node online, repo target served
  deliver                   ingest + dispatch + wait for review; prints the evidence
  verify                    gates on a ticket in review: verifications passed, remote
                            branch head == receipt head, draft PR base/head, machine
                            review refused (403)
  followup                  a second trigger on the same thread; reports the outcome
  expect-stale              reviewing a superseded candidate must fail with 409

Exit code 0 = the section passed; 1 = a check failed; 2 = usage/environment error.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


def out_progress(message: str) -> None:
    print(message, file=sys.stderr)


class Control:
    def __init__(self, base: str, token: str, review_headers: dict[str, str] | None = None) -> None:
        self.base = base.rstrip("/")
        self.token = token
        self.review_headers = review_headers or {}

    def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        query: str = "",
        human: bool = False,
    ) -> tuple[int, Any]:
        data = json.dumps(body).encode() if body is not None else None
        # A human request must not carry the master token: the middleware prefers
        # it, and review is human-only.
        headers = {"Content-Type": "application/json"}
        if human:
            headers.update(self.review_headers)
        else:
            headers["X-Skein-Token"] = self.token
        request = urllib.request.Request(
            self.base + path + query,
            data=data,
            method=method,
            headers=headers,
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read().decode("utf-8", "replace")
                return response.status, (json.loads(raw) if raw.strip() else None)
        except urllib.error.HTTPError as error:
            raw = error.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(raw) if raw.strip() else None
            except json.JSONDecodeError:
                parsed = raw
            return error.code, parsed
        except (urllib.error.URLError, OSError) as error:
            # A driver's contract is JSON evidence and a clean exit, never a traceback:
            # main() turns RuntimeError into that.
            raise RuntimeError(
                f"{method} {path}: control plane unreachable at {self.base}: {error}"
            ) from error


def git(repo: str, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if done.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {done.stderr.strip()[:300]}")
    return done.stdout.strip()


def wait_for_review(control: Control, ticket_id: str, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status, detail = control.request("GET", f"/internal/tickets/{ticket_id}")
        if status != 200:
            raise RuntimeError(f"ticket detail returned {status}: {detail}")
        state = detail["ticket"]["status"]
        if state == "review":
            return detail
        if state in ("rejected", "done"):
            raise RuntimeError(f"ticket reached final state {state} before review")
        time.sleep(1.0)
    raise RuntimeError(f"ticket {ticket_id} did not reach review within {timeout:.0f}s")


def cmd_preflight(control: Control, args: argparse.Namespace) -> dict:
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: Any) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        out_progress(f"{'ok  ' if ok else 'FAIL'} {name}: {detail}")

    try:
        with urllib.request.urlopen(control.base + "/health/ready", timeout=5) as response:
            check("ready", response.status == 200, response.status)
    except (urllib.error.URLError, OSError) as error:
        check("ready", False, str(error))

    try:
        status, detail = control.request("GET", "/internal/nodes")
    except RuntimeError as error:
        # Preflight reports an unreachable control plane as a failed check, not a crash.
        status, detail = 0, {"error": str(error)}
    nodes = (detail or {}).get("nodes", []) if status == 200 else []
    check("nodes", status == 200 and bool(nodes), [node.get("id") for node in nodes])
    if args.node:
        wanted = [node for node in nodes if node.get("id") == args.node]
        check(
            "node-online",
            bool(wanted) and wanted[0].get("status") == "online",
            {node.get("id"): node.get("status") for node in nodes},
        )
    if args.repo_target:
        served = {target for node in nodes for target in (node.get("repo_targets") or [])}
        check("repo-target", args.repo_target in served, sorted(served))

    return {"section": "preflight", "ok": all(item["ok"] for item in checks), "checks": checks}


def cmd_deliver(control: Control, args: argparse.Namespace) -> dict:
    external_id = args.external_id or f"pilot-{time.strftime('%Y%m%dT%H%M%SZ')}-{os.getpid()}"
    status, created = control.request(
        "POST",
        "/internal/triggers",
        {
            "source": "pilot",
            "external_id": external_id,
            "thread_key": args.thread_key or external_id,
            "title": args.title,
            "text": args.text or args.title,
            "mentioned": True,
        },
    )
    if status != 200:
        raise RuntimeError(f"trigger ingest returned {status}: {created}")
    ticket_id = created["ticket_id"]
    out_progress(f"ticket {ticket_id} ingested ({external_id})")

    deadline = time.monotonic() + args.dispatch_timeout
    dispatched: Any = None
    query = (
        f"?repo_target={urllib.parse.quote(args.repo_target, safe='')}"
        if args.repo_target
        else ""
    )
    while time.monotonic() < deadline:
        status, dispatched = control.request(
            "POST", f"/internal/tickets/{ticket_id}/dispatch", None, query
        )
        if status == 200 and (dispatched or {}).get("ok"):
            break
        time.sleep(1.0)
    else:
        raise RuntimeError(f"dispatch did not succeed: {dispatched}")
    out_progress(f"dispatched to {(dispatched or {}).get('worker_id')}")

    detail = wait_for_review(control, ticket_id, args.timeout)
    receipt = detail.get("receipt") or {}
    return {
        "section": "deliver",
        "ok": True,
        "ticket_id": ticket_id,
        "external_id": external_id,
        "thread_key": args.thread_key or external_id,
        "status": detail["ticket"]["status"],
        "receipt": {
            "head_sha": receipt.get("head_sha"),
            "branch": receipt.get("branch"),
            "candidate_id": receipt.get("candidate_id"),
            "dispatch_id": receipt.get("dispatch_id"),
            "verification_state": (detail.get("review") or {}).get("verification_state"),
            "control_verification_state": (detail.get("review") or {}).get(
                "control_verification_state"
            ),
            "pr_url": receipt.get("pr_url"),
            "pr_base": receipt.get("pr_base"),
            "pushed": receipt.get("pushed"),
            "push_error": receipt.get("push_error"),
        },
    }


def cmd_verify(control: Control, args: argparse.Namespace) -> dict:
    status, detail = control.request("GET", f"/internal/tickets/{args.ticket}")
    if status != 200:
        raise RuntimeError(f"ticket detail returned {status}: {detail}")
    receipt = detail.get("receipt") or {}
    review = detail.get("review") or {}
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail_line: Any) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail_line})
        out_progress(f"{'ok  ' if ok else 'FAIL'} {name}: {detail_line}")

    check("ticket-in-review", detail["ticket"]["status"] == "review", detail["ticket"]["status"])
    check("verification-passed", review.get("verification_state") == "passed", review.get("verification_state"))
    check(
        "control-verification-passed",
        args.skip_control_verification or review.get("control_verification_state") == "passed",
        review.get("control_verification_state"),
    )

    head = str(receipt.get("head_sha") or "")
    branch = str(receipt.get("branch") or "")
    if args.repo:
        remote = args.remote or "origin"
        remote_head = git(args.repo, "ls-remote", remote, f"refs/heads/{branch}").split()
        check(
            "remote-head-matches",
            bool(remote_head) and remote_head[0] == head,
            remote_head[0] if remote_head else f"refs/heads/{branch} not found",
        )
    if receipt.get("pushed"):
        check("pr-draft", str(receipt.get("pr_url") or "").startswith("http"), receipt.get("pr_url"))
        check("pr-base", bool(receipt.get("pr_base")), receipt.get("pr_base"))
    else:
        check("pushed", not args.expect_push, receipt.get("push_error"))

    # The master token is a machine credential: review must refuse it.
    status, refused = control.request(
        "POST", f"/internal/tickets/{args.ticket}/review", {"decision": "approve"}
    )
    check("machine-review-refused", status in (401, 403), {"status": status, "detail": refused})

    return {
        "section": "verify",
        "ok": all(item["ok"] for item in checks),
        "ticket_id": args.ticket,
        "checks": checks,
    }


def cmd_followup(control: Control, args: argparse.Namespace) -> dict:
    status, before = control.request("GET", f"/internal/tickets/{args.ticket}")
    if status != 200:
        raise RuntimeError(f"ticket detail returned {status}: {before}")
    thread = before.get("thread") or {}
    # Threads are per source: a follow-up must land on the ticket's own
    # (source, thread_key), or it would open an unrelated thread.
    source = str(thread.get("source") or args.source or "pilot")
    thread_key = str(thread.get("thread_key") or args.thread_key or "")
    if not thread_key:
        raise RuntimeError("the ticket has no thread key; pass --thread-key")
    external_id = f"{args.external_id or 'pilot'}-followup-{time.strftime('%Y%m%dT%H%M%SZ')}"
    status, created = control.request(
        "POST",
        "/internal/triggers",
        {
            "source": source,
            "external_id": external_id,
            "thread_key": thread_key,
            "title": args.title,
            "text": args.text or args.title,
            "mentioned": True,
        },
    )
    if status != 200:
        raise RuntimeError(f"follow-up ingest returned {status}: {created}")
    trigger_id = str(created.get("trigger_id") or "")
    time.sleep(2.0)
    status, after = control.request("GET", f"/internal/tickets/{args.ticket}")
    triggers = [
        {"id": row.get("id"), "state": row.get("state")}
        for row in (after or {}).get("triggers", [])
    ]
    # Ingest answering 2xx only says it accepted the request. The durable trigger must
    # actually belong to this ticket, or the follow-up was dropped somewhere.
    landed = bool(trigger_id) and any(row.get("id") == trigger_id for row in triggers)
    return {
        "section": "followup",
        "ok": status == 200 and landed,
        "ticket_id": args.ticket,
        "trigger_id": trigger_id,
        "external_id": external_id,
        "created": created.get("created"),
        "direct": created.get("direct"),
        "ticket_status": (after or {}).get("ticket", {}).get("status"),
        "triggers": triggers,
    }


def cmd_expect_stale(control: Control, args: argparse.Namespace) -> dict:
    if not control.review_headers:
        raise RuntimeError(
            "expect-stale reviews as a signed-in person: pass --review-headers"
            " (the pilot's authenticator headers; review is machine-refused)"
        )
    status, detail = control.request("GET", f"/internal/tickets/{args.ticket}")
    if status != 200:
        raise RuntimeError(f"ticket detail returned {status}: {detail}")
    receipt = detail.get("receipt") or {}
    candidate_id = str(receipt.get("candidate_id") or "")
    review_status, refused = control.request(
        "POST",
        f"/internal/tickets/{args.ticket}/review",
        {"decision": "approve", "candidate_id": candidate_id, "head_sha": "0" * 40},
        human=True,
    )
    stale = review_status == 409 and "review_changed" in json.dumps(refused or {})
    return {
        "section": "expect-stale",
        "ok": bool(stale),
        "ticket_id": args.ticket,
        "response": {"status": review_status, "detail": refused},
    }


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True, help="control plane base URL")
    parser.add_argument("--token-env", default="SKEIN_TOKEN", help="env var holding the master token")
    parser.add_argument(
        "--review-headers",
        default=None,
        help="JSON object of headers a signed-in reviewer sends (pilot authenticator);"
        " required by expect-stale",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    pre = sub.add_parser("preflight")
    pre.add_argument("--node")
    pre.add_argument("--repo-target")

    deliver = sub.add_parser("deliver")
    deliver.add_argument("--title", required=True)
    deliver.add_argument("--text")
    deliver.add_argument("--thread-key")
    deliver.add_argument("--repo-target")
    deliver.add_argument("--external-id")
    deliver.add_argument("--timeout", type=float, default=600.0)
    deliver.add_argument("--dispatch-timeout", type=float, default=120.0)

    verify = sub.add_parser("verify")
    verify.add_argument("--ticket", required=True)
    verify.add_argument("--repo", help="local clone of the pilot repository")
    verify.add_argument("--remote", default="origin")
    verify.add_argument("--expect-push", action="store_true")
    verify.add_argument("--skip-control-verification", action="store_true")

    followup = sub.add_parser("followup")
    followup.add_argument("--ticket", required=True)
    followup.add_argument("--title", required=True)
    followup.add_argument("--text")
    followup.add_argument("--thread-key")
    followup.add_argument("--source", default="pilot")
    followup.add_argument("--external-id")

    stale = sub.add_parser("expect-stale")
    stale.add_argument("--ticket", required=True)
    # Accept the shared option after the subcommand too; SUPPRESS keeps the
    # top-level value when it is not repeated.
    for subparser in (pre, deliver, verify, followup, stale):
        subparser.add_argument("--review-headers", default=argparse.SUPPRESS)

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    token = os.environ.get(args.token_env, "")
    if not token:
        print(f"pilot: {args.token_env} is empty; the master token is required", file=sys.stderr)
        raise SystemExit(2)
    review_headers: dict[str, str] = {}
    if args.review_headers:
        try:
            parsed = json.loads(args.review_headers)
        except json.JSONDecodeError as error:
            print(f"pilot: --review-headers is not valid JSON: {error}", file=sys.stderr)
            raise SystemExit(2) from None
        if not isinstance(parsed, dict):
            print("pilot: --review-headers must be a JSON object of header names to values", file=sys.stderr)
            raise SystemExit(2)
        review_headers = {str(key): str(value) for key, value in parsed.items()}
    control = Control(args.base, token, review_headers)
    handlers = {
        "preflight": cmd_preflight,
        "deliver": cmd_deliver,
        "verify": cmd_verify,
        "followup": cmd_followup,
        "expect-stale": cmd_expect_stale,
    }
    try:
        evidence = handlers[args.command](control, args)
    except RuntimeError as error:
        print(json.dumps({"section": args.command, "ok": False, "error": str(error)}, ensure_ascii=False))
        raise SystemExit(1) from None
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    raise SystemExit(0 if evidence.get("ok") else 1)


if __name__ == "__main__":
    main()
