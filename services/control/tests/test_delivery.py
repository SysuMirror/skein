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


def open_preview(core, wid, sub, actor="person"):
    core.delivery.mark_opened(wid, sub["id"], sub["head_sha"], actor)


def test_chat_and_router_share_only_the_current_preview(delivery):
    from skein.agent.context import build_router_context

    core, wid, _ = delivery
    thread = core.store.get_work(wid)["thread_id"]

    async def submit():
        await core.dispatch_work(wid)
        await core.wait_workers()

    asyncio.run(submit())
    sub = core.store.pending_submission_for_work(wid)
    event, _ = core.post_message(thread, "Preview status?", to_router=True)

    def snapshot():
        chat = core.get_thread_detail(thread)["works"][0]
        context = build_router_context(core.store, [event])["works"][0]
        assert chat.get("preview") == context.get("preview")
        return chat.get("preview")

    expected = {"state": "ready", "head_sha": FIRST, "submission_id": sub["id"],
                "expires_at": core.store.delivery_state(sub["id"])["expires_at"]}
    assert snapshot() == expected
    other = core.create_thread(title="other", actor="person")
    assert not core.get_thread_detail(other["id"])["works"]
    core.store.save_delivery(sub, "system", {
        **expected, "state": "preview_failed", "reason": "build failed",
        "preview_url": "private", "preview_opened_by": "private",
    })
    assert snapshot() == {
        "state": "preview_failed", "head_sha": FIRST, "submission_id": sub["id"], "reason": "build failed",
    }
    core.store.save_delivery(sub, "system", {**expected, "expires_at": 1})
    assert snapshot()["state"] == "expired"
    core.store.save_delivery(sub, "system", {**expected, "head_sha": SECOND})
    assert snapshot() is None
    core.store.save_delivery(sub, "system", expected)
    asyncio.run(core.review(wid, "reject", note="finished", **version(sub)))
    assert snapshot() is None


def test_first_successful_rerun_starts_waiting_preview_once(delivery, monkeypatch):
    core, wid, _ = delivery

    async def scenario():
        with monkeypatch.context() as patch:
            patch.setattr(core.delivery, "preview_eligible", lambda _: False)
            await core.dispatch_work(wid)
            await core.wait_workers()
        sub = core.store.latest_submission_for_work(wid)
        assert core.delivery.current(sub)["state"] == "waiting"
        await core.verify_submission(wid)
        assert core.delivery.current(sub)["state"] == "ready"
        await core.verify_submission(wid)
        assert len([d for d in core.store.list_decisions() if d["action"] == "delivery"]) == 2

    asyncio.run(scenario())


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
        with pytest.raises(ConflictError, match="preview_not_verified"):
            await core.review(wid, "approve", **version(old))
        open_preview(core, wid, old)
        result = await core.review(wid, "approve", **version(old))
        assert result["resumed"]
        await core.wait_workers()
        new = core.store.latest_submission_for_work(wid)
        assert new["base_sha"] == TARGET and new["head_sha"] == SECOND
        assert core.delivery.current(old)["state"] == "closed"
        assert core.store.integration_request(old["session_id"]) == (TARGET, FIRST)
        assert core.delivery.current(new)["preview_url"] != before["preview_url"]
        with pytest.raises(ConflictError, match="delivery_stale"):
            await core.review(wid, "approve", **version(old))
        with pytest.raises(ConflictError):
            await core.deliver(wid, "release", **version(new))
        open_preview(core, wid, new)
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

    host.preview.return_value = "https://preview.example.invalid"
    assert run("preview", first)["smoke"]
    host.preview.return_value = (None, 1234567890)
    preview = run("preview", second)
    assert preview["embedded"] and preview["smoke"] and preview["expires_at"] == 1234567890
    assert "preview_url" not in preview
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
        open_preview(core, wid, sub)
        approval = asyncio.create_task(core.review(wid, "approve", **version(sub)))
        await asyncio.wait_for(started.wait(), 2)
        with pytest.raises(ConflictError, match="delivery_busy"):
            await core.cancel_work(wid, actor="person")
        with pytest.raises(ConflictError, match="delivery_busy"):
            await core.review(wid, "reject", **version(sub))
        finish.set()
        assert (await approval)["work_status"] == "done"

    asyncio.run(scenario())


@pytest.fixture()
def ready_preview(delivery, rigs):
    core, wid, _ = delivery

    async def prepare():
        await core.dispatch_work(wid)
        await core.wait_workers()

    asyncio.run(prepare())
    sub = core.store.pending_submission_for_work(wid)
    url = f"/internal/agent/works/{wid}/preview/{sub['id']}/{FIRST}"
    return core, wid, sub, rigs(agent=core).client, url


def test_preview_route_requires_human_reviewer_and_bound_revision(ready_preview):
    from helpers import machine, signed_in

    _, wid, _, client, url = ready_preview
    path = f"/internal/agent/works/{wid}"
    member = signed_in("reader", "member")
    admin = signed_in("person", "admin")
    assert "preview_url" not in client.get(path, headers=member).json()["delivery"]
    assert client.get(url).status_code == 401
    for headers in [machine(), member]:
        assert client.get(url, headers=headers).status_code == 403
        assert client.post(url, headers=headers, json={}).status_code == 403
    assert client.get(url.replace(FIRST, SECOND), headers=admin).status_code == 409
    opened = client.get(url, headers=admin, follow_redirects=False)
    assert opened.status_code == 303
    assert opened.headers["location"] == "https://preview.invalid/" + FIRST
    assert opened.headers["cache-control"] == "no-store"
    assert opened.headers["referrer-policy"] == "no-referrer"


def test_preview_navigation_returns_to_work_without_opening_another_revision(ready_preview):
    from helpers import machine, signed_in

    core, wid, old, client, url = ready_preview
    admin = signed_in("person", "admin")
    html = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
    for headers, status in [({}, 401), (machine(), 403), (signed_in("reader"), 403)]:
        assert client.get(url, headers={**headers, **html}).status_code == status

    # The fake delivery adapter requests a new submission on first integration.
    async def revise():
        open_preview(core, wid, old)
        await core.review(wid, "approve", **version(old))
        await core.wait_workers()

    asyncio.run(revise())
    new = core.store.pending_submission_for_work(wid)
    assert new["head_sha"] == SECOND
    stale = client.get(url, headers={**admin, **html})
    assert stale.status_code == 409
    assert stale.headers["content-type"].startswith("text/html")
    assert stale.headers["cache-control"] == "no-store"
    assert stale.headers["referrer-policy"] == "no-referrer"
    assert "提交已更新" in stale.text
    assert f'/console/#/works/{core.store.get_work(wid)["code"]}' in stale.text
    assert "preview.invalid" not in stale.text
    assert not core.delivery.preview_verified(new, core.delivery.current(new))
    assert client.get(url, headers=admin).json() == {"detail": "delivery_stale"}
    post = client.post(url, headers={**admin, **html}, json={})
    assert post.json() == {"detail": "delivery_stale"}
    fetch = client.get(url, headers={**admin, **html, "Sec-Fetch-Mode": "cors"})
    assert fetch.json() == {"detail": "delivery_stale"}

    asyncio.run(core.cancel_work(wid, actor="person"))
    ended = client.get(url, headers={**admin, **html})
    assert ended.status_code == 409
    assert "没有待验收的提交" in ended.text and "返回任务" in ended.text
    assert client.get(url, headers=admin).json() == {"detail": "no_pending_submission"}


@pytest.mark.parametrize("status", [502, 503])
def test_unavailable_embedded_preview_does_not_record_a_visit(ready_preview, status):
    from fastapi.responses import Response
    from helpers import signed_in

    async def unavailable(*args):
        if status == 502:
            raise RuntimeError("adapter diagnostic")
        return Response("adapter diagnostic", status_code=status)

    core, _, sub, client, url = ready_preview
    core.delivery.preview_handler = unavailable
    core.store.save_delivery(sub, "system", {**core.delivery.current(sub), "embedded": True})
    admin = signed_in("person", "admin")
    failed = client.get(url, headers={**admin, "Accept": "text/html", "Sec-Fetch-Mode": "navigate"})
    assert failed.status_code == status
    assert "返回任务" in failed.text and "adapter diagnostic" not in failed.text
    assert not core.delivery.preview_verified(sub, core.delivery.current(sub))


def test_embedded_preview_blocks_expired_access_and_reaps_after_restart(delivery, rigs):
    import time

    from fastapi.responses import Response
    from helpers import signed_in

    from skein.agent.delivery import Delivery

    core, wid, adapter = delivery
    adapter.write_text(adapter.read_text().replace('close="closed"', 'expire="expired", close="closed"')
                       .replace('smoke=True,', 'smoke=True, embedded=True, preview_only=True, '
                                'expires_at=int(__import__("time").time())+600,'))
    calls = []

    async def handle(sid, head, user, body):
        calls.append((sid, head, user, body))
        return Response("ok")

    async def prepare():
        core.delivery.preview_handler = handle
        await core.dispatch_work(wid)
        await core.wait_workers()

    asyncio.run(prepare())
    sub = core.store.latest_submission_for_work(wid)
    url = f"/internal/agent/works/{wid}/preview/{sub['id']}/{FIRST}"
    client = rigs(agent=core).client
    admin = signed_in("reviewer", "admin")
    assert client.get(url, headers=admin).text == "ok"
    assert client.post(url, headers=admin, content="unsafe").status_code == 415
    assert client.post(url, headers=admin, json={}).text == "ok"
    assert calls == [(sub["id"], FIRST, "reviewer", b) for b in (None, b"{}")]
    record = core.delivery.current(sub)
    core.store.save_delivery(sub, "system", {**record, "expires_at": int(time.time()) - 1})
    expired = client.get(url, headers={**admin, "Accept": "text/html"})
    assert expired.status_code == 409 and "过期" in expired.text and "返回任务" in expired.text
    assert len(calls) == 2
    assert client.get(url, headers=admin).status_code == 409
    assert client.post(url, headers=admin, json={}).status_code == 409
    with pytest.raises(ConflictError, match="delivery_gate_blocked"):
        asyncio.run(core.review(wid, "approve", **version(sub)))
    fresh = Delivery(core.store, core.delivery.command)
    asyncio.run(fresh.reap())
    assert core.store.delivery_state(sub["id"])["state"] == "expired"
    assert not core.store.due_previews(time.time())
    assert core.store.pending_submission_for_work(wid)["id"] == sub["id"]
    asyncio.run(core.deliver(wid, "preview", **version(sub)))
    assert client.get(url, headers=admin).text == "ok"
    assert asyncio.run(core.review(wid, "approve", **version(sub)))["work_status"] == "done"
    assert client.get(url, headers=admin).status_code == 409
    assert fresh.current(sub)["state"] == "closed"


def test_preview_ttl_defaults_to_seven_days_and_caps_longer_adapter_deadlines(delivery):
    import time

    from skein.agent.delivery import PREVIEW_TTL

    core, wid, adapter = delivery
    original = adapter.read_text()

    async def submit():
        await core.dispatch_work(wid)
        await core.wait_workers()

    before = int(time.time())
    asyncio.run(submit())
    sub = core.store.pending_submission_for_work(wid)
    state = core.delivery.current(sub)
    assert state["state"] == "ready"
    assert before + PREVIEW_TTL <= state["expires_at"] <= int(time.time()) + PREVIEW_TTL

    adapter.write_text(original.replace(
        "smoke=True,", 'smoke=True, expires_at=int(__import__("time").time())+20*86400,'))
    capped = asyncio.run(core.deliver(wid, "preview", **version(sub)))
    assert capped["state"] == "ready"
    assert int(time.time()) + PREVIEW_TTL - 5 <= capped["expires_at"] <= int(time.time()) + PREVIEW_TTL

    adapter.write_text(original.replace(
        "smoke=True,", 'smoke=True, expires_at=int(__import__("time").time())+600,'))
    shorter = asyncio.run(core.deliver(wid, "preview", **version(sub)))
    assert shorter["state"] == "ready"
    assert int(time.time()) + 595 <= shorter["expires_at"] <= int(time.time()) + 605


def test_preview_limit_evicts_the_least_recently_used_and_relaunches_on_demand(delivery):
    import time

    from skein.agent import delivery as delivery_module

    core, _, adapter = delivery
    adapter.write_text(adapter.read_text().replace(
        'close="closed"', 'expire="expired", close="closed"'))

    async def dispatch(ids):
        for wid in ids:
            await core.dispatch_work(wid)
            await core.wait_workers()

    works = [
        core.file_work(title=f"lru {i}", actor="person", plan_first=False, thread_key=f"lru-{i}")["id"]
        for i in range(3)
    ]
    asyncio.run(dispatch(works))
    subs = [core.store.pending_submission_for_work(wid) for wid in works]
    assert all(core.store.delivery_state(sub["id"])["state"] == "ready" for sub in subs)
    expiry = int(time.time()) + delivery_module.PREVIEW_TTL
    for rank, sub in enumerate(subs, 1):
        record = core.store.delivery_state(sub["id"])
        core.store.save_delivery(sub, "system", {
            **record, "ready_at": 1000 * rank, "preview_opened_at": 0, "expires_at": expiry,
        })
    opened = core.store.delivery_state(subs[0]["id"])
    core.store.save_delivery(subs[0], "system", {**opened, "preview_opened_at": 5000})

    fourth = core.file_work(title="lru 3", actor="person", plan_first=False, thread_key="lru-3")
    asyncio.run(dispatch([fourth["id"]]))
    fourth_sub = core.store.pending_submission_for_work(fourth["id"])
    assert core.store.delivery_state(fourth_sub["id"])["state"] == "ready"
    assert core.store.delivery_state(subs[1]["id"])["state"] == "expired"
    assert core.store.delivery_state(subs[0]["id"])["state"] == "ready"
    assert core.store.delivery_state(subs[2]["id"])["state"] == "ready"
    assert len(core.delivery._live_previews()) == delivery_module.MAX_READY_PREVIEWS

    relaunched = asyncio.run(core.deliver(works[1], "preview", **version(subs[1])))
    assert relaunched["state"] == "ready"
    assert core.store.delivery_state(subs[1]["id"])["state"] == "ready"
    assert len(core.delivery._live_previews()) == delivery_module.MAX_READY_PREVIEWS
    assert core.store.delivery_state(subs[2]["id"])["state"] == "expired"
