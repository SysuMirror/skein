import pytest

from skein import execution


def test_an_empty_execution_object_means_no_overrides():
    for raw in (None, {}, "{}", "not json", {"strict_tools": False}):
        rules = execution.load(raw)
        assert rules == {}
        assert execution.describe(rules) == ""


def test_valid_overrides_are_normalized_and_described():
    rules = execution.normalize(
        {
            "verify_command": "  python -m pytest   -q tests/test_ui.py ",
            "task_timeout_ms": 480_000,
            "verify_timeout_ms": 120_000,
            "token_budget": 250_000,
            "strict_tools": True,
        }
    )
    assert rules == {
        "verify_command": "python -m pytest -q tests/test_ui.py",
        "task_timeout_ms": 480_000,
        "verify_timeout_ms": 120_000,
        "token_budget": 250_000,
        "strict_tools": True,
    }
    assert execution.describe(rules) == (
        "verify: python -m pytest -q tests/test_ui.py; task timeout 480s;"
        " verify timeout 120s; token budget 250000 tokens; strict tools"
    )


@pytest.mark.parametrize(
    "raw",
    [
        ["verify"],
        {"verify": "pytest"},
        {"verify_command": ["pytest"]},
        {"task_timeout_ms": "480000"},
        {"task_timeout_ms": True},
        {"task_timeout_ms": 1_000},
        {"task_timeout_ms": 10_000_000},
        {"verify_timeout_ms": 1_000},
        {"verify_timeout_ms": 5_000_000},
        {"token_budget": 100},
        {"token_budget": 200_000_000},
        {"token_budget": "500000"},
        {"strict_tools": "yes"},
        {"verify_command": "x" * (execution.VERIFY_COMMAND_CHARS + 1)},
    ],
)
def test_bad_execution_shapes_are_rejected(raw):
    with pytest.raises((TypeError, ValueError)):
        execution.normalize(raw)


def test_required_capabilities_are_normalized_and_described():
    rules = execution.normalize(
        {"required_capabilities": [" Sandbox ", "sandbox", "verify", ""]}
    )
    assert rules == {"required_capabilities": ["sandbox", "verify"]}
    assert execution.describe(rules).endswith("requires: sandbox, verify")


@pytest.mark.parametrize(
    "raw",
    [
        "sandbox",
        [1],
        ["bad cap"],
        ["-bad"],
        [f"cap{i}" for i in range(execution.MAX_REQUIRED_CAPABILITIES + 1)],
    ],
)
def test_bad_required_capabilities_are_rejected(raw):
    with pytest.raises((TypeError, ValueError)):
        execution.normalize({"required_capabilities": raw})
