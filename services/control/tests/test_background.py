from __future__ import annotations

import asyncio

from helpers import make_app

from skein.background import TaskSupervisor


def test_task_supervisor_cancels_and_awaits_tasks():
    async def scenario():
        supervisor = TaskSupervisor("test")

        async def sleeper():
            await asyncio.sleep(3600)

        task = supervisor.spawn(sleeper(), name="sleeper")
        await asyncio.sleep(0)
        assert supervisor.tasks == [task]
        assert task.get_name() == "test:sleeper"
        await supervisor.shutdown(timeout=1)
        assert task.done()
        assert task.cancelled()

    asyncio.run(scenario())


def test_app_tracks_and_stops_router_loop(tmp_path):
    rig = make_app(tmp_path, router_mode="rules")
    with rig.client:
        tasks = list(rig.client.app.state.recovery_tasks)
        assert len(tasks) == 6
        assert "skein-control:router-proactive" in {task.get_name() for task in tasks}
    assert all(task.done() for task in tasks)
    rig.conn.close()
