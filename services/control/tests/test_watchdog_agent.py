import json

import pytest

from skein import watchdog_agent
from skein.config import Config
from skein.llm import ChatResult, ModelError


class FakeClient:
    def __init__(self, brief):
        self._brief = brief
        self.reported = []
        self.triggers = []
        self.open = {}

    def brief(self, limit=20):
        return self._brief

    def report_finding(self, finding):
        self.reported.append(finding)
        existing = self.open.get(finding["dedup_key"])
        if existing is not None:
            return {"finding": existing, "created": False}
        stored = {"id": f"f-{len(self.reported)}", **finding, "state": "open"}
        self.open[finding["dedup_key"]] = stored
        return {"finding": stored, "created": True}

    def file_model_finding(self, finding):
        self.triggers.append(finding)
        return {"trigger_id": "tr-1", "state": "routed"}


class FakeModel:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = 0

    async def complete(self, model, messages):
        self.calls += 1
        payload = self.payloads[min(self.calls - 1, len(self.payloads) - 1)]
        if isinstance(payload, Exception):
            raise payload
        return ChatResult(json.dumps(payload), 10, 5)


def _brief():
    return {
        "generated_at": 1,
        "signals": [{"kind": "dispatch_stalled", "id": "d1", "ticket_id": "t1"}],
        "active_dispatches": [{"dispatch_id": "d1", "ticket_id": "t1"}],
        "recent_failed": [],
        "open_findings": [],
    }


def test_analyse_once_reports_findings_and_files_ticket_for_new_actionable_one():
    client = FakeClient(_brief())
    model = FakeModel(
        [
            {
                "reply": "looks stuck",
                "findings": [
                    {
                        "dedup_key": "stalled:d1",
                        "severity": "warning",
                        "target_kind": "dispatch",
                        "target_id": "d1",
                        "ticket_id": "t1",
                        "dispatch_id": "d1",
                        "signal_kind": "dispatch_stalled",
                        "summary": "worker has not advanced for ten minutes",
                        "action": "file_ticket",
                        "title": "Watchdog: stalled dispatch",
                        "text": "Worker stopped progressing.",
                    },
                    {
                        "target_kind": "ticket",
                        "ticket_id": "t1",
                        "summary": "just a note",
                        "action": "note",
                    },
                ],
            }
        ]
    )

    reported = watchdog_agent.analyse_once(
        client, model, "test-model", file_tickets=True, run_id="run-1"
    )

    assert len(reported) == 2
    assert len(client.reported) == 2
    assert len(client.triggers) == 1
    assert client.triggers[0]["dedup_key"] == "stalled:d1"
    assert client.reported[0]["run_id"] == "run-1"
    assert client.reported[0]["model"] == "test-model"
    # A second pass sees the open finding as duplicate and files no second ticket.
    second = watchdog_agent.analyse_once(client, model, "test-model", file_tickets=True)
    assert len(client.triggers) == 1
    assert all(entry["created"] is False for entry in second)


def test_analyse_once_ignores_unknown_actions_and_skips_empty_brief():
    client = FakeClient(_brief())
    model = FakeModel(
        [
            {
                "reply": "hmm",
                "findings": [
                    {"summary": "danger", "action": "cancel_dispatch"},
                    {"summary": ""},
                    "not an object",
                ],
            }
        ]
    )
    reported = watchdog_agent.analyse_once(client, model, "test-model", file_tickets=True)
    assert len(reported) == 1
    assert client.reported[0]["action"] == "note"
    assert client.triggers == []

    empty = FakeClient(
        {
            "generated_at": 1,
            "signals": [],
            "active_dispatches": [],
            "recent_failed": [],
            "open_findings": [],
        }
    )
    exploding = FakeModel([AssertionError("model must not be called")])
    assert watchdog_agent.analyse_once(empty, exploding, "test-model") == []


def test_analyse_once_surfaces_model_error_and_dedup_key_is_stable():
    client = FakeClient(_brief())
    with pytest.raises(ModelError):
        watchdog_agent.analyse_once(
            client, FakeModel([ModelError("gateway down")]), "test-model"
        )
    items = watchdog_agent.normalise_findings(
        [{"target_kind": "dispatch", "target_id": "d1", "summary": "Stuck"}]
    )
    assert items[0]["dedup_key"] == watchdog_agent._dedup_key(
        {"target_kind": "dispatch", "target_id": "d1", "summary": "Stuck"}
    )


def test_watchdog_agent_config_requires_gateway_and_model():
    with pytest.raises(ValueError):
        Config.from_env({"SKEIN_WATCHDOG_AGENT": "1", "SKEIN_ROUTER_MODEL": "m"})
    with pytest.raises(ValueError):
        Config.from_env(
            {"SKEIN_WATCHDOG_AGENT": "1", "SKEIN_LLM_BASE": "http://x", "SKEIN_LLM_KEY": "k"}
        )
    cfg = Config.from_env(
        {
            "SKEIN_WATCHDOG_AGENT": "1",
            "SKEIN_LLM_BASE": "http://x",
            "SKEIN_LLM_KEY": "k",
            "SKEIN_ROUTER_MODEL": "router-model",
        }
    )
    assert cfg.watchdog_agent is True
    assert cfg.watchdog_model == ""
    configured = Config.from_env(
        {
            "SKEIN_WATCHDOG_AGENT": "1",
            "SKEIN_WATCHDOG_MODEL": "watch-model",
            "SKEIN_LLM_BASE": "http://x",
            "SKEIN_LLM_KEY": "k",
        }
    )
    assert configured.watchdog_model == "watch-model"
