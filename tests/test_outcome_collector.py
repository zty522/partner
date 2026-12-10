"""Detached business-outcome collector for applied evolution candidates."""
from __future__ import annotations

import json
from pathlib import Path

from partner.evolution import outcome_collector as collector


def test_schedule_spawns_detached_collector(tmp_path, monkeypatch):
    calls = {}

    class FakeProcess:
        pid = 4242

    def fake_popen(command, **kwargs):
        calls["command"] = command
        calls["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr(collector.subprocess, "Popen", fake_popen)
    receipt = collector.schedule_business_outcome(
        str(tmp_path), "cand_x", job_id="job_1", message="你好")
    assert receipt["scheduled"] is True
    assert receipt["pid"] == 4242
    assert "collect_apply_outcome.py" in " ".join(calls["command"])
    assert "--candidate" in calls["command"] and "cand_x" in calls["command"]
    assert calls["kwargs"].get("start_new_session") is True
    assert Path(receipt["log"]).parent.is_dir()


def test_collect_writes_measured_business_outcome(tmp_path, monkeypatch):
    receipt_dir = tmp_path / "state" / "evolution" / "applied" / "cand_ok"
    receipt_dir.mkdir(parents=True)
    receipt_path = receipt_dir / "apply.json"
    receipt_path.write_text(json.dumps({"candidate_id": "cand_ok", "applied": True}),
                            encoding="utf-8")
    def bench(workspace, candidate_id):
        return {"ok": True, "summary": {"pass_rate": 1.0, "passed": 6},
                "task_ids": ["tool_use/basic_tool"], "report": "report.json"}
    outcome = collector.collect_business_outcome(str(tmp_path), "cand_ok", benchmark_runner=bench)
    assert outcome["status"] == "completed"
    saved = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert saved["business"]["status"] == "completed"
    assert saved["business"]["kind"] == "benchmark"
    assert saved["business"]["scorecard"]["pass_rate"] == 1.0
    assert saved["business_collected_at"]


def test_collect_records_failure_honestly(tmp_path, monkeypatch):
    receipt_dir = tmp_path / "state" / "evolution" / "applied" / "cand_bad"
    receipt_dir.mkdir(parents=True)
    receipt_path = receipt_dir / "apply.json"
    receipt_path.write_text(json.dumps({"candidate_id": "cand_bad"}), encoding="utf-8")
    outcome = collector.collect_business_outcome(
        str(tmp_path), "cand_bad",
        benchmark_runner=lambda workspace, candidate_id: {
            "ok": False, "summary": {"pass_rate": 0.0}, "task_ids": ["x"], "report": ""})
    assert outcome["status"] == "failed"
    saved = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert saved["business"]["status"] == "failed"
