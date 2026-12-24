"""Run operator-defined suites for the submitted diff, independently of worker claims."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from skein.agent.models import _path_matches


async def verify_changes(
    baseline: str,
    rules: dict[str, dict],
    changed: list[str],
    run: Callable[[str], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    if not rules:
        if not baseline:
            return {"state": "skipped", "command": "", "exit_code": None, "log_tail": ""}
        return await run(baseline)

    commands = {"baseline": baseline} if baseline else {}
    uncovered = set(changed)
    for name, rule in rules.items():
        matched = {
            path for path in changed
            if any(_path_matches(path, pattern) for pattern in rule["paths"])
        }
        if matched:
            commands[name] = rule["command"]
            uncovered.difference_update(matched)

    checks = []
    for name, command in commands.items():
        result = await run(command)
        checks.append({"name": name, **result})

    failures = [c for c in checks if c["state"] != "passed"]
    summary = [f"{c['name']}: {c['state']}" for c in checks]
    if not changed:
        summary.append("No changed files to verify.")
    if uncovered:
        summary.append(
            f"No verification rule for {len(uncovered)} file(s): " + ", ".join(sorted(uncovered))[:500]
        )
    ok = bool(changed) and not uncovered and not failures
    # Put the summary last so the console and rerun tail always retain the verdict.
    logs = [f"[{c['name']}] {c['log_tail']}" for c in (failures or checks)]
    return {
        "state": "passed" if ok else "failed",
        "command": "\n".join(commands.values()),
        "exit_code": failures[0]["exit_code"] if failures else (0 if ok else None),
        "log_tail": "\n".join(logs + summary)[-4000:],
        "checks": checks,
        "uncovered": sorted(uncovered)[:100],
    }
