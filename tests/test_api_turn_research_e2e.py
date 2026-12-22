"""Live, isolated research check for the HTTP ``/api/turn`` contract.

This test deliberately checks only the web boundary: a request is accepted into
a temporary workspace and returns a queued job. No production workspace,
executor, model provider, or external service is used.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "docs-local/evidence/20261222-round2"


@pytest.mark.e2e
@pytest.mark.timeout(45)
def test_api_turn_research_probe_isolated(tmp_path):
    """Run the probe as a subprocess, proving temp workspace/ephemeral port use."""
    output = tmp_path / "evidence"
    command = [sys.executable, str(ROOT / "scripts/research_api_turn_e2e.py"),
               "--output-dir", str(output), "--message", "research e2e boundary probe"]
    completed = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, timeout=40)
    assert completed.returncode == 0, completed.stderr + "\n" + completed.stdout
    result = json.loads((output / "result.json").read_text(encoding="utf-8"))
    assert result["executor_requested"] is False
    assert result["port"] > 0
    assert result["temp_workspace"]
    assert result["temp_workspace"] not in str(ROOT)
    health = next(item for item in result["observations"] if item["step"] == "healthz")
    turn = next(item for item in result["observations"] if item["step"] == "turn")
    assert health["status"] == 200, result
    assert turn["status"] == 200, result
    assert turn["body"]["status"] == "queued", result
    live_log = (output / "server_live.log").read_text(encoding="utf-8")
    assert '"event": "source_snapshot"' in live_log

    # Preserve a compact, local-only evidence copy for the research round.
    # Only when the private docs-local tree already exists: a clean public
    # checkout (GitHub CI) must not end up with a half-populated docs-local,
    # which would trip the docs contract that requires docs-local/current_status.md.
    if (ROOT / "docs-local").is_dir():
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        (EVIDENCE / "pytest_probe_result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (EVIDENCE / "pytest_probe_live.log").write_text(live_log, encoding="utf-8")
