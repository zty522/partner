"""Governed Event Flow candidates (data, not code).

Flow definitions under ``partner/event_flows/definitions/`` are the runtime
source of truth.  This module lets self-evolution propose/validate/stage a new
flow version without generating Python builders:

1. validate the document against the flow schema;
2. reject duplicate node ids, unknown dependencies, cycles, unknown event types;
3. require a monotonic version bump for an existing flow;
4. stage the exact definition + index preview in an isolated directory;
5. (production apply, caller-side) write the JSON/index atomically, run the
   deterministic benchmark gate and a flow-consistency check, revert on failure.

Every receipt records the document sha256, base/active version and touched files
so the evolution ledger can audit what changed and from what.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFINITIONS_REL = Path("partner") / "event_flows" / "definitions"
INDEX_FILE = "index.json"
VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


class FlowCandidateError(ValueError):
    pass


def _version_tuple(value: Any) -> Tuple[int, int, int]:
    match = VERSION_RE.match(str(value or ""))
    if not match:
        raise FlowCandidateError(f"invalid flow version: {value!r}")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def _sha256(value: Dict[str, Any]) -> str:
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _event_names() -> set[str]:
    from partner.event_fabric.catalog import build_catalog

    return set(build_catalog().names())


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _load_repo_definitions(repo_root: Path | None = None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    repo_root = Path(repo_root).expanduser().resolve() if repo_root else _default_repo_root()
    directory = repo_root / DEFINITIONS_REL
    try:
        index = json.loads((directory / INDEX_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FlowCandidateError(f"cannot read flow index: {exc}") from exc
    versions: Dict[str, Any] = {}
    for path in sorted(directory.glob("*.json")):
        if path.name == INDEX_FILE:
            continue
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        versions[f"{document.get('name')}__{document.get('version')}"] = document
    return index, versions


def validate_flow_candidate(repo_root: str | Path | None, document: Any) -> Dict[str, Any]:
    """Return ``{ok, problems, name, version, base_version, sha256, ...}``."""

    root = Path(repo_root).expanduser().resolve() if repo_root else _default_repo_root()
    result: Dict[str, Any] = {"ok": False, "problems": [], "name": "", "version": "",
                              "base_version": "", "sha256": "", "nodes": 0, "events": []}
    if not isinstance(document, dict):
        result["problems"].append("flow document must be an object")
        return result
    result["sha256"] = _sha256(document)
    from partner.agent.spec_validate import validate as _validate

    schema = json.loads((root / "partner/spec/schemas/flow.schema.json").read_text(encoding="utf-8"))
    for problem in _validate(document, schema):
        result["problems"].append(f"schema: {problem}")
    name = str(document.get("name") or "")
    version = str(document.get("version") or "")
    result["name"], result["version"] = name, version
    if not name or not VERSION_RE.match(version):
        return result
    try:
        index, versions = _load_repo_definitions(root)
    except FlowCandidateError as exc:
        result["problems"].append(str(exc))
        return result
    active_versions = index.get("active") if isinstance(index.get("active"), dict) else {}
    base_version = str(active_versions.get(name) or "")
    result["base_version"] = base_version
    if base_version:
        if _version_tuple(version) <= _version_tuple(base_version):
            result["problems"].append(
                f"new version {version} must be greater than active {base_version}")
    else:
        result["problems"].append(f"flow {name!r} is not an active flow; new flows need a registry route")
    nodes = document.get("nodes") if isinstance(document.get("nodes"), list) else []
    result["nodes"] = len(nodes)
    known_events = _event_names()
    node_ids: List[str] = []
    for row in nodes:
        if not isinstance(row, dict):
            result["problems"].append("node must be an object")
            continue
        node_id = str(row.get("node_id") or "")
        event_type = str(row.get("event_type") or "")
        node_ids.append(node_id)
        if not node_id:
            result["problems"].append("node_id is required")
        if event_type not in known_events:
            result["problems"].append(f"node {node_id!r} uses unregistered event_type {event_type!r}")
        result["events"].append(event_type)
    if len(node_ids) != len(set(node_ids)):
        result["problems"].append("duplicate node_id")
    # Graph semantics (dependencies/cycles/reachability) reuse the runtime registry.
    try:
        from partner.event_fabric.flows import definition_from_dict
        from partner.event_flows.registry import EventFlowRegistry

        registry = EventFlowRegistry()
        registry.register(definition_from_dict(document))
    except Exception as exc:  # noqa: BLE001 - validator reports, never raises
        result["problems"].append(f"graph: {type(exc).__name__}: {exc}")
    # Delivery safety: a flow must still reach a send node, otherwise a flow
    # candidate could silently produce no user-visible result.
    event_types = {str(row.get("event_type")) for row in nodes if isinstance(row, dict)}
    if "delivery.send_text" not in event_types and "delivery.send_pdf" not in event_types:
        result["problems"].append("flow must contain a delivery.send_text/send_pdf node")
    result["ok"] = not result["problems"]
    return result


def stage_flow_candidate(repo_root: str | Path | None, document: Dict[str, Any], *,
                         stage_dir: str | Path) -> Dict[str, Any]:
    """Write the candidate definition + index preview into an isolated stage."""

    validation = validate_flow_candidate(repo_root, document)
    if not validation["ok"]:
        return {"ok": False, "status": "rejected", "validation": validation}
    root = Path(repo_root).expanduser().resolve() if repo_root else _default_repo_root()
    stage = Path(stage_dir).expanduser().resolve()
    stage.mkdir(parents=True, exist_ok=True)
    index, versions = _load_repo_definitions(root)
    name, version = validation["name"], validation["version"]
    file_name = f"{name}__{version}.json"
    new_index = dict(index)
    active = dict(new_index.get("active") or {})
    active[name] = version
    files = sorted(set(new_index.get("files") or []) | {file_name})
    new_index.update({"active": active, "files": files})
    (stage / file_name).write_text(json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                                   encoding="utf-8")
    (stage / INDEX_FILE).write_text(json.dumps(new_index, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                                    encoding="utf-8")
    receipt = {
        "ok": True,
        "status": "staged",
        "validation": validation,
        "file": str((root / DEFINITIONS_REL / file_name).relative_to(root)),
        "index": str((root / DEFINITIONS_REL / INDEX_FILE).relative_to(root)),
        "stage_files": [file_name, INDEX_FILE],
        "document_sha256": validation["sha256"],
        "base_version": validation["base_version"],
        "staged_at": __import__("time").strftime("%Y-%m-%dT%H:%M:%S"),
    }
    (stage / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                        encoding="utf-8")
    receipt["stage_dir"] = str(stage)
    return receipt


def flow_candidate_files(repo_root: str | Path | None, document: Dict[str, Any]) -> Dict[str, str]:
    """Return ``{repo-relative path: text}`` that applying the candidate writes."""

    validation = validate_flow_candidate(repo_root, document)
    if not validation["ok"]:
        raise FlowCandidateError("; ".join(validation["problems"])[:800])
    root = Path(repo_root).expanduser().resolve() if repo_root else _default_repo_root()
    index, _versions = _load_repo_definitions(root)
    name, version = validation["name"], validation["version"]
    file_name = f"{name}__{version}.json"
    new_index = dict(index)
    active = dict(new_index.get("active") or {})
    active[name] = version
    new_index.update({"active": active,
                      "files": sorted(set(new_index.get("files") or []) | {file_name})})
    return {
        f"partner/event_flows/definitions/{file_name}":
            json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "partner/event_flows/definitions/index.json":
            json.dumps(new_index, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    }


__all__ = ["DEFINITIONS_REL", "FlowCandidateError", "flow_candidate_files",
           "stage_flow_candidate", "validate_flow_candidate"]
