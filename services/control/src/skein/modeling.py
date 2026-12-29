"""Built-in architecture modeling: the control plane reads a repository and asks its
configured model for a living ``.arch/*.mmd`` model following ADD / arch-modeling.

Project Hub runs this in-process when the operator policy authorizes a repository for
modeling without an external ``command`` adapter. Repository access is read-only: file
trees and raw file text are fetched from the configured GitHub-compatible API (or read
from an applied checkout); repository code is never executed.
"""

from __future__ import annotations

import asyncio
import base64
import re
import tarfile
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from skein import architecture
from skein.llm import ChatModel, ModelError, complete_json

MAX_FILES = 36
MAX_FILE_CHARS = 5_000
MAX_PROSE_CHARS = 4_000
PROSE_FILES = 7
MAX_CONTEXT_CHARS = 130_000
MAX_MANIFEST = 600
MAX_PLAN_DIAGRAMS = 14
MAX_DIAGRAM_CHARS = 8_000
FETCH_CONCURRENCY = 6
GENERATE_CONCURRENCY = 3
MODEL_TIMEOUT = 240.0
MODEL_MAX_TOKENS = 4096

SKIP_DIRS = {
    ".git", ".github", ".venv", "venv", "node_modules", "vendor", "third_party",
    "dist", "build", "target", "coverage", "__pycache__", "wheelhouse", "libs",
    "devdebs", "public", "static", "assets", "tests", "test", "__tests__",
    "fixtures", "examples", "migrations_old",
}
SKIP_FILES = {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "composer.lock", "go.sum"}
SOURCE_EXTS = {
    ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte",
    ".go", ".rs", ".java", ".kt", ".cs", ".rb", ".php", ".swift", ".scala",
    ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".m", ".mm",
    ".sql", ".sh", ".bash", ".ps1", ".proto", ".graphql",
    ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".md", ".txt",
    ".cmake",
}
CODE_EXTS = {
    ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte",
    ".go", ".rs", ".java", ".kt", ".cs", ".rb", ".php", ".swift", ".scala",
    ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".m", ".mm",
}
CONFIG_NAMES = {
    "readme.md", "readme.zh-cn.md", "agents.md", "claude.md", "architecture.md",
    "config.yml", "config.yaml", "config.py", "settings.py", "package.json",
    "pyproject.toml", "cmakelists.txt", "makefile", "dockerfile", "docker-compose.yml",
    "docker-compose.yaml", "compose.yml", "compose.yaml", "go.mod", "cargo.toml",
    "pom.xml", "build.gradle", "setup.py", "requirements.txt",
}
FOCUS_WORDS = (
    "main", "app", "core", "server", "route", "handler", "api", "schema", "model",
    "migration", "config", "auth", "session", "token", "login", "user", "account",
    "worker", "client", "router", "store", "database", "domain", "service", "index",
)
KEY_WORDS = (
    "route", "core", "main", "config", "schema", "model", "migration", "domain",
    "server", "index", "entry",
)
FAMILY = {
    "OVERVIEW": ("flowchart", "graph"),
    "FLOW": ("flowchart", "graph"),
    "DOMAIN": ("classdiagram",),
    "CLASS": ("classdiagram",),
    "DATA": ("classdiagram", "erdiagram"),
    "SEQUENCE": ("sequencediagram",),
    "STATE": ("statediagram",),
    "OTHER": (),
}
ANNOTATION_KINDS = (
    "proposal", "question", "design", "impl", "drift", "commonality", "accidental",
)

PLAN_SYSTEM = """\
你是架构建模器。按“架构驱动开发（ADD）/ arch-modeling”规范阅读仓库，为它规划 .arch/ 下的活体架构图谱（Mermaid）。
只输出一个 JSON 对象，不要任何解释或 Markdown 围栏，也不要在 JSON 之前输出分析或总结文字：
{"diagrams":[{"path":"全景边界.mmd","purpose":"一句话说明这张图回答什么问题"}]}

规则：
1. 架构层（方向层）必须使用中文文件名，至少包含：
   - 全景边界.mmd：全景边界图（flowchart），按业务域/能力分组列出模块与依赖方向；
   - 领域概念.mmd：领域概念图（classDiagram），只放核心领域概念、关键语义属性与真实关系；
   - 业务流-<场景>.mmd：跨域主干业务意图流（flowchart），每个独立核心闭环一张。
2. 实现层（约束层，按需、宁缺毋滥）放在 impl/ 下，只为真正非平凡的机制建图：
   - impl/state-<对象>.mmd（stateDiagram-v2，生命周期状态机）
   - impl/seq-<机制>.mmd（sequenceDiagram，跨组件协议顺序与关键失败分支）
   - impl/schema-<主题>.mmd（erDiagram 或 classDiagram，持久化表结构）
   - impl/dto-<主题>.mmd 或 impl/class-<主题>.mmd（classDiagram，跨边界数据契约/组件契约）
   - impl/flow-<机制>.mmd（flowchart，多路径决策流）
   普通 CRUD、简单透传不建图。
3. 图谱语言无关、低熵：节点/类/状态只表达单一业务概念或原子动作，用中文短名词或动宾短语；
   不得出现函数名、类名、字段名、表名、HTTP 路径、Redis 键名、结构体/JSON 字面量或 if 条件。
4. 源码是唯一事实来源：文档区可能大幅落后于实现（仍然描述已经删除的功能）。
   先看源码区的路由注册、处理器、仓储与迁移；只有源码中存在对应实现的功能才可入图，
   仅存在于文档中的功能一律视为已下线，不要为它建图或写进节点/状态/流程。
5. 全仓库共 3–12 张图（仓库简单时可更少），必须包含 全景边界.mmd；不要重复建同构图。
6. path 只能是相对 .arch/ 的 .mmd 文件（不带 .arch/ 前缀，不能含隐藏目录或 ..）。
   架构层文件名必须是 全景边界.mmd / 领域概念.mmd / 业务流-<场景>.mmd，不要用英文名。
"""

DIAGRAM_SYSTEM = """\
你是架构建模器（arch-modeling）。只为指定的单个 .arch 图谱文件编写 Mermaid 源码。
只输出一个 JSON 对象：{"source":"<Mermaid 源码>"}，不要任何解释或 Markdown 围栏；
不要在 JSON 之前输出分析、要点或总结文字。

写作规则：
- 第一行必须是合法的图声明，并与文件名匹配：全景边界/业务流- 用 flowchart LR 或 flowchart TD；
  领域概念/class-/dto- 用 classDiagram；impl/state- 用 stateDiagram-v2；impl/seq- 用 sequenceDiagram；
  impl/schema- 用 erDiagram 或 classDiagram。
- flowchart 节点统一写成 `Id["中文标签"]`（Id 用 ASCII 字母数字下划线），不要把含空格的中文短语直接当节点 ID；
  节点形状括号必须成对，如 A["标签"]、B{"判断?"}、C(["开始"])，不要漏写右括号或右方括号。
- stateDiagram-v2 只使用顶层状态转移和顶层注解；注解必须写成块形式：
  note right of 状态名
    第一行
    第二行
  end note
  禁止 `state X { ... }` 子块、`note right of X : 行内文字` 以及字面量 \\n；状态名用不含空格和标点的短语。
- sequenceDiagram 的注解只能写成单行 `Note right of 参与者: 说明`（或 `Note over A,B: 说明`），不要用多行块或 `end note`。
- 节点/类/状态/参与者只表达单一业务概念、状态或原子动作，标签用中文短名词或动宾短语；
  不写完整主谓句、分号拼接条款，也不写函数名、类名、字段名、表名、HTTP 接口路径、Redis 键名或 if 表达式。
- 用图的结构（subgraph、箭头、状态迁移、参与者生命线、类关系、实体基数）承载约束，
  不要把说明文字塞进方框。
- 源码是唯一事实来源：文档区可能落后于实现并描述已删除的功能。先核对源码区的路由、处理器与表结构，
  只写当前源码可验证的结构、状态与流程；文档提到的功能若源码中不存在，不要绘制，也不要在批注里提及。
- 只可为真实节点添加下钻跳转，且目标必须在本次图谱清单内（仅 flowchart 与 classDiagram 支持 click）：
  flowchart：click NodeId href "./业务流-登录.mmd" "下钻说明"
  classDiagram：click ClassId href "./impl/schema-x.mmd" "说明"
  stateDiagram-v2 与 sequenceDiagram 不支持 click，禁止写 click 行；关联其他图请写在批注正文中。
- 可在文件末尾写 1–3 条批注，严格按此格式：
  %% @review id=r1 author=ai:architect kind=proposal status=open targets=<节点ID或diagram> | <一句话设计取舍或风险>
  kind 只能用 proposal、question、design、impl、drift、commonality、accidental；只写源码可验证的事实。
- 源码放在 JSON 字符串里，用 \\n 换行；整张图控制在 3000 字符以内。
"""


def _interesting(path: str) -> bool:
    parts = PurePosixPath(path).parts
    if not parts or any(part.startswith(".") for part in parts[:-1]):
        return False
    if any(part.lower() in SKIP_DIRS for part in parts[:-1]):
        return False
    name = parts[-1].lower()
    if name in SKIP_FILES or name.endswith((".min.js", ".min.css", ".map")):
        return False
    return PurePosixPath(name).suffix in SOURCE_EXTS or name in CONFIG_NAMES


def _score(path: str) -> int:
    lower = path.lower()
    name = lower.rsplit("/", 1)[-1]
    score = max(0, 40 - 3 * lower.count("/"))
    if name in CONFIG_NAMES:
        score += 45
    if lower.endswith(".md"):
        score += 25
    if not _is_prose(path):
        if any(word in name for word in FOCUS_WORDS):
            score += 20
        if any(word in name for word in KEY_WORDS):
            score += 12
        if "/src/" in lower or lower.startswith("src/") or "/app/" in lower:
            score += 10
        if PurePosixPath(name).suffix in CODE_EXTS:
            score += 8
    return score


def _is_prose(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    return name.endswith((".md", ".txt")) or name in CONFIG_NAMES


def _select_paths(paths: list[str], limit: int = MAX_FILES) -> list[str]:
    candidates = [path for path in paths if _interesting(path)]
    prose = sorted(
        (path for path in candidates if _is_prose(path)),
        key=lambda path: (-_score(path), path),
    )[:PROSE_FILES]
    code = sorted(
        (path for path in candidates if not _is_prose(path)),
        key=lambda path: (-_score(path), path),
    )[: max(0, limit - len(prose))]
    return prose + code


def _clip(text: str, limit: int = MAX_FILE_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…（已截断）"


def _clip_for(path: str, text: str) -> str:
    return _clip(text, MAX_PROSE_CHARS if _is_prose(path) else MAX_FILE_CHARS)


def _context_digest(manifest: list[str], files: dict[str, str]) -> str:
    lines = ["仓库文件清单（节选）："]
    for path in manifest[:MAX_MANIFEST]:
        lines.append("  " + path)
    if len(manifest) > MAX_MANIFEST:
        lines.append(f"  … 共 {len(manifest)} 个文件")
    source: list[str] = []
    docs: list[str] = []
    used = 0
    ordered = [p for p in files if not _is_prose(p)] + [p for p in files if _is_prose(p)]
    for path in ordered:
        block = f"\n===== {path} =====\n{_clip(files[path])}\n"
        if used + len(block) > MAX_CONTEXT_CHARS:
            break
        (docs if _is_prose(path) else source).append(block)
        used += len(block)
    parts = ["\n".join(lines)]
    if source:
        parts.append("\n【源码与配置 · 唯一事实来源】" + "".join(source))
    if docs:
        parts.append(
            "\n【文档 · 可能落后于实现，仅用于术语参考】" + "".join(docs)
        )
    return "\n".join(parts)


def _read_checkout_context(root: str) -> dict[str, Any]:
    base = Path(root)
    if not base.is_dir():
        raise ValueError("检查目录不存在")
    manifest: list[str] = []
    files: dict[str, str] = {}
    candidates: list[str] = []
    for path in base.rglob("*"):
        try:
            if not path.is_file() or path.is_symlink():
                continue
            rel = path.relative_to(base).as_posix()
            if path.stat().st_size > 2_000_000:
                continue
        except OSError:
            continue
        manifest.append(rel)
        if _interesting(rel):
            candidates.append(rel)
    manifest.sort()
    used = 0
    for rel in _select_paths(candidates):
        try:
            text = (base / rel).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "\x00" in text[:1024]:
            continue
        clipped = _clip_for(rel, text)
        if used + len(clipped) > MAX_CONTEXT_CHARS:
            break
        files[rel] = clipped
        used += len(clipped)
    return {"manifest": manifest, "files": files}


def _api_token_headers(token: str) -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "skein-modeling"}
    if token:
        headers["Authorization"] = "Bearer " + token
    return headers


def _raw_base(api_base: str) -> str:
    host = urlsplit(api_base).netloc.lower()
    if host == "api.github.com":
        return "https://raw.githubusercontent.com"
    return ""


async def _fetch_blob(
    client: httpx.AsyncClient, *, api_base: str, repository: str, entry: dict[str, Any],
) -> str:
    blob = str(entry.get("sha") or "")
    if not blob:
        return ""
    response = await client.get(f"{api_base}/repos/{repository}/git/blobs/{blob}")
    response.raise_for_status()
    data = response.json()
    if data.get("encoding") != "base64":
        return ""
    raw = base64.b64decode(data.get("content") or "")
    text = raw.decode("utf-8", "ignore")
    return "" if "\x00" in text[:1024] else text


def _raw_url(raw_base: str, repository: str, sha: str, path: str) -> str:
    return f"{raw_base}/{repository}/{sha}/{quote(path, safe='/')}"


async def _api_context(
    repository: str, sha: str, *, api_base: str, token: str = "", proxy: str = "",
) -> dict[str, Any]:
    """Tree + raw/blob API snapshot used for non-GitHub-hosted installations."""
    base = api_base.rstrip("/")
    raw_base = _raw_base(api_base)
    headers = _api_token_headers(token)
    blob_timeout = httpx.Timeout(connect=5.0, read=20.0, write=10.0, pool=10.0)
    raw_timeout = httpx.Timeout(connect=3.0, read=8.0, write=5.0, pool=5.0)
    try:
        async with httpx.AsyncClient(
            headers=headers, timeout=blob_timeout, trust_env=False, proxy=proxy or None,
        ) as client:
            response = await client.get(f"{base}/repos/{repository}/git/trees/{sha}?recursive=1")
            response.raise_for_status()
            tree = response.json()
            if tree.get("truncated"):
                raise ValueError("仓库目录树过大，无法完整读取")
            entries = [
                entry for entry in tree.get("tree", [])
                if entry.get("type") == "blob"
                and entry.get("mode") in ("100644", "100755")
                and int(entry.get("size") or 0) <= 2_000_000
            ]
            by_path = {str(entry["path"]): entry for entry in entries}
            manifest = sorted(by_path)
            selected = _select_paths(manifest)
            # The raw CDN is not reachable from every network; probe once with a short
            # timeout and fall back to the API blob endpoint for the whole batch.
            raw_text: dict[str, str] = {}
            if raw_base and selected:
                try:
                    probe = await client.get(
                        _raw_url(raw_base, repository, sha, selected[0]), timeout=raw_timeout
                    )
                    if probe.status_code == 200 and "\x00" not in probe.text[:1024]:
                        raw_text[selected[0]] = probe.text
                except httpx.HTTPError:
                    pass
            use_raw = bool(raw_text)
            semaphore = asyncio.Semaphore(FETCH_CONCURRENCY)

            async def one(path: str) -> tuple[str, str]:
                async with semaphore:
                    if path in raw_text:
                        return path, raw_text[path]
                    if use_raw:
                        try:
                            raw = await client.get(
                                _raw_url(raw_base, repository, sha, path), timeout=raw_timeout
                            )
                            if raw.status_code == 200:
                                text = raw.text
                                return path, "" if "\x00" in text[:1024] else text
                        except httpx.HTTPError:
                            pass
                    try:
                        return path, await _fetch_blob(
                            client, api_base=base, repository=repository, entry=by_path[path]
                        )
                    except (httpx.HTTPError, ValueError):
                        return path, ""

            results = await asyncio.gather(*(one(path) for path in selected))
    except ValueError:
        raise
    except (httpx.HTTPError, KeyError, TypeError) as exc:
        raise ValueError("无法读取仓库内容，请核对分支与访问额度") from exc
    files: dict[str, str] = {}
    used = 0
    for path, text in results:
        if not text.strip():
            continue
        clipped = _clip_for(path, text)
        if used + len(clipped) > MAX_CONTEXT_CHARS:
            break
        files[path] = clipped
        used += len(clipped)
    return {"manifest": manifest[:MAX_MANIFEST + 50], "files": files}


ARCHIVE_CONCURRENCY = 1


def _archive_entries(fileobj) -> tuple[list[str], dict[str, str]]:
    """Read every path plus interesting text files from a GitHub source archive."""
    manifest: list[str] = []
    texts: dict[str, str] = {}
    with tarfile.open(fileobj=fileobj, mode="r:gz") as archive:
        for member in archive:
            if not member.isfile():
                continue
            rel = member.name.split("/", 1)[1] if "/" in member.name else member.name
            if not rel:
                continue
            manifest.append(rel)
            if member.size > 2_000_000 or not _interesting(rel):
                continue
            handle = archive.extractfile(member)
            if handle is None:
                continue
            raw = handle.read()
            if b"\x00" in raw[:1024]:
                continue
            texts[rel] = raw.decode("utf-8", "ignore")
    manifest.sort()
    return manifest, texts


async def _archive_context(
    repository: str, sha: str, *, api_base: str = "https://api.github.com", token: str = "",
) -> dict[str, Any]:
    """Stream the repository source archive; authenticated tarball API when a token is set."""
    api_base = api_base.rstrip("/")
    if token:
        url = f"{api_base}/repos/{repository}/tarball/{sha}"
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "skein-modeling",
            "Authorization": "Bearer " + token,
        }
    else:
        url = f"https://codeload.github.com/{repository}/tar.gz/{sha}"
        headers = {"User-Agent": "skein-modeling"}
    timeout = httpx.Timeout(connect=10.0, read=240.0, write=10.0, pool=10.0)
    async with httpx.AsyncClient(
        timeout=timeout, trust_env=False, follow_redirects=True, headers=headers,
    ) as client:
        with tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024) as tmp:
            async with client.stream("GET", url) as response:
                if response.status_code != 200:
                    raise ValueError("repository archive unavailable")
                async for chunk in response.aiter_bytes(65536):
                    tmp.write(chunk)
            tmp.seek(0)
            manifest, texts = await asyncio.to_thread(_archive_entries, tmp)
    if not manifest:
        raise ValueError("repository archive is empty")
    files: dict[str, str] = {}
    used = 0
    for rel in _select_paths(manifest):
        text = texts.get(rel)
        if not text or not text.strip():
            continue
        clipped = _clip_for(rel, text)
        if used + len(clipped) > MAX_CONTEXT_CHARS:
            break
        files[rel] = clipped
        used += len(clipped)
    return {"manifest": manifest[:MAX_MANIFEST + 50], "files": files}


async def repository_context(
    repository: str, sha: str, *, api_base: str, token: str = "", proxy: str = "",
) -> dict[str, Any]:
    """Read-only repository snapshot: full manifest plus bounded interesting file text."""
    if _raw_base(api_base):
        try:
            return await _archive_context(repository, sha, api_base=api_base, token=token)
        except (httpx.HTTPError, tarfile.TarError, OSError, EOFError, ValueError):
            pass
    return await _api_context(repository, sha, api_base=api_base, token=token, proxy=proxy)


def _valid_architecture_name(path: str) -> bool:
    if path.startswith("impl/"):
        return True
    stem = PurePosixPath(path).stem
    return stem in ("全景边界", "领域概念") or (
        stem.startswith("业务流-") and len(stem) > 4
    )


def _validate_plan(parsed: dict) -> list[dict[str, str]]:
    if not isinstance(parsed, dict) or not isinstance(parsed.get("diagrams"), list):
        raise ValueError("缺少 diagrams 数组")  # noqa: TRY004 - complete_json repairs ValueError
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in parsed["diagrams"]:
        if not isinstance(raw, dict) or not isinstance(raw.get("path"), str):
            raise ValueError("diagrams 的每一项需要 path 字符串")  # noqa: TRY004
        path = architecture.normalize_path(raw["path"])
        if any(part.startswith(".") for part in PurePosixPath(path).parts):
            raise ValueError(f"不允许隐藏路径: {path}")
        if len(path) > 120:
            raise ValueError("图谱路径过长")
        if not _valid_architecture_name(path):
            raise ValueError(
                f"架构层图谱必须使用中文文件名（全景边界.mmd / 领域概念.mmd / 业务流-<场景>.mmd）：{path}"
            )
        if path in seen:
            raise ValueError(f"重复的图谱路径: {path}")
        seen.add(path)
        purpose = raw.get("purpose")
        items.append({"path": path, "purpose": str(purpose)[:300] if purpose else ""})
    if not items:
        raise ValueError("图谱计划为空")
    if len(items) > MAX_PLAN_DIAGRAMS:
        raise ValueError(f"图谱数量过多（最多 {MAX_PLAN_DIAGRAMS} 张）")
    if "全景边界.mmd" not in seen:
        raise ValueError("图谱计划必须包含 全景边界.mmd")
    return items


def _first_line(source: str) -> str:
    for line in source.splitlines():
        trimmed = line.strip()
        if trimmed and not trimmed.startswith("%%"):
            return trimmed.lower()
    return ""


def _normalize_source(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    text = text.strip()
    if "\n" not in text and "\\n" in text:
        text = text.replace("\\n", "\n")
    if '\\"' in text:
        text = text.replace('\\"', '"')
    return text.strip()


_FLOW_ARROW = re.compile(
    r"\s*(?:<-->|<--|-->|---|==>|===|-\.->|-\.-|--x|--o|x--x|o--o)\s*"
)
_FLOW_SKIP = re.compile(
    r"^(?:%%|flowchart\b|graph\b|subgraph\b|end\b|direction\b|click\b|style\b"
    r"|classDef\b|class\b|linkStyle\b)"
)


def _flowchart_space_issue(text: str) -> str:
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or _FLOW_SKIP.match(stripped):
            continue
        stripped = re.sub(r"\s-\.\s+.*?\s+\.->", " -.->", stripped)
        stripped = re.sub(r"\s==\s+.*?\s+==>", " ==>", stripped)
        stripped = re.sub(r"\s--\s+.*?\s+-->", " -->", stripped)
        for segment in _FLOW_ARROW.split(stripped):
            piece = re.sub(r"^\|[^|]*\|\s*", "", segment.strip())
            if not piece:
                continue
            for node in piece.split("&"):
                node = node.strip()
                if not node:
                    continue
                cleaned = re.sub(r'"[^"]*"|\'[^\']*\'', "", node)
                for pattern in (r"\[[^\]]*\]", r"\([^)]*\)", r"\{[^}]*\}"):
                    cleaned = re.sub(pattern, "", cleaned)
                if re.search(r"\S\s+\S", cleaned.strip()):
                    return (
                        f"第 {number} 行节点「{node[:40]}」含未加引号的空格，"
                        '请改用 ASCII 节点 ID 加引号标签，如 A["中文 标签"]'
                    )
    return ""


def _flowchart_bracket_issue(text: str) -> str:
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or _FLOW_SKIP.match(stripped):
            continue
        cleaned = re.sub(r'"[^"]*"|\'[^\']*\'', "", stripped)
        cleaned = re.sub(r"\|[^|]*\|", "", cleaned)
        pairs = (("[", "]"), ("(", ")"), ("{", "}"))
        for left, right in pairs:
            if cleaned.count(left) != cleaned.count(right):
                return f"第 {number} 行节点形状括号 {left}{right} 未成对闭合"
    return ""


def _sequence_note_issue(text: str) -> str:
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if re.match(r"(?i)^note\b", stripped) and not re.match(
            r"(?i)^note\s+(?:(?:right|left)\s+of|over)\s+[^:]+:.+", stripped
        ):
            return (
                f"第 {number} 行时序图注解格式无效，须写成单行 "
                "Note right of 参与者: 说明 或 Note over A,B: 说明"
            )
        if re.match(r"(?i)^end\s+note\b", stripped):
            return f"第 {number} 行：时序图不支持 end note 多行块注解"
    return ""


def _validate_diagram(path: str, parsed: dict) -> str:
    if not isinstance(parsed, dict) or not isinstance(parsed.get("source"), str):
        raise ValueError("缺少 source 字符串字段")  # noqa: TRY004
    text = _normalize_source(parsed["source"])
    if not text:
        raise ValueError("图谱源码为空")
    if len(text) > MAX_DIAGRAM_CHARS:
        raise ValueError(f"图谱超过 {MAX_DIAGRAM_CHARS} 字符，请精简")
    try:
        architecture.build_snapshot({path: text})
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{path}: {exc}") from None
    kind = architecture.diagram_kind(path)
    expected = FAMILY.get(kind, ())
    first = _first_line(text)
    if expected and not any(first.startswith(prefix) for prefix in expected):
        raise ValueError(
            f"{path} 的第一行必须是 {' / '.join(expected)} 类型的 Mermaid 图声明"
        )
    if kind == "STATE":
        if re.search(r"^\s*state\s+.+\{\s*$", text, re.MULTILINE):
            raise ValueError(
                f"{path}: 状态图不要使用 state 子块，改用顶层状态转移与块状 note"
            )
        if re.search(r"^\s*note\s+(right|left)(\s+of\s+[^:\n]+)?\s*:", text, re.MULTILINE):
            raise ValueError(
                f"{path}: 状态图注解要写成 note right of 状态名 / 正文 / end note 的块形式"
            )
        if re.search(r"^\s*click\s+", text, re.MULTILINE):
            raise ValueError(f"{path}: 状态图不支持 click 语法，请改用批注说明关联关系")
    if kind == "SEQUENCE" and re.search(r"^\s*click\s+", text, re.MULTILINE):
        raise ValueError(f"{path}: 时序图不支持 click 语法，请改用批注说明关联关系")
    if kind == "SEQUENCE":
        issue = _sequence_note_issue(text)
        if issue:
            raise ValueError(f"{path}: {issue}")
    if kind in ("OVERVIEW", "FLOW"):
        issue = _flowchart_space_issue(text) or _flowchart_bracket_issue(text)
        if issue:
            raise ValueError(f"{path}: {issue}")
    if kind in ("CLASS", "DATA", "DOMAIN"):
        depth = 0
        er = first.startswith("erdiagram")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("%%"):
                continue
            if er:
                # erDiagram relationship cardinalities use braces (``||--o{``);
                # only entity blocks open with a trailing ``{`` and close on ``}``.
                if stripped.endswith("{"):
                    depth += 1
                elif stripped == "}":
                    depth -= 1
                    if depth < 0:
                        raise ValueError(f"{path}: 出现多余的右花括号")
                continue
            for char in re.sub(r'"[^"]*"', "", line):
                if char == "{":
                    depth += 1
                elif char == "}":
                    depth -= 1
                    if depth < 0:
                        raise ValueError(f"{path}: 出现多余的右花括号")
        if depth != 0:
            raise ValueError(f"{path}: 花括号没有成对闭合")
    for line in text.splitlines():
        stripped = line.strip()
        if architecture.REVIEW_LINE.match(stripped) and "kind=" in stripped:
            kind_part = re.search(r"kind=([A-Za-z-]+)", stripped)
            if kind_part and kind_part.group(1).lower() not in ANNOTATION_KINDS:
                raise ValueError(f"{path} 使用了未知批注 kind={kind_part.group(1)}")
    return text


def _repair(messages: list[dict]) -> Callable[[str, str], list[dict]]:
    def build(issue: str, text: str) -> list[dict]:
        return [
            *messages,
            {"role": "assistant", "content": text},
            {
                "role": "user",
                "content": f"上次输出无效：{issue}。请修正并只返回 system 描述的 JSON 对象，不要任何解释。",
            },
        ]
    return build


def _plan_messages(repository: str, branch: str, sha: str, digest: str) -> list[dict]:
    return [
        {"role": "system", "content": PLAN_SYSTEM},
        {
            "role": "user",
            "content": (
                f"仓库：{repository}（分支 {branch}，提交 {sha}）\n{digest}\n\n"
                "请输出该仓库的 .arch 图谱计划 JSON。"
            ),
        },
    ]


def _diagram_messages(
    repository: str, branch: str, sha: str, plan: list[dict[str, str]],
    current: dict[str, str], digest: str,
) -> list[dict]:
    listing = "\n".join(f"- {item['path']}：{item['purpose']}" for item in plan)
    return [
        {"role": "system", "content": DIAGRAM_SYSTEM},
        {
            "role": "user",
            "content": (
                f"仓库：{repository}（分支 {branch}，提交 {sha}）\n"
                f"本次图谱清单：\n{listing}\n\n"
                f"现在只编写：{current['path']}\n"
                f"这张图的目的：{current['purpose'] or '按图谱清单与源码自行判断'}\n"
                f"{digest}\n\n请输出 {{\"source\": \"<Mermaid 源码>\"}}。"
            ),
        },
    ]


async def _ask_validated(
    client: ChatModel, model: str, messages: list[dict], validate,
):
    """One validated JSON completion with up to two independent rounds."""
    last: Exception | None = None
    for _ in range(2):
        try:
            return await complete_json(
                client, model, messages, validate=validate, repair=_repair(messages),
            )
        except ValueError as exc:
            last = exc
    raise last if last is not None else ValueError("model did not return a JSON object")


async def model_repository(
    client: ChatModel,
    model: str,
    *,
    repository: str,
    branch: str,
    sha: str,
    api_base: str = "https://api.github.com",
    token: str = "",
    proxy: str = "",
    checkout: str = "",
    fetch: Callable[..., Awaitable[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Read the repository and return ``{"sha": sha, "files": {path: mermaid}}``."""
    if fetch is not None:
        context = await fetch(repository, sha)
    elif checkout:
        context = _read_checkout_context(checkout)
    else:
        context = await repository_context(
            repository, sha, api_base=api_base, token=token, proxy=proxy,
        )
    manifest = list(context.get("manifest") or [])
    files = dict(context.get("files") or {})
    if not manifest and not files:
        raise ValueError("仓库没有可读取的文件")
    digest = _context_digest(manifest, files)

    plan_messages = _plan_messages(repository, branch, sha, digest)
    try:
        plan_reply = await _ask_validated(
            client, model, plan_messages, _validate_plan,
        )
    except (ModelError, ValueError) as exc:
        detail = str(exc).strip() or type(exc).__name__
        raise ValueError(f"架构建模计划失败：{detail[:200]}") from None
    plan = plan_reply.value

    semaphore = asyncio.Semaphore(GENERATE_CONCURRENCY)

    async def generate(item: dict[str, str]) -> tuple[str, str]:
        async with semaphore:
            messages = _diagram_messages(repository, branch, sha, plan, item, digest)
            try:
                reply = await _ask_validated(
                    client, model, messages,
                    lambda parsed: _validate_diagram(item["path"], parsed),
                )
            except (ModelError, ValueError) as exc:
                detail = str(exc).strip() or type(exc).__name__
                raise ValueError(f"生成图谱 {item['path']} 失败：{detail[:200]}") from None
            return item["path"], str(reply.value)

    results = await asyncio.gather(*(generate(item) for item in plan))
    diagrams = dict(results)
    try:
        snapshot = architecture.build_snapshot(diagrams)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"架构建模输出无效：{exc}") from None
    if not snapshot["diagrams"]:
        raise ValueError("架构建模未生成图谱")
    return {"sha": sha, "files": diagrams}


__all__ = ["model_repository", "repository_context"]
