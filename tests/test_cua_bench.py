"""Deterministic tests for the service-backed CUA benchmark harness."""
from __future__ import annotations

from scripts.cua_bench import run_scenario


def test_service_backed_bench_uses_real_cua_seam(tmp_path):
    row = run_scenario(tmp_path, "test-model", "form")
    assert row["status"] == "done"
    assert row["synthetic_bridge"] is True
    assert row["actions"] >= 1
    assert row["steps"] >= row["actions"]
    assert row["usage"]["total_tokens"] > 0
