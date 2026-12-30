"""Review-driven fixes: clarification gate, approval gates, delivery persistence and context."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import time
from pathlib import Path

import pytest
from agent_helpers import FunctionModel, PlanFirstWorker, ScriptedModel, context_of

from skein.agent import AgentStore, SuperAgent, context
from skein.agent.store import ConflictError


@contextlib.contextmanager
def make_core(tmp_path, *, model=None, driver=None, **kwargs):
    store = AgentStore.open(tmp_path / "core.db")
    driver = driver if driver is not None else PlanFirstWorker()
    core = SuperAgent(
        store,
        model_client=model or ScriptedModel([]),
        driver=driver,
        pulse_interval_s=0,
        **kwargs,
    )
    driver.core = core
    try:
        yield core, store, driver
    finally:
        with contextlib.suppress(Exception):
            core.close()


def run(core, awaitable):
    async def scenario():
        result = await awaitable
        await core.wait_workers()
        return result

    return asyncio.run(scenario())


def make_thread_session(core, title="Work"):
    thread = core.create_thread(title="Console", actor="u1")
    session = core.create_project_session(title=title, goal="goal", actor="u1", thread_id=thread["id"])
    return thread, session


# ---------------- 01 clarification gate ----------------


@pytest.mark.parametrize("question_first", [True, False])
def test_ask_user_blocks_all_write_actions_in_the_same_turn(tmp_path, question_first):
    ask = {
        "type": "ask_user", "header": "目标", "question": "要修改哪个仓库？",
        "options": [{"label": "仓库 A", "description": "", "recommended": True},
                    {"label": "仓库 B", "description": ""}],
    }
    work = {"type": "create_work", "title": "Change A", "plan_first": False, "dispatch": True}
    actions = [ask, work] if question_first else [work, ask]
    model = ScriptedModel([{"replies": [], "actions": actions}])
    with make_core(tmp_path, model=model) as (core, store, driver):
        thread = core.create_thread(actor="u1")
        core.post_message(thread["id"], "改一下 A 和 B", actor="u1")
        turn = asyncio.run(core.run_once())
        assert turn["ok"] is True
        assert store.list_works() == []
        assert driver.started == []
        assert len(store.list_questions(thread["id"])) == 1
        skipped = [d for d in store.list_decisions() if d["action"] == "create_work"]
        assert skipped and skipped[0]["result"]["error"] == "clarification_required"


def test_missing_project_in_second_work_does_not_inherit_the_first(tmp_path):
    first, second = PlanFirstWorker(), PlanFirstWorker()
    model = ScriptedModel([
        {"replies": [], "actions": [
            {"type": "create_work", "project": "p-one", "title": "A",
             "plan_first": False, "dispatch": True},
            {"type": "create_work", "title": "B missing target",
             "plan_first": False, "dispatch": True},
        ]},
    ])
    store = AgentStore.open(tmp_path / "core.db")
    core = SuperAgent(store, model_client=model, pulse_interval_s=0)
    try:
        core.register_project("p-one", "One", repository="team/one", driver=first)
        core.register_project("p-two", "Two", repository="team/two", driver=second)
        thread = core.create_thread(actor="u1")
        core.post_message(thread["id"], "改 A 和 B", actor="u1")

        async def scenario():
            await core.run_once()
            await core.wait_workers()

        asyncio.run(scenario())
        works = store.list_works()
        assert [work["title"] for work in works] == ["A"]
        assert works[0]["project"] == "p-one"
        assert second.started == []
        failed = [d for d in store.list_decisions() if d["action"] == "create_work"]
        assert any("project_required" in str(d["result"].get("error")) for d in failed)
    finally:
        core.close()


# ---------------- 13 human plan approval ----------------


def test_human_plan_approval_rejects_assistant_and_allows_human(tmp_path):
    with make_core(tmp_path) as (core, store, driver):
        work = core.file_work(
            title="Plan work", actor="person", plan_first=True, plan_approval="human",
        )
        assert work["plan_approval"] == "human"
        run(core, core.dispatch_work(work["code"], actor="person"))
        report = store.list_open_reports()[0]
        refused = asyncio.run(core.apply_router_action(
            {"type": "decide_report", "report": report["id"], "decision": "approve"}, [], turn_id="t1",
        ))
        assert refused["ok"] is False and "human_plan_approval_required" in refused["error"]
        assert store.get_work(work["id"])["status"] == "waiting"
        assert store.get_report(report["id"])["status"] == "open"
        assert driver.resumed == []
        decided = run(core, core.decide_report(report["id"], "approve", actor="person", note="go"))
        assert decided["resumed"] is True
        assert store.get_work(work["id"])["status"] == "review"


# ---------------- 02 stored submission target and delivery obligation ----------------


class SubmitWorker(PlanFirstWorker):
    def __init__(self, head: str):
        super().__init__()
        self.head = head

    async def start(self, session, work):
        self.session = session.id
        self.started.append((session.id, work.code, work.plan_first))
        await self.core.worker_submit(
            self.session,
            head_sha=self.head,
            base_sha="b" * 40,
            changed_files=["src/file.py"],
            verification={"state": "passed", "acceptance": {"state": "passed", "items": []}},
            summary="done",
        )


def _delivery_adapter(tmp_path: Path, name: str = "adapter.py") -> Path:
    adapter = tmp_path / name
    adapter.write_text(
        "import json, sys\n"
        "task = json.load(sys.stdin)\n"
        "open(sys.argv[1], 'a').write(task['action'] + '\\n')\n"
        "state = dict(preview='ready', integrate='integrated', close='closed', "
        "release='released', expire='expired')[task['action']]\n"
        "print(json.dumps(dict(head_sha=task['head_sha'], state=state, smoke=True, "
        "preview_url='https://preview.invalid/' + task['head_sha'], "
        "pr_url='https://review.invalid/' + task['submission_id'])))\n",
        encoding="utf8",
    )
    return adapter


def _version(sub):
    return {"head_sha": sub["head_sha"], "submission_id": sub["id"], "actor": "person"}


def test_submission_keeps_delivery_obligation_across_restart(tmp_path):
    log = tmp_path / "delivery.log"
    adapter = _delivery_adapter(tmp_path)
    db = tmp_path / "agent.db"
    command = [sys.executable, str(adapter), str(log)]
    store = AgentStore.open(db)
    core = SuperAgent(store, pulse_interval_s=0)
    core.register_project(
        "p-b", "Backend", repository="team/b", driver=SubmitWorker("a" * 40),
        delivery_command=command, max_concurrent=2,
    )
    work = core.file_work(title="B work", actor="person", plan_first=False, project="p-b")
    run(core, core.dispatch_work(work["code"], actor="person"))
    sub = store.latest_submission_for_work(work["id"])
    target = store.submission_target(sub["id"])
    assert target["project"] == "p-b" and target["delivery_required"] is True
    assert target["delivery_command"] == command
    core.close()

    # Restart without project B: approval must stay pending and fail closed.
    store = AgentStore.open(db)
    restarted = SuperAgent(store, pulse_interval_s=0)
    try:
        with pytest.raises(ConflictError, match="delivery_target_unavailable"):
            asyncio.run(restarted.review(work["code"], "approve", actor="person"))
        with pytest.raises(ConflictError, match="delivery_target_unavailable"):
            asyncio.run(restarted.review(work["code"], "approve", **_version(sub)))
        assert store.get_work(work["id"])["status"] == "review"
        # Restoring a different delivery executable is also a configuration change.
        restarted.register_project(
            "p-b", "Backend", repository="team/b", driver=SubmitWorker("a" * 40),
            delivery_command=[sys.executable, str(adapter), str(tmp_path / "other.log")],
        )
        with pytest.raises(ConflictError, match="delivery_config_changed"):
            asyncio.run(restarted.review(work["code"], "approve", **_version(sub)))
        restarted.register_project(
            "p-b", "Backend", repository="team/b", driver=SubmitWorker("a" * 40),
            delivery_command=command,
        )
        with pytest.raises(ConflictError, match="delivery_stale"):
            asyncio.run(restarted.review(work["code"], "approve", actor="person"))
        with pytest.raises(ConflictError, match="preview_not_verified"):
            asyncio.run(restarted.review(work["code"], "approve", **_version(sub)))
        restarted.runtime_for("p-b").delivery.mark_opened(
            work["code"], sub["id"], sub["head_sha"], "person",
        )
        result = asyncio.run(restarted.review(work["code"], "approve", **_version(sub)))
        assert result["work_status"] == "done"
        assert log.read_text().splitlines() == ["preview", "integrate"]
        with pytest.raises(ConflictError, match="work_not_in_review"):
            asyncio.run(restarted.review(work["code"], "approve", **_version(sub)))
    finally:
        restarted.close()


# ---------------- 03 runtime delivery lock and follow-ups ----------------


def test_followup_during_integration_is_rejected_not_dropped(tmp_path, monkeypatch):
    adapter = _delivery_adapter(tmp_path)
    store = AgentStore.open(tmp_path / "core.db")
    core = SuperAgent(store, pulse_interval_s=0)
    worker = SubmitWorker("a" * 40)
    core.register_project(
        "p-a", "A", repository="team/a", driver=PlanFirstWorker(), max_concurrent=2,
    )
    core.register_project(
        "p-b", "B", repository="team/b", driver=worker,
        delivery_command=[sys.executable, str(adapter), str(tmp_path / "log")],
        max_concurrent=2,
    )
    work = core.file_work(title="B work", actor="person", plan_first=False, project="p-b")
    run(core, core.dispatch_work(work["code"], actor="person"))
    sub = store.latest_submission_for_work(work["id"])
    runtime = core.runtime_for("p-b")
    assert core.delivery is None and runtime.delivery is not None

    async def scenario():
        started, finish = asyncio.Event(), asyncio.Event()
        original = runtime.delivery._call

        async def delayed(action, submission):
            if action == "integrate":
                started.set()
                await finish.wait()
                return {"state": "integrated"}
            return await original(action, submission)

        monkeypatch.setattr(runtime.delivery, "_call", delayed)
        runtime.delivery.mark_opened(work["code"], sub["id"], sub["head_sha"], "person")
        approval = asyncio.create_task(core.review(work["code"], "approve", **_version(sub)))
        await asyncio.wait_for(started.wait(), 2)
        with pytest.raises(ConflictError, match="delivery_busy"):
            await core.steer_worker(work["code"], "also update X", actor="router")
        event, _ = core.post_message(work["thread_id"], "also update X", actor="person")
        assert event["status"] == "pending"
        session = store.live_session_for_work(work["id"])
        assert store.pending_inbox(session["id"]) == []
        finish.set()
        assert (await approval)["work_status"] == "done"
        assert not any(d["action"] == "inbox_dropped" for d in store.list_decisions())
        assert event["status"] == "pending"

    try:
        asyncio.run(scenario())
    finally:
        core.close()


def test_same_path_in_different_projects_is_not_a_duplicate(tmp_path):
    from agent_helpers import GatedWorker

    first, second = GatedWorker(), GatedWorker()
    store = AgentStore.open(tmp_path / "core.db")
    core = SuperAgent(store, model_client=ScriptedModel([]), pulse_interval_s=0)
    core.register_project("p-one", "One", repository="team/one", driver=first, max_concurrent=2)
    core.register_project("p-two", "Two", repository="team/two", driver=second, max_concurrent=2)
    try:
        thread = core.create_thread(actor="u1")
        event, _ = core.post_message(thread["id"], "change both readmes", actor="u1")
        events = [store.get_event(event["id"])]

        async def create(project):
            return await core.apply_router_action({
                "type": "create_work", "event": event["id"], "project": project,
                "title": f"Edit README in {project}", "scope": {"allow": ["README.md"]},
                "plan_first": False, "dispatch": True,
            }, events, turn_id="t1")

        async def scenario():
            r1 = await create("p-one")
            r2 = await create("p-two")
            r3 = await create("p-one")
            first.gate.set()
            second.gate.set()
            await core.wait_workers()
            return r1, r2, r3

        first_result, second_result, third_result = asyncio.run(scenario())
        assert first_result["ok"] is True and second_result["ok"] is True
        assert third_result["ok"] is False
        assert "same_files_in_progress" in third_result["error"]
        assert len(store.list_works()) == 2
        assert len(first.started) == 1 and len(second.started) == 1
    finally:
        core.close()


# ---------------- 05 per-project preview cleanup ----------------


def test_preview_reaper_only_cleans_its_own_project(tmp_path):
    logs = {"p-a": tmp_path / "a.log", "p-b": tmp_path / "b.log"}
    adapters = {key: _delivery_adapter(tmp_path, f"{key}.py") for key in logs}
    store = AgentStore.open(tmp_path / "core.db")
    core = SuperAgent(store, pulse_interval_s=0)
    for key in ("p-a", "p-b"):
        core.register_project(
            key, key, repository=f"team/{key}",
            delivery_command=[sys.executable, str(adapters[key]), str(logs[key])],
            max_concurrent=2,
        )
    try:
        session = store.create_project_session(title="s")
        work = store.create_work(
            session_id=session["id"], title="B work", project="p-b", repository="team/p-b",
        )
        worker_session = store.start_session(work["id"])
        sub = store.create_submission(
            work_id=work["id"], session_id=worker_session["id"], branch="b",
            head_sha="a" * 40, base_sha="b" * 40, changed_files=["src/x"],
            verification={"state": "passed", "acceptance": {"state": "passed", "items": []}},
            scope_check={"state": "passed"},
            project="p-b", repository="team/p-b",
            delivery_required=True,
            delivery_command=core.runtime_for("p-b").delivery.command,
        )
        record = {"state": "ready", "head_sha": sub["head_sha"], "submission_id": sub["id"],
                  "expires_at": int(time.time()) - 1}
        store.save_delivery(sub, "system", record)
        asyncio.run(core.runtime_for("p-a").delivery.reap())
        assert not logs["p-a"].exists() and not logs["p-b"].exists()
        asyncio.run(core.runtime_for("p-b").delivery.reap())
        assert not logs["p-a"].exists()
        assert logs["p-b"].read_text().splitlines() == ["expire"]
        assert store.delivery_state(sub["id"])["state"] == "expired"
    finally:
        core.close()


# ---------------- 07 autonomy budget ignores ignored events ----------------


def test_ignored_events_do_not_reset_autonomy_budget(tmp_path):
    class NoopWorker(PlanFirstWorker):
        async def start(self, session, work):
            self.started.append((session.id, work.code, work.plan_first))

    driver = NoopWorker()
    with make_core(tmp_path, driver=driver, max_concurrent=10) as (core, store, _):
        thread, session = make_thread_session(core)
        works = [
            store.create_work(session_id=session["id"], thread_id=thread["id"],
                              title=f"w{i}", plan_first=True)
            for i in range(7)
        ]
        core.post_message(thread["id"], "start", actor="u1")
        event = next(e for e in store.recent_events(limit=5) if e["type"] == "message")

        async def scenario():
            results = []
            for work in works[:6]:
                results.append(await core.apply_router_action(
                    {"type": "dispatch_work", "work": work["code"]}, [event], turn_id="t1",
                ))
            return results

        results = asyncio.run(scenario())
        assert all(item["ok"] for item in results)
        # Blank, filtered/record-only and duplicate events must not reset the budget.
        for external_id, text in (("blank", ""), ("filtered", "noise"), ("recorded", "note")):
            store.ingest_event(
                source="console", external_id=external_id, event_type="message",
                thread_id=thread["id"], actor="u1", text=text, status="ignored",
                message_role="user",
            )
        assert store.autonomous_launches(thread["id"]) == 6
        duplicate = core.ingest(
            source="console", text="start", external_id=event["external_id"],
            thread_key=thread["external_key"],
        )
        assert duplicate.get("duplicate") is True
        assert store.autonomous_launches(thread["id"]) == 6
        refused = asyncio.run(core.apply_router_action(
            {"type": "dispatch_work", "work": works[6]["code"]}, [event], turn_id="t2",
        ))
        assert refused["ok"] is False and "autonomy_budget_exhausted" in refused["error"]


# ---------------- 08/09 scoped decisions and compact project directory ----------------


def test_context_does_not_leak_other_session_decisions(tmp_path):
    seen = {}

    def handler(messages):
        ctx = context_of(messages)
        seen["ctx"] = ctx
        event_id = ctx["events"][0]["id"]
        return {"replies": [{"event": event_id, "text": "ok"}], "actions": []}

    with make_core(tmp_path, model=FunctionModel(handler)) as (core, store, _):
        thread_a, _session_a = make_thread_session(core, title="A")
        thread_b, session_b = make_thread_session(core, title="B")
        work_b = store.create_work(session_id=session_b["id"], thread_id=thread_b["id"],
                                   title="B unique-marker", plan_first=False)
        store.record_decision(actor="router", action="create_work",
                              args={"title": "B unique-marker"}, result={"ok": True, "marker": "B-UNIQUE-MARKER"},
                              work_id=work_b["id"])
        core.post_message(thread_a["id"], "hello A", actor="u1")
        asyncio.run(core.run_once())
        prompt = json.dumps(seen["ctx"], ensure_ascii=False)
        assert "B-UNIQUE-MARKER" not in prompt
        assert "B unique-marker" not in json.dumps(seen["ctx"].get("recent_decisions"), ensure_ascii=False)
        event = next(e for e in store.recent_events(limit=10) if e["type"] == "message")
        search = core.read_tool({"type": "search", "query": "unique-marker"}, [event])
        assert search["results"] == []
        inspect = core.read_tool({"type": "inspect", "id": work_b["code"]}, [event])
        assert inspect["ok"] is False and inspect["error"] == "not_in_scope"


def test_project_directory_stays_compact_and_keeps_recent_messages(tmp_path):
    def handler(messages):
        ctx = context_of(messages)
        event_id = ctx["events"][0]["id"]
        return {"replies": [{"event": event_id, "text": "ok"}], "actions": []}

    model = FunctionModel(handler)
    store = AgentStore.open(tmp_path / "core.db")
    core = SuperAgent(store, model_client=model, pulse_interval_s=0)
    try:
        for index in range(12):
            key = f"p-{index:02d}"
            diagrams = [{"path": f"impl/diagram-{i}.mmd", "kind": "IMPL", "layer": "impl"}
                        for i in range(12)]
            core.register_project(
                key, f"Project {index}", repository=f"team/repo-{index}",
                driver=PlanFirstWorker(), max_concurrent=2,
                architecture_provider=lambda _work, d=diagrams: {
                    "status": "ready", "source": "modeling", "revision": "rev1",
                    "summary": {"total": 12}, "diagrams": d, "text": "arch " * 300,
                },
            )
        thread = core.create_thread(actor="u1")
        for index in range(10):
            store.append_message(thread["id"], "user", f"old message {index}")
        bundle = context.build_router_context(
            store,
            [{"id": "ev1", "source": "console", "type": "message", "thread_id": thread["id"],
              "actor": "u1", "text": "update repository repo-3", "payload": {},
              "created_at": time.time()}],
            projects=core.project_summaries([{"text": "update repository repo-3", "payload": {}}]),
            max_chars=12_000,
        )
        assert len(bundle["messages"]) >= 10
        assert all("diagrams" not in item for item in bundle["projects"] if item["id"] != "p-03")
        focus = next(item for item in bundle["projects"] if item["id"] == "p-03")
        assert "diagrams" in focus["architecture"]
    finally:
        core.close()


# ---------------- 10 action receipts and partial success ----------------


def test_failed_action_withholds_misleading_reply_and_reports_both_sides(tmp_path):
    model = ScriptedModel([
        {
            "replies": [{"event": "evt", "text": "已派往不存在的仓库 C"}],
            "actions": [
                {"type": "create_work", "project": "p-one", "title": "Good",
                 "plan_first": False, "dispatch": True},
                {"type": "create_work", "project": "p-missing", "title": "Bad",
                 "plan_first": False, "dispatch": True},
            ],
        },
    ])
    store = AgentStore.open(tmp_path / "core.db")
    core = SuperAgent(store, model_client=model, pulse_interval_s=0)
    try:
        core.register_project("p-one", "One", repository="team/one", driver=PlanFirstWorker())
        thread = core.create_thread(actor="u1")
        core.post_message(thread["id"], "改两个仓库", actor="u1")

        async def scenario():
            await core.run_once()
            await core.wait_workers()

        asyncio.run(scenario())
        messages = store.thread_messages(thread["id"])
        assert not any("不存在的仓库" in message["content"] for message in messages)
        assert len(store.list_works()) == 1
        notice = next(e for e in store.recent_events(limit=10) if e["type"] == "notice")
        assert notice["payload"]["successes"][0]["work_code"] == store.list_works()[0]["code"]
        assert notice["payload"]["failures"][0]["action"] == "create_work"
        assert "project_not_found" in notice["payload"]["failures"][0]["error"]
        assert "Already applied" in notice["text"]
    finally:
        core.close()


# ---------------- 12 question todo and thread-bound answer ----------------


def test_open_question_is_in_todos_and_answer_checks_thread(tmp_path):
    model = ScriptedModel([{
        "replies": [],
        "actions": [{
            "type": "ask_user", "header": "目标", "question": "要改哪个仓库？",
            "options": [{"label": "仓库 A", "description": ""},
                        {"label": "仓库 B", "description": ""}],
        }],
    }])
    with make_core(tmp_path, model=model) as (core, store, _):
        thread = core.create_thread(actor="u1")
        other = core.create_thread(actor="u1")
        core.post_message(thread["id"], "改登录页", actor="u1")
        asyncio.run(core.run_once())
        todos = core.todos()
        assert todos["counts"]["questions"] == 1
        item = next(i for i in todos["todos"] if i["kind"] == "question")
        assert item["thread_id"] == thread["id"]
        question = store.list_questions(thread["id"])[0]
        with pytest.raises(ValueError, match="question_thread_mismatch"):
            core.answer_question(question["id"], ["仓库 A"], thread_id=other["id"])
        answered = core.answer_question(question["id"], ["仓库 A"], thread_id=thread["id"])
        assert answered["thread_id"] == thread["id"]
        assert store.list_questions(thread["id"]) == []
        assert core.todos()["counts"]["questions"] == 0


# ---------------- 15 correction creates new work with confirmed rules ----------------


def test_correct_work_keeps_old_record_and_carries_request(tmp_path):
    with make_core(tmp_path) as (core, store, _):
        thread, session = make_thread_session(core)
        event, _ = core.post_message(
            thread["id"], "只修改登录页的提示文字，保留用户名登录", actor="u1",
        )
        old = store.create_work(
            session_id=session["id"], thread_id=thread["id"], title="登录页提示",
            summary="修改提示", acceptance=["请输入注册邮箱"],
            scope={"allow": ["src/**"]}, plan_first=False,
            origin_event_id=event["id"],
        )
        result = run(core, core.correct_work(
            old["code"], actor="person", acceptance=["请输入注册邮箱或用户名"],
            scope={"allow": ["frontend/src/views/LoginView.vue"]},
        ))
        assert result["superseded"] == old["code"]
        assert store.get_work(old["id"])["status"] == "cancelled"
        new = store.get_work(result["code"])
        assert new["id"] != old["id"] and new["status"] == "open"
        assert new["scope"] == {"allow": ["frontend/src/views/LoginView.vue"]}
        assert new["acceptance"] == ["请输入注册邮箱或用户名"]
        assert result["carried"]["request"].startswith("只修改登录页")
        assert result["carried"]["project"] == old["project"]
        decision = next(d for d in store.list_decisions() if d["action"] == "correct_work")
        assert decision["args"]["old_rules"]["scope"] == {"allow": ["src/**"]}
        assert decision["args"]["new_rules"]["scope"] == {"allow": ["frontend/src/views/LoginView.vue"]}


@pytest.mark.parametrize("message", ["批准方案，继续实施", "进度如何？不要批准。"])
def test_human_plan_requires_a_card_even_when_there_is_only_one_candidate(tmp_path, message):
    with make_core(tmp_path) as (core, store, driver):
        work = core.file_work(
            title="Plan work", actor="alice", plan_first=True, plan_approval="human",
        )
        report, card = ask_for_plan(core, store, work)
        event, _ = core.post_message(work["thread_id"], message, actor="alice", to_router=True)
        assert "sole_plan_id" not in event["payload"]
        core.model_client.outputs.append({"reply": "Approved", "actions": [
            {"type": "decide_report", "report": report["id"], "decision": "approve"}
        ]})
        turn = run(core, core.run_once())
        assert turn["actions"][0]["needs_plan_choice"]
        assert "方案卡" in store.reply_for_event(event["id"])
        assert store.get_report(report["id"])["status"] == "open"
        assert not driver.resumed and not store.pending_event_count()
        core.answer_question(card["id"], ["批准"], actor="alice")
        run(core, core.run_once())
        resolved = store.get_report(report["id"])
        assert resolved["status"] == "approved" and resolved["decided_by"] == "alice"
        assert store.get_work(work["id"])["status"] == "review"
        with pytest.raises(ConflictError, match="report_already_resolved"):
            run(core, core.decide_report(report["id"], "approve", actor="alice"))


def ask_for_plan(core, store, work):
    run(core, core.dispatch_work(work["code"], actor="alice"))
    report = store.list_open_reports()[0]
    event = next(e for e in store.recent_events() if e["type"] == "report")
    assert event["status"] == "done"
    # Drain a separately filed work event. The report needs no model request.
    run(core, core.run_once())
    question, = store.list_questions(work["thread_id"])
    assert question["report_id"] == report["id"]
    assert work["code"] in question["question"]
    return report, question


def test_plan_revision_keeps_worker_and_rules_without_model_reinterpretation(tmp_path):
    model = ScriptedModel([])
    with make_core(tmp_path, model=model) as (core, store, driver):
        work = core.file_work(
            title="Login", actor="alice", plan_first=True, plan_approval="human",
            scope={"allow": ["ui/login.py"]}, acceptance=["Keyboard navigation"],
        )
        report, question = ask_for_plan(core, store, work)
        note = "Add focus tests to the plan and keep the file scope."
        answer = core.answer_question(question["id"], ["退回修改"], note, actor="alice")
        model.outputs.append({"actions": None, "reply": "Approved."})
        turn = run(core, core.run_once())
        assert model.calls == 1 and turn["events"] == [answer["event_id"]]
        assert turn["prompt_tokens"] == turn["completion_tokens"] == 0
        assert "退回" in turn["replies"][0]["text"]
        assert [a["ok"] for a in turn["actions"]] == [True]
        assert driver.resumed == [
            (report["session_id"], report["id"], "request_changes", note, work["code"])
        ]
        revised, = store.list_open_reports()
        assert revised["work_id"] == work["id"] and revised["id"] != report["id"]
        assert revised["session_id"] == report["session_id"]
        assert store.get_report(report["id"])["decided_by"] == "alice"
        assert len(store.list_works()) == 1
        current = store.get_work(work["id"])
        assert current["status"] == "waiting" and current["plan_approval"] == "human"
        assert current["scope"] == work["scope"] and current["acceptance"] == work["acceptance"]
        assert not driver.steered and not driver.released


def test_bound_question_expires_when_its_plan_is_decided_elsewhere(tmp_path):
    model = ScriptedModel([])
    with make_core(tmp_path, model=model) as (core, store, driver):
        work = core.file_work(title="Login", actor="alice", plan_first=True, plan_approval="human")
        report, question = ask_for_plan(core, store, work)
        with pytest.raises(ValueError, match="note is required"):
            core.answer_question(question["id"], ["退回修改"], actor="alice")
        with pytest.raises(ValueError, match="answer_required"):
            core.answer_question(question["id"], ["批准", "驳回"], actor="alice")
        run(core, core.decide_report(report["id"], "request_changes", actor="alice", note="retry"))
        fresh, = store.list_questions()
        assert fresh["id"] != question["id"] and fresh["report_id"] != report["id"]
        assert fresh["work_id"] == work["id"]
        with pytest.raises(ValueError, match="question_not_found"):
            core.answer_question(question["id"], ["批准"], actor="alice")
        assert len(driver.resumed) == 1
        assert store.get_work(work["id"])["status"] == "waiting"


@pytest.mark.parametrize("decision", [None, "approve"])
def test_incomplete_or_mismatched_card_option_cannot_approve(tmp_path, decision):
    model = ScriptedModel([])
    with make_core(tmp_path, model=model) as (core, store, driver):
        work = core.file_work(title="Login", actor="alice", plan_first=True, plan_approval="human")
        report, question = ask_for_plan(core, store, work)
        option = {"label": "退回修改"}
        if decision:
            option["decision"] = decision
        store.record_decision(
            actor="router", action="ask_user", event_id=question["event_id"], report_id=report["id"],
            args={"options": [option]}, result={"ok": True, "question_id": "q_old"},
        )
        with pytest.raises(ValueError, match="invalid_plan_answer"):
            core.answer_question("q_old", ["退回修改"], "Add tests", actor="alice")
        assert store.get_report(report["id"])["status"] == "open"
        assert not driver.resumed and store.pending_event_count() == 0


def test_concurrent_detail_decision_cannot_be_replayed_by_queued_card(tmp_path):
    model = ScriptedModel([])
    with make_core(tmp_path, model=model) as (core, store, driver):
        work = core.file_work(title="Login", actor="alice", plan_first=True, plan_approval="human")
        report, question = ask_for_plan(core, store, work)
        core.answer_question(question["id"], ["批准"], actor="alice")
        run(core, core.decide_report(report["id"], "reject", actor="bob"))
        turn = run(core, core.run_once())
        assert "report_already_resolved" in turn["actions"][0]["error"]
        assert "未成功" in turn["replies"][0]["text"]
        assert store.get_report(report["id"])["decided_by"] == "bob"
        assert not driver.resumed and store.pending_event_count() == 0


def test_plan_answer_and_another_question_get_independent_turns(tmp_path):
    model = ScriptedModel([])
    with make_core(tmp_path, model=model) as (core, store, driver):
        first = core.file_work(title="Login", actor="alice", plan_first=True, plan_approval="human")
        report, question = ask_for_plan(core, store, first)
        other = core.file_work(title="Docs", actor="alice", plan_first=True, plan_approval="human")
        run(core, core.dispatch_work(other["code"], actor="alice"))
        other_plan, = store.list_reports_for_work(other["id"])
        other_event = next(
            e for e in store.recent_events() if e["payload"].get("report_id") == other_plan["id"]
        )
        assert first["thread_id"] == other["thread_id"]
        answer = core.answer_question(question["id"], ["批准"], actor="alice")
        turn = run(core, core.run_once())
        assert turn["events"] == [answer["event_id"]] and model.calls == 1
        assert [item["ok"] for item in turn["actions"]] == [True]
        decision, = [d for d in store.list_decisions() if d["action"] == "decide_report"]
        assert decision["event_id"] == answer["event_id"] and decision["turn_id"] == turn["turn_id"]
        assert store.get_event(other_event["id"])["status"] == "done"
        assert store.get_event(other["event_id"])["status"] == "pending"
        other_turn = run(core, core.run_once())
        assert other["event_id"] in other_turn["events"] and model.calls == 2
        assert other_event["id"] not in other_turn["events"]
        question, = store.list_questions()
        assert question["report_id"] == other_plan["id"]
        assert store.get_report(report["id"])["status"] == "approved"
        assert store.get_report(other_plan["id"])["status"] == "open"
        assert len(driver.resumed) == 1 and driver.resumed[0][1] == report["id"]


@pytest.mark.parametrize("kind", ["cancel_work", "correct_work", "decide_report"])
def test_plan_answer_cannot_authorize_another_action_or_be_replayed(tmp_path, kind):
    model = ScriptedModel([])
    with make_core(tmp_path, model=model) as (core, store, driver):
        first = core.file_work(title="Login", actor="alice", plan_first=True, plan_approval="human")
        report, question = ask_for_plan(core, store, first)
        answer = core.answer_question(question["id"], ["批准"], actor="alice")
        other = core.file_work(
            title="Docs", actor="alice", plan_first=True, thread_key="other", plan_approval="human",
        )
        run(core, core.dispatch_work(other["code"], actor="alice"))
        other_plan, = store.list_reports_for_work(other["id"])
        model.outputs.append({"actions": [{
            "type": kind, "event": answer["event_id"], "work": other["code"],
            "scope": {"allow": ["docs/**"]}, "report": other_plan["id"], "decision": "approve",
        }]})
        turn = run(core, core.run_once())
        assert model.calls == 1 and turn["events"] == [answer["event_id"]]
        assert store.get_report(report["id"])["status"] == "approved"
        replay = run(core, core.run_once())
        assert "event_not_in_batch" in replay["actions"][0]["error"]
        assert store.get_work(other["id"])["status"] == "waiting"
        assert store.get_report(other_plan["id"])["status"] == "open"
        assert len(driver.resumed) == 1 and len(store.list_works()) == 2


def test_console_card_in_trigger_thread_works_without_model_or_channel_upgrade(tmp_path):
    model = ScriptedModel([{"actions": [{
        "type": "create_work", "title": "Login", "plan_first": True, "plan_approval": "human",
    }]}])
    with make_core(tmp_path, model=model) as (core, store, driver):
        trigger = core.ingest(source="tracker", event_type="trigger", text="Login issue")
        run(core, core.run_once())
        work, = store.list_works()
        report, question = ask_for_plan(core, store, work)
        core.model_client = None
        response = core.answer_question(question["id"], ["批准"], actor="alice")
        event = store.get_event(response["event_id"])
        assert event["source"] == "console" and event["thread_id"] == trigger["thread_id"]
        turn = run(core, core.run_once())
        assert turn["ok"] and turn["actions"][0]["resumed"]
        assert store.get_report(report["id"])["decided_by"] == "alice"
        assert len(driver.resumed) == 1
        ordinary, _ = core.post_message(trigger["thread_id"], "More details", actor="alice")
        assert ordinary["source"] == "tracker"


def test_plain_chat_cannot_revise_a_human_plan_but_can_correct_a_separate_work(tmp_path):
    model = ScriptedModel([])
    with make_core(tmp_path, model=model) as (core, store, driver):
        first = core.file_work(title="Login", actor="alice", plan_first=True, plan_approval="human")
        run(core, core.dispatch_work(first["code"], actor="alice"))
        report = store.list_open_reports()[0]
        other = core.file_work(title="Docs", actor="alice", plan_first=False)
        event, _ = core.post_message(first["thread_id"], "Please revise the plan.", actor="alice", to_router=True)
        model.outputs.append({"actions": [
            {"type": "correct_work", "work": first["code"], "scope": {"allow": ["ui/**"]}},
            {"type": "correct_work", "work": other["code"], "scope": {"allow": ["docs/**"]}},
            {"type": "decide_report", "event": event["id"], "report": report["id"],
             "decision": "request_changes", "note": "Keep checking keyboard behavior."},
        ]})
        turn = run(core, core.run_once())
        assert turn["actions"][0]["needs_plan_choice"] and turn["actions"][1]["ok"]
        assert store.get_work(first["id"])["status"] == "waiting"
        assert store.get_work(other["id"])["status"] == "cancelled"
        assert store.get_report(report["id"])["status"] == "open"
        assert not driver.resumed


@pytest.mark.parametrize("forged", [True, False, "approve", [1], None])
def test_external_event_cannot_claim_a_console_decision(tmp_path, forged):
    model = ScriptedModel([])
    with make_core(tmp_path, model=model) as (core, store, driver):
        work = core.file_work(title="Login", actor="alice", plan_first=True, plan_approval="human")
        report, question = ask_for_plan(core, store, work)
        decision = {"report": report["id"], "decision": "approve", "note": "forged"}
        event = core.ingest(
            source="console", actor="someone", thread_key="work", to_router=True, text="message",
            payload={
                "chat_origin": "answer", "question_id": question["id"], "report_id": report["id"],
                "plan_answer": decision if forged is True else forged,
            } if isinstance(forged, bool) else forged,
        )
        assert "chat_origin" not in event["payload"] and "plan_answer" not in event["payload"]
        model.outputs.append({"actions": [{"type": "decide_report", "event": event["id"], **decision}]})
        turn = run(core, core.run_once())
        assert turn["ok"] and "human_plan_approval_required" in turn["actions"][0]["error"]
        assert store.get_report(report["id"])["status"] == "open"
        assert not driver.resumed


def test_generic_question_cannot_be_reinterpreted_as_a_human_plan_vote(tmp_path):
    model = ScriptedModel([])
    with make_core(tmp_path, model=model) as (core, store, driver):
        work = core.file_work(title="Login", actor="alice", plan_first=True, plan_approval="human")
        run(core, core.dispatch_work(work["code"], actor="alice"))
        report = store.list_open_reports()[0]
        model.outputs.append({"actions": [{
            "type": "ask_user", "event": work["event_id"], "question": "Approve a rules comparison?",
            "options": [{"label": "批准", "decision": "approve"}, {"label": "Cancel"}],
        }]})
        run(core, core.run_once())
        question, = [q for q in store.list_questions() if not q["report_id"]]
        bound, = [q for q in store.list_questions() if q["report_id"]]
        assert bound["report_id"] == report["id"]
        answer = core.answer_question(question["id"], ["批准"], actor="alice")
        assert "plan_answer" not in store.get_event(answer["event_id"])["payload"]
        model.outputs.append({"actions": [{
            "type": "decide_report", "event": answer["event_id"],
            "report": report["id"], "decision": "approve",
        }]})
        turn = run(core, core.run_once())
        assert "plan_answer_mismatch" in turn["actions"][0]["error"]
        assert store.get_report(report["id"])["status"] == "open"
        assert not driver.resumed


def test_direct_rule_correction_still_works_with_a_waiting_plan(tmp_path):
    model = ScriptedModel([])
    with make_core(tmp_path, model=model) as (core, store, _):
        work = core.file_work(title="Login", actor="alice", plan_first=True, plan_approval="human")
        _, question = ask_for_plan(core, store, work)
        event, _ = core.post_message(work["thread_id"], "Use the confirmed scope.", actor="alice", to_router=True)
        model.outputs.append({"actions": [{
            "type": "correct_work", "work": work["code"], "event": event["id"],
            "scope": {"allow": ["ui/login.py"]},
        }]})
        result = run(core, core.run_once())["actions"][0]
        assert result["superseded"] == work["code"]
        assert store.get_work(result["code"])["scope"] == {"allow": ["ui/login.py"]}
        assert question["id"] not in [item["id"] for item in store.list_questions()]


# ---------------- 15b in-place extension keeps the same work, worker and session ----------------


def test_amend_work_changes_rules_in_place_and_queues_the_same_worker(tmp_path):
    with make_core(tmp_path) as (core, store, driver):
        thread, session = make_thread_session(core)
        event, _ = core.post_message(thread["id"], "给登录页加提示", actor="u1")
        work = store.create_work(
            session_id=session["id"], thread_id=thread["id"], title="登录页提示",
            summary="修改提示", acceptance=["请输入注册邮箱"],
            scope={"allow": ["src/**"]}, plan_first=True, origin_event_id=event["id"],
        )
        run(core, core.dispatch_work(work["code"], actor="u1"))
        assert store.get_work(work["id"])["status"] == "waiting"
        worker_session = store.live_session_for_work(work["id"])["id"]
        sessions_before = [s["id"] for s in store.list_sessions(limit=None)]
        result = run(core, core.amend_work(
            work["code"], actor="router",
            acceptance=["请输入注册邮箱", "保留用户名登录"],
            scope={"allow": ["src/**", "docs/**"]},
            text="补充：保留用户名登录，并同步架构文档。",
        ))
        amended = store.get_work(work["id"])
        assert amended["id"] == work["id"] and amended["status"] == "waiting"
        assert amended["acceptance"] == ["请输入注册邮箱", "保留用户名登录"]
        assert amended["scope"] == {"allow": ["src/**", "docs/**"]}
        assert [w["code"] for w in store.list_works()] == [work["code"]]
        assert [s["id"] for s in store.list_sessions(limit=None)] == sessions_before
        assert result["steered"] is True and result["queued"] is True
        assert [item["text"] for item in store.pending_inbox(worker_session)] == [
            "补充：保留用户名登录，并同步架构文档。"
        ]
        decision = next(d for d in store.list_decisions() if d["action"] == "amend_work")
        assert decision["work_id"] == work["id"]
        # Resuming the same worker carries the queued instruction into the plan revision.
        report = store.list_open_reports()[0]
        run(core, core.decide_report(
            report["id"], "request_changes", note="按更新后的规则出方案", actor="alice",
        ))
        resumed_session, _, _, note, code = driver.resumed[-1]
        assert resumed_session == worker_session and code == work["code"]
        assert "按更新后的规则出方案" in note and "补充：保留用户名登录" in note


def test_amend_work_on_open_work_applies_to_the_next_dispatch(tmp_path):
    with make_core(tmp_path) as (core, store, driver):
        thread, session = make_thread_session(core)
        work = store.create_work(
            session_id=session["id"], thread_id=thread["id"], title="登录页提示",
            summary="修改提示", acceptance=["请输入注册邮箱"],
            scope={"allow": ["src/**"]}, plan_first=False,
        )
        result = run(core, core.amend_work(
            work["code"], actor="router", acceptance=["请输入注册邮箱或用户名"],
        ))
        assert result["steered"] is False and result["session_id"] == ""
        assert store.get_work(work["id"])["acceptance"] == ["请输入注册邮箱或用户名"]
        run(core, core.dispatch_work(work["code"], actor="u1"))
        assert driver.work_briefs[0].acceptance == ["请输入注册邮箱或用户名"]


def test_amend_work_refuses_review_and_closed_works(tmp_path):
    with make_core(tmp_path) as (core, store, _):
        thread, session = make_thread_session(core)
        work = store.create_work(
            session_id=session["id"], thread_id=thread["id"], title="Login", plan_first=False,
        )
        run(core, core.dispatch_work(work["code"], actor="u1"))
        assert store.get_work(work["id"])["status"] == "review"
        with pytest.raises(ConflictError, match="work_in_review"):
            run(core, core.amend_work(work["code"], actor="router", acceptance=["B"]))
        run(core, core.review(work["code"], "reject", actor="alice"))
        with pytest.raises(ConflictError, match="work_already_closed"):
            run(core, core.amend_work(work["code"], actor="router", acceptance=["B"]))
        other = store.create_work(
            session_id=session["id"], thread_id=thread["id"], title="Notes", plan_first=False,
        )
        with pytest.raises(ValueError, match="nothing_to_amend"):
            run(core, core.amend_work(other["code"], actor="router"))


def test_clarified_expansion_amends_the_same_work_and_follows_the_chosen_option(tmp_path):
    model = ScriptedModel([])
    seen = []
    with make_core(tmp_path, model=model) as (core, store, _driver):
        thread, session = make_thread_session(core, title="回复拟人化")
        event, _ = core.post_message(thread["id"], "把回复拟人化的分层架构理顺", actor="u1")
        work = store.create_work(
            session_id=session["id"], thread_id=thread["id"], title="回复拟人化优化",
            summary="评论区回复去 AI 味", acceptance=["回复更自然"],
            scope={"allow": ["bot/**"]}, plan_first=True, origin_event_id=event["id"],
        )
        run(core, core.dispatch_work(work["code"], actor="u1"))
        msg, _ = core.post_message(thread["id"], "补充：要做 LangGraph 分层重构", actor="u1", to_router=True)
        model.outputs.append({"replies": [{"event": msg["id"], "text": "需要确认范围"}], "actions": [{
            "type": "ask_user", "event": msg["id"], "header": "重构范围确认",
            "question": "是在当前任务上扩大范围，还是作为单独的新任务来做？",
            "options": [
                {"label": "扩展现有任务", "description": "同一任务继续", "recommended": True},
                {"label": "作为单独新任务", "description": "新建任务"},
            ],
        }]})
        run(core, core.run_once())
        question, = store.list_questions(thread["id"])
        answer = core.answer_question(question["id"], ["扩展现有任务"], actor="u1")
        answered = store.get_event(answer["event_id"])
        assert answered["payload"]["question_answer"]["answers"] == ["扩展现有任务"]
        assert answered["payload"]["question_answer"]["options"] == ["扩展现有任务", "作为单独新任务"]

        def handler(messages):
            seen.append(context_of(messages))
            return {
                "replies": [{"event": answer["event_id"], "text": "已在原任务上扩展范围。"}],
                "actions": [{
                    "type": "amend_work", "event": answer["event_id"], "work": work["code"],
                    "acceptance": ["回复更自然", "按分层架构重构"],
                    "scope": {"allow": ["bot/**", "bot/graph/**"]},
                    "text": "把 LangGraph 分层架构一并纳入本次重构。",
                }],
            }

        core.model_client = FunctionModel(handler)
        turn = run(core, core.run_once())
        assert turn["ok"] and turn["actions"][0]["ok"]
        assert seen[0]["events"][0]["payload"]["question_answer"]["answers"] == ["扩展现有任务"]
        amended = store.get_work(work["id"])
        assert amended["status"] == "waiting"
        assert amended["acceptance"] == ["回复更自然", "按分层架构重构"]
        assert amended["scope"] == {"allow": ["bot/**", "bot/graph/**"]}
        assert [w["code"] for w in store.list_works()] == [work["code"]]
        assert [s["title"] for s in store.list_project_sessions()] == ["回复拟人化"]
        live = store.live_session_for_work(work["id"])
        assert [item["text"] for item in store.pending_inbox(live["id"])] == [
            "把 LangGraph 分层架构一并纳入本次重构。"
        ]
        assert not any(e["type"] == "notice" for e in store.recent_events(limit=20))
        assert store.autonomous_launches(thread["id"]) == 1


@pytest.mark.parametrize("order", ["correct_first", "steer_first"])
def test_replacing_a_work_drops_a_parallel_steer_instead_of_failing(tmp_path, order):
    model = ScriptedModel([])
    with make_core(tmp_path, model=model) as (core, store, _driver):
        thread, session = make_thread_session(core)
        event, _ = core.post_message(thread["id"], "改写登录页", actor="u1")
        work = store.create_work(
            session_id=session["id"], thread_id=thread["id"], title="登录页提示",
            summary="修改提示", acceptance=["请输入注册邮箱"],
            scope={"allow": ["src/**"]}, plan_first=True, origin_event_id=event["id"],
        )
        run(core, core.dispatch_work(work["code"], actor="u1"))
        msg, _ = core.post_message(thread["id"], "范围改为仅登录页", actor="u1", to_router=True)
        replace = {
            "type": "correct_work", "event": msg["id"], "work": work["code"],
            "scope": {"allow": ["frontend/login/**"]},
        }
        steer = {
            "type": "steer_worker", "event": msg["id"], "work": work["code"], "text": "仅改登录页",
        }
        actions = [replace, steer] if order == "correct_first" else [steer, replace]
        model.outputs.append({
            "replies": [{"event": msg["id"], "text": "已按新范围重建任务。"}],
            "actions": actions,
        })
        turn = run(core, core.run_once())
        assert turn["ok"] and len(turn["actions"]) == 1
        assert turn["actions"][0]["superseded"] == work["code"]
        assert store.get_work(work["id"])["status"] == "cancelled"
        assert [w["code"] for w in store.list_works() if w["status"] != "cancelled"] == [
            turn["actions"][0]["code"]
        ]
        assert [d for d in store.list_decisions() if d["action"] == "steer_worker"] == []
        assert not any(e["type"] == "notice" for e in store.recent_events(limit=20))
        assert not any(
            m["role"] == "system" and "部分操作未能执行" in m["content"]
            for m in store.thread_messages(thread["id"], limit=20)
        )
        assert store.reply_for_event(msg["id"]) == "已按新范围重建任务。"


def test_clipped_payload_keeps_the_structured_question_answer():
    answer = {
        "question_id": "q_abc", "header": "范围确认", "question": "长" * 400,
        "options": ["扩展现有任务 W-123456", "作为单独新任务"],
        "answers": ["扩展现有任务 W-123456"],
    }
    payload = {
        "thread_id": "th_1", "chat_origin": "answer", "question_id": "q_abc",
        "question_answer": answer,
        "plan_answer": {"report": "rp_1", "decision": "approve", "note": "n"},
    }
    clipped = context._clip_payload(payload)
    assert clipped["_truncated"] is True
    assert clipped["question_answer"]["answers"] == ["扩展现有任务 W-123456"]
    assert clipped["question_answer"]["options"] == ["扩展现有任务 W-123456", "作为单独新任务"]
    assert len(clipped["question_answer"]["question"]) < 400


def test_repeated_rule_correction_does_not_stack_the_session_suffix(tmp_path):
    with make_core(tmp_path) as (core, store, _):
        thread, session = make_thread_session(core, title="登录页提示")
        work = store.create_work(
            session_id=session["id"], thread_id=thread["id"], title="登录页提示", plan_first=False,
        )
        first = run(core, core.correct_work(work["code"], actor="person", title="登录页提示"))
        second = run(core, core.correct_work(first["code"], actor="person", title="登录页提示"))
        assert first["code"] != work["code"] and second["code"] != first["code"]
        titles = [s["title"] for s in store.list_project_sessions()]
        assert titles.count("登录页提示（修正）") == 2
        assert "登录页提示（修正）（修正）" not in titles


# ---------------- 16 delivery requirement split and preview eligibility ----------------


def test_fanout_acceptance_is_scoped_before_and_after_sibling_dispatch(tmp_path):
    from skein.agent import acceptance

    with make_core(tmp_path) as (core, store, _):
        thread, session = make_thread_session(core)
        shared = "Rename the login label in auth. Add a paragraph in web."
        event, _ = core.post_message(thread["id"], shared, actor="u1")

        def create(project, text, remaining):
            return store.create_work(
                session_id=session["id"], thread_id=thread["id"], title=project,
                project=project, summary=text, origin_event_id=event["id"], remaining=remaining,
            )

        def requirements(work):
            return acceptance.requirements_for(store, _snapshot(core, work), "")

        first = create("auth", "Rename the login label", [{"type": "create_work", "project": "web"}])
        assert requirements(first) == [first["summary"]]
        second = create("web", "Add a paragraph", [])
        assert requirements(first) == [first["summary"]]
        assert requirements(second) == [second["summary"]]

        # A single assignment still retains original details missing from its summary.
        event, _ = core.post_message(thread["id"], "Rename the label but retain autofill.", actor="u1")
        single = create("auth", "Rename the label", [])
        assert requirements(single) == ["Rename the label but retain autofill."]


def test_delivery_requirement_is_not_a_functional_acceptance_criterion(tmp_path):
    from skein.agent import acceptance
    from skein.agent.delivery import Delivery

    with make_core(tmp_path) as (core, store, _):
        thread, session = make_thread_session(core)
        event, _ = core.post_message(thread["id"], "只改占位文案", actor="u1")
        work = store.create_work(
            session_id=session["id"], thread_id=thread["id"], title="登录文案",
            summary="修改占位文案", acceptance=[
                "仅改占位文案，保留登录和校验逻辑",
                "从任务页打开本次提交的预览，截图不能替代",
            ],
            plan_first=False, origin_event_id=event["id"],
        )
        snapshot = _snapshot(core, work)
        requirements = acceptance.requirements_for(store, snapshot, session["id"])
        assert any("占位文案" in item for item in requirements)
        assert not any("预览" in item for item in requirements)
        sub = {
            "base_sha": "a" * 40, "head_sha": "b" * 40, "session_id": "ws_x",
            "verification": {
                "state": "failed",
                "acceptance": {"state": "failed", "tests_state": "passed", "items": []},
            },
            "scope_check": {"state": "passed"},
        }
        delivery = Delivery(store, ["adapter"])
        assert delivery.preview_eligible(sub) is True
        assert delivery.eligible(sub) is False


def _snapshot(core, work):
    from skein.agent.models import work_snapshot

    return work_snapshot(work)
