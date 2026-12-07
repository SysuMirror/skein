"""控制面侧的代码托管 PR：worker 只推分支，这里用托管方的 API 建 draft PR。

令牌只留在控制面，不进节点、不进 worker。只在 result 明确 pushed 时调用。

换一家代码托管（GitLab、Gitea、自建……）= 实现 :class:`ForgeClient` 上的方法，
在 ``FORGES`` 里登记，再用 ``SKEIN_FORGE`` 选上。详见 docs/extending.md。
读外部 PR 的 diff 与 CI 只走托管方的 HTTP API，绝不 clone、checkout 或执行 PR 里的代码。
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

Http = Callable[[str, str, dict | None], tuple[int, dict]]

log = logging.getLogger("skein.forge")

_REMOTE_RE = re.compile(
    r"github\.com[/:](?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)

# 分支存在性缓存的存活期：develop 可能中途被建出来，不能永远缓存。
_BASE_TTL = 600.0


class ForgeError(RuntimeError):
    pass


def _error_detail(data: dict) -> str:
    """GitHub 错误体：message + errors[] 里的 code/message（如 422 的 "not all refs are readable"，
    只看 message 会丢掉真正原因）。"""
    parts = [str(data.get("message") or "")]
    errors = data.get("errors")
    if isinstance(errors, list):
        for item in errors:
            if isinstance(item, dict):
                detail = str(item.get("message") or item.get("code") or "").strip()
                field = str(item.get("field") or "").strip()
                if detail:
                    parts.append(f"{field}: {detail}" if field else detail)
    return " | ".join(part for part in parts if part)


@dataclass(frozen=True)
class PullRequest:
    number: int
    url: str
    state: str = "open"
    base: str = ""
    repo: str = ""


@dataclass(frozen=True)
class RepoTarget:
    """A repository target: the forge slug and the PR base branch (empty = auto)."""

    slug: str = ""
    base: str = ""


def normalize_repos(raw: dict[str, Any] | None) -> dict[str, RepoTarget]:
    """值兼容 "owner/repo"、{"slug": ..., "base": ...} 与 RepoTarget 本身三种写法。"""
    repos: dict[str, RepoTarget] = {}
    for key, value in (raw or {}).items():
        if isinstance(value, RepoTarget):
            repos[str(key)] = value
        elif isinstance(value, str):
            repos[str(key)] = RepoTarget(slug=value)
        elif isinstance(value, dict):
            repos[str(key)] = RepoTarget(
                slug=str(value.get("slug") or ""),
                base=str(value.get("base") or ""),
            )
    return repos


def github_repo_from_remote(remote: str) -> str | None:
    """从 git remote 里取 owner/repo；不是 GitHub 就返回 None。"""
    value = (remote or "").strip()
    if not value:
        return None
    match = _REMOTE_RE.search(value)
    if match is None:
        return None
    return f"{match.group('owner')}/{match.group('repo')}"


class ForgeClient(Protocol):
    """一家代码托管的最小接口。PR 服务只依赖这几件事。"""

    name: str

    def repo_from_remote(self, remote: str) -> str | None:
        """从 worker 回报的 git remote 认出仓库标识；认不出返回 None。"""
        ...

    def repo_info(self, repo: str) -> dict | None:
        """仓库元数据（至少含 ``default_branch``）；查不到返回 None。"""
        ...

    def has_branch(self, repo: str, branch: str) -> bool: ...

    def create(
        self, repo: str, head: str, base: str, title: str, body: str, draft: bool = True
    ) -> PullRequest: ...

    def list_comments(self, repo: str, number: int) -> list[dict]:
        """Issue/PR conversation comments (GitHub issues API). Returns [] when none."""
        ...

    def create_comment(self, repo: str, number: int, body: str) -> dict:
        """Post one comment; returns the created comment JSON (at least id)."""
        ...

    def pull_files(self, repo: str, number: int) -> list[dict]:
        """Read-only file summaries (filename and patch) for one pull request."""
        ...

    def pull_checks(self, repo: str, number: int) -> list[dict]:
        """Read-only check and status rows (name, state, conclusion) for one pull request."""
        ...


class GitHubClient:
    name = "github"

    def __init__(
        self,
        token: str,
        api: str = "https://api.github.com",
        timeout: float = 15.0,
        http: Http | None = None,
    ) -> None:
        self._token = token
        self._api = api.rstrip("/")
        self._timeout = timeout
        self._http = http or self._urllib

    def repo_from_remote(self, remote: str) -> str | None:
        return github_repo_from_remote(remote)

    def _urllib(self, method: str, url: str, payload: dict | None) -> tuple[int, dict]:
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode()
        request = urllib.request.Request(
            url,
            data=body,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
                "User-Agent": "skein-control",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                raw = response.read()
                return response.status, json.loads(raw.decode() or "{}")
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                data = json.loads(raw.decode() or "{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                data = {"message": raw.decode("utf-8", "replace")}
            return exc.code, data
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ForgeError(f"github request failed: {exc}") from exc

    def _pull(self, data: dict, repo: str = "") -> PullRequest | None:
        number = data.get("number")
        url = str(data.get("html_url") or "")
        if not isinstance(number, int) or not url:
            return None
        raw_base = data.get("base")
        base = str(raw_base.get("ref") or "") if isinstance(raw_base, dict) else str(raw_base or "")
        return PullRequest(
            number=number,
            url=url,
            state=str(data.get("state") or "open"),
            base=base,
            repo=repo,
        )

    def repo_info(self, repo: str) -> dict | None:
        status, data = self._http("GET", f"{self._api}/repos/{repo}", None)
        return data if status == 200 and isinstance(data, dict) else None

    def has_branch(self, repo: str, branch: str) -> bool:
        url = f"{self._api}/repos/{repo}/branches/{urllib.parse.quote(branch, safe='')}"
        status, _ = self._http("GET", url, None)
        return status == 200

    def find_open(self, repo: str, head: str) -> PullRequest | None:
        owner = repo.split("/", 1)[0]
        query = urllib.parse.urlencode({"state": "open", "head": f"{owner}:{head}"})
        status, data = self._http(
            "GET", f"{self._api}/repos/{repo}/pulls?{query}", None
        )
        if status != 200 or not isinstance(data, list):
            return None
        for item in data:
            if isinstance(item, dict):
                found = self._pull(item, repo)
                if found is not None:
                    return found
        return None

    def create(
        self,
        repo: str,
        head: str,
        base: str,
        title: str,
        body: str,
        draft: bool = True,
    ) -> PullRequest:
        if "/" not in repo:
            raise ForgeError(f"invalid repo: {repo}")
        if not head:
            raise ForgeError("missing head branch")
        payload = {
            "title": title[:250],
            "head": head,
            "base": base,
            "body": body[:60000],
            "draft": draft,
        }
        status, data = self._http("POST", f"{self._api}/repos/{repo}/pulls", payload)
        if status == 201:
            created = self._pull(data, repo)
            if created is not None:
                return created
            raise ForgeError("github returned an unexpected pull request payload")
        if status == 422:
            existing = self.find_open(repo, head)
            if existing is not None:
                return existing
        raise ForgeError(f"github {status}: {_error_detail(data)}"[:300])

    def _check_issue(self, repo: str, number: int) -> None:
        if "/" not in repo:
            raise ForgeError(f"invalid repo: {repo}")
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise ForgeError(f"invalid issue number: {number}")

    def list_comments(self, repo: str, number: int) -> list[dict]:
        """Issue/PR conversation comments (GitHub issues API). Returns [] when none."""
        self._check_issue(repo, number)
        status, data = self._http(
            "GET", f"{self._api}/repos/{repo}/issues/{number}/comments", None
        )
        if status != 200 or not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict)]

    def create_comment(self, repo: str, number: int, body: str) -> dict:
        """Post one comment; returns the created comment JSON (at least id)."""
        self._check_issue(repo, number)
        if not isinstance(body, str) or not body.strip():
            raise ForgeError("empty comment body")
        status, data = self._http(
            "POST",
            f"{self._api}/repos/{repo}/issues/{number}/comments",
            {"body": body[:60000]},
        )
        if status == 201 and isinstance(data, dict):
            return data
        detail = _error_detail(data) if isinstance(data, dict) else ""
        raise ForgeError(f"github {status}: {detail}"[:300])

    def pull_files(self, repo: str, number: int) -> list[dict]:
        """Read-only file summaries for one pull request. Never clones or checks out."""
        self._check_issue(repo, number)
        status, data = self._http(
            "GET",
            f"{self._api}/repos/{repo}/pulls/{number}/files?per_page=100",
            None,
        )
        if status != 200 or not isinstance(data, list):
            detail = _error_detail(data) if isinstance(data, dict) else ""
            raise ForgeError(f"github {status}: {detail}"[:300])
        files: list[dict] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            files.append(
                {
                    "filename": str(item.get("filename") or ""),
                    "status": str(item.get("status") or ""),
                    "additions": _count(item.get("additions")),
                    "deletions": _count(item.get("deletions")),
                    "patch": str(item.get("patch") or "")[:4000],
                }
            )
        return files

    def pull_checks(self, repo: str, number: int) -> list[dict]:
        """Check runs and commit statuses on the pull request head. Read-only."""
        self._check_issue(repo, number)
        status, data = self._http("GET", f"{self._api}/repos/{repo}/pulls/{number}", None)
        if status != 200 or not isinstance(data, dict):
            detail = _error_detail(data) if isinstance(data, dict) else ""
            raise ForgeError(f"github {status}: {detail}"[:300])
        head = data.get("head")
        sha = str(head.get("sha") or "") if isinstance(head, dict) else ""
        if not sha:
            raise ForgeError("pull request has no head sha")
        quoted = urllib.parse.quote(sha, safe="")
        runs_status, runs = self._http(
            "GET",
            f"{self._api}/repos/{repo}/commits/{quoted}/check-runs?per_page=100",
            None,
        )
        if runs_status != 200 or not isinstance(runs, dict):
            detail = _error_detail(runs) if isinstance(runs, dict) else ""
            raise ForgeError(f"github {runs_status}: {detail}"[:300])
        state_status, combined = self._http(
            "GET", f"{self._api}/repos/{repo}/commits/{quoted}/status", None
        )
        if state_status != 200 or not isinstance(combined, dict):
            detail = _error_detail(combined) if isinstance(combined, dict) else ""
            raise ForgeError(f"github {state_status}: {detail}"[:300])
        checks: list[dict] = []
        for run in runs.get("check_runs") or []:
            if not isinstance(run, dict):
                continue
            checks.append(
                {
                    "name": str(run.get("name") or ""),
                    "state": str(run.get("status") or ""),
                    "conclusion": str(run.get("conclusion") or ""),
                    "url": str(run.get("html_url") or ""),
                }
            )
        for item in combined.get("statuses") or []:
            if not isinstance(item, dict):
                continue
            item_state = str(item.get("state") or "")
            checks.append(
                {
                    "name": str(item.get("context") or ""),
                    "state": item_state,
                    "conclusion": item_state,
                    "url": str(item.get("target_url") or ""),
                }
            )
        return checks


def _count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


# 可选的代码托管。新增一家：实现 ForgeClient，在这里登记一个 builder。
FORGES: dict[str, Callable[[Any], ForgeClient | None]] = {
    "github": lambda cfg: (
        GitHubClient(str(getattr(cfg, "github_token", "") or ""), api=str(getattr(cfg, "github_api", "") or "https://api.github.com"))
        if getattr(cfg, "github_token", "")
        else None
    ),
}


def build_forges(cfg: Any) -> list[ForgeClient]:
    """按配置装好可用的代码托管。没配令牌就是空列表（不建 PR，其余照常）。"""
    name = (str(getattr(cfg, "forge", "") or "github")).strip().lower()
    builder = FORGES.get(name)
    if builder is None:
        log.warning("unknown SKEIN_FORGE=%r; available: %s", name, ", ".join(sorted(FORGES)))
        return []
    client = builder(cfg)
    return [client] if client is not None else []


class PullRequestService:
    """把一次 worker result 变成 draft PR。

    基准分支解析顺序：仓库级 base → 全局 SKEIN_GITHUB_BASE → 自动
    （仓库有 develop 用 develop，否则用仓库默认分支）。自动结果按仓库短暂缓存。
    """

    def __init__(
        self,
        client: ForgeClient | Sequence[ForgeClient],
        repos: dict[str, RepoTarget | str] | None = None,
        base: str = "",
        draft: bool = True,
    ) -> None:
        self._forges = [client] if not isinstance(client, Sequence) else list(client)
        if not self._forges:
            raise ValueError("PullRequestService needs at least one forge")
        self._repos = normalize_repos(repos)
        self._base = (base or "").strip()
        self._draft = draft
        self._auto_cache: dict[str, tuple[str, float]] = {}

    def _forge_for_remote(self, remote: str) -> tuple[ForgeClient, str] | None:
        for forge in self._forges:
            repo = forge.repo_from_remote(remote)
            if repo:
                return forge, repo
        return None

    def _target_for(self, result: dict) -> tuple[ForgeClient, str, RepoTarget] | None:
        found = self._forge_for_remote(str(result.get("remote") or ""))
        if found is not None:
            forge, repo = found
            return forge, repo, RepoTarget(slug=repo)
        target = self._repos.get(str(result.get("repo_target") or ""))
        if target is not None and target.slug:
            return self._forges[0], target.slug, target
        return None

    def github_client(self) -> GitHubClient | None:
        """The forge that can read and post issue comments, when one is configured."""
        for forge in self._forges:
            if isinstance(forge, GitHubClient):
                return forge
        return None

    def base_for(self, repo_target: str, repo: str) -> str:
        target = self._repos.get(repo_target)
        if target is not None and target.base:
            return target.base
        if self._base:
            return self._base
        return self._auto_base(repo)

    def _auto_base(self, repo: str) -> str:
        if not repo:
            return "main"
        cached = self._auto_cache.get(repo)
        if cached is not None and time.monotonic() < cached[1]:
            return cached[0]
        forge = self._forges[0]
        info = forge.repo_info(repo)
        default = str(info.get("default_branch") or "") if info else ""
        try:
            has_develop = forge.has_branch(repo, "develop")
        except ForgeError as exc:
            # 网络抖动 ≠ 仓库没有 develop：退回默认分支，但不缓存，下次重新探测
            log.warning("develop probe failed for %s: %s", repo, exc)
            return default or "main"
        branch = "develop" if has_develop else (default or "main")
        if not has_develop:
            log.warning("no develop branch on %s, using %s", repo, branch)
        self._auto_cache[repo] = (branch, time.monotonic() + _BASE_TTL)
        return branch

    @staticmethod
    def _body(ticket: dict, result: dict, base: str = "") -> str:
        code = str(ticket.get("code") or "")
        title = str(ticket.get("title") or "")
        summary = str(ticket.get("summary") or "").strip()
        parts = [
            f"Skein ticket {code}: {title}",
            "",
        ]
        if summary:
            parts += ["Summary:", summary[:4000], ""]
        parts += [
            f"- Branch: {result.get('branch') or ''}",
            f"- Base commit: {result.get('base_commit') or ''}",
        ]
        if base:
            parts += [f"- Target branch: {base}"]
        parts += [
            "- Commits:",
            str(result.get("commits") or "(none)")[:3000],
            "",
            "- Changes:",
            str(result.get("diffstat") or "(none)")[:3000],
            "",
            "Delivered by a Skein worker; waiting for human review.",
            "Skein does not merge.",
        ]
        verification = result.get("verification")
        if isinstance(verification, dict):
            parts += [
                "",
                "- Verification:",
                f"  command: {str(verification.get('command') or '')[:500]}",
                f"  state: {verification.get('state') or 'error'}",
                f"  exit code: {verification.get('exit_code')}",
                f"  log tail: {str(verification.get('log_tail') or '')[:2000]}",
            ]
        return "\n".join(parts)

    def open_for(self, ticket: dict, result: Any) -> PullRequest | None:
        if not isinstance(result, dict):
            return None
        if not result.get("ok") or not result.get("pushed") or not result.get("branch"):
            return None
        target = self._target_for(result)
        if target is None:
            return None
        forge, repo, _ = target
        repo_target = str(result.get("repo_target") or "")
        base = self.base_for(repo_target, repo)
        code = str(ticket.get("code") or "")
        title = str(ticket.get("title") or "").strip() or "Skein fix"
        head = str(result.get("branch"))
        # PR creation is an external side effect. A control-plane crash after the forge
        # accepted the request but before the dispatch row stored the URL must converge on
        # the same PR, not open a second one. Forges that can look up an open PR expose
        # ``find_open``; older plugins simply skip this preflight.
        find = getattr(forge, "find_open", None)
        if callable(find):
            existing = find(repo, head)
            if existing is not None:
                if not existing.base:
                    existing = PullRequest(
                        number=existing.number,
                        url=existing.url,
                        state=existing.state,
                        base=base,
                        repo=existing.repo,
                    )
                return existing
        pr = forge.create(
            repo=repo,
            head=head,
            base=base,
            title=f"{code}: {title}" if code else title,
            body=self._body(ticket, result, base),
            draft=self._draft,
        )
        if not pr.base:
            pr = PullRequest(
                number=pr.number, url=pr.url, state=pr.state, base=base, repo=pr.repo
            )
        return pr
