"""Architecture model helpers: annotations, entity/line diffs, snapshots, worker context."""

from __future__ import annotations

import asyncio
import subprocess

import pytest

from skein import architecture as arch

SAMPLE = """flowchart LR
  Gateway[网关] --> Kernel[内核]
  Kernel --> Store[(存储)]
  click Kernel href "./kernel/context.mmd" "下钻内核域"

%% @review id=r1 author=ai:architect kind=impl status=open targets=Kernel | 待把存储协议抽为共性模块
%% @reply to=r1 author=ai:verifier | 阶段 1 通过，待落码
%% @review id=r2 author=human kind=question status=resolved targets=Store,diagram | 存储是否拆分待定
"""

UPDATED = """flowchart LR
  Gateway[网关] --> Kernel[统一内核]
  Kernel --> Store[(存储)]
  Kernel --> Audit[(审计)]
  click Kernel href "./kernel/context.mmd" "下钻内核域"

%% @review id=r1 author=ai:architect kind=impl status=resolved targets=Kernel | 待把存储协议抽为共性模块
%% @reply to=r1 author=ai:verifier | 阶段 1 通过，待落码
%% @review id=r3 author=ai:verifier kind=drift status=open targets=Audit | 审计节点缺少持久化协议
"""


def test_parse_annotations_threads_aliases_and_status():
    items = arch.parse_annotations(SAMPLE)
    assert [item["id"] for item in items] == ["r1", "r2"]
    first, second = items
    assert first["kind"] == "impl" and first["status"] == "open"
    assert first["author"] == "ai:architect"
    assert first["targets"] == ["Kernel"]
    assert "共性模块" in first["message"]
    assert first["replies"] == [
        {"author": "ai:verifier", "message": "阶段 1 通过，待落码", "line": 7}
    ]
    assert second["status"] == "resolved" and second["targets"] == ["diagram"]
    assert arch.annotation_counts(SAMPLE) == {"impl": 1}


def test_annotation_aliases_and_strip():
    text = "flowchart LR\n  A --> B\n\n%% @review id=x author=human kind=duplicate status=open targets=A | 重复\n"
    item = arch.parse_annotations(text)[0]
    assert item["kind"] == "commonality"
    assert arch.strip_annotations(text) == "flowchart LR\n  A --> B"


def test_diagram_classification_and_path_guard():
    assert arch.diagram_kind("context.mmd") == "OVERVIEW"
    assert arch.diagram_kind("impl/seq-retry.mmd") == "SEQUENCE"
    assert arch.diagram_kind("impl/dto.mmd") == "DATA"
    assert arch.diagram_kind("domain.mmd") == "DOMAIN"
    assert arch.diagram_kind("flow-checkout.mmd") == "FLOW"
    assert arch.diagram_kind("state-order.mmd") == "STATE"
    assert arch.diagram_kind("class-boundary.mmd") == "CLASS"
    assert arch.diagram_kind("全景边界.mmd") == "OVERVIEW"
    assert arch.diagram_kind("领域概念.mmd") == "DOMAIN"
    assert arch.diagram_kind("业务流-登录.mmd") == "FLOW"
    assert arch.diagram_kind("impl/状态机-会话.mmd") == "STATE"
    assert arch.diagram_kind("impl/时序-登录.mmd") == "SEQUENCE"
    assert arch.diagram_kind("impl/表结构-账号.mmd") == "DATA"
    assert arch.diagram_kind("impl/组件契约-内核.mmd") == "CLASS"
    assert arch.diagram_layer("业务流-登录.mmd") == "architecture"
    assert arch.diagram_layer("impl/时序-登录.mmd") == "impl"
    assert arch.diagram_layer("context.mmd") == "architecture"
    assert arch.diagram_layer("impl/state.mmd") == "impl"
    assert arch.diagram_layer("billing/impl/impl/seq.mmd") == "impl"
    assert arch.normalize_path("./.arch/context.mmd") == "context.mmd"
    for bad in ("../escape.mmd", "/abs.mmd", "C:/abs.mmd", "notes.txt", "", "a/../b.mmd"):
        with pytest.raises(ValueError):
            arch.normalize_path(bad)


def test_structural_and_annotation_diff():
    diff = arch.compute_diagram_diff(SAMPLE, UPDATED, base_ref="abc123")
    assert diff["file_status"] == "modified"
    nodes = {node["id"]: node for node in diff["nodes"]}
    assert nodes["Kernel"]["status"] == "modified"
    assert nodes["Kernel"]["before_label"] == "内核"
    assert nodes["Kernel"]["after_label"] == "统一内核"
    assert nodes["Audit"]["status"] == "added"
    assert any(line["type"] == "add" for line in diff["lines"])
    assert diff["added_lines"] > 0 and diff["removed_lines"] > 0
    assert [item["id"] for item in diff["annotation_changes"]["added"]] == ["r3"]
    assert [item["id"] for item in diff["annotation_changes"]["resolved"]] == ["r1"]

    added = arch.compute_diagram_diff(None, SAMPLE)
    assert added["file_status"] == "added"
    assert {node["id"] for node in added["nodes"]} >= {"Gateway", "Kernel", "Store"}
    deleted = arch.compute_diagram_diff(SAMPLE, None)
    assert deleted["file_status"] == "deleted"
    assert {node["id"] for node in deleted["removed_nodes"]} >= {"Gateway", "Kernel"}
    unchanged = arch.compute_diagram_diff(SAMPLE, SAMPLE + "%% @review id=r9 author=human kind=proposal status=open targets=diagram | 注\n")
    assert unchanged["file_status"] == "unchanged"


def test_entity_extraction_across_diagram_families():
    flow = """flowchart TD
  subgraph Core[核心]
    A[读取] --> B{校验}
  end
  B -->|通过| C[写入]"""
    entities = arch.extract_entities(flow)
    assert entities["Core"]["label"] == "核心"
    assert entities["B"]["label"] == "校验"

    cls = """classDiagram
  class Service {
    +submit()
    -record()
  }
  Service : +run()"""
    entities = arch.extract_entities(cls)
    assert "submit" in entities["Service"]["signature"]

    state = """stateDiagram-v2
  [*] --> Draft
  Draft --> Approved : approve
  state "已归档" as Archived"""
    entities = arch.extract_entities(state)
    assert entities["Archived"]["label"] == "已归档"
    assert "Draft" in entities and "Approved" in entities

    seq = """sequenceDiagram
  participant U as 用户
  participant R as 路由
  U->>R: 提交
  R->>U: 确认"""
    entities = arch.extract_entities(seq)
    assert entities["U"]["label"] == "用户"
    assert entities["#1"]["label"] == "提交"

    er = """erDiagram
  WORK ||--o{ SUBMISSION : has
  WORK {
    string id PK
  }"""
    entities = arch.extract_entities(er)
    assert "id PK" in entities["WORK"]["signature"]


def test_snapshot_summary_and_bounded_brief():
    snapshot = arch.build_snapshot({
        "context.mmd": SAMPLE,
        "impl/seq-sync.mmd": "sequenceDiagram\n  A->>B: sync",
    })
    assert snapshot["summary"]["total"] == 2
    assert snapshot["summary"]["architecture"] == 1
    assert snapshot["summary"]["impl"] == 1
    assert snapshot["summary"]["open_annotations"] == 1
    assert snapshot["summary"]["open_by_kind"] == {"impl": 1}
    by_path = {item["path"]: item for item in snapshot["diagrams"]}
    assert by_path["context.mmd"]["layer"] == "architecture"
    assert by_path["impl/seq-sync.mmd"]["kind"] == "SEQUENCE"

    brief = arch.brief_for(snapshot, limit=3000)
    assert "living architecture model under .arch/ is complete" in brief
    assert ".arch/context.mmd" in brief
    assert len(brief) <= 3000
    assert "kind=impl" in brief

    context = arch.context_from_snapshot(snapshot, source="modeling")
    assert context["status"] == "ready" and context["source"] == "modeling"
    assert arch.context_from_snapshot({}, source="modeling") is None
    assert arch.context_from_files({}, source="checkout") is None

    with pytest.raises(ValueError):
        arch.build_snapshot({"../escape.mmd": "flowchart LR"})
    with pytest.raises(ValueError):
        arch.build_snapshot({".hidden/context.mmd": "flowchart LR"})


def test_checkout_reading_skips_symlinks_and_evolve_sandbox(tmp_path):
    arch_dir = tmp_path / ".arch"
    (arch_dir / "impl").mkdir(parents=True)
    (arch_dir / "context.mmd").write_text(SAMPLE, encoding="utf-8")
    (arch_dir / "impl" / "state.mmd").write_text("stateDiagram-v2\n  [*] --> Ready", encoding="utf-8")
    (arch_dir / ".evolve" / "candidate").mkdir(parents=True)
    (arch_dir / ".evolve" / "candidate" / "context.mmd").write_text("flowchart LR", encoding="utf-8")
    (arch_dir / "notes.txt").write_text("ignored", encoding="utf-8")
    files = arch.read_arch_files(tmp_path)
    assert sorted(files) == ["context.mmd", "impl/state.mmd"]

    context = arch.context_from_checkout(str(tmp_path))
    assert context["status"] == "ready" and context["source"] == "checkout"
    assert ".arch/impl/state.mmd" in context["text"]
    assert arch.context_from_checkout(str(tmp_path / "missing")) is None


def _git_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    env = {**__import__("os").environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}

    def run(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True, env=env)

    run("init", "-q")
    (repo / ".arch").mkdir()
    (repo / ".arch" / "context.mmd").write_text(SAMPLE, encoding="utf-8")
    (repo / "README.md").write_text("hello", encoding="utf-8")
    run("add", "-A")
    run("commit", "-qm", "init")
    base = run("rev-parse", "HEAD").strip()
    (repo / ".arch" / "context.mmd").write_text(UPDATED, encoding="utf-8")
    (repo / ".arch" / "impl").mkdir()
    (repo / ".arch" / "impl" / "state.mmd").write_text(
        "stateDiagram-v2\n  [*] --> Draft\n  Draft --> Done", encoding="utf-8"
    )
    run("add", "-A")
    run("commit", "-qm", "change")
    head = run("rev-parse", "HEAD").strip()
    return repo, base, head


def test_collect_git_changes_between_commits(tmp_path):
    repo, base, head = _git_repo(tmp_path)

    async def runner(*args):
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=str(repo), stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await proc.communicate()
        if proc.returncode:
            raise RuntimeError(err.decode())
        text = out.decode()
        return text if "-z" in args or args[0] == "cat-file" else text.strip()

    evidence = asyncio.run(arch.collect_git_changes(runner, base, head, modeled=True))
    assert evidence["modeled"] is True
    assert evidence["changed"] == 2
    assert len(evidence["base_revision"]) == 16 and len(evidence["after_revision"]) == 16
    assert evidence["base_revision"] != evidence["after_revision"]
    expected = arch.build_snapshot(arch.read_arch_files(repo))["revision"]
    assert evidence["after_revision"] == expected
    assert asyncio.run(arch.tree_revision(runner, base)) == evidence["base_revision"]
    by_path = {item["path"]: item for item in evidence["diagrams"]}
    assert by_path["impl/state.mmd"]["file_status"] == "added"
    assert by_path["impl/state.mmd"]["layer"] == "impl"
    assert by_path["context.mmd"]["file_status"] == "modified"
    assert any(node["id"] == "Audit" for node in by_path["context.mmd"]["nodes"])
    assert "统一内核" in by_path["context.mmd"]["after"]
    assert "@review" not in by_path["context.mmd"]["after"]
    assert by_path["impl/state.mmd"]["after"].startswith("stateDiagram-v2")
    assert evidence["annotations"]["added"] >= 1
    assert evidence["annotations"]["resolved"] >= 1
    summary = arch.summarize_changes(evidence)
    assert summary["diagrams"] == 2 and summary["modeled"] is True

    same = asyncio.run(arch.collect_git_changes(runner, head, head, modeled=False))
    assert same["diagrams"] == [] and same["changed"] == 0
    assert same["base_revision"] == same["after_revision"] == evidence["after_revision"]


def test_annotation_only_change_is_collected_without_body_nodes(tmp_path):
    repo, base, _ = _git_repo(tmp_path)
    subprocess.run(["git", "checkout", "-q", base], cwd=repo, check=True)
    target = repo / ".arch" / "context.mmd"
    text = target.read_text(encoding="utf-8")
    updated = text.replace("status=open", "status=resolved", 1)
    target.write_text(updated, encoding="utf-8")
    env = {**__import__("os").environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "commit", "-qm", "resolve annotation"], cwd=repo, check=True, env=env)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    async def runner(*args):
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=str(repo), stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await proc.communicate()
        if proc.returncode:
            raise RuntimeError(err.decode())
        text_out = out.decode()
        return text_out if "-z" in args or args[0] == "cat-file" else text_out.strip()

    evidence = asyncio.run(arch.collect_git_changes(runner, base, head, modeled=True))
    assert evidence["changed"] == 1
    diagram = evidence["diagrams"][0]
    assert diagram["path"] == "context.mmd" and diagram["file_status"] == "modified"
    assert diagram["nodes"] == [] and diagram["removed_nodes"] == []
    assert diagram["lines"] == []
    assert [item["id"] for item in diagram["annotation_changes"]["resolved"]] == ["r1"]
    assert arch.summarize_changes(evidence)["annotations_resolved"] == 1
