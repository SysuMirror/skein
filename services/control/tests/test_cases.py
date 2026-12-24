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
from skein.agent.container_driver import ContainerWorkerDriver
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


@pytest.mark.parametrize("scenario", ["model", "reference", "outage", "stall"])
def test_hidden_plan_replayed_after_confirmed_failure(tmp_path, monkeypatch, scenario):
    with_reference = scenario != "model"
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
    if with_reference:
        ref = tmp_path / "independent.py"
        ref.write_text(
            "import json, sys, os, pathlib\n"
            "assert 'PRIVATE_WORKER_SECRET' not in os.environ\n"
            "assert not list(pathlib.Path('.').iterdir())\n"
            "data = json.load(sys.stdin)\n"
            "assert all(set(x) == {'n'} for x in data)\n"
            "print(json.dumps([{'actual': x['n']} for x in data]))\n",
            encoding="utf8",
        )
        rule["reference_argv"] = [sys.executable, str(ref)]
    driver = LocalWorktreeWorkerDriver(
        repo_path=repo, worktree_root=tmp_path / "trees", agent_command=cmd, verify_command=verify,
    )

    if scenario == "stall":
        implement = driver._implement

        async def pause_first_repair(path, prompt, home):
            if "Independent review found gaps" in prompt:
                return None
            return await implement(path, prompt, home)

        monkeypatch.setattr(driver, "_implement", pause_first_repair)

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
            if scenario == "outage" and marker.read_text() == "xx":
                return RuntimeError("reviewer offline")
            return clean_checks()
        line = next(i for i, s in enumerate(data["evidence"].splitlines(), 1) if "+hello from agent" in s)
        return {"items": [item(1, line=line), item(2, line=line)]}

    model = FunctionModel(answer)
    with make_core(tmp_path, model=model, driver=driver, acceptance_mode="repair",
                   case_runners={"demo": rule}) as (core, store, _):
        thread, session = make_thread_session(core)
        work = make_work(core, session, thread)
        run(core, core.dispatch_work(work["code"], actor="user"))
        if scenario == "stall":
            report, = store.list_reports_for_work(work["id"])
            assert report["proposal"]["reason"] == "implementation_stalled"
            run(core, core.decide_report(report["id"], "approve", actor="user", note="resume"))
        submission, = store.list_submissions_for_work(work["id"])
        report = submission["verification"]["acceptance"]
        assert report["state"] == "passed" and report["repairs"] == 1, report
        assert report["independent"][0]["state"] == "passed"
        assert marker.read_text() == "xxx"
        assert model.calls == (5 if with_reference else 10)
        previous, = store.repair_suites(submission["session_id"])
        assert previous["state"] == "failed"
        assert not store.repair_suites(submission["session_id"], pending_only=True)
        assert report["quality"]["state"] == "passed"
        assert previous["cases"][0]["actual"] is False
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


def test_reference_config_requires_trusted_argv_and_known_fields():
    ok = {**RULE, "reference_argv": ["calc"], "fields": ["value"], "vary": ["value"]}
    assert parse_case_runners(json.dumps({"rule": ok})) == {"rule": ok}
    for change in [
        {"reference_argv": "shell"}, {"reference_argv": []}, {"vary": ["unknown"]},
        {"vary": ["value", "value"]}, {"vary": "value"}, {"vary": []},
    ]:
        with pytest.raises(ValueError, match="CASE_RUNNERS"):
            parse_case_runners(json.dumps({"rule": {**ok, **change}}))
    with pytest.raises(ValueError):
        parse_case_runners(json.dumps({"rule": {**RULE, "vary": ["value"], "fields": ["value"]}}))


def test_reference_corrects_model_and_rechecks_before_each_run(tmp_path):
    class Driver:
        drift = False
        calls = 0

        async def run_reference(self, session, argv, inputs):
            data = json.loads(inputs)
            assert argv == ["ref"] and all(set(x) == {"n", "factor"} for x in data)
            self.calls += 1
            return json.dumps([
                {"actual": x["n"] * x["factor"] + int(self.drift)} if x["n"] else {"skip": True}
                for x in data
            ])

        async def run_cases(self, session, argv, inputs):
            assert argv == RULE["argv"]
            return json.dumps([{"actual": x["n"] * x["factor"]} for x in json.loads(inputs)])

    rule = {**RULE, "reference_argv": ["ref"], "fields": ["n", "factor"], "vary": ["factor"]}
    proposals = {"cases": [
        {"name": f"n={n}", "input": {"n": n, "factor": n + 1}, "expected": -1} for n in range(4)
    ]}
    driver = Driver()
    model = ScriptedModel([proposals])
    with make_core(tmp_path, model=model, driver=driver, acceptance_mode="repair",
                   case_runners={"calc": rule}) as (core, _store, _):
        thread, session = make_thread_session(core)
        work = core._brief(make_work(core, session, thread))
        for _ in range(2):
            asyncio.run(cases.prepare(core, work, "sid", ["request"]))
        assert model.calls == 1 and driver.calls == 2
        result, = asyncio.run(cases.evaluate(core, driver, "sid", ["request"], ["src/a"]))
        assert result["source"] == "reference" and result["state"] == "passed"
        assert result["corrected"] == ["n=1", "n=2", "n=3"] and result["skipped"] == 4
        assert len(result["cases"]) == 12
        assert all(row["expected"] == row["actual"] for row in result["cases"])
        driver.drift = True
        changed, = asyncio.run(cases.evaluate(core, driver, "sid", ["request"], ["other"], [result]))
        assert changed["state"] == "uncertain" and "变化" in changed["reason"]
        assert driver.calls == 4 and model.calls == 1


@pytest.mark.parametrize("output", [
    "[]", "invalid", json.dumps([{"actual": {"token": "private"}}] * 4),
    json.dumps([{"skip": 1}] * 4), json.dumps([{"actual": i} for i in range(4)]),
    json.dumps([{"actual": None}] * 4),
])
def test_unstable_sensitive_or_broken_reference_never_falls_back_to_model(tmp_path, output):
    class Driver:
        async def run_reference(self, *args):
            return output

        async def run_cases(self, *args):
            pytest.fail("no verified plan")

    rule = {**RULE, "reference_argv": ["calc"]}
    model = ScriptedModel([PLAN, PLAN])
    with make_core(tmp_path, model=model, driver=Driver(), acceptance_mode="repair",
                   case_runners={"calc": rule}) as (core, store, driver):
        thread, session = make_thread_session(core)
        work = core._brief(make_work(core, session, thread))
        asyncio.run(cases.prepare(core, work, "sid", ["request"]))
        result, = asyncio.run(cases.evaluate(core, driver, "sid", ["request"], ["src/a"]))
        assert result["state"] == "uncertain" and not result["cases"]
        assert model.calls <= 2 and "private" not in json.dumps(store.list_decisions())


@pytest.mark.parametrize("bad", [None, "{}", '[{"n": 1, "expected": 0}]', '[{"n": 2}]' * 2])
def test_expansion_receives_only_inputs_and_cannot_supply_expectations(tmp_path, bad):
    class Driver:
        expansions = 0

        async def run_reference(self, session, argv, inputs):
            items = json.loads(inputs)
            if argv == ["generate"]:
                self.expansions += 1
                assert items == [{"n": i} for i in range(4)]
                return bad or '[{"n": 0},{"n": 5},{"n": 5}]'
            assert argv == ["calc"]
            return json.dumps([{"actual": x["n"]} for x in items])

    rule = {**RULE, "fields": ["n"], "reference_argv": ["calc"], "expand_argv": ["generate"]}
    model = ScriptedModel([PLAN])
    with make_core(tmp_path, model=model, driver=Driver(), acceptance_mode="repair",
                   case_runners={"calc": rule}) as (core, store, driver):
        thread, session = make_thread_session(core)
        work = core._brief(make_work(core, session, thread))
        for _ in range(2):
            asyncio.run(cases.prepare(core, work, "sid", ["request"]))
        assert driver.expansions == 1
        decision, = [d for d in store.list_decisions() if d["action"] == "case_plan"]
        assert decision["result"]["ok"] is (bad is None)
        assert decision["result"]["count"] == (5 if bad is None else 0)


def test_container_reference_has_no_candidate_mount_or_worker_settings(tmp_path):
    runtime = tmp_path / "fake_runtime.py"
    runtime.write_text(
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        "assert args[args.index('--network')+1] == 'none'\n"
        "assert not {'-v', '-e', '--privileged'}.intersection(args)\n"
        "assert args[-3:] == ['calc', 'test-image', 'mode']\n"
        "print(json.dumps([{'actual': x['n']} for x in json.load(sys.stdin)]))\n",
        encoding="utf8",
    )
    driver = ContainerWorkerDriver(
        repo_path=tmp_path, worktree_root=tmp_path / "trees", image="test-image",
        runtime=[sys.executable, str(runtime)], agent_command=["worker"], network="bridge",
        env={"SECRET": "private"}, container_options=["--privileged"],
    )
    raw = asyncio.run(driver.run_reference("sid", ["calc", "mode"], b'[{"n": 2}]'))
    assert json.loads(raw) == [{"actual": 2}]
