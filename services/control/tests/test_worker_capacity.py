"""Plan and review decisions share the project limit with newly dispatched work."""

import asyncio
import sqlite3

import pytest
from agent_helpers import SteeringWorker

from skein.agent import AgentStore, SuperAgent
from skein.agent.store import ConflictError

NOTE = "Keep the existing shortcut"


class SlotWorker(SteeringWorker):
    """Hold a single named run until the test has submitted its decisions."""

    def __init__(self):
        super().__init__()
        self.started_blocker = asyncio.Event()
        self.release_blocker = asyncio.Event()
        self.finished = asyncio.Event()

    async def start(self, session, work):
        if work.title == "Hold slot":
            self.started_blocker.set()
            await self.release_blocker.wait()
        await super().start(session, work)
        if work.title != "Hold slot":
            self.finished.set()


def make_agent(path):
    core = SuperAgent(AgentStore.open(path), pulse_interval_s=0)
    for project in ("web", "api"):
        core.register_project(project, project, repository=f"team/{project}",
                              driver=SlotWorker(), max_concurrent=1)
    return core, core.runtime_for("web").driver


async def dispatch(core, title, *, plan=False, project="web"):
    work = core.file_work(title=title, actor="client", thread_key=title, project=project,
                          plan_first=plan, plan_approval="human" if plan else "router")
    await core.dispatch_work(work["id"], actor="client")
    return work


async def awaiting_decision(core, action):
    work = await dispatch(core, "Shortcut", plan=action != "review")
    await core.wait_workers()
    if action == "review":
        item = core.store.pending_submission_for_work(work["id"])
    else:
        item, = core.store.list_open_reports()
    return work, item


async def decide(core, action, item):
    if action == "review":
        return await core.review(item["work_id"], "request_changes", actor="client", note=NOTE,
                                 submission_id=item["id"], head_sha=item["head_sha"])
    return await core.decide_report(item["id"], action, actor="client", note=NOTE)


def assert_continued_once(core, driver, work, item, action, note=NOTE):
    session, = core.store.list_sessions(work_id=work["id"])
    assert session["id"] == item["session_id"]
    if action == "review":
        assert driver.steered == [(session["id"], note)]
        assert core.store.pending_submission_for_work(work["id"])["head_sha"] == "sha-revised"
    else:
        assert driver.resumed == [(session["id"], item["id"], action, note, work["code"])]
        if action == "request_changes":
            card, = core.store.list_questions(work["thread_id"])
            assert card["report_id"] != item["id"]
        else:
            assert core.store.pending_submission_for_work(work["id"])["head_sha"] == "sha-approved"


@pytest.mark.parametrize("action", ["approve", "request_changes", "review"])
@pytest.mark.parametrize("outcome", ["release", "restart", "cancel"])
def test_continuation_waits_for_its_own_project(tmp_path, action, outcome):
    async def scenario():
        path = tmp_path / "agent.db"
        core, driver = make_agent(path)
        try:
            work, item = await awaiting_decision(core, action)
            await dispatch(core, "Hold slot")
            await asyncio.wait_for(driver.started_blocker.wait(), timeout=2)
            result = await decide(core, action, item)
            assert result["work_status"] == "queued" and not result["resumed"]
            assert not core.store.list_questions(work["thread_id"])
            assert not core.store.pending_submission_for_work(work["id"])
            with pytest.raises(ConflictError):
                await decide(core, action, item)

            # A different repository must keep making progress while web is full.
            api = await dispatch(core, "Endpoint", project="api")
            await asyncio.wait_for(core.runtime_for("api").driver.finished.wait(), timeout=2)
            assert core.store.pending_submission_for_work(api["id"])
            assert not driver.resumed and not driver.steered
            assert core.store.get_work(work["id"])["status"] == "queued"

            if outcome == "restart":
                await core.aclose()
                core, driver = make_agent(path)
                assert (await core.recover())["promoted"] == 1
            else:
                if outcome == "cancel":
                    await core.cancel_work(work["id"], actor="client")
                driver.release_blocker.set()
            while await core.wait_workers():
                pass
            assert core.store.count_queued_works() == 0
            assert (await core.recover())["promoted"] == 0
            if outcome == "cancel":
                assert core.store.get_work(work["id"])["status"] == "cancelled"
                assert core.store.get_session(item["session_id"])["status"] == "released"
                assert not driver.resumed and not driver.steered
            else:
                assert_continued_once(core, driver, work, item, action)
        finally:
            await core.aclose()

    asyncio.run(scenario())


def test_busy_project_cannot_hide_another_projects_first_dispatch(monkeypatch):
    async def scenario():
        core, web = make_agent(":memory:")
        api = core.runtime_for("api").driver
        try:
            await dispatch(core, "Hold slot", project="web")
            api_blocker = await dispatch(core, "Hold slot", project="api")
            await asyncio.wait_for(web.started_blocker.wait(), timeout=2)
            await asyncio.wait_for(api.started_blocker.wait(), timeout=2)

            # Seed more than two pages of older jobs without doing pairwise goal checks.
            backlog = 101
            for i in range(backlog):
                work = core.file_work(title=f"Page {i}", actor="client", project="web")
                assert core.store.update_work_status(work["id"], "queued", from_states=("open",))

            compared = set()
            repository_peers = core.store.repository_peers

            def track_peers(work, **kwargs):
                peers = repository_peers(work, **kwargs)
                compared.add(work["id"])
                compared.update(peer["id"] for peer in peers)
                return peers

            monkeypatch.setattr(core.store, "repository_peers", track_peers)
            endpoint = await dispatch(core, "Endpoint", project="api")
            assert core.store.count_queued_works() == backlog + 1
            assert not core.store.list_sessions(work_id=endpoint["id"])
            api.release_blocker.set()
            await asyncio.wait_for(api.finished.wait(), timeout=2)
            assert core.store.pending_submission_for_work(endpoint["id"])
            assert len(core.store.list_sessions(work_id=endpoint["id"])) == 1
            assert core.store.count_queued_works() == backlog
            assert compared == {api_blocker["id"], endpoint["id"]}
            assert not web.started
        finally:
            await core.aclose()

    asyncio.run(scenario())


def test_recovery_cleans_every_interrupted_session_even_beyond_the_first_page():
    async def scenario():
        core, driver = make_agent(":memory:")
        try:
            interrupted = set()
            for i in range(51):
                work = core.file_work(title=f"Interrupted {i}", actor="client", project="web")
                interrupted.add(core.store.start_session(work["id"])["id"])
            assert (await core.recover())["sessions"] == len(interrupted)
            assert not core.store.list_sessions(statuses=("active",))
            assert (await core.recover())["sessions"] == 0
            assert sorted(sid for sid, _ in driver.released) == sorted(interrupted)
        finally:
            await core.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("action", ["approve", "request_changes", "review"])
@pytest.mark.parametrize("failure", ["session", "inbox"])
def test_failed_slot_claim_keeps_decision_and_followup_until_recovery(action, failure, tmp_path):
    async def scenario():
        path = tmp_path / "agent.db"
        core, driver = make_agent(path)
        try:
            work, item = await awaiting_decision(core, action)
            # The vote commits before the separate attempt to claim a free slot.
            extra = "Keep keyboard navigation accessible"
            if failure == "inbox":
                event, _ = core.post_message(work["thread_id"], extra, actor="client", target_project="web")
                trigger = "UPDATE OF delivered_at ON session_inbox"
            else:
                trigger = "UPDATE OF status ON worker_sessions WHEN NEW.status = 'active'"
            core.store._conn.execute(
                f"CREATE TEMP TRIGGER fail_claim BEFORE {trigger} "
                "BEGIN SELECT RAISE(ABORT, 'failed slot claim'); END"
            )
            result = await decide(core, action, item)
            assert result["work_status"] == "queued" and result["resumed"] is False
            assert not core.store.list_questions(work["thread_id"])
            assert not core.store.pending_submission_for_work(work["id"])
            with pytest.raises(ConflictError):
                await decide(core, action, item)

            if failure == "session":
                event, _ = core.post_message(work["thread_id"], extra, actor="client", target_project="web")
            assert event["status"] == "done"
            assert (await core.recover())["promoted"] == 0
            assert core.store.get_work(work["id"])["status"] == "queued"
            pending, = core.store.pending_inbox(item["session_id"])
            assert pending["source_event_id"] == event["id"]
            assert not driver.resumed and not driver.steered

            # A fresh connection removes the temporary trigger, not the queued work.
            await core.aclose()
            core, driver = make_agent(path)
            assert (await core.recover())["promoted"] == 1
            await core.wait_workers()
            assert not core.store.pending_inbox(item["session_id"])
            assert_continued_once(core, driver, work, item, action, note=f"{NOTE}\n\n{extra}")
            assert (await core.recover())["promoted"] == 0
        finally:
            await core.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("action", ["approve", "request_changes", "review"])
@pytest.mark.parametrize("table", ["works", "worker_sessions"])
def test_failed_transition_keeps_the_original_decision_retryable(table, action):
    async def scenario():
        core, driver = make_agent(":memory:")
        store = core.store
        try:
            work, item = await awaiting_decision(core, action)
            before = store.get_work(work["id"]), store.get_session(item["session_id"])
            cards = store.list_questions(work["thread_id"])
            store._conn.execute(
                f"CREATE TEMP TRIGGER fail_transition BEFORE UPDATE OF status ON {table} "
                "BEGIN SELECT RAISE(ABORT, 'interrupted transition'); END"
            )
            with pytest.raises(sqlite3.IntegrityError, match="interrupted transition"):
                await decide(core, action, item)
            store._conn.execute("DROP TRIGGER fail_transition")
            assert (store.get_work(work["id"]), store.get_session(item["session_id"])) == before
            assert store.list_questions(work["thread_id"]) == cards
            if action == "review":
                assert store.pending_submission_for_work(work["id"]) == item
            else:
                assert cards and store.get_report(item["id"]) == item
            assert not driver.resumed and not driver.steered
            assert (await decide(core, action, item))["resumed"]
            await core.wait_workers()
            assert_continued_once(core, driver, work, item, action)
        finally:
            await core.aclose()

    asyncio.run(scenario())
