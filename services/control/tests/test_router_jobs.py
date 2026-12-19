import asyncio
import json

import pytest
from helpers import make_app, signed_in

from skein import chat_jobs, db
from skein.auth import Principal
from skein.llm import ChatResult
from skein.router import Router


class FakeHub:
    def available_repo_targets(self):
        return ["app"]

    async def dispatch_ticket(self, ticket_id, repo_target):
        return {"ok": True}

    async def cancel_ticket(self, ticket_id):
        return True


class SequenceModel:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = 0

    async def complete(self, model, messages):
        self.calls += 1
        payload = self.payloads[min(self.calls - 1, len(self.payloads) - 1)]
        if isinstance(payload, Exception):
            raise payload
        return ChatResult(json.dumps(payload), 10, 5)


class SlowModel:
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def complete(self, model, messages):
        self.started.set()
        await self.release.wait()
        return ChatResult(json.dumps({"reply": "late", "actions": []}), 10, 5)


@pytest.fixture()
def conn(tmp_path):
    connection = db.connect(tmp_path / "jobs.db")
    db.migrate(connection)
    yield connection
    connection.close()


def _router(conn, model=None):
    return Router(
        conn,
        FakeHub(),
        model_client=model,
        model="test-model" if model is not None else "",
        mode="model" if model is not None else "off",
    )


def test_submit_and_process_chat_job(conn):
    model = SequenceModel([{"reply": "hello back", "actions": []}])
    router = _router(conn, model)
    principal = Principal(sub="u1", name="Alice", role="admin")
    job = router.submit_chat_job(principal, "s1", "hello", "cid-1")
    assert job["state"] == "queued"
    assert job["replayed"] is False
    duplicate = router.submit_chat_job(principal, "s1", "hello", "cid-1")
    assert duplicate["job_id"] == job["job_id"]
    assert duplicate["replayed"] is True
    assert asyncio.run(router.process_next_chat_job()) is True
    done = router.chat_job(job["job_id"])
    assert done["state"] == "done"
    assert done["reply"] == "hello back"
    assert done["actions"] == []
    assert model.calls == 1
    assert asyncio.run(router.process_next_chat_job()) is False
    # Idempotent replay after completion returns the stored result.
    again = router.submit_chat_job(principal, "s1", "hello", "cid-1")
    assert again["replayed"] is True
    assert again["state"] == "done"
    assert again["reply"] == "hello back"


def test_chat_job_waits_for_running_session_turn(conn):
    router = _router(conn, SequenceModel([{"reply": "done", "actions": []}]))
    principal = Principal(sub="u1", role="admin")
    job = router.submit_chat_job(principal, "s1", "hello")
    router._ensure_session("s1")
    router._record_turn("t-running", "s1", "running", 0, [], [], "m", 0, 0, 0)
    assert asyncio.run(router.process_next_chat_job()) is False
    assert router.chat_job(job["job_id"])["state"] == "queued"
    router._finish_turn("t-running", "s1", "done", [], "m", 0, 0, 1)
    assert asyncio.run(router.process_next_chat_job()) is True
    assert router.chat_job(job["job_id"])["state"] == "done"


def test_chat_job_failure_is_recorded(conn):
    router = _router(conn, SequenceModel([RuntimeError("boom")]))
    job = router.submit_chat_job(Principal(sub="u1", role="admin"), "s1", "hi")
    assert asyncio.run(router.process_next_chat_job()) is True
    failed = router.chat_job(job["job_id"])
    assert failed["state"] == "failed"
    assert "RuntimeError: boom" in failed["error"]
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM router_turns WHERE session_id = 's1' AND state = 'running'"
        ).fetchone()[0]
        == 0
    )


def test_stop_queued_and_running_chat_jobs(conn):
    model = SlowModel()
    router = _router(conn, model)
    principal = Principal(sub="u1", role="admin")

    queued = router.submit_chat_job(principal, "s-q", "wait")
    cancelled = router.cancel_chat_job(queued["job_id"])
    assert cancelled["state"] == "cancelled"
    assert asyncio.run(router.process_next_chat_job()) is False

    async def scenario():
        running = router.submit_chat_job(principal, "s-r", "slow")
        processor = asyncio.create_task(router.process_next_chat_job())
        await asyncio.wait_for(model.started.wait(), timeout=2)
        stopped = router.cancel_chat_job(running["job_id"])
        assert stopped["cancel_requested"] is True
        await asyncio.wait_for(processor, timeout=2)
        final = router.chat_job(running["job_id"])
        assert final["state"] == "cancelled"
        assert final["error"] == "cancelled"
        running_turns = conn.execute(
            "SELECT COUNT(*) FROM router_turns WHERE session_id = 's-r' AND state = 'running'"
        ).fetchone()[0]
        assert running_turns == 0

    asyncio.run(scenario())


def test_cancelling_the_queue_task_cancels_the_job_and_propagates(conn):
    model = SlowModel()
    router = _router(conn, model)
    principal = Principal(sub="u1", role="admin")

    async def scenario():
        running = router.submit_chat_job(principal, "s-q", "slow")
        processor = asyncio.create_task(router.process_next_chat_job())
        await asyncio.wait_for(model.started.wait(), timeout=2)
        processor.cancel()
        with pytest.raises(asyncio.CancelledError):
            await processor
        final = router.chat_job(running["job_id"])
        assert final["state"] == "cancelled"
        assert final["error"] == "cancelled"
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM router_turns"
                " WHERE session_id = 's-q' AND state = 'running'"
            ).fetchone()[0]
            == 0
        )

    asyncio.run(scenario())


def test_recover_startup_settles_interrupted_jobs_and_turns(conn):
    model = SlowModel()
    router = _router(conn, model)
    first, _ = chat_jobs.enqueue(conn, "s-crash", {"sub": "u1"}, "one")
    chat_jobs.claim_next(conn)
    router._ensure_session("s-crash")
    router._record_turn("t-crash", "s-crash", "running", 0, [], [], "m", 0, 0, 0)
    cancelled, _ = chat_jobs.enqueue(conn, "s-cancel", {"sub": "u1"}, "two")
    chat_jobs.claim_next(conn)
    conn.execute(
        "UPDATE router_chat_jobs SET cancel_requested = 1 WHERE id = ?",
        (cancelled["id"],),
    )
    queued, _ = chat_jobs.enqueue(conn, "s-queued", {"sub": "u1"}, "three")

    recovered = router.recover_startup()
    assert {item["job_id"] for item in recovered["jobs"]} == {first["id"], cancelled["id"]}
    crashed = router.chat_job(first["id"])
    assert (crashed["state"], crashed["error"]) == ("failed", "interrupted")
    stopped = router.chat_job(cancelled["id"])
    assert (stopped["state"], stopped["error"]) == ("cancelled", "cancelled")
    assert router.chat_job(queued["id"])["state"] == "queued"
    turn = conn.execute("SELECT state, error FROM router_turns WHERE id = 't-crash'").fetchone()
    assert (turn["state"], turn["error"]) == ("failed", "interrupted")


def test_stopping_a_running_job_without_a_live_task_settles_it(conn):
    router = _router(conn, SlowModel())
    job, _ = chat_jobs.enqueue(conn, "s-dead", {"sub": "u1"}, "one")
    chat_jobs.claim_next(conn)
    stopped = router.cancel_chat_job(job["id"])
    assert (stopped["state"], stopped["error"]) == ("cancelled", "cancelled")


def test_unexpected_chat_error_finalizes_the_turn(conn):
    model = SequenceModel([RuntimeError("boom"), {"reply": "ok", "actions": []}])
    router = _router(conn, model)
    principal = Principal(sub="u1", role="admin")
    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(router.chat(principal, "s-err", "first"))
    turn = conn.execute(
        "SELECT state, error FROM router_turns WHERE session_id = 's-err'"
    ).fetchone()
    assert turn["state"] == "failed" and "RuntimeError: boom" in turn["error"]
    result = asyncio.run(router.chat(principal, "s-err", "second"))
    assert result["reply"] == "ok"
    states = [
        row["state"]
        for row in conn.execute(
            "SELECT state FROM router_turns WHERE session_id = 's-err' ORDER BY rowid"
        )
    ]
    assert states == ["failed", "done"]


def test_chat_jobs_store_is_durable_and_lists_recent(conn):
    principal = {"sub": "u1", "role": "admin", "kind": "session"}
    first, created = chat_jobs.enqueue(conn, "s1", principal, "one", "c1")
    assert created is True
    chat_jobs.finish(conn, first["id"], "done", reply="ok", actions=[{"tool": "x"}], tools=["x"])
    second, _ = chat_jobs.enqueue(conn, "s2", principal, "two", "")
    jobs = chat_jobs.list_jobs(conn)
    assert [item["id"] for item in jobs] == [second["id"], first["id"]]
    assert chat_jobs.get(conn, first["id"])["actions"] == [{"tool": "x"}]
    assert chat_jobs.finish(conn, first["id"], "failed")["state"] == "done"


def test_chat_job_routes_and_permissions(tmp_path):
    rig = make_app(tmp_path)
    admin = signed_in("u1", "admin")
    member = signed_in("u2", "member")
    denied = rig.client.post(
        "/internal/router/chat/async", json={"message": "hi"}, headers=member
    )
    assert denied.status_code == 403
    created = rig.client.post(
        "/internal/router/chat/async",
        json={"session_id": "api-s", "message": "hello", "client_message_id": "api-cid"},
        headers=admin,
    )
    assert created.status_code == 202
    body = created.json()
    assert body["state"] == "queued"
    replay = rig.client.post(
        "/internal/router/chat/async",
        json={"session_id": "api-s", "message": "hello", "client_message_id": "api-cid"},
        headers=admin,
    )
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    job_id = body["job_id"]
    fetched = rig.client.get(f"/internal/router/jobs/{job_id}", headers=admin)
    assert fetched.status_code == 200
    assert fetched.json()["job_id"] == job_id
    listed = rig.client.get("/internal/router/jobs?session_id=api-s", headers=admin)
    assert [item["job_id"] for item in listed.json()["jobs"]] == [job_id]
    stopped = rig.client.post(f"/internal/router/jobs/{job_id}/stop", headers=admin)
    assert stopped.status_code == 200
    assert stopped.json()["state"] == "cancelled"
    assert rig.client.get("/internal/router/jobs/missing", headers=admin).status_code == 404
    assert rig.client.post("/internal/router/jobs/missing/stop", headers=admin).status_code == 404
    assert rig.client.get("/internal/router/jobs", headers=member).status_code == 403
