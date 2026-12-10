"""Bridge between external agent_benchmark reports and the RSI scorecard."""
from __future__ import annotations

import json
from pathlib import Path

from benchmark.rsi.agent_benchmark import (build_summary, discover_reports, gate,
                                           latest_per_system, scorecard)


def _write_report(root: Path, system: str, run: str, tasks: list[dict]) -> Path:
    path = root / "results" / "result-v1.2.0" / f"{system}-{run}" / "report.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "suite": "partner_benchmark", "version": "1.2.0", "partner_version": "1.3.2",
        "run_id": run, "name": system, "started_at": "2026-12-10T20:00:00",
        "tasks": [
            {"id": task_id, "status": "implemented", "result": result,
             "wrapper_run": {"rc": 0, "seconds": seconds}}
            for task_id, result, seconds in tasks
        ] + [{"id": "t9_spec", "status": "spec_only", "result": "skipped:spec_only"}],
    }), encoding="utf-8")
    return path


def test_reports_are_discovered_and_normalized(tmp_path):
    _write_report(tmp_path, "partner", "20261210-200000",
                  [("t1", "passed", 10.0), ("t2", "failed", 20.0)])
    _write_report(tmp_path, "dsh", "20261210-200100",
                  [("t1", "passed", 5.0), ("t2", "passed", 6.0)])
    reports = discover_reports(tmp_path)
    assert len(reports) == 2
    latest = latest_per_system(reports)
    assert set(latest) == {"partner", "dsh"}
    assert latest["partner"]["tasks"][0]["task_id"] == "t1"
    card = scorecard(latest["partner"])
    assert card["total"] == 2 and card["passed"] == 1 and card["pass_rate"] == 0.5
    assert card["regressions"] == ["t2"]
    assert card["seconds"] == 30.0


def test_latest_run_wins_per_system(tmp_path):
    _write_report(tmp_path, "partner", "20261210-190000", [("t1", "failed", 1.0)])
    _write_report(tmp_path, "partner", "20261210-200000", [("t1", "passed", 2.0)])
    latest = latest_per_system(discover_reports(tmp_path))
    assert latest["partner"]["run_id"] == "20261210-200000"
    assert latest["partner"]["tasks"][0]["ok"] is True


def test_gate_requires_min_pass_rate_and_tasks(tmp_path):
    _write_report(tmp_path, "partner", "20261210-200000", [("t1", "passed", 1.0)])
    report = latest_per_system(discover_reports(tmp_path))["partner"]
    assert gate(report)["ok"] is True
    assert gate(report, min_pass_rate=1.0)["ok"] is True
    _write_report(tmp_path, "partner", "20261210-200100", [("t1", "failed", 1.0)])
    failed = latest_per_system(discover_reports(tmp_path))["partner"]
    assert gate(failed)["ok"] is False
    empty = gate({"system": "x", "tasks": []})
    assert empty["ok"] is False and "no implemented tasks" in empty["reasons"][0]


def test_build_summary_contains_scorecards(tmp_path):
    _write_report(tmp_path, "partner", "20261210-200000", [("t1", "passed", 10.0)])
    _write_report(tmp_path, "codex", "20261210-200100", [("t1", "passed", 5.0)])
    summary = build_summary(discover_reports(tmp_path))
    assert summary["systems"] == ["codex", "partner"]
    assert summary["scorecards"]["codex"]["seconds"] == 5.0
    assert summary["latest_runs"]["partner"] == "20261210-200000"
