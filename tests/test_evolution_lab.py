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


# ---------------------------------------------------------------------------
# 2026-12-10: explicit lab candidate patch chain
# ---------------------------------------------------------------------------

def test_lab_candidate_carries_explicit_patch_and_tests(tmp_path):
    from partner.evolution.lab import _candidate_from_args

    candidate = _candidate_from_args(
        reason="r", hypothesis="h", target_files=["partner/quality/dod.py"],
        improvement_focus="i", rollback="", risk="",
        patch="--- a/partner/quality/dod.py\n+++ b/partner/quality/dod.py\n",
        reproducer_tests=["benchmark/x.py::test_case"],
        regression_tests=["tests/test_message_closing_summary.py"],
    )
    assert candidate["candidate_id"].startswith("cand_lab_")
    assert candidate["unified_diff"].startswith("--- a/")
    assert candidate["reproducer_tests"] == ["benchmark/x.py::test_case"]
    assert candidate["regression_tests"] == ["tests/test_message_closing_summary.py"]


def test_start_lab_accepts_patch_file(tmp_path):
    _write_job(tmp_path, {"job_id": "job_failed3", "status": "failed",
                          "title": "t", "error": "boom"})
    patch = tmp_path / "candidate.patch"
    patch.write_text("--- a/partner/x.py\n+++ b/partner/x.py\n@@ -1 +1 @@\n-a\n+b\n",
                     encoding="utf-8")
    result = start_lab(str(tmp_path), reason="r", target_files=["partner/x.py"],
                       patch_file=str(patch),
                       reproducer_tests=["benchmark/x.py::test_case"],
                       regression_tests=["tests/test_ok.py"])
    assert result["started"] is True
    job = json.loads((tmp_path / "state/application/jobs" / f"{result['job_id']}.json")
                     .read_text(encoding="utf-8"))
    source = job["intent_contract"]["source_candidate"]
    assert source["unified_diff"].startswith("--- a/")
    assert job["intent_contract"]["reproducer_tests"] == ["benchmark/x.py::test_case"]


def test_candidate_propose_uses_explicit_lab_candidate(tmp_path):
    from types import SimpleNamespace

    from partner.events.improvement.self_evolution import candidate_propose

    explicit = {"candidate_id": "cand_lab_x", "unified_diff": "--- a/x\n+++ b/x\n",
                "reproducer_tests": ["benchmark/x.py::t"],
                "regression_tests": ["tests/ok.py"], "target_files": ["partner/x.py"]}
    ctx = SimpleNamespace(workspace=str(tmp_path), job_id="job_x", flow_id="flow_x",
                          request="r")
    params = {"intent_contract": {"source_candidate": explicit,
                                  "target_files": ["partner/x.py"]}}
    out = candidate_propose(ctx, params)
    assert out["status"] == "completed"
    assert out["semantic_output"]["candidate_id"] == "cand_lab_x"
    assert out["token_usage"]["model_calls"] == 0


def test_start_lab_auto_requires_actionable_candidate(tmp_path):
    result = start_lab(str(tmp_path), reason="auto lab from failure",
                       evidence=["job_1: failed"],
                       require_actionable_candidate=True)
    assert result["started"] is False
    assert result["reason"] == "no_actionable_candidate"
    assert active_lab_jobs(str(tmp_path)) == []
