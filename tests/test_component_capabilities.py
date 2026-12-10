"""Regression (2026-12-10): orchestration capabilities are discoverable components.

The scheduler, the data-driven workflow runner and node dispatch are capability
seams that self-evolution must be able to read as components (manifest + docs +
describe), not only as code.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from partner.agent.component import ComponentContext, load_manifest, resolve_entrypoint
from partner.agent.registry import ComponentRegistry

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPONENTS_DIR = REPO_ROOT / "partner" / "components"
EXPECTED = {
    "task_scheduler": "capability",
    "workflow_runner": "flow",
    "node_dispatch": "capability",
}


@pytest.fixture()
def registry(tmp_path: Path) -> ComponentRegistry:
    registry = ComponentRegistry(workspace=tmp_path, root=COMPONENTS_DIR)
    registry.discover()
    return registry


def test_new_capability_components_are_discovered(registry: ComponentRegistry):
    infos = {info.name: info for info in registry.list()}
    for name, kind in EXPECTED.items():
        info = infos[name]
        assert info.status == "discovered", info.error
        assert info.kind == kind
        assert info.version == "1.0.0"
    assert registry.report()["failed"] == 0


def test_capability_components_start_and_describe(tmp_path: Path):
    for name in EXPECTED:
        component_dir = COMPONENTS_DIR / name
        manifest = load_manifest(component_dir / "manifest.json")
        assert manifest.docs == "README.md"
        assert (component_dir / manifest.docs).read_text(encoding="utf-8").startswith("# ")
        build = resolve_entrypoint(manifest, component_dir)
        component = build(ComponentContext(workspace=tmp_path))
        component.start()
        health = component.health()
        assert health["status"] == "ok"
        described = component.describe()
        assert described["name"] == name
        json.dumps(described, ensure_ascii=False)
        component.stop()


def test_scheduler_component_reports_contract(tmp_path: Path):
    component_dir = COMPONENTS_DIR / "task_scheduler"
    manifest = load_manifest(component_dir / "manifest.json")
    component = resolve_entrypoint(manifest, component_dir)(ComponentContext(workspace=tmp_path))
    component.start()
    contract = component.describe_scheduler()
    assert contract["claim_requires_status"] == "ready"
    assert set(contract["lease_fields"]) == {"lease_owner", "lease_expiry", "fencing_token"}
    assert "fencing" in contract["single_owner"]
    component.stop()


def test_node_dispatch_component_reports_rules(tmp_path: Path):
    component_dir = COMPONENTS_DIR / "node_dispatch"
    manifest = load_manifest(component_dir / "manifest.json")
    component = resolve_entrypoint(manifest, component_dir)(ComponentContext(workspace=tmp_path))
    component.start()
    rules = component.describe_dispatch()
    assert "only when graph metadata.execution == 'scheduled'" in rules["non_root_nodes"]
    assert "never dispatched" in rules["projection_nodes"]
    assert rules["execution_ports"] == ["node_step_executor", "graph_run_recorder"]
    component.stop()
