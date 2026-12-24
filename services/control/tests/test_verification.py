import asyncio
import json

import pytest

from skein.agent.verification import verify_changes
from skein.config import Config


def test_progress_and_check_defaults_and_validation():
    cfg = Config.from_env({})
    assert not cfg.agent_verify_rules and not cfg.agent_stall_timeout_s
    for bad in ["-1", "900", "NaN", "inf", "oops"]:
        with pytest.raises(ValueError, match="STALL_TIMEOUT"):
            Config.from_env({"SKEIN_AGENT_STALL_TIMEOUT": bad})
    for bad in ["bad", "[]", '{"x":{}}', '{"x":{"paths":[],"command":"test"}}']:
        with pytest.raises(ValueError, match="VERIFY_RULES"):
            Config.from_env({"SKEIN_AGENT_VERIFY_RULES": bad})


@pytest.mark.parametrize("changed, state, uncovered", [
    ([], "failed", []),
    (["src/a", "tests/用例.py"], "passed", []),
    (["src/a", "other"], "failed", ["other"]),
])
def test_matching_suites_run_once_and_uncovered_changes_fail(changed, state, uncovered):
    rules = {
        "flows": {"paths": ["src/**", "tests/*"], "command": "check flows"},
        "docs": {"paths": ["docs/**"], "command": "check docs"},
    }
    cfg = Config.from_env({"SKEIN_AGENT_VERIFY_RULES": json.dumps(rules)})
    seen = []

    async def execute(command):
        seen.append(command)
        return {"state": "passed", "command": command, "exit_code": 0, "log_tail": "ok"}

    result = asyncio.run(verify_changes("quick", cfg.agent_verify_rules, changed, execute))
    assert seen == (["quick", "check flows"] if changed else ["quick"])
    assert result["state"] == state
    assert result["uncovered"] == uncovered
