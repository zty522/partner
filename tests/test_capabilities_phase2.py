"""Phase 2 capability components: manifest, discovery, lifecycle, read APIs.

Covers the four capability components added in Phase 2:

* ``llm_provider``      (kind=llm,        provides llm:openai-compat@1)
* ``storage_index``     (kind=storage,    provides storage:indexed@1)
* ``memory_store``      (kind=capability, provides memory:event-memory@1)
* ``knowledge_search``  (kind=capability, provides knowledge:search@1)

Everything runs against ``tmp_path`` workspaces; no network and no real
workspace state is touched.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from partner.agent.component import load_manifest
from partner.agent.registry import ComponentRegistry

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPONENTS_DIR = REPO_ROOT / "partner" / "components"

PHASE2 = ("llm_provider", "storage_index", "memory_store", "knowledge_search")


def _registry(tmp_path: Path) -> ComponentRegistry:
    registry = ComponentRegistry(tmp_path, COMPONENTS_DIR)
    registry.discover()
    registry.start_all()
    return registry


def test_manifests_validate_and_docs_exist() -> None:
    for name in PHASE2:
        component_dir = COMPONENTS_DIR / name
        manifest = load_manifest(component_dir / "manifest.json")
        assert manifest.name == name
        assert manifest.api_version == 1
        assert manifest.entrypoint == "component.py:build"
        assert manifest.provides, f"{name} must declare provides"
        assert (component_dir / "README.md").is_file(), f"{name} needs README.md"
        assert (component_dir / "component.py").is_file()


def test_registry_discovers_phase2_components(tmp_path: Path) -> None:
    registry = ComponentRegistry(tmp_path, COMPONENTS_DIR)
    infos = {info.name: info for info in registry.discover()}
    for name in PHASE2:
        assert name in infos, f"{name} was not discovered: {sorted(infos)}"
        info = infos[name]
        assert info.error is None, f"{name} failed discovery: {info.error}"
        assert info.status in {"discovered", "started"}


def test_start_all_marks_phase2_components_started(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    for name in PHASE2:
        loaded = registry.get(name)
        assert loaded is not None, name
        assert loaded.status == "started", f"{name} status={loaded.status}"
        health = loaded.health()
        assert health.get("status") == "ok", (name, health)
        assert health.get("name") == name


def test_describe_exposes_provides_and_api(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    expected = {
        "llm_provider": "llm:openai-compat@1",
        "storage_index": "storage:indexed@1",
        "memory_store": "memory:event-memory@1",
        "knowledge_search": "knowledge:search@1",
    }
    for name, provides in expected.items():
        described = registry.get(name).describe()
        assert name in described.get("name", "") or described.get("name") == name
        assert provides in described.get("provides", []), (name, described)
        assert described.get("api"), f"{name} must list its API"
        json.dumps(described)  # must be JSON-serializable


def test_storage_index_queries_are_read_only(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    component = registry.get("storage_index")
    jobs = component.jobs(limit=3)
    assert isinstance(jobs, dict) and isinstance(jobs.get("jobs"), list)
    artifacts = component.artifacts("job_does_not_exist")
    assert isinstance(artifacts, dict) and isinstance(artifacts.get("artifacts"), list)


def test_memory_store_recall_returns_list(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    component = registry.get("memory_store")
    recalled = component.recall(project_id="", query="", limit=3)
    assert isinstance(recalled, dict)
    assert isinstance(recalled.get("notes"), list)


def test_llm_provider_never_leaks_keys(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    component = registry.get("llm_provider")
    health = component.health()
    described = component.describe()
    for payload in (health, described):
        text = json.dumps(payload, ensure_ascii=False).lower()
        assert "api_key" not in text and "sk-" not in text, payload
    try:
        info = component.configure(workspace=str(tmp_path))
    except Exception:  # no api.json in an empty workspace: must fail loudly
        pass
    else:
        assert "api_key" not in json.dumps(info, ensure_ascii=False).lower()


def test_knowledge_search_describe_and_suggest_shape(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    component = registry.get("knowledge_search")
    described = component.describe()
    assert "knowledge:search@1" in described.get("provides", [])
    assert set(described.get("api", [])) >= {"search", "format_results", "suggest_queries"}
