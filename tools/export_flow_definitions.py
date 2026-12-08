#!/usr/bin/env python3
"""Export every registered Event Flow definition to JSON (Phase 4).

The Python builders stay in the tree as the authoring source during the
migration; this script materialises their output into
``partner/event_flows/definitions/`` so flows become reviewable, versionable
data (and the default registry loads that data instead).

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
    from partner.event_flows.registry import _builder_registry

    registry = _builder_registry()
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()

    expected = expected_files()
    if args.check:
        problems = [name for name, content in expected.items()
                    if not (OUT_DIR / name).is_file()
                    or (OUT_DIR / name).read_text(encoding="utf-8") != content]
        extra = sorted({p.name for p in OUT_DIR.glob("*.json")} - set(expected)) if OUT_DIR.is_dir() else []
        if problems or extra:
            print("flow definitions out of date:", ", ".join(sorted(problems)[:10]),
                  "| extra:", extra[:10])
            return 1
        print(f"flow definitions up to date ({len(expected)} files)")
        return 0

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, content in expected.items():
        (OUT_DIR / name).write_text(content, encoding="utf-8", newline="\n")
    print(f"wrote {len(expected)} definition files to {OUT_DIR.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
