"""Benchmark fast suite: deterministic tasks run through the real runner."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_fast_suite_runs_and_writes_report(tmp_path: Path):
    out = tmp_path / "report"
    result = subprocess.run(
        [sys.executable, "benchmark/runners/run_suite.py", "--fast", "--out", str(out)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["schema_version"] == 1
    assert report["fast"] is True
    assert len(report["tasks"]) >= 11
    assert report["summary"]["pass_rate"] == 1.0
    assert all(row["ok"] for row in report["tasks"])
    domains = report["summary"]["domains"]
    assert {"tool_use", "deep_research", "code_patch", "evolution",
            "active_learning", "domain"} <= set(domains)
    assert all(row["pass_rate"] == 1.0 for row in domains.values())
    assert (out / "report.html").is_file()
    # receipts must carry a frozen task spec hash for auditability
    assert all(len(row["spec_sha256"]) == 64 for row in report["tasks"])


def test_scorecard_and_gate_reject_a_regression():
    sys.path.insert(0, str(ROOT))
    from benchmark.rsi import gates, scorecard

    receipts = [
        {"task_id": "a", "ok": True, "score": 1.0},
        {"task_id": "b", "ok": False, "score": 0.0},
    ]
    summary = scorecard.summarize(receipts, seconds=1.0)
    assert summary["passed"] == 1 and summary["regressions"] == ["b"]
    ok, reason = gates.fast_suite_passed({"summary": summary})
    assert ok is False and "pass_rate" in reason
