# -*- coding: utf-8 -*-
"""System-level evolution events: regression trigger/track skip semantics and
the deterministic benchmark gate result contract."""
import json
from pathlib import Path

import pytest


class _FakeCtx:
    def __init__(self, workspace, job_id="parent_job"):
        self.workspace = workspace
        self.job_id = job_id
        self.working_dir = workspace


def test_trigger_regression_skips_without_regression_mode(tmp_path):
    from partner.events.system_evolution import trigger_regression
    out = trigger_regression(_FakeCtx(str(tmp_path)), {"regression_mode": False})
    assert out["ok"] is True
    assert out["status"] == "skipped"
    # no job is persisted in skip mode
    assert not (tmp_path / "state/evolution_regression/parent_job/regression_job.json").exists()


def test_track_regression_skips_without_job(tmp_path):
    from partner.events.system_evolution import track_regression
    out = track_regression(_FakeCtx(str(tmp_path)), {"regression_mode": False})
    assert out["ok"] is True
    assert out["status"] == "completed"
    assert out["semantic_output"]["status"] == "skipped"


def test_track_regression_reports_submit_failure(tmp_path):
    from partner.events.system_evolution import track_regression, REGRESSION_DIR
    folder = tmp_path / REGRESSION_DIR / "parent_job"
    folder.mkdir(parents=True)
    (folder / "regression_job.json").write_text(
        json.dumps({"ok": False, "status": "failed", "reason": "invalid target"}), encoding="utf-8")
    out = track_regression(_FakeCtx(str(tmp_path)), {"regression_mode": True})
    assert out["ok"] is True
    assert out["semantic_output"]["status"] == "regression_submit_failed"
    assert (folder / "regression_evidence.json").exists()


def test_benchmark_gate_result_contract(tmp_path):
    from partner.events.system_evolution import benchmark_gate
    probe = tmp_path / "probe_test.py"
    probe.write_text("def test_ok():\n    assert 1 == 1\n", encoding="utf-8")
    out = benchmark_gate(_FakeCtx(str(tmp_path)), {"benchmark_suites": [str(probe)]})
    assert out["ok"] is True
    assert out["semantic_output"]["gate_passed"] is True
    assert isinstance(out["semantic_output"]["results"], list)
    assert (tmp_path / "benchmark_gate.json").exists()


def test_trigger_regression_builds_full_payload(tmp_path, monkeypatch):
    from partner.events import system_evolution

    captured = {}

    def fake_submit(payload, workspace_root):
        captured["payload"] = payload
        return {"ok": True, "job_id": "job_fake_regression", "assigned_instance": "02"}

    monkeypatch.setattr("partner.application.submit_client.submit", fake_submit)
    fake_ctx = _FakeCtx(str(tmp_path))
    fake_ctx.instance_id = "01"
    fake_ctx.sender_id = "TESTUSEROPENID"
    out = system_evolution.trigger_regression(
        fake_ctx, {"regression_mode": True, "regression_instance": "01"})
    assert out["ok"] is True
    assert out["semantic_output"]["status"] == "submitted"
    payload = captured["payload"]
    # constructor must accept the full current SubmitPayload contract
    assert payload.instance == "01"
    assert payload.recipient_ref == "inst01_TESTUSEROPENID"
    assert payload.subject_allowed_instances == ["01"]
    assert payload.mode == "project_iteration"
    assert payload.execution_constraints.get("evolution_cycle") is False
    assert payload.execution_constraints.get("max_rounds") == 3
    assert payload.request_id.startswith("reg")
    assert (tmp_path / "state/evolution_regression/parent_job/regression_job.json").exists()
