"""Offline acceptance cases, including the real local subprocess and repair loop."""

import asyncio
import json
import sys

import pytest
from agent_helpers import FunctionModel, ScriptedModel, run
from test_acceptance import clean_checks, item
from test_core_flow import make_core, make_thread_session, make_work
from test_local_driver import _fake_agent_repo

from skein.agent import cases
from skein.agent.local_driver import LocalWorktreeWorkerDriver
from skein.config import Config, parse_case_runners

RULE = {"paths": ["src/**"], "argv": ["probe"], "contract": "Return the number in n."}
PLAN = {"cases": [{"name": f"probe {i}", "input": {"n": i}, "expected": i} for i in range(4)]}


def batches(values):
    return [{"answers": values[i:i + 2]} for i in range(0, len(values), 2)]


def test_rules_are_opt_in_and_never_accept_shell_strings():
    assert Config.from_env({}).agent_case_runners == {}
    assert parse_case_runners(json.dumps({"demo": RULE})) == {"demo": RULE}
    for bad in ["[]", "!", '{"bad":{}}', json.dumps({"bad": {**RULE, "argv": "probe"}})]:
        with pytest.raises(ValueError, match="CASE_RUNNERS"):
            parse_case_runners(bad)
    with pytest.raises(ValueError, match="ACCEPTANCE"):
        Config.from_env({"SKEIN_AGENT_CASE_RUNNERS": json.dumps({"demo": RULE})})


def test_hidden_plan_replayed_after_confirmed_failure(tmp_path, monkeypatch):
    repo, cmd, verify, _ = _fake_agent_repo(tmp_path)
    marker = tmp_path / "runs"
    monkeypatch.setenv("PRIVATE_WORKER_SECRET", "do-not-forward")
    (tmp_path / "fake_agent.py").write_text(
        "import sys, pathlib\n"
        "pathlib.Path('src/app.txt').write_text('hello from agent\\n')\n"
        "assert 'probe 2' not in sys.argv[1]\n"
        "if 'probe 0' in sys.argv[1]: pathlib.Path('src/fix').touch()\n",
        encoding="utf8",
    )
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import json, os, pathlib, sys\n"
        "assert 'PRIVATE_WORKER_SECRET' not in os.environ\n"
        "inputs = json.load(sys.stdin)\n"
        "assert inputs == [{'n': i} for i in range(4)]\n"
        "with pathlib.Path(sys.argv[1]).open('a') as f: f.write('x')\n"
        "fixed = pathlib.Path('src/fix').exists()\n"
        "print(json.dumps([{'actual': i if fixed or i else False} for i in range(4)]))\n",
        encoding="utf8",
    )
    rule = {**RULE, "argv": [sys.executable, str(probe), str(marker)]}
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo, worktree_root=tmp_path / "trees", agent_command=cmd, verify_command=verify,
    )

    def answer(messages):
        data = json.loads(messages[1]["content"].splitlines()[0])
        if messages[0]["content"] == cases.DESIGN:
            assert set(data) == {"requirements", "contract"}
            assert not marker.exists()
            return PLAN
        if messages[0]["content"] == cases.ORACLE:
            assert set(data) == {"requirements", "contract", "inputs"}
            if marker.exists():
                assert data["inputs"] == [{"n": 0}]
                return {"answers": [{"value": 0}]}
            assert len(data["inputs"]) == 2
            return {"answers": [{"value": x["n"]} for x in data["inputs"]]}
        if messages[0]["content"] == cases.CHALLENGE:
            pair, = data["comparisons"]
            assert set(pair) == {"input", "A", "B"}
            choice = "A" if type(pair["A"]) is int else "B"
            return {"answers": [{"choice": choice, "reason": "must be a number"}]}
        if "areas" in data:
            return clean_checks()
        line = next(i for i, s in enumerate(data["evidence"].splitlines(), 1) if "+hello from agent" in s)
        return {"items": [item(1, line=line), item(2, line=line)]}

    model = FunctionModel(answer)
    with make_core(tmp_path, model=model, driver=driver, acceptance_mode="repair",
                   case_runners={"demo": rule}) as (core, store, _):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread)
        run(core, core.dispatch_work(work["code"], actor="user"))
        submission, = store.list_submissions_for_work(work["id"])
        report = submission["verification"]["acceptance"]
        assert report["state"] == "passed" and report["repairs"] == 1, report
        assert report["independent"][0]["state"] == "passed"
        assert marker.read_text() == "xxx"
        assert model.calls == 10
        assert [d["action"] for d in store.list_decisions()].count("case_plan") == 1
        assert len(store.list_sessions(work_id=work["id"])) == 1
        assert submission["status"] == "pending"


@pytest.mark.parametrize("observations", [
    ["[]"], ["bad json"], [TimeoutError()], ['[{"actual":1},{"actual":1},{"actual":2}]',
                                              '[{"actual":0},{"actual":1},{"actual":2}]'],
])
def test_uncertain_checks_never_green(tmp_path, observations):
    class Driver:
        async def run_cases(self, session_id, argv, inputs):
            assert json.loads(inputs) == [{"n": i} for i in range(3)]
            value = observations.pop(0)
            if isinstance(value, Exception):
                raise value
            return value

    answers = {"answers": [{"value": i} for i in range(3)] + [{"uncertain": True}]}
    model = ScriptedModel(["truncated", PLAN, *batches(answers["answers"])])
    with make_core(tmp_path, model=model, case_runners={"demo": RULE}, acceptance_mode="repair") as (core, _, _):
        thread, session = make_thread_session(core)
        work = core._brief(make_work(core, session, thread))
        for _ in range(2):
            asyncio.run(cases.prepare(core, work, "sid", ["request"]))
        assert model.calls == 4
        result, = asyncio.run(cases.evaluate(core, Driver(), "sid", ["request"], ["src/a"]))
        assert result["state"] == "uncertain" and result["disputed"] == ["probe 3"]
        assert not observations
        changed, = asyncio.run(cases.evaluate(core, Driver(), "sid", ["revision"], ["src/a"]))
        assert changed["state"] == "uncertain" and not changed["cases"]
        assert not asyncio.run(cases.evaluate(core, Driver(), "sid", ["request"], ["docs/a"]))
        core.case_runners = {}
        lost, = asyncio.run(cases.evaluate(core, Driver(), "sid", ["request"], ["src/a"], [result]))
        assert lost["state"] == "uncertain"


def test_bad_fields_and_one_sided_plans_do_not_get_a_verdict(tmp_path):
    rule = {**RULE, "fields": ["n"]}
    assert parse_case_runners(json.dumps({"test": rule}))["test"] == rule
    with pytest.raises(ValueError, match="CASE_RUNNERS"):
        parse_case_runners(json.dumps({"test": {**rule, "fields": ["n", "n"]}}))
    malformed = {"cases": [{**c, "input": {"state": c["input"]}} for c in PLAN["cases"]]}
    narrow = {"cases": [{**c, "expected": None} for c in PLAN["cases"]]}
    model = ScriptedModel([malformed, narrow, *batches([{"value": None}] * 4)])
    with make_core(tmp_path, model=model, case_runners={"demo": rule}, acceptance_mode="repair") as (core, store, _):
        thread, session = make_thread_session(core)
        work = core._brief(make_work(core, session, thread))
        asyncio.run(cases.prepare(core, work, "sid", ["request"]))
        assert model.calls == 4
        result, = asyncio.run(cases.evaluate(core, None, "sid", ["request"], ["src/a"]))
        assert result["state"] == "uncertain" and "一种" in result["reason"]
        decision, = [d for d in store.list_decisions() if d["action"] == "case_plan"]
        assert not decision["result"]["ok"]


def test_reproducible_mismatch_with_unconfirmed_expectation_is_not_a_defect(tmp_path):
    class Driver:
        async def run_cases(self, *args):
            return json.dumps([{"actual": i} for i in [9, 1, 2, 3]])

    model = ScriptedModel([PLAN, *batches([{"value": i} for i in range(4)]), {"answers": [{"value": 9}]}])
    with make_core(tmp_path, model=model, case_runners={"demo": RULE}, acceptance_mode="repair") as (core, _, _):
        thread, session = make_thread_session(core)
        work = core._brief(make_work(core, session, thread))
        asyncio.run(cases.prepare(core, work, "sid", ["request"]))
        result, = asyncio.run(cases.evaluate(core, Driver(), "sid", ["request"], ["src/a"]))
        assert result["state"] == "uncertain" and result["disputed"] == ["probe 0"]


def test_position_bias_prevents_repair(tmp_path):
    class Driver:
        async def run_cases(self, *args):
            return json.dumps([{"actual": i} for i in [9, 1, 2, 3]])

    biased = {"answers": [{"choice": "A", "reason": "first answer"}]}
    model = ScriptedModel([
        PLAN, *batches([{"value": i} for i in range(4)]),
        {"answers": [{"value": 0}]}, biased, biased,
    ])
    with make_core(tmp_path, model=model, case_runners={"demo": RULE}, acceptance_mode="repair") as (core, _, _):
        thread, session = make_thread_session(core)
        work = core._brief(make_work(core, session, thread))
        asyncio.run(cases.prepare(core, work, "sid", ["request"]))
        result, = asyncio.run(cases.evaluate(core, Driver(), "sid", ["request"], ["src/a"]))
        assert result["state"] == "uncertain" and "匿名" in result["reason"]
        assert model.calls == 6
