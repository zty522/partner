"""Load Event Flow definitions from JSON data (Phase 4).

The data form of every registered flow lives in
``partner/event_flows/definitions/``:

* ``index.json`` pins the active version of each flow and lists every file.
* ``<name>__<version>.json`` is one ``EventFlowDefinition`` (the same shape
  produced by :func:`partner.event_fabric.flows.definition_to_dict`).

The loader is deliberately independent from the Python builders, so the
default registry can be built without importing any flow-builder module.
"""
from __future__ import annotations

import json
import os
import pathlib
from typing import Any

from partner.event_fabric.flows import EventFlowDefinition, definition_from_dict

SCHEMA_VERSION = 1
INDEX_FILE = "index.json"
DEFINITIONS_DIR = pathlib.Path(__file__).resolve().parent / "definitions"


def definitions_dir() -> pathlib.Path:
    """Active definitions directory (PARTNER_FLOWS_DIR overrides for canary runs)."""

    override = str(os.environ.get("PARTNER_FLOWS_DIR") or "").strip()
    if override:
        return pathlib.Path(override).expanduser().resolve()
    return DEFINITIONS_DIR


class FlowDefinitionError(ValueError):
    """A definitions directory is malformed or internally inconsistent."""


def _load_json(path: pathlib.Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:  # noqa: PERF203
        raise FlowDefinitionError(f"cannot read flow definition {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise FlowDefinitionError(f"flow definition {path} is not a JSON object")
    return data


def load_flow_definitions(
    directory: str | pathlib.Path | None = None,
) -> tuple[dict[str, EventFlowDefinition], dict[tuple[str, str], EventFlowDefinition]]:
    """Return ``(active, versions)`` loaded from the definitions directory."""
    root = pathlib.Path(directory) if directory else definitions_dir()
    if not root.is_dir():
        raise FlowDefinitionError(f"flow definitions directory not found: {root}")
    index = _load_json(root / INDEX_FILE)
    if index.get("schema_version") != SCHEMA_VERSION:
        raise FlowDefinitionError(
            f"unsupported flow definitions schema_version: {index.get('schema_version')!r}"
        )
    active_versions = index.get("active") or {}
    if not isinstance(active_versions, dict):
        raise FlowDefinitionError("index.json field 'active' must be an object")

    versions: dict[tuple[str, str], EventFlowDefinition] = {}
    for path in sorted(root.glob("*.json")):
        if path.name == INDEX_FILE:
            continue
        definition = definition_from_dict(_load_json(path))
        if not definition.name or not definition.version:
            raise FlowDefinitionError(f"{path.name}: name and version are required")
        if not definition.nodes:
            raise FlowDefinitionError(f"{path.name}: a flow needs at least one node")
        for node in definition.nodes:
            if not node.node_id or not node.event_type:
                raise FlowDefinitionError(f"{path.name}: node needs node_id and event_type")
        key = (definition.name, definition.version)
        if key in versions and versions[key] != definition:
            raise FlowDefinitionError(f"conflicting definitions for {definition.name}@{definition.version}")
        versions[key] = definition

    active: dict[str, EventFlowDefinition] = {}
    for name, version in active_versions.items():
        key = (str(name), str(version))
        if key not in versions:
            raise FlowDefinitionError(f"index.json points at a missing definition {name}@{version}")
        active[str(name)] = versions[key]
    return active, versions
