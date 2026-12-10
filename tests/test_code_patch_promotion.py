"""Regression (2026-12-10): isolated code-patch candidates are governable.

The lab used to reach compare=promoted but decision=inconclusive because the
candidate was never registered (and a code patch cannot declare an Event
execution contract).  These tests pin the new path: registration with the
isolation experiment as execution evidence, plus operator-supplied business
delta / outcome artifacts for the C3 outcome gate.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from partner.events.improvement.self_evolution import (
    _register_code_patch_candidate,
    candidate_isolate,
    promotion_decide,
)
from partner.governance.candidate_execution import load_candidate
from partner.governance.evolution_loop import start_experiment


def _ctx(tmp_path: Path, job_id: str = "job_lab") -> SimpleNamespace:
    return SimpleNamespace(workspace=str(tmp_path), job_id=job_id,
                           flow_id="flow_lab", request="r")


def _experiment(tmp_path: Path) -> str:
    result = start_experiment(str(tmp_path), {
        "issue_id": "issue_1", "hypothesis": "h", "intervention": "patch",
        "baseline": {}, "success_criteria": ["reproducer passes"],
        "project_id": "agent_self_evolution", "tests": ["benchmark/t.py::test_x"],
    })
    return str(result["experiment"]["experiment_id"])


def test_candidate_isolate_registers_code_patch_candidate(tmp_path, monkeypatch):
    workspace = tmp_path

    def fake_isolate(_workspace, _candidate):
        return {"directory": str(workspace / "isolated"),
                "experiment_id": "experiment_iso_1",
                "manifest_sha256": "abc123", "tests": ["benchmark/t.py::test_x"]}

    import partner.runtime.matched_execution as matched

    monkeypatch.setattr(matched, "isolate", fake_isolate)
    candidate = {
        "candidate_id": "cand_iso_1",
        "unified_diff": "--- a/partner/x.py\n+++ b/partner/x.py\n",
        "target_files": ["partner/x.py"],
        "reproducer_tests": ["benchmark/t.py::test_x"],
        "regression_tests": ["tests/test_ok.py"],
        "success_criteria": ["reproducer passes"],
        "change": "fix x",
        "causal_hypothesis": "x is wrong because y",
    }
    params = {
        "intent_contract": {"target_files": ["partner/x.py"],
                            "evidence_refs": ["job_failed: boom"],
                            "allowed_instances": ["01"]},
        "flow_outputs": {
            "observe": {"issue": {"issue_id": "issue_1"}},
            "candidate": {"semantic_output": dict(candidate)},
            "critic": {"semantic_output": {"accepted": True}},
        },
    }
    value = candidate_isolate(_ctx(workspace), params)
    assert value.get("candidate_registration_error") is None, value.get("candidate_registration_error")
    registered = load_candidate(str(workspace), "cand_iso_1")
    assert registered is not None
    assert registered["artifact_type"] == "code_patch"
    contract = registered["execution_contract"]
    assert contract["isolation_experiment"] == "experiment_iso_1"
    assert contract["manifest_sha256"] == "abc123"
    assert registered["execution_ready"] is False  # no Event contract
    assert registered["status"] == "candidate"
    assert registered["experiment_id"].startswith("experiment_")


def _promotable_params(tmp_path: Path, *, business_delta: bool):
    experiment_id = _experiment(tmp_path)
    candidate_id = "cand_promote_1"
    _register_code_patch_candidate(
        _ctx(tmp_path), {"intent_contract": {"business_delta": business_delta},
                         "project_id": "agent_self_evolution"},
        {"candidate_id": candidate_id, "target_files": ["partner/x.py"],
         "reproducer_tests": ["benchmark/t.py::test_x"],
         "regression_tests": ["tests/test_ok.py"],
         "success_criteria": ["reproducer passes"], "change": "fix x",
         "rollback": "revert"},
        {"isolation": {"experiment_id": experiment_id, "manifest_sha256": "abc123"},
         "experiment": {"experiment_id": experiment_id}},
    )
    receipts = tmp_path / "state" / "event_runtime" / "isolated" / experiment_id
    receipts.mkdir(parents=True, exist_ok=True)
    baseline = receipts / "baseline_receipt.json"
    candidate = receipts / "candidate_receipt.json"
    baseline.write_text("{}", encoding="utf-8")
    candidate.write_text("{}", encoding="utf-8")
    outcome = tmp_path / "state" / "outcomes" / "执行结果.md"
    outcome.parent.mkdir(parents=True, exist_ok=True)
    outcome.write_text("# outcome\n", encoding="utf-8")
    comparison = {
        "decision": "promoted",
        "improved": True,
        "regression_passed": True,
        "criteria_results": {"matched_tests": True, "target_defect_fixed": True,
                             "no_new_regression": True},
        "evidence_refs": [str(baseline), str(candidate)],
        "outcome_evidence": [str(outcome)],
    }
    params = {
        "project_id": "agent_self_evolution",
        "intent_contract": {"business_delta": business_delta,
                            "outcome_evidence": [str(outcome)],
                            "allowed_instances": ["01"]},
        "flow_outputs": {
            "candidate": {"semantic_output": {"candidate_id": candidate_id}},
            "isolate": {"experiment": {"experiment_id": experiment_id}},
            "compare": {"semantic_output": comparison},
        },
        "metrics_before": {"pass_rate": 0.0},
        "metrics_after": {"pass_rate": 1.0},
    }
    return params


def test_code_patch_with_outcome_evidence_promotes(tmp_path):
    params = _promotable_params(tmp_path, business_delta=True)
    value = promotion_decide(_ctx(tmp_path), params)
    assert value["production_effective"] is False
    assert value["status"] == "promoted", (value.get("status"), value.get("reason"))
    criteria = value["decision"]["criteria_results"]
    assert criteria["execution_evidence"]["kind"] == "isolated_code_patch"
    assert criteria["outcome_based"]["ok"] is True
    assert value["candidate_promotion"]["status"] == "promoted"
    updated = load_candidate(str(tmp_path), "cand_promote_1")
    assert updated["status"] == "promoted"
    assert updated["promotion_decision_id"]


def test_code_patch_without_business_delta_stays_inconclusive(tmp_path):
    params = _promotable_params(tmp_path, business_delta=False)
    value = promotion_decide(_ctx(tmp_path), params)
    assert value["status"] == "inconclusive", value.get("reason")
    criteria = value["decision"]["criteria_results"]
    assert criteria["outcome_based"]["ok"] is False
    assert "business_delta" in criteria["outcome_based"]["reason"] or \
        "outcome" in criteria["outcome_based"]["reason"]
