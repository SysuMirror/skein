"""Optional Git fast-forward adapter. Import from a trusted private launcher.

The launcher supplies a dedicated bare mirror, a deployment provider and credentials
for the mirror's origin. Never load provider code or Git config from a worker checkout.
"""

import re
import subprocess


def deliver(task, mirror, provider, *, integration="develop", production="main", env=None):
    """Run one idempotent request. The provider owns hosting, smoke tests and cleanup."""
    sid, head, base = (task[k] for k in ("submission_id", "head_sha", "base_sha"))
    if not re.fullmatch(r"[A-Za-z0-9_-]+", sid) or not all(
        re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", rev) for rev in (base, head)
    ):
        raise ValueError("invalid delivery identity")
    if integration == production:
        raise ValueError("integration and production must differ")
    candidate = "skein/" + sid
    action = task["action"]

    def git(*args, check=True):
        return subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *args], cwd=mirror,
            env=env, check=check, capture_output=True, text=True, timeout=60,
        )

    def tip(branch):
        ref = "refs/heads/" + branch
        return git("ls-remote", "--exit-code", "origin", ref).stdout.split()[0]

    def push(branch, old):
        ref = "refs/heads/" + branch
        git("merge-base", "--is-ancestor", old, head)
        git("push", "--force-with-lease=" + ref + ":" + old, "origin", head + ":" + ref)

    def reply(state, **fields):
        return {"head_sha": head, "state": state, **fields}

    if action == "expire":
        provider.expire(candidate, head)
        return reply("expired")
    if action == "close":
        provider.close(candidate, head)
        return reply("closed")
    if action == "preview":
        # Import only the requested commit from the unprivileged repository.
        git("fetch", "--no-tags", "--no-write-fetch-head", "worker", head)
        git("merge-base", "--is-ancestor", base, head)
        ref = "refs/heads/" + candidate
        if not git("ls-remote", "origin", ref).stdout:
            git("push", "--force-with-lease=" + ref + ":", "origin", head + ":" + ref)
        if tip(candidate) != head:
            raise ValueError("candidate moved")
        pr_url = provider.pull_request(candidate, integration, head)
        url = provider.preview(candidate, head)
        provider.check(candidate, head)
        ttl = {}
        if isinstance(url, tuple):
            url, ttl["expires_at"] = url
        if url is None:
            if "expires_at" not in ttl:
                raise ValueError("embedded preview needs a deadline")
            return reply("ready", pr_url=pr_url, embedded=True, smoke=True, **ttl)
        return reply("ready", pr_url=pr_url, preview_url=url, smoke=True, **ttl)
    if action not in ("integrate", "release"):
        raise ValueError("unknown action")

    git("fetch", "--no-tags", "origin")
    current = tip(integration)
    if action == "release":
        if current != head:
            raise ValueError("release superseded")
        live = tip(production)
        if live != head:
            provider.check(integration, head)
            push(production, live)
        provider.check(production, head)
        return reply("released")

    if current != head:
        if tip(candidate) != head:
            raise ValueError("candidate moved")
        if current != base:
            result = git("merge-tree", "--write-tree", current, head, check=False)
            if result.returncode not in (0, 1):
                raise ValueError("merge analysis failed")
            provider.sync_base(current)
            return reply("conflict" if result.returncode else "stale", target_sha=current)
        try:
            provider.check(candidate, head)
        except (TimeoutError, ConnectionError, ValueError):
            # It is safe to rebuild or reject this preview before attempting the push.
            return reply("preview_failed")
        push(integration, current)
    provider.check(integration, head)
    provider.sync_base(head)
    provider.merged(candidate, head)
    return reply("integrated")
