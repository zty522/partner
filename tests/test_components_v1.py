"""组件协议 v1 真实能力样例测试：fs_toolset / flow_catalog_runner / chat_responder。

全部使用 ``tmp_path`` 与 fake LLM，不依赖真实网络、模型或运行中的 web 服务。
这些组件是「组件能装真实能力」的证明：
- fs_toolset 真的通过 WorkspaceFS/NullShell 读写工作区（只读）；
- flow_catalog_runner 真的读取 Event Flow 目录并生成拓扑干跑计划；
- chat_responder 真的调用 LLM seam（测试里换成 fake provider）。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from partner.agent.component import ComponentContext, load_manifest, resolve_entrypoint
from partner.agent.registry import ComponentRegistry
from partner.llm import seam as llm_seam

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPONENTS_DIR = REPO_ROOT / "partner" / "components"
SAMPLE_NAMES = ("fs_toolset", "flow_catalog_runner", "chat_responder")
EXPECTED_KINDS = {
    "fs_toolset": "tool",
    "flow_catalog_runner": "flow",
    "chat_responder": "llm",
}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def make_component(tmp_path: Path, name: str, workspace: Optional[Path] = None):
    """Load one sample component the same way the registry does."""

    component_dir = COMPONENTS_DIR / name
    manifest = load_manifest(component_dir / "manifest.json")
    factory = resolve_entrypoint(manifest, component_dir)
    context = ComponentContext(workspace=workspace or tmp_path)
    return manifest, factory(context)


def new_registry(tmp_path: Path) -> ComponentRegistry:
    registry = ComponentRegistry(workspace=tmp_path, root=COMPONENTS_DIR)
    registry.discover()
    return registry


@pytest.fixture()
def registry(tmp_path: Path) -> ComponentRegistry:
    return new_registry(tmp_path)


class FakeProvider:
    """No-network stand-in for ``partner.llm.seam.build_provider``."""

    name = "fake-compat"
    model = "fake-model"
    base_url = "https://api.fake.example:8080/v1/chat/completions"
    api_key = "sk-SECRET-DO-NOT-LEAK"

    def __init__(self) -> None:
        self.calls = []

    async def chat(self, messages, *, tools=None, max_tokens=2048, temperature=0.0,
                   timeout=120.0, purpose="chat", model="", **kwargs):
        self.calls.append(
            {"messages": list(messages), "max_tokens": max_tokens, "model": model}
        )
        return llm_seam.LLMResponse(
            content="fake answer",
            model=self.model,
            provider=self.name,
            usage={"total_tokens": 3},
            elapsed_ms=7,
        )


# ---------------------------------------------------------------------------
# discovery / manifest / registry shape
# ---------------------------------------------------------------------------


def test_discover_sample_components_without_errors(registry: ComponentRegistry):
    infos = {info.name: info for info in registry.list()}
    for name in SAMPLE_NAMES:
        assert name in infos, f"未发现组件 {name}"
        info = infos[name]
        assert info.status == "discovered"
        assert info.error is None
        assert info.kind == EXPECTED_KINDS[name]
        assert info.version == "1.0.0"
        assert info.docs == "README.md"

    report = registry.report()
    assert report["ok"] is True
    assert report["failed"] == 0
    assert report["total"] >= len(SAMPLE_NAMES)
    json.dumps(report, ensure_ascii=False)  # JSON-serializable


def test_manifest_fields_and_describe_shape(registry: ComponentRegistry):
    for name, kind in EXPECTED_KINDS.items():
        manifest = registry.get(name).manifest
        assert manifest is not None
        assert manifest.name == name
        assert manifest.kind == kind
        assert manifest.api_version == 1
        assert manifest.entrypoint == "component.py:build"
        assert manifest.docs == "README.md"
        assert manifest.enabled is True
        assert 4 <= len(manifest.summary) <= 200
        assert manifest.provides, "provides 不能为空"

        described = registry.describe(name)
        assert described["name"] == name
        assert described["kind"] == kind
        assert described["status"] == "discovered"
        assert described["error"] is None
        assert isinstance(described["docs_text"], str)
        assert "# " in described["docs_text"]
        assert described["path"]
        json.dumps(described, ensure_ascii=False)


def test_registry_start_and_stop_samples(tmp_path: Path):
    registry = new_registry(tmp_path)

    started = registry.start_all().value
    assert started["failed"] == 0
    for name in SAMPLE_NAMES:
        loaded = registry.get(name)
        assert loaded.info.status == "started"
        assert loaded.instance is not None
        health = loaded.health()
        assert health["status"] == "ok"
        assert health["started"] is True

    stopped = registry.stop_all().value
    assert stopped["failed"] == 0
    for name in SAMPLE_NAMES:
        assert registry.get(name).info.status == "stopped"


# ---------------------------------------------------------------------------
# fs_toolset
# ---------------------------------------------------------------------------


def test_fs_toolset_reads_real_files_and_denies_writes(tmp_path: Path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "hello.txt").write_text("组件测试内容", encoding="utf-8")
    _, component = make_component(tmp_path, "fs_toolset", workspace=workspace)
    component.start()

    tools = {row["name"]: row for row in component.list_tools()}
    assert {"fs_read", "fs_list"} <= set(tools)
    assert tools["fs_read"]["description"]
    assert tools["fs_read"]["allowed"] is True
    assert tools["fs_list"]["allowed"] is True
    assert tools["fs_write"]["allowed"] is False

    listing = component.execute("fs_list", {"path": "."})
    assert listing["ok"] is True
    entries = json.loads(listing["text"])
    assert any(
        entry["name"] == "hello.txt" and entry["type"] == "file" for entry in entries
    )
    assert listing["meta"]["path"] == "."

    read = component.execute("fs_read", {"path": "hello.txt"})
    assert read["ok"] is True
    assert "组件测试内容" in read["text"]

    denied = component.execute("fs_write", {"path": "denied.txt", "content": "不应写入"})
    assert denied["ok"] is False
    assert "只读" in denied["error"]
    assert "fs_write" in denied["error"]
    assert denied["meta"]["denied"] is True
    assert not (workspace / "denied.txt").exists()

    unknown = component.execute("no_such_tool", {})
    assert unknown["ok"] is False
    assert "未知工具" in unknown["error"]

    health = component.health()
    assert health["calls"] == 2
    assert health["denied"] == 2
    component.stop()


# ---------------------------------------------------------------------------
# flow_catalog_runner
# ---------------------------------------------------------------------------


def test_flow_catalog_lists_real_flows_and_plans(tmp_path: Path):
    _, component = make_component(tmp_path, "flow_catalog_runner")
    component.start()

    flows = component.list_flows()
    assert len(flows) >= 2
    names = {row["name"] for row in flows}
    assert {"self_improvement_cycle", "project_iteration"} <= names
    for row in flows:
        assert row["version"]
        assert isinstance(row["description"], str)
        assert row["node_count"] >= 1
        assert row["entry_nodes"]

    described = component.describe_flow("project_iteration")
    assert described["ok"] is True
    assert described["nodes"]
    assert described["entry_nodes"]
    assert described["node_count"] == len(described["nodes"])
    first_node = described["nodes"][0]
    assert {"node_id", "event_type", "depends_on"} <= set(first_node)

    plan = component.run_flow("project_iteration", dry_run=True)
    assert plan["ok"] is True
    assert plan["dry_run"] is True
    assert plan["entry_nodes"] == described["entry_nodes"]
    assert plan["node_sequence"][0] in described["entry_nodes"]
    assert len(plan["node_sequence"]) == described["node_count"]
    assert plan["estimated_events"] == described["node_count"]

    refused = component.run_flow("project_iteration", dry_run=False)
    assert refused["ok"] is False
    assert refused["dry_run"] is False
    assert refused["rejected"] is True
    assert "/api/turn" in refused["reason"]

    unknown = component.describe_flow("does_not_exist")
    assert unknown["ok"] is False
    assert "未知 flow" in unknown["error"]

    assert component.health()["status"] == "ok"
    assert component.health()["plans"] == 1
    component.stop()


# ---------------------------------------------------------------------------
# chat_responder
# ---------------------------------------------------------------------------


def test_chat_responder_describe_redacts_provider(monkeypatch, tmp_path: Path):
    fake = FakeProvider()
    monkeypatch.setattr(llm_seam, "build_provider", lambda *args, **kwargs: fake)
    _, component = make_component(tmp_path, "chat_responder")

    described = component.describe()
    assert described["configured"] is True
    assert described["provider"] == "fake-compat"
    assert described["model"] == "fake-model"
    assert described["base_url"] == "api.fake.example:8080"

    payload = json.dumps(described, ensure_ascii=False)
    assert "DO-NOT-LEAK" not in payload
    assert "sk-SECRET" not in payload
    assert "api_key" not in payload
    assert "/v1" not in described["base_url"]


def test_chat_responder_respond_uses_fake_llm(monkeypatch, tmp_path: Path):
    fake = FakeProvider()
    captured: Dict[str, Any] = {}

    def fake_build(workspace="", provider="", *, model=""):
        captured["workspace"] = workspace
        captured["provider"] = provider
        return fake

    monkeypatch.setattr(llm_seam, "build_provider", fake_build)
    _, component = make_component(tmp_path, "chat_responder")

    result = asyncio.run(component.respond("你好，组件", max_tokens=64))
    assert result["text"] == "fake answer"
    assert result["model"] == "fake-model"
    assert result["provider"] == "fake-compat"
    assert result["elapsed_ms"] == 7
    assert len(fake.calls) == 1
    assert fake.calls[0]["max_tokens"] == 64
    assert fake.calls[0]["messages"][0]["role"] == "user"
    assert "你好，组件" in fake.calls[0]["messages"][0]["content"]
    assert captured["workspace"] == str(tmp_path)
    assert component.health()["calls"] == 1


def test_chat_responder_describe_survives_missing_config(monkeypatch, tmp_path: Path):
    def boom(*args, **kwargs):
        raise llm_seam.LLMError("api_key=sk-LEAK-CONFIG", code="ERR_LLM_CONFIG")

    monkeypatch.setattr(llm_seam, "build_provider", boom)
    _, component = make_component(tmp_path, "chat_responder")

    described = component.describe()
    assert described["configured"] is False
    assert described["error"]
    payload = json.dumps(described, ensure_ascii=False)
    assert "LEAK" not in payload
    assert "api_key" not in payload
