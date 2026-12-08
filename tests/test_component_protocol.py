"""Tests for the partner component protocol v1.

Covers: manifest schema validation, error codes, duplicate detection,
requirement checking, entrypoint resolution, registry isolation on start
failures, ``describe()`` JSON serializability, sync/async lifecycle, and the
bundled ``demo_echo`` example component.

Everything is built under ``tmp_path``; no runtime/server state is touched.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from partner.agent import spec_validate
from partner.agent.component import (
    ComponentContext,
    ComponentManifest,
    load_manifest,
    resolve_entrypoint,
)
from partner.agent.errors import (
    ERR_COMPONENT_API_VERSION,
    ERR_COMPONENT_DEPENDENCY,
    ERR_COMPONENT_DUPLICATE,
    ERR_COMPONENT_ENTRYPOINT,
    ERR_COMPONENT_MANIFEST,
    ERR_COMPONENT_START,
    ComponentError,
)
from partner.agent.registry import ComponentRegistry

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPONENTS_DIR = REPO_ROOT / "partner" / "components"

COMPONENT_SOURCE = '''
class GoodComponent:
    def __init__(self):
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.started = False
        self.stopped = True

    def health(self):
        return {"status": "ok" if self.started else "stopped"}

    def describe(self):
        return {"name": "good_one", "started": self.started}

    def run(self):
        return "ok"


def build(ctx):
    return GoodComponent()
'''

BOOM_SOURCE = '''
def build(ctx):
    raise RuntimeError("build exploded")
'''

ASYNC_SOURCE = '''
class AsyncComponent:
    def __init__(self):
        self.started = False

    async def start(self):
        self.started = True

    async def stop(self):
        self.started = False

    async def health(self):
        return {"status": "ok" if self.started else "stopped"}

    async def describe(self):
        return {"name": "async_one", "started": self.started}


def build(ctx):
    return AsyncComponent()
'''


# ── helpers ─────────────────────────────────────────────────────────────────
def make_manifest(name: str = "good_one", **overrides: Any) -> Dict[str, Any]:
    """Return a valid manifest dict, overridable per test."""

    data: Dict[str, Any] = {
        "name": name,
        "version": "1.0.0",
        "kind": "tool",
        "summary": "测试用组件：用于组件协议单元测试的最小实现。",
        "api_version": 1,
        "entrypoint": "component.py:build",
        "docs": "README.md",
        "provides": {"tool": f"{name}@1"},
    }
    data.update(overrides)
    return data


def write_component(
    root: Path,
    dir_name: str,
    *,
    manifest: Optional[Dict[str, Any]] = None,
    source: Optional[str] = COMPONENT_SOURCE,
    readme: Optional[str] = "# 组件测试说明\n\n这是一个测试组件的 README。\n",
) -> Path:
    """Create one component directory under ``root`` and return its path."""

    component_dir = root / dir_name
    component_dir.mkdir(parents=True, exist_ok=True)
    manifest_data = manifest if manifest is not None else make_manifest(name=dir_name)
    (component_dir / "manifest.json").write_text(
        json.dumps(manifest_data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if source is not None:
        (component_dir / "component.py").write_text(source, encoding="utf-8")
    if readme is not None:
        (component_dir / "README.md").write_text(readme, encoding="utf-8")
    return component_dir


# ── manifest validation ─────────────────────────────────────────────────────
def test_valid_manifest_loads(tmp_path: Path) -> None:
    component_dir = write_component(tmp_path, "good_one")

    manifest = load_manifest(component_dir / "manifest.json")

    assert isinstance(manifest, ComponentManifest)
    assert manifest.name == "good_one"
    assert manifest.version == "1.0.0"
    assert manifest.kind == "tool"
    assert manifest.api_version == 1
    assert manifest.entrypoint == "component.py:build"
    assert manifest.provides == {"tool": "good_one@1"}
    assert manifest.enabled is True
    # A component directory is accepted as well as the file itself.
    assert load_manifest(component_dir).name == "good_one"
    assert manifest.to_dict()["summary"].startswith("测试用组件")


def test_missing_name_rejected(tmp_path: Path) -> None:
    data = make_manifest()
    del data["name"]
    component_dir = write_component(tmp_path, "no_name", manifest=data)

    with pytest.raises(ComponentError) as caught:
        load_manifest(component_dir)

    error = caught.value
    assert error.code == ERR_COMPONENT_MANIFEST
    assert error.field == "name"
    assert error.details["errors"][0]["path"] == "name"


def test_bad_name_pattern_rejected(tmp_path: Path) -> None:
    component_dir = write_component(
        tmp_path, "bad_pattern", manifest=make_manifest(name="Bad_Name")
    )

    with pytest.raises(ComponentError) as caught:
        load_manifest(component_dir)

    error = caught.value
    assert error.code == ERR_COMPONENT_MANIFEST
    assert error.field == "name"
    assert error.message == "pattern"
    assert "name: pattern" in str(error)


def test_api_version_2_rejected(tmp_path: Path) -> None:
    component_dir = write_component(
        tmp_path, "api_two", manifest=make_manifest(api_version=2)
    )

    with pytest.raises(ComponentError) as caught:
        load_manifest(component_dir)

    error = caught.value
    assert error.code == ERR_COMPONENT_API_VERSION
    assert error.field == "api_version"


def test_unknown_manifest_field_rejected(tmp_path: Path) -> None:
    data = make_manifest()
    data["unexpected"] = True
    component_dir = write_component(tmp_path, "good_one", manifest=data)

    with pytest.raises(ComponentError) as caught:
        load_manifest(component_dir)

    assert caught.value.code == ERR_COMPONENT_MANIFEST
    assert caught.value.field == "unexpected"


# ── spec_validate subset ────────────────────────────────────────────────────
def test_spec_validate_subset() -> None:
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "pattern": "^[a-z]+$", "minLength": 2},
            "kind": {"enum": ["tool", "llm"]},
            "api_version": {"const": 1},
            "count": {"type": "integer", "minimum": 1},
        },
        "required": ["name", "kind"],
        "additionalProperties": False,
    }
    errors = spec_validate.validate(
        {
            "name": "A",
            "kind": "nope",
            "api_version": 2,
            "count": 1.5,
            "extra": True,
        },
        schema,
    )
    by_path = {(error["path"], error["message"]) for error in errors}

    assert ("name", "pattern") in by_path
    assert ("name", "minLength") in by_path
    assert ("kind", "enum") in by_path
    assert ("api_version", "const") in by_path
    assert ("count", "type") in by_path
    assert ("extra", "additionalProperties") in by_path
    assert spec_validate.validate({"name": "ok", "kind": "tool"}, schema) == []


# ── entrypoint ──────────────────────────────────────────────────────────────
def test_entrypoint_missing_file_rejected(tmp_path: Path) -> None:
    manifest = make_manifest(entrypoint="missing.py:build")
    component_dir = write_component(tmp_path, "broken_entry", manifest=manifest)

    with pytest.raises(ComponentError) as caught:
        resolve_entrypoint(load_manifest(component_dir), component_dir)

    assert caught.value.code == ERR_COMPONENT_ENTRYPOINT
    assert caught.value.field == "entrypoint"


def test_entrypoint_missing_factory_rejected(tmp_path: Path) -> None:
    manifest = make_manifest(entrypoint="component.py:does_not_exist")
    component_dir = write_component(tmp_path, "no_factory", manifest=manifest)

    with pytest.raises(ComponentError) as caught:
        resolve_entrypoint(load_manifest(component_dir), component_dir)

    assert caught.value.code == ERR_COMPONENT_ENTRYPOINT


# ── registry constraints ────────────────────────────────────────────────────
def test_duplicate_name_rejected(tmp_path: Path) -> None:
    write_component(
        tmp_path, "first", manifest=make_manifest(name="same_name")
    )
    write_component(
        tmp_path, "second", manifest=make_manifest(name="same_name")
    )

    registry = ComponentRegistry(tmp_path, root=tmp_path)
    registry.discover()

    duplicates = [
        info
        for info in registry.list()
        if info.error is not None
        and info.error["code"] == ERR_COMPONENT_DUPLICATE
    ]
    assert len(duplicates) == 1
    assert duplicates[0].status == "failed"
    # The first registration stays usable.
    assert registry.get("same_name").manifest is not None
    assert registry.get("same_name").info.status == "discovered"


def test_unknown_requirement_rejected(tmp_path: Path) -> None:
    manifest = make_manifest(
        name="needs_unknown", requires={"unknown_service": "1"}
    )
    write_component(tmp_path, "needs_unknown", manifest=manifest)

    registry = ComponentRegistry(tmp_path, root=tmp_path)
    registry.discover()

    info = registry.get("needs_unknown").info
    assert info.status == "failed"
    assert info.error is not None
    assert info.error["code"] == ERR_COMPONENT_DEPENDENCY
    assert info.error["field"] == "requires.unknown_service"


def test_describe_json_serializable(tmp_path: Path) -> None:
    write_component(
        tmp_path,
        "good_one",
        readme="# 说明\n\n这是用于 describe() 测试的 README 正文。\n",
    )

    registry = ComponentRegistry(tmp_path, root=tmp_path)
    registry.discover()
    described = registry.describe("good_one")

    payload = json.loads(json.dumps(described, ensure_ascii=False))
    assert payload["name"] == "good_one"
    assert payload["status"] == "discovered"
    assert payload["kind"] == "tool"
    assert "describe() 测试的 README 正文" in payload["docs_text"]


# ── lifecycle isolation ─────────────────────────────────────────────────────
def test_start_all_contains_component_failures(tmp_path: Path) -> None:
    events: list = []

    def emit(event_type: str, payload: Dict[str, Any]) -> int:
        events.append((event_type, payload))
        return len(events)

    write_component(tmp_path, "good_one")
    # Component whose entrypoint file never exists: rejected at discovery.
    write_component(
        tmp_path,
        "bad_entry",
        manifest=make_manifest(name="bad_entry"),
        source=None,
    )
    # Component whose build() raises: rejected at start time.
    write_component(
        tmp_path,
        "boom",
        manifest=make_manifest(name="boom"),
        source=BOOM_SOURCE,
    )

    registry = ComponentRegistry(tmp_path, root=tmp_path, emit=emit)
    registry.discover()

    assert registry.report()["failed"] == 1  # bad_entry

    registry.start_all()

    report = registry.report()
    assert report["started"] == 1
    assert report["failed"] == 2
    assert report["ok"] is False
    assert json.loads(json.dumps(report))  # JSON-serializable

    good = registry.get("good_one")
    assert good.info.status == "started"
    assert good.instance.started is True

    bad_entry = registry.get("bad_entry")
    assert bad_entry.info.status == "failed"
    assert bad_entry.info.error["code"] == ERR_COMPONENT_ENTRYPOINT

    boom = [info for info in registry.list() if info.name == "boom"][0]
    assert boom.status == "failed"
    assert boom.error["code"] == ERR_COMPONENT_START

    emit_types = [event[0] for event in events]
    assert "component/registered" in emit_types
    assert "component/error" in emit_types

    registry.stop_all()
    good_after_stop = registry.get("good_one")
    assert good_after_stop.info.status == "stopped"
    assert good_after_stop.instance.started is False


def test_start_all_awaitable_from_async_context(tmp_path: Path) -> None:
    write_component(tmp_path, "good_one")

    async def run() -> Dict[str, Any]:
        registry = ComponentRegistry(tmp_path, root=tmp_path)
        registry.discover()
        report = await registry.start_all()
        assert registry.get("good_one").info.status == "started"
        registry.stop_all()
        return report

    report = asyncio.run(run())
    assert report["total"] == 1
    assert report["started"] == 1


def test_async_component_lifecycle(tmp_path: Path) -> None:
    write_component(
        tmp_path,
        "async_one",
        manifest=make_manifest(name="async_one"),
        source=ASYNC_SOURCE,
    )

    registry = ComponentRegistry(tmp_path, root=tmp_path)
    registry.discover()
    registry.start_all()

    info = registry.get("async_one")
    assert info.info.status == "started"
    # The protocol allows async members; the caller awaits them.
    assert asyncio.run(info.health())["status"] == "ok"
    assert asyncio.run(info.describe())["started"] is True

    registry.stop_all()
    assert registry.get("async_one").info.status == "stopped"
    assert registry.get("async_one").instance.started is False


# ── bundled demo_echo ──────────────────────────────────────────────────────
def test_demo_echo_build_and_execute(tmp_path: Path) -> None:
    component_dir = COMPONENTS_DIR / "demo_echo"
    assert (component_dir / "manifest.json").is_file()
    assert (component_dir / "README.md").is_file()

    manifest = load_manifest(component_dir / "manifest.json")
    assert manifest.name == "demo_echo"
    assert manifest.kind == "tool"
    assert manifest.api_version == 1
    assert manifest.provides.get("tool") == "demo_echo@1"
    assert manifest.docs == "README.md"

    factory = resolve_entrypoint(manifest, component_dir)
    component = factory(ComponentContext(workspace=tmp_path))
    assert component.started is False

    component.start()
    assert component.health()["status"] == "ok"
    assert component.execute({"text": "你好，组件"}) == {"text": "你好，组件"}
    assert component.execute({"text": "abc"}) == {"text": "abc"}
    assert json.loads(json.dumps(component.describe(), ensure_ascii=False))

    with pytest.raises(ValueError):
        component.execute({})
    with pytest.raises(ValueError):
        component.execute({"text": 123})

    component.stop()
    assert component.health()["status"] == "stopped"


def test_default_discovery_includes_demo_echo(tmp_path: Path) -> None:
    registry = ComponentRegistry(tmp_path)
    registry.discover()  # default root: partner/components

    names = {info.name for info in registry.list()}
    assert "demo_echo" in names
    assert registry.get("demo_echo").manifest.kind == "tool"
    assert registry.list(kind="tool")
    # 2026-12-08: partner/components/ now ships chat_responder (kind=llm); assert
    # the default-root llm set explicitly instead of assuming it is empty.
    assert {info.name for info in registry.list(kind="llm")} == {"chat_responder", "llm_provider"}
