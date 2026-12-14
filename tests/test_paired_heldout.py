"""Paired baseline/candidate replay must include held-out metrics."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from partner.evolution.outcome_gate import paired_metrics_gate
from partner.runtime.matched_execution import compare


def _write_receipts(tmp_path: Path, *, held_out_candidate_failed=False):
    experiment = "experiment_heldout1"
    directory = tmp_path / "state/event_runtime/isolated" / experiment
    directory.mkdir(parents=True)
    manifest = {
        "experiment_id": experiment, "tests": ["tests/t.py::test_target"],
        "regression_tests": ["tests/t.py::test_reg"], "held_out_tests": ["tests/t.py::test_hold"],
        "test_hashes": {}, "source_hashes": {}, "expectations": [
            {"test_name": "test_target", "kind": "repair"}],
        "extra_tests": [], "extra_test_hashes": {}, "patch_sha256": "",
        "timeout": 120, "production_effective": False,
    }
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    manifest_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    for kind in ("baseline", "candidate"):
        log = directory / f"{kind}.log"
        log.write_text("log", encoding="utf-8")
        cases = [
            {"name": "test_target", "class": "t", "failed": kind == "baseline", "error": False, "skipped": False},
            {"name": "test_reg", "class": "t", "failed": False, "error": False, "skipped": False},
            {"name": "test_hold", "class": "t",
             "failed": (kind == "candidate" and held_out_candidate_failed),
             "error": False, "skipped": False},
        ]
        row = {"experiment_id": experiment, "kind": kind, "executed": True, "exit_code": 0,
               "timed_out": False, "command": ["pytest"], "started_at": 1, "finished_at": 2,
               "manifest_sha256": manifest_sha, "log_sha256": hashlib.sha256(log.read_bytes()).hexdigest(),
               "cases": cases, "receipt_path": str(directory / f"{kind}_receipt.json"),
               "production_effective": False}
        (directory / f"{kind}_receipt.json").write_text(json.dumps(row), encoding="utf-8")
    return directory, experiment


def test_compare_records_baseline_candidate_and_held_out_metrics(tmp_path):
    directory, experiment = _write_receipts(tmp_path)
    result = compare(tmp_path, {"experiment_id": experiment, "kind": "baseline"},
                     {"experiment_id": experiment, "kind": "candidate"})
    assert result["decision"] == "promoted"
    assert result["metrics"]["baseline"]["held_out_total"] == 1
    assert result["metrics"]["candidate"]["held_out_passed"] == 1
    assert result["held_out_tests"] == ["tests/t.py::test_hold"]
    ok, reason = paired_metrics_gate(result)
    assert ok is True and reason == ""


def test_missing_or_regressed_held_out_metrics_cannot_promote(tmp_path):
    directory, experiment = _write_receipts(tmp_path, held_out_candidate_failed=True)
    result = compare(tmp_path, {"experiment_id": experiment, "kind": "baseline"},
                     {"experiment_id": experiment, "kind": "candidate"})
    ok, reason = paired_metrics_gate(result)
    assert ok is False and "held-out" in reason
    ok2, reason2 = paired_metrics_gate({"metrics": {}, "held_out_tests": []})
    assert ok2 is False and "metrics" in reason2
