"""Structured outcome contracts replace filename heuristics."""
from __future__ import annotations

import hashlib
import json

from partner.evolution.outcome_gate import outcome_gate, outcome_gate_for


def _artifact(tmp_path, payload):
    path = tmp_path / "metrics.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _contract(artifact, **overrides):
    base = {
        "metric": "copy_success_rate",
        "predicted": 1.0,
        "criterion": {"op": "gte", "target": 0.9},
        "actual": 1.0,
        "artifact": artifact,
        "value_path": "metrics.copy_success_rate",
    }
    base.update(overrides)
    return base


def test_valid_contract_passes(tmp_path):
    artifact = _artifact(tmp_path, {"metrics": {"copy_success_rate": 1.0}})
    ok, reason = outcome_gate(False, [], outcome_contract=_contract(artifact))
    assert ok is True and reason == ""


def test_missing_contract_fails_even_with_business_delta_and_report_name(tmp_path):
    ok, reason = outcome_gate(True, [str(tmp_path / "comparison_report.json")])
    assert ok is False and "outcome_contract" in reason


def test_missing_fields_fail(tmp_path):
    artifact = _artifact(tmp_path, {"metrics": {"copy_success_rate": 1.0}})
    contract = _contract(artifact)
    contract.pop("criterion")
    ok, reason = outcome_gate(True, [], outcome_contract=contract)
    assert ok is False and "criterion" in reason


def test_artifact_hash_mismatch_fails(tmp_path):
    artifact = _artifact(tmp_path, {"metrics": {"copy_success_rate": 1.0}})
    artifact["sha256"] = "0" * 64
    ok, reason = outcome_gate(True, [], outcome_contract=_contract(artifact))
    assert ok is False and "sha256" in reason


def test_declared_actual_mismatch_fails(tmp_path):
    artifact = _artifact(tmp_path, {"metrics": {"copy_success_rate": 1.0}})
    ok, reason = outcome_gate(True, [], outcome_contract=_contract(artifact, actual=0.99))
    assert ok is False and "does not match" in reason


def test_criterion_failure_fails(tmp_path):
    artifact = _artifact(tmp_path, {"metrics": {"copy_success_rate": 0.4}})
    ok, reason = outcome_gate(True, [], outcome_contract=_contract(
        artifact, actual=0.4, predicted=0.9))
    assert ok is False and "does not satisfy" in reason


def test_direction_and_range_are_checked(tmp_path):
    artifact = _artifact(tmp_path, {"metrics": {"copy_success_rate": 0.95}})
    ok, reason = outcome_gate(True, [], outcome_contract=_contract(
        artifact, actual=0.95, baseline=0.8, direction="increase",
        criterion={"op": "in_range", "min": 0.9, "max": 1.0}))
    assert ok is True
    bad = _contract(artifact, actual=0.95, baseline=0.98, direction="increase",
                    criterion={"op": "in_range", "min": 0.9, "max": 1.0})
    ok2, reason2 = outcome_gate(True, [], outcome_contract=bad)
    assert ok2 is False and "increase" in reason2


def test_wrapper_reads_contract_from_comparison(tmp_path):
    artifact = _artifact(tmp_path, {"actual": 1.0})
    contract = _contract(artifact, value_path="actual")
    ok, _ = outcome_gate_for({"outcome_contract": contract}, True, [])
    assert ok is True
