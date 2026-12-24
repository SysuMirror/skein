"""Delivery runs without a network, credentials or a hosting account."""

import asyncio
import sys

import pytest
from agent_helpers import PlanFirstWorker

from skein.agent import AgentStore, SuperAgent
from skein.agent.store import ConflictError
from skein.config import Config

FIRST, SECOND, BASE, TARGET = (letter * 40 for letter in "abcd")


class Worker(PlanFirstWorker):
    async def start(self, session, work):
        self.session = session.id
        await self.submit(FIRST, BASE)

    async def submit(self, head, base):
        await self.core.worker_submit(
            self.session, head_sha=head, base_sha=base, changed_files=["src/file"],
            verification={"state": "passed", "acceptance": {"state": "passed", "items": []}},
        )

    def require_base(self, session, target):
        assert self.session == session and target == TARGET
        self.base = target

    async def steer(self, session, work, text):
        assert self.session == session.id
        await self.submit(SECOND, self.base)


@pytest.fixture()
def delivery(tmp_path, monkeypatch):
    adapter = tmp_path / "adapter.py"
    adapter.write_text("""
import json, os, sys
data = json.load(sys.stdin)
assert set(data) == {"action", "submission_id", "work_id", "head_sha", "base_sha"}
assert "FAKE_SECRET" not in os.environ
action, head = data["action"], data["head_sha"]
state = dict(preview="ready", integrate="integrated", close="closed", release="released")[action]
if action == "integrate" and head.startswith("a"):
    state = "conflict"
print(json.dumps(dict(head_sha=head, state=state, smoke=True, target_sha="d"*40,
                      preview_url="https://preview.invalid/" + head,
                      pr_url="https://review.invalid/" + data["submission_id"],
                      secret="should never appear")))
""", encoding="utf8")
    monkeypatch.setenv("FAKE_SECRET", "hidden")
    driver = Worker()
    core = SuperAgent(AgentStore.open(tmp_path / "agent.db"), driver=driver,
                      delivery_command=[sys.executable, str(adapter)])
    driver.core = core
    work = core.file_work(title="test", actor="person", plan_first=False)
    yield core, work["id"], adapter
    core.close()


def version(sub):
    return {"head_sha": sub["head_sha"], "submission_id": sub["id"], "actor": "person"}


def test_repair_requires_new_preview_and_verdict(delivery):
    core, wid, _ = delivery

    async def scenario():
        await core.dispatch_work(wid)
        await core.wait_workers()
        old = core.store.latest_submission_for_work(wid)
        before = core.delivery.current(old)
        assert before["state"] == "ready" and "secret" not in before
        with pytest.raises(ConflictError, match="delivery_stale"):
            await core.review(wid, "approve", actor="person")
        with pytest.raises(ConflictError, match="gate_blocked"):
            await core.review(wid, "approve", override=True, **version(old))
        result = await core.review(wid, "approve", **version(old))
        assert result["resumed"]
        await core.wait_workers()
        new = core.store.latest_submission_for_work(wid)
        assert new["base_sha"] == TARGET and new["head_sha"] == SECOND
        assert core.delivery.current(old)["state"] == "closed"
        assert core.delivery.current(new)["preview_url"] != before["preview_url"]
        with pytest.raises(ConflictError, match="delivery_stale"):
            await core.review(wid, "approve", **version(old))
        with pytest.raises(ConflictError):
            await core.deliver(wid, "release", **version(new))
        result = await core.review(wid, "approve", **version(new))
        assert result["work_status"] == "done"
        assert core.delivery.current(new)["state"] == "integrated"
        assert (await core.deliver(wid, "release", **version(new)))["state"] == "released"
        with pytest.raises(ConflictError, match="delivery_not_integrated"):
            await core.deliver(wid, "release", **version(new))

    asyncio.run(scenario())


@pytest.mark.parametrize("bad", [
    'head_sha="f"*40', 'smoke=False', 'preview_url="javascript:alert(1)"',
    'pr_url="https://user:password@preview.invalid/"',
    'preview_url="https://preview.invalid/?token=secret"',
])
def test_invalid_preview_is_not_approvable(delivery, bad):
    core, wid, adapter = delivery
    original = adapter.read_text()
    adapter.write_text(original.replace("print(json.dumps(dict(", "out = dict(")
                       .replace('appear")))', 'appear")') +
                       "\nout.update(" + bad + ")\nprint(json.dumps(out))\n")

    async def scenario():
        await core.dispatch_work(wid)
        await core.wait_workers()
        sub = core.store.latest_submission_for_work(wid)
        assert core.delivery.current(sub)["state"] == "preview_failed"
        with pytest.raises(ConflictError, match="delivery_gate_blocked"):
            await core.review(wid, "approve", **version(sub))
        adapter.write_text(original)
        assert (await core.deliver(wid, "preview", **version(sub)))["state"] == "ready"
        await core.cancel_work(wid, actor="person")
        assert core.delivery.current(sub)["state"] == "closed"

    asyncio.run(scenario())


def test_delivery_requires_acceptance():
    for value in ('["program"]', '{}', '[""]', 'null'):
        with pytest.raises(ValueError, match="SKEIN_AGENT_DELIVERY"):
            Config.from_env({"SKEIN_AGENT_DELIVERY": value})


def test_git_delivery_uses_immutable_candidates_and_fresh_base(tmp_path):
    import runpy
    import subprocess
    from pathlib import Path
    from unittest.mock import Mock

    helper = Path(__file__).resolve().parents[3] / "deploy/scripts/git_delivery.py"
    deliver = runpy.run_path(str(helper))["deliver"]
    worker, server, mirror = [tmp_path / key for key in ("worker", "server", "mirror")]

    def git(*args, cwd=worker):
        return subprocess.check_output(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgSign=false", *map(str, args)], cwd=cwd, text=True,
        ).strip()

    def commit(text):
        (worker / "shared").write_text(text)
        git("add", "shared")
        git("commit", "-qm", text)
        return git("rev-parse", "HEAD")

    git("init", "-q", worker, cwd=tmp_path)
    base = commit("base")
    for path in [server, mirror]:
        git("init", "-q", "--bare", path)
    git("push", server, "HEAD:refs/heads/develop", "HEAD:refs/heads/main")
    git("remote", "add", "worker", worker, cwd=mirror)
    git("remote", "add", "origin", server, cwd=mirror)
    first = commit("first")
    git("switch", "--detach", base)
    second = commit("second")
    host = Mock()

    def run(action, head):
        return deliver({"action": action, "submission_id": "sub_" + head,
                        "head_sha": head, "base_sha": base}, mirror, host)

    for head in [first, second]:
        assert run("preview", head)["smoke"]
    host.check.side_effect = TimeoutError
    assert run("integrate", first)["state"] == "preview_failed"
    assert git("rev-parse", "develop", cwd=server) == base
    host.check.side_effect = None
    assert run("integrate", first)["state"] == "integrated"
    host.merged.assert_called_once_with("skein/sub_" + first, first)
    assert git("rev-parse", "main", cwd=server) == base
    assert run("integrate", second) == {
        "state": "conflict", "target_sha": first, "head_sha": second,
    }
    assert git("rev-parse", "develop", cwd=server) == first
    with pytest.raises(ValueError, match="superseded"):
        run("release", second)
    assert run("release", first)["state"] == "released"
    assert git("rev-parse", "main", cwd=server) == first


def test_busy_verdict_excludes_concurrent_mutations(delivery, monkeypatch):
    core, wid, _ = delivery

    async def scenario():
        await core.dispatch_work(wid)
        await core.wait_workers()
        sub = core.store.latest_submission_for_work(wid)
        started, finish = asyncio.Event(), asyncio.Event()

        async def delayed(action, submission):
            assert action == "integrate"
            started.set()
            await finish.wait()
            return {"state": "integrated"}

        monkeypatch.setattr(core.delivery, "_call", delayed)
        approval = asyncio.create_task(core.review(wid, "approve", **version(sub)))
        await asyncio.wait_for(started.wait(), 2)
        with pytest.raises(ConflictError, match="delivery_busy"):
            await core.cancel_work(wid, actor="person")
        with pytest.raises(ConflictError, match="delivery_busy"):
            await core.review(wid, "reject", **version(sub))
        finish.set()
        assert (await approval)["work_status"] == "done"

    asyncio.run(scenario())
