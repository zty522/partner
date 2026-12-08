from __future__ import annotations

import json
import pathlib

import pytest

from partner.agent.spec_validate import validate
from partner.event_flows.loader import (
    DEFINITIONS_DIR,
    INDEX_FILE,
    FlowDefinitionError,
    load_flow_definitions,
)
from partner.event_flows.builders import builder_registry
from partner.event_flows.registry import build_flow_registry

SCHEMA_PATH = pathlib.Path(__file__).resolve().parents[1] / "partner" / "spec" / "schemas" / "flow.schema.json"


def _schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _definition_files() -> list[pathlib.Path]:
    return [p for p in sorted(DEFINITIONS_DIR.glob("*.json")) if p.name != INDEX_FILE]


def test_active_flows_match_python_builders():
    active, _ = load_flow_definitions()
    builder = builder_registry()
    assert set(active) == set(builder.names())
    for name in builder.names():
        loaded = active[name]
        authored = builder.get(name)
        assert (loaded.name, loaded.version) == (authored.name, authored.version)
        assert loaded.description == authored.description
        assert loaded.soft_orchestrated == authored.soft_orchestrated
        assert loaded.nodes == authored.nodes


def test_all_versions_match_python_builders():
    _, versions = load_flow_definitions()
    builder = builder_registry()
    assert set(versions) == set(builder._versions)
    for key, definition in builder._versions.items():
        assert versions[key] == definition


def test_default_registry_is_data_driven_and_keeps_the_frozen_hash(monkeypatch):
    monkeypatch.delenv("PARTNER_FLOWS_FROM_PYTHON", raising=False)
    data_registry = build_flow_registry("")
    builder = builder_registry()
    assert data_registry.names() == builder.names()
    assert data_registry.version == builder.version
    assert set(data_registry._versions) == set(builder._versions)


def test_python_builder_path_is_still_available(monkeypatch):
    monkeypatch.setenv("PARTNER_FLOWS_FROM_PYTHON", "1")
    registry = build_flow_registry("")
    assert registry.version == builder_registry().version


def test_index_lists_every_definition_file():
    index = json.loads((DEFINITIONS_DIR / INDEX_FILE).read_text(encoding="utf-8"))
    _, versions = load_flow_definitions()
    assert index["schema_version"] == 1
    assert set(index["files"]) == {f"{name}__{version}.json" for name, version in versions}
    for name, version in index["active"].items():
        assert (name, version) in versions


def test_every_definition_validates_against_the_schema():
    schema = _schema()
    for path in _definition_files():
        problems = validate(json.loads(path.read_text(encoding="utf-8")), schema)
        assert problems == [], f"{path.name}: {problems}"


def test_loader_rejects_unknown_active_version(tmp_path):
    (tmp_path / INDEX_FILE).write_text(
        json.dumps({"schema_version": 1, "active": {"missing_flow": "9.9.9"}, "files": []}),
        encoding="utf-8",
    )
    with pytest.raises(FlowDefinitionError):
        load_flow_definitions(tmp_path)


def test_loader_rejects_bad_schema_version(tmp_path):
    (tmp_path / INDEX_FILE).write_text(json.dumps({"schema_version": 99}), encoding="utf-8")
    with pytest.raises(FlowDefinitionError):
        load_flow_definitions(tmp_path)
def test_runtime_registry_does_not_import_the_builders_at_module_level():
    registry_source = pathlib.Path(
        __file__).resolve().parents[1] / "partner" / "event_flows" / "registry.py"
    text = registry_source.read_text(encoding="utf-8")
    head = text.split("def build_flow_registry", 1)[0]
    assert "builders" not in head, "runtime registry must not import the authoring builders"

def test_runtime_registry_does_not_import_the_builders_at_module_level():
    registry_source = pathlib.Path(
        __file__).resolve().parents[1] / "partner" / "event_flows" / "registry.py"
    text = registry_source.read_text(encoding="utf-8")
    head = text.split("def build_flow_registry", 1)[0]
    assert "builders" not in head, "runtime registry must not import the authoring builders"