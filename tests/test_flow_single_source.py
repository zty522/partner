"""Event Flow definitions: committed JSON is the single source of truth.

The default runtime registry loads ``partner/event_flows/definitions/``; the
Python builders are a legacy authoring input.  ``tools/export_flow_definitions.py
--check`` (also wired into scripts/ci.sh) validates the committed JSON
(schema/index/graph consistency), not builder equality, so a data-only flow
change (including a governed self-evolution flow candidate) can pass CI.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_default_registry_loads_only_data_and_never_imports_builders():
    code = (
        "import sys\n"
        "from partner.event_flows.registry import build_flow_registry\n"
        "registry = build_flow_registry()\n"
        "assert registry.names(), 'no flows loaded'\n"
        "print('BUILDERS_IMPORTED=' + str('partner.event_flows.builders' in sys.modules))\n"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
    assert "BUILDERS_IMPORTED=False" in result.stdout, result.stdout


def test_committed_flow_definitions_validate_as_data():
    result = subprocess.run([sys.executable, "tools/export_flow_definitions.py", "--check"],
                            cwd=str(ROOT), capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, (result.stdout + result.stderr)[-3000:]
    assert "JSON is authoritative" in result.stdout


def test_committed_definitions_parse_as_data():
    index = json.loads((ROOT / "partner/event_flows/definitions/index.json").read_text(encoding="utf-8"))
    assert index["schema_version"] == 1
    active = index["active"]
    assert active.get("self_evolution")
    files = sorted((ROOT / "partner/event_flows/definitions").glob("*__*.json"))
    assert len(files) >= 80
