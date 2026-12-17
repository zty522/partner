"""Host-side evidence-gate integration tests (T3/T4/T5)."""
from __future__ import annotations

import json

import pytest


def test_evidence_gate_contract_accepts_counterfactual_field():
    from partner.events.evidence_gate import contract_from_experiment

    payload = {"experiment_id": "exp-1", "project_id": "agent_self_evolution", "decision": "promoted",
               "candidate_id": "cand-1", "baseline": {"metrics": {"failure_rate": 0.2}},
               "candidate_metrics": {"failure_rate": 0.0},
               "counterfactual": {"contract_id": "claim-1", "verdict": "supported",
                                  "arm_refs": ["c:/a.json"], "effect": {"improvement_A": 0.2}}}
    contract = contract_from_experiment("/tmp/ws", payload)
    assert contract["counterfactual"]["verdict"] == "supported"
    assert contract["counterfactual"]["contract_id"] == "claim-1"


def _promotion_workspace(tmp_path):
    ws = tmp_path / "ws"
    (ws / "share/mind/governance/experiments").mkdir(parents=True)
    (ws / "share/mind/governance/experiments/exp-1.json").write_text(json.dumps({
        "experiment_id": "exp-1", "project_id": "agent_self_evolution",
        "hypothesis": "h", "intervention": "i", "success_criteria": ["a"], "tests": [],
    }), encoding="utf-8")
    (ws / "share/mind/governance/promotion_decisions.jsonl").write_text(json.dumps({
        "experiment_id": "exp-1", "candidate_id": "cand-1", "decision": "promoted",
        "metrics_before": {"failure_rate": 0.2}, "metrics_after": {"failure_rate": 0.0},
        "review": {"reviewer_source": {"kind": "independent", "provider": "test", "model": "m"}},
    }) + "\n", encoding="utf-8")
    evidence = ws / "evidence.md"
    evidence.write_text("real evidence", encoding="utf-8")
    (ws / "config").mkdir()
    (ws / "config/evidence_gate.json").write_text(json.dumps({"enabled": True, "mode": "record_only"}), encoding="utf-8")
    return ws, evidence


def test_real_promotion_caller_records_evidence_gate_without_changing_status(tmp_path):
    from partner.events.improvement.self_evolution import apply_evidence_gate_to_promotion

    ws, evidence = _promotion_workspace(tmp_path)
    value = {"ok": True, "status": "promoted", "decision": {"experiment_id": "exp-1"}}
    comparison = {"decision": "promoted", "counterfactual": {
        "contract_id": "claim-1", "verdict": "supported", "arm_refs": ["c:/a.json"],
        "effect": {"improvement_A": 0.2}}}
    new_value, info = apply_evidence_gate_to_promotion(
        ws, params={"candidate_id": "cand-1", "project_id": "agent_self_evolution"},
        comparison=comparison, value=value, evidence_paths=[str(evidence)],
        metrics_before={"failure_rate": 0.2}, metrics_after={"failure_rate": 0.0},
        requested="promoted",
    )
    assert info["mode"] == "record_only"
    assert info["blocked"] is False
    assert new_value["status"] == "promoted"
    assert new_value["evidence_gate"]["contract_id"] == "experiment-exp-1"
    assert new_value["evidence_gate"]["counterfactual"]["contract_id"] == "claim-1"
    assert (ws / "state/evidence_gate/events.jsonl").is_file()
    assert (ws / "state/evidence_gate/ledger.jsonl").is_file()


def test_real_promotion_caller_enforce_can_only_downgrade(tmp_path):
    from partner.events.improvement.self_evolution import apply_evidence_gate_to_promotion

    ws, evidence = _promotion_workspace(tmp_path)
    (ws / "config/evidence_gate.json").write_text(json.dumps({"enabled": True, "mode": "enforce"}), encoding="utf-8")
    value = {"ok": True, "status": "promoted", "decision": {"experiment_id": "exp-1"}}
    new_value, info = apply_evidence_gate_to_promotion(
        ws, params={"candidate_id": "cand-1", "project_id": "agent_self_evolution"},
        comparison={"decision": "promoted"}, value=value, evidence_paths=[str(evidence)],
        metrics_before={}, metrics_after={}, requested="promoted",
    )
    assert info["mode"] == "enforce"
    assert info["blocked"] is True
    assert new_value["status"] in {"rejected", "inconclusive"}
    assert new_value["production_effective"] is False
    assert "evidence_gate" in new_value["reason"]


def test_evidence_gate_disabled_is_a_noop(tmp_path):
    from partner.events.improvement.self_evolution import apply_evidence_gate_to_promotion

    ws, evidence = _promotion_workspace(tmp_path)
    (ws / "config/evidence_gate.json").write_text(json.dumps({"enabled": False, "mode": "enforce"}), encoding="utf-8")
    value = {"ok": True, "status": "promoted", "decision": {"experiment_id": "exp-1"}}
    new_value, info = apply_evidence_gate_to_promotion(
        ws, params={"candidate_id": "cand-1"}, comparison={"decision": "promoted"},
        value=value, evidence_paths=[str(evidence)], metrics_before={}, metrics_after={}, requested="promoted",
    )
    assert info == {"skipped": "disabled"}
    assert new_value is value
