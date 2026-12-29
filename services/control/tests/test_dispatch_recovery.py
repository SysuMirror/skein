"""An interrupted Router turn must not regenerate already committed work."""

import asyncio

import pytest
from agent_helpers import PlanFirstWorker, ScriptedModel

from skein import metrics
from skein.agent import AgentStore, SuperAgent, coordination


@pytest.mark.parametrize("interrupt", ["web", "api", "finish", "drain"])
def test_dispatch_survives_interrupted_fanout(monkeypatch, interrupt):
    async def scenario():
        model = ScriptedModel([])
        store = AgentStore.open(":memory:")
        core = SuperAgent(store, model_client=model, pulse_interval_s=0)
        drivers = {name: PlanFirstWorker() for name in ("web", "api")}
        for name, driver in drivers.items():
            driver.core = core
            core.register_project(name, name, repository=f"team/{name}", driver=driver)
        thread = core.create_thread(actor="client")["id"]
        event, _ = core.post_message(thread, "Plan both changes separately.", actor="client")
        model.outputs.append({"actions": [
            {"type": "create_work", "event": event["id"], "title": "Login", "project": project,
             "plan_first": True, "plan_approval": "human", "dispatch": True}
            for project in drivers
        ]})
        entered, release = asyncio.Event(), asyncio.Event()

        async def gate(store, client, model, work):
            if work["project"] == ("web" if interrupt == "drain" else interrupt):
                entered.set()
                await release.wait()

        def stop_before_commit(*args, **kwargs):
            raise asyncio.CancelledError

        try:
            with monkeypatch.context() as patch:
                patch.setattr(coordination, "check_goals", gate)
                if interrupt == "finish":
                    patch.setattr(store, "finish_turn", stop_before_commit)
                task = asyncio.create_task(core.run_once())
                if interrupt != "finish":
                    await asyncio.wait_for(entered.wait(), timeout=2)
                    output = metrics.render(core.metrics())
                    assert "skein_events_processing 1" in output
                    assert core.metrics()["operations_active"] >= 1
                if interrupt == "drain":
                    draining = asyncio.create_task(core.drain())
                    await asyncio.sleep(0)
                    assert not draining.done()
                    release.set()
                    await draining
                    assert (await task)["ok"]
                else:
                    if interrupt != "finish":
                        task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
            await core.wait_workers()
            if interrupt == "drain":
                core.post_message(thread, "A new topic", actor="client")
                assert await core.run_once() is None
            else:
                assert (await core.recover())["events"] == 1
                assert (await core.run_once())["recovered"]
                await core.wait_workers()
            works = store.list_works()
            assert len(works) == 2 and {w["project"] for w in works} == set(drivers)
            assert all(w["origin_event_id"] == event["id"] for w in works)
            assert all(len(driver.started) == 1 and not driver.resumed for driver in drivers.values())
            assert model.calls == 1
            assert store.get_event(event["id"])["status"] == "done"
            assert core.metrics()["events_processing"] == core.metrics()["operations_active"] == 0
            assert not store._conn.execute("SELECT 1 FROM agent_meta WHERE key LIKE 'dispatch:%'").fetchone()
        finally:
            await core.aclose()

    asyncio.run(scenario())
