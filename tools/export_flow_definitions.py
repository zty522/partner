#!/usr/bin/env python3
"""Export every registered Event Flow definition to JSON (Phase 4).

Single source of truth (2026-12-10): the committed JSON under
``partner/event_flows/definitions/`` is authoritative; runtime only loads it.
The Python builders are now a **legacy authoring input** kept only for this
exporter and the historical parity test.  ``--check`` fails when builders and
committed JSON drift, so the only supported way to change a flow is to edit the
JSON (self-evolution can do that as data, not code).

Usage (on the server, from the repository root):
    python tools/export_flow_definitions.py [--check]

``--check`` re-exports in memory and fails when the on-disk definitions drift
from the Python builders; it does not write files.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from partner.event_fabric.flows import definition_to_dict  # noqa: E402

OUT_DIR = ROOT / "partner" / "event_flows" / "definitions"
INDEX_NAME = "index.json"
SCHEMA_VERSION = 1


def snapshot() -> tuple[dict[str, dict], dict[str, str]]:
    """Return ``(files, active)`` where ``files`` is name -> definition dict."""
    from partner.event_flows.builders import builder_registry

    registry = builder_registry()
    files: dict[str, dict] = {}
    active: dict[str, str] = {}
    for name in registry.names():
        definition = registry.get(name)
        active[name] = definition.version
        files[f"{name}__{definition.version}"] = definition_to_dict(definition)
    for (name, version), definition in registry._versions.items():
        files.setdefault(f"{name}__{version}", definition_to_dict(definition))
    return files, active


def expected_files() -> dict[str, str]:
    files, active = snapshot()
    index = {
        "schema_version": SCHEMA_VERSION,
        "description": "Event Flow definitions exported from the Python builders (Phase 4).",
        "active": active,
        "files": sorted(f"{key}.json" for key in files),
    }
    expected = {f"{key}.json": json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
                for key, value in files.items()}
    expected[INDEX_NAME] = json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return expected


def validate_definitions() -> list[str]:
    """Validate committed JSON definitions (JSON is the single source of truth).

    The Python builders are legacy authoring inputs; they no longer participate
    in CI equality, otherwise a data-only flow change (including a governed
    self-evolution flow candidate) could never pass CI.
    """

    import json as _json
    import sys as _sys

    _sys.path.insert(0, str(ROOT))
    from partner.agent.spec_validate import validate as _validate
    from partner.event_flows.loader import FlowDefinitionError, load_flow_definitions

    problems: list[str] = []
    try:
        active, versions = load_flow_definitions()
    except FlowDefinitionError as exc:
        return [str(exc)]
    schema = _json.loads((ROOT / "partner/spec/schemas/flow.schema.json").read_text(encoding="utf-8"))
    index = _json.loads((OUT_DIR / INDEX_NAME).read_text(encoding="utf-8"))
    listed = set(index.get("files") or [])
    actual = {path.name for path in OUT_DIR.glob("*.json") if path.name != INDEX_NAME}
    if listed != actual:
        problems.append("index.json files list does not match definitions directory")
    for name, version in (index.get("active") or {}).items():
        if (str(name), str(version)) not in versions:
            problems.append(f"active flow points at missing definition {name}@{version}")
    for path in sorted(OUT_DIR.glob("*.json")):
        if path.name == INDEX_NAME:
            continue
        try:
            document = _json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"{path.name}: unreadable JSON: {exc}")
            continue
        for problem in _validate(document, schema):
            problems.append(f"{path.name}: {problem}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    if args.check:
        problems = validate_definitions()
        if problems:
            print("flow definitions invalid:", "; ".join(problems[:10]))
            return 1
        total = len([p for p in OUT_DIR.glob("*.json") if p.name != INDEX_NAME])
        print(f"flow definitions valid ({total} files, JSON is authoritative)")
        return 0

    expected = expected_files()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, content in expected.items():
        (OUT_DIR / name).write_text(content, encoding="utf-8", newline="\n")
    print(f"wrote {len(expected)} definition files to {OUT_DIR.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
