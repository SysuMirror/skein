"""Built-in architecture modeling: prompt rounds, validation, repair and repo reading."""

from __future__ import annotations

import asyncio
import io
import json
import tarfile

import pytest

from skein import architecture, modeling
from skein.llm import ChatResult

PLAN = {
    "diagrams": [
        {"path": "全景边界.mmd", "purpose": "系统边界与依赖方向"},
        {"path": "领域概念.mmd", "purpose": "核心领域概念"},
        {"path": "impl/seq-login.mmd", "purpose": "登录协议顺序"},
    ]
}

SOURCES = {
    "全景边界.mmd": (
        "flowchart LR\n  Web[前端] --> Api[接口]\n"
        "%% @review id=r1 author=ai:architect kind=proposal status=open targets=Api | 拆分接口\n"
    ),
    "领域概念.mmd": "classDiagram\n  class Account {\n    +账号标识\n  }\n",
    "impl/seq-login.mmd": (
        "sequenceDiagram\n  participant U as 用户\n  participant A as 接口\n"
        "  U->>A: 提交登录\n  A-->>U: 返回会话\n"
    ),
}


class Scripted:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[list[dict]] = []

    async def complete(self, model, messages):
        self.calls.append(messages)
        return ChatResult(content=self.handler(messages))


def _target(messages: list[dict]) -> str:
    for message in messages:
        content = message.get("content") or ""
        for path in SOURCES:
            if f"现在只编写：{path}" in content:
                return path
    return ""


async def _fake_fetch(repository, sha):
    return {
        "manifest": ["README.md", "src/app.py", "src/other.py"],
        "files": {"README.md": "# Demo\n一个小服务", "src/app.py": "serve()"},
    }


def test_model_repository_plans_and_generates_valid_snapshot():
    def handler(messages):
        system = messages[0]["content"]
        if system == modeling.PLAN_SYSTEM:
            return json.dumps(PLAN, ensure_ascii=False)
        return json.dumps({"source": SOURCES[_target(messages)]}, ensure_ascii=False)

    client = Scripted(handler)
    result = asyncio.run(
        modeling.model_repository(
            client, "arch-model", repository="team/app", branch="main",
            sha="a" * 40, fetch=_fake_fetch,
        )
    )
    assert result["sha"] == "a" * 40
    assert set(result["files"]) == set(SOURCES)
    snapshot = architecture.build_snapshot(result["files"])
    assert snapshot["summary"]["total"] == 3
    assert snapshot["summary"]["architecture"] == 2
    assert snapshot["summary"]["impl"] == 1
    assert snapshot["summary"]["open_annotations"] == 1
    assert len(client.calls) == 1 + len(SOURCES)
    # The repository digest reaches both planning and per-diagram prompts.
    assert "src/app.py" in client.calls[0][-1]["content"]
    assert "src/app.py" in client.calls[1][-1]["content"]


def test_model_repository_repairs_invalid_diagram_once():
    attempts = {"全景边界.mmd": 0}

    def handler(messages):
        system = messages[0]["content"]
        if system == modeling.PLAN_SYSTEM:
            return json.dumps(PLAN, ensure_ascii=False)
        path = _target(messages)
        if path == "全景边界.mmd":
            attempts["全景边界.mmd"] += 1
            if attempts["全景边界.mmd"] == 1:
                # Wrong diagram family for a flow-based file.
                return json.dumps({"source": "sequenceDiagram\n  A->>B: 错图种\n"})
        return json.dumps({"source": SOURCES[path]}, ensure_ascii=False)

    client = Scripted(handler)
    result = asyncio.run(
        modeling.model_repository(
            client, "arch-model", repository="team/app", branch="main",
            sha="b" * 40, fetch=_fake_fetch,
        )
    )
    assert set(result["files"]) == set(SOURCES)
    assert attempts["全景边界.mmd"] == 2
    repair_turns = [
        call for call in client.calls
        if call[-1]["content"].startswith("上次输出无效：")
    ]
    assert len(repair_turns) == 1
    assert "全景边界.mmd" in repair_turns[0][-1]["content"]


def test_model_repository_rejects_plan_without_context():
    def handler(messages):
        if messages[0]["content"] == modeling.PLAN_SYSTEM:
            return json.dumps({"diagrams": [{"path": "领域概念.mmd", "purpose": "概念"}]})
        return "{}"

    client = Scripted(handler)
    with pytest.raises(ValueError, match="架构建模计划失败"):
        asyncio.run(
            modeling.model_repository(
                client, "arch-model", repository="team/app", branch="main",
                sha="c" * 40, fetch=_fake_fetch,
            )
        )


def test_validate_plan_normalizes_arch_prefix_and_rejects_escape():
    plan = modeling._validate_plan({"diagrams": [
        {"path": ".arch/全景边界.mmd", "purpose": "边界"},
        {"path": "impl/state-x.mmd"},
    ]})
    assert [item["path"] for item in plan] == ["全景边界.mmd", "impl/state-x.mmd"]
    with pytest.raises(ValueError):
        modeling._validate_plan({"diagrams": [{"path": "../全景边界.mmd"}]})


def test_read_checkout_context_skips_vendored_and_binary(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "index.js").write_text("module.exports=1\n")
    (tmp_path / "devdebs").mkdir()
    (tmp_path / "devdebs" / "lib.deb").write_bytes(b"binary")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text("on: push\n")
    (tmp_path / "src" / "blob.py").write_bytes(b"\x00\x01\x02")
    context = modeling._read_checkout_context(str(tmp_path))
    assert set(context["files"]) == {"README.md", "src/main.py"}
    assert "node_modules/pkg/index.js" in context["manifest"]
    assert "src/main.py" in modeling._select_paths(context["manifest"])


def test_validate_diagram_rejects_composite_state_blocks():
    source = "stateDiagram-v2\n  [*] --> 待扫码\n  state 待扫码 {\n    note right : TTL\n  }\n"
    with pytest.raises(ValueError, match="state 子块"):
        modeling._validate_diagram("impl/state-qr-login.mmd", {"source": source})
    inline = "stateDiagram-v2\n  [*] --> 待扫码\n  note right of 待扫码 : TTL\n  待扫码 --> [*]\n"
    with pytest.raises(ValueError, match="块形式"):
        modeling._validate_diagram("impl/state-qr-login.mmd", {"source": inline})
    block = "stateDiagram-v2\n  [*] --> 待扫码\n  note right of 待扫码\n    TTL\n  end note\n  待扫码 --> [*]\n"
    assert modeling._validate_diagram("impl/state-qr-login.mmd", {"source": block}) == block.strip()


def test_validate_diagram_rejects_unbalanced_class_braces():
    source = 'classDiagram\n  class A {\n    +x\n  }\n  click A href "./flow-login.mmd" "说明"}\n'
    with pytest.raises(ValueError, match="右花括号"):
        modeling._validate_diagram("domain.mmd", {"source": source})


def test_archive_entries_reads_manifest_and_skips_binary_and_vendor():
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in [
            ("repo-sha/README.md", b"# Demo\n"),
            ("repo-sha/src/app.py", b"print(1)\n"),
            ("repo-sha/node_modules/pkg/index.js", b"x\n"),
            ("repo-sha/src/blob.py", b"\x00\x01"),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    buffer.seek(0)
    manifest, texts = modeling._archive_entries(buffer)
    assert manifest == ["README.md", "node_modules/pkg/index.js", "src/app.py", "src/blob.py"]
    assert set(texts) == {"README.md", "src/app.py"}


def test_validate_diagram_accepts_er_relationship_cardinality_braces():
    source = (
        "erDiagram\n"
        "  orders {\n    TEXT id PK\n  }\n"
        "  order_events {\n    TEXT order_id FK\n  }\n"
        '  orders ||--o{ order_events : "记录操作历史"\n'
    )
    path = "impl/schema-工单存储.mmd"
    assert modeling._validate_diagram(path, {"source": source}) == source.strip()
    broken = source.replace("    TEXT id PK\n  }\n", "    TEXT id PK\n", 1)
    with pytest.raises(ValueError, match="花括号没有成对闭合"):
        modeling._validate_diagram(path, {"source": broken})


def test_validate_diagram_rejects_click_in_state_and_sequence():
    state = "stateDiagram-v2\n  [*] --> A\n  click A href \"./flow-x.mmd\" \"说明\"\n  A --> [*]\n"
    with pytest.raises(ValueError, match="不支持 click"):
        modeling._validate_diagram("impl/state-x.mmd", {"source": state})
    sequence = "sequenceDiagram\n  A->>B: 调用\n  click A href \"./flow-x.mmd\" \"说明\"\n"
    with pytest.raises(ValueError, match="不支持 click"):
        modeling._validate_diagram("impl/seq-x.mmd", {"source": sequence})


def test_validate_diagram_rejects_unquoted_spaces_in_flowchart_nodes():
    bad = "flowchart TD\n  A[开始] -->|是| 取活动皮肤 ID\n"
    with pytest.raises(ValueError, match="未加引号的空格"):
        modeling._validate_diagram("impl/flow-x.mmd", {"source": bad})
    good = (
        "flowchart TD\n"
        "  A[\"开始\"] --> B{\"缓存命中?\"}\n"
        "  B -- 是 --> C[\"恢复缓存\"]\n"
        "  click A href \"./业务流-登录.mmd\" \"说明\"\n"
    )
    assert modeling._validate_diagram("impl/flow-x.mmd", {"source": good}) == good.strip()


def test_validate_diagram_requires_single_line_sequence_notes():
    block = "sequenceDiagram\n  A->>B: 调用\n  note right of A\n    说明\n  end note\n"
    with pytest.raises(ValueError, match="单行"):
        modeling._validate_diagram("impl/seq-x.mmd", {"source": block})
    inline = (
        "sequenceDiagram\n  participant A as 请求层\n  participant B as 后端\n"
        "  A->>B: 调用\n  Note right of A: 统一拦截\n  Note over A,B: 说明\n"
    )
    assert modeling._validate_diagram("impl/seq-x.mmd", {"source": inline}) == inline.strip()


def test_validate_plan_requires_chinese_architecture_names():
    with pytest.raises(ValueError, match="中文文件名"):
        modeling._validate_plan({"diagrams": [
            {"path": "全景边界.mmd"}, {"path": "context.mmd"},
        ]})
    with pytest.raises(ValueError, match="全景边界"):
        modeling._validate_plan({"diagrams": [{"path": "领域概念.mmd"}]})
    plan = modeling._validate_plan({"diagrams": [
        {"path": "全景边界.mmd"}, {"path": "领域概念.mmd"},
        {"path": "业务流-登录.mmd"}, {"path": "impl/state-会话.mmd"},
    ]})
    assert [item["path"] for item in plan] == [
        "全景边界.mmd", "领域概念.mmd", "业务流-登录.mmd", "impl/state-会话.mmd",
    ]


def test_validate_diagram_accepts_chinese_architecture_names():
    overview = "flowchart LR\n  A[前端] --> B[后端]\n"
    assert modeling._validate_diagram("全景边界.mmd", {"source": overview}) == overview.strip()
    flow = "flowchart TD\n  A[开始] --> B[结束]\n"
    assert modeling._validate_diagram("业务流-登录.mmd", {"source": flow}) == flow.strip()
    domain = "classDiagram\n  class 账号 {\n    +邮箱\n  }\n"
    assert modeling._validate_diagram("领域概念.mmd", {"source": domain}) == domain.strip()
    with pytest.raises(ValueError, match="classdiagram"):
        modeling._validate_diagram("领域概念.mmd", {"source": overview})


def test_validate_diagram_normalizes_double_escaped_newlines():
    raw = 'classDiagram\\nclass 账号 {\\n  +邮箱\\n}\\n'
    assert modeling._validate_diagram("领域概念.mmd", {"source": raw}) == (
        "classDiagram\nclass 账号 {\n  +邮箱\n}"
    )
    note = "sequenceDiagram\n  Note right of A: 第一行\\n第二行\n"
    assert modeling._validate_diagram("impl/seq-x.mmd", {"source": note}) == note.strip()


def test_validate_diagram_rejects_unbalanced_flowchart_node_shape():
    bad = 'flowchart TD\n  Start(["候选人投递岗位"] --> Check{"开启?"}\n'
    with pytest.raises(ValueError, match="括号"):
        modeling._validate_diagram("impl/flow-决策.mmd", {"source": bad})
    good = (
        'flowchart TD\n  Start(["候选人投递岗位"]) --> Check{"开启?"}\n'
        '  Check -->|"是"| Done(["已加入部门"])\n'
    )
    assert modeling._validate_diagram("impl/flow-决策.mmd", {"source": good}) == good.strip()


def test_validate_diagram_unescapes_double_escaped_quotes():
    raw = 'classDiagram\n  class A {\n    +x\n  }\n  A \\"1\\" --> \\"*\\" B : 关联\n'
    cleaned = modeling._validate_diagram("领域概念.mmd", {"source": raw})
    assert 'A "1" --> "*" B : 关联' in cleaned
