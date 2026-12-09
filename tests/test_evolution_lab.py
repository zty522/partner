"""Self-evolution lab: ordinary runs never spawn evolution; the lab does it
explicitly, with persisted evidence."""

from __future__ import annotations

import json
from types import SimpleNamespace

from partner.events.improvement import evolution_pipeline
from partner.evolution.lab import active_lab_jobs, latest_evidence, start_lab


def _write_job(workspace, row):
    jobs = workspace / "state/application/jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    path = jobs / f"{row['job_id']}.json"
    path.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
    return path


def test_latest_evidence_collects_failed_jobs(tmp_path):
    _write_job(tmp_path, {"job_id": "job_failed1", "status": "failed",
                          "title": "读取工作区", "error": "timeout"})
    _write_job(tmp_path, {"job_id": "job_ok", "status": "completed", "title": "ok"})
    rows = latest_evidence(tmp_path)
    assert len(rows) == 1
    assert "job_failed1" in rows[0]


def test_start_lab_creates_one_self_evolution_job(tmp_path):
    _write_job(tmp_path, {"job_id": "job_failed2", "status": "failed",
                          "title": "检索卡死", "error": "source_retrieve timeout"})
    result = start_lab(str(tmp_path), reason="routing misclassifies local reads")
    assert result["started"] is True
    assert result["job_id"].startswith("job_")
    assert result["evidence_refs"]
    job = json.loads((tmp_path / "state/application/jobs" / f"{result['job_id']}.json")
                     .read_text(encoding="utf-8"))
    assert job["flow_type"] == "self_evolution"
    assert job["status"] == "queued"
    assert job["intent_contract"]["lab_run"] is True
    assert job["intent_contract"]["evidence_refs"] == result["evidence_refs"]
    assert active_lab_jobs(tmp_path) == [result["job_id"]]


def test_start_lab_is_idempotent_for_active_runs(tmp_path):
    _write_job(tmp_path, {"job_id": "job_failed3", "status": "failed", "title": "x"})
    first = start_lab(str(tmp_path), reason="first")
    assert first["started"] is True
    second = start_lab(str(tmp_path), reason="second")
    assert second["started"] is False
    assert second["reason"] == "already_running"


def test_start_lab_refuses_without_evidence(tmp_path):
    result = start_lab(str(tmp_path), reason="no failures yet")
    assert result["started"] is False
    assert result["reason"] == "no_evidence"


def test_reflect_to_evolve_is_off_by_default():
    out = evolution_pipeline.reflect_to_evolve(SimpleNamespace(), {})
    assert out["ok"] is True
    assert out["semantic_output"]["decision"] == "disabled_by_contract"


def test_reflect_to_evolve_respects_explicit_contract():
    params = {"intent_contract": {"execution_constraints": {"evolution_cycle": False}}}
    out = evolution_pipeline.reflect_to_evolve(SimpleNamespace(), params)
    assert out["semantic_output"]["decision"] == "disabled_by_contract"


def test_operator_script_boots_composition_root(tmp_path):
    """The lab entry point must be runnable by path (no external PYTHONPATH)."""

    import subprocess
    import sys as _sys
    from pathlib import Path as _Path

    root = _Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [_sys.executable, str(root / "scripts/runtime/run_evolution_lab.py"), "--help"],
        cwd=str(root), capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr[-800:]
    assert "self-evolution lab" in result.stdout.lower()
