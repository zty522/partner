"""Deterministic schema coverage for the CUA benchmark runner."""
from __future__ import annotations

from pathlib import Path

from scripts.cua_bench import SCENARIOS, run_scenario


def test_bench_scenario_records_required_metrics(tmp_path: Path):
    row = run_scenario(tmp_path, "gpt-6.1-terra", "settings")
    assert row["status"] == "done"
    assert row["synthetic_bridge"] is True
    assert row["model"] == "gpt-6.1-terra"
    assert row["scenario"] in SCENARIOS
    assert row["total_ms"] >= 0
    assert row["to_first_action_ms"] is not None
    assert row["actions"] >= 1
    assert "usage" in row
