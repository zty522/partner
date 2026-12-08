"""Phase 2 step 2 capability components: session log, flow/tool registry, event catalog."""

from __future__ import annotations

import json
from pathlib import Path

from partner.agent.component import load_manifest
from partner.agent.registry import ComponentRegistry

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPONENTS_DIR = REPO_ROOT / "partner" / "components"

PHASE2B = ("session_log", "flow_registry", "tool_registry", "event_catalog")


def _registry(tmp_path: Path) -> ComponentRegistry:
    registry = ComponentRegistry(tmp_path, COMPONENTS_DIR)
    registry.discover()
    registry.start_all()
    return registry


def test_manifests_validate() -> None:
    for name in PHASE2B:
        component_dir = COMPONENTS_DIR / name
        manifest = load_manifest(component_dir / "manifest.json")
        assert manifest.name == name
        assert manifest.api_version == 1
        assert manifest.entrypoint == "component.py:build"
        assert manifest.provides
        assert (component_dir / "README.md").is_file()


def test_discovery_has_no_errors(tmp_path: Path) -> None:
    infos = {info.name: info for info in ComponentRegistry(tmp_path, COMPONENTS_DIR).discover()}
    for name in PHASE2B:
        assert name in infos, sorted(infos)
        assert infos[name].error is None, infos[name].error


def test_flow_registry_lists_real_flows(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    listed = registry.get("flow_registry").list_flows()
    assert listed["count"] >= 20, listed["count"]
    names = {row["name"] for row in listed["flows"]}
    assert "project_iteration" in names
    described = registry.get("flow_registry").describe_flow("project_iteration")
    assert described["nodes"], described


def test_event_catalog_lists_real_events(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    listed = registry.get("event_catalog").list_events()
    assert listed["count"] > 100, listed["count"]
    version = registry.get("event_catalog").catalog_version()
    assert version["version"]


def test_tool_registry_exposes_builtin_tools(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    listed = registry.get("tool_registry").list_tools()
    assert listed["count"] >= 4, listed["count"]
    names = {row.get("name") for row in listed["tools"] if isinstance(row, dict)}
    assert {"fs_read", "fs_write", "fs_list", "shell_exec"} <= names, names
    described = registry.get("tool_registry").describe_tool("fs_read")
    assert described["side_effects"] in {"read", "none"} or described["side_effects"]


def test_session_log_roundtrip(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    component = registry.get("session_log")
    created = component.create(title="phase2 smoke")
    session_id = created["session_id"]
    assert session_id
    appended = component.append(session_id, "message/user", {"text": "hello"})
    assert appended["seq"] >= 1
    listed = component.events(session_id)
    assert listed["count"] >= 1
    projected = component.bubbles(session_id)
    assert isinstance(projected["bubbles"], list)
    json.dumps(projected)
