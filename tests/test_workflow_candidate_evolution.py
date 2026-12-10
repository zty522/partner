"""Regression (2026-12-10): workflow documents as self-evolution candidates.

A data-driven workflow is the safest orchestration surface self-evolution can
produce: it is validated and compiled into a TaskGraph deterministically, its
validation receipts are execution evidence, and the existing promotion gates
(consistency, execution contract, outcome) still apply.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from partner.events.improvement.self_evolution import (
    _compare_workflow_candidate,
    _isolate_workflow_candidate,
    _register_isolated_candidate,
    _validate_workflow_candidate,
    candidate_isolate,
    matched_compare,
    promotion_decide,
)
from partner.governance.candidate_execution import load_candidate


def _workflow(name: str = "candidate_smoke") -> dict:
    return {
        "api_version": 1,
        "name": name,
        "description": "candidate orchestration",
        "steps": [
            {"id": "inspect", "kind": "subagent", "prompt": "inspect"},
            {"id": "summary", "kind": "agent_turn", "prompt": "summarise",
             "depends_on": ["inspect"]},
        ],
    }


def _ctx(tmp_path: Path, job_id: str = "job_wf") -> SimpleNamespace:
    return SimpleNamespace(workspace=str(tmp_path), job_id=job_id,
                           flow_id="flow_wf", request="r")


def test_validate_workflow_candidate_ok_and_invalid():
    ok = _validate_workflow_candidate(_workflow())
    assert ok["ok"] is True
    assert ok["steps"] == 2
    assert ok["graph_tasks"] == 2

    invalid = _workflow()
    invalid["steps"].append({"id": "bad", "kind": "flow", "prompt": "x"})
    result = _validate_workflow_candidate(invalid)
    assert result["ok"] is False
    assert result["problems"]
    assert _validate_workflow_candidate({"name": "x", "steps": []})["ok"] is False


def test_candidate_isolate_validates_and_registers_workflow_candidate(tmp_path):
    workspace = tmp_path
    candidate = {
        "candidate_id": "cand_wf_1",
        "artifact_type": "workflow",
        "workflow_document": _workflow(),
        "target_files": ["workflows/candidate_smoke.json"],
        "causal_hypothesis": "the orchestration can be reused",
        "success_criteria": ["workflow validates"],
        "change": "add workflow",
    }
    params = {
        "intent_contract": {"allowed_instances": ["01"],
                            "evidence_refs": ["job_failed: boom"]},
        "flow_outputs": {
            "observe": {"issue": {"issue_id": "issue_wf"}},
            "candidate": {"semantic_output": dict(candidate)},
            "critic": {"semantic_output": {"accepted": True}},
        },
    }
    value = candidate_isolate(_ctx(workspace), params)
    assert value.get("candidate_registration_error") is None, value.get("candidate_registration_error")
    assert value["workflow_validation"]["ok"] is True
    assert value["isolation"]["kind"] == "workflow"
    registered = load_candidate(str(workspace), "cand_wf_1")
    assert registered is not None
    assert registered["artifact_type"] == "workflow"
    contract = registered["execution_contract"]
    assert contract["kind"] == "workflow"
    assert contract["workflow_experiment"] == value["isolation"]["experiment_id"]


def test_isolate_rejects_invalid_workflow_without_registration(tmp_path):
    candidate = {
        "candidate_id": "cand_wf_bad",
        "artifact_type": "workflow",
        "workflow_document": {"name": "bad", "steps": [{"id": "x", "kind": "flow"}]},
        "target_files": ["workflows/bad.json"],
        "causal_hypothesis": "h",
        "success_criteria": ["bad"],
    }
    params = {
        "intent_contract": {"allowed_instances": ["01"]},
        "flow_outputs": {
            "observe": {"issue": {"issue_id": "issue_wf"}},
            "candidate": {"semantic_output": dict(candidate)},
            "critic": {"semantic_output": {"accepted": True}},
        },
    }
    value = candidate_isolate(_ctx(tmp_path), params)
    assert value["workflow_validation"]["ok"] is False
    assert "isolation" not in value
    assert load_candidate(str(tmp_path), "cand_wf_bad") is None


def test_matched_compare_workflow_candidate_promotes(tmp_path):
    isolation = _isolate_workflow_candidate(_ctx(tmp_path), {"workflow_document": _workflow()},
                                            _validate_workflow_candidate(_workflow()))
    params = {
        "flow_outputs": {
            "isolate": {"workflow_validation": _validate_workflow_candidate(_workflow()),
                        "isolation": isolation},
        }
    }
    out = matched_compare(_ctx(tmp_path), params)
    comparison = out["semantic_output"]
    assert comparison["decision"] == "promoted"
    assert comparison["improved"] is True
    assert comparison["regression_passed"] is True
    assert comparison["evidence_refs"]


def test_promotion_of_workflow_candidate_with_outcome(tmp_path):
    isolation = _isolate_workflow_candidate(_ctx(tmp_path), {"workflow_document": _workflow()},
                                            _validate_workflow_candidate(_workflow()))
    validation = isolation["validation"]
    from partner.governance.evolution_loop import start_experiment

    experiment = start_experiment(str(tmp_path), {
        "issue_id": "issue_wf", "hypothesis": "h", "intervention": "workflow",
        "baseline": {}, "success_criteria": ["valid"], "project_id": "agent_self_evolution",
    })["experiment"]["experiment_id"]
    _register_isolated_candidate(
        _ctx(tmp_path), {"intent_contract": {"business_delta": True,
                                             "allowed_instances": ["01"]},
                         "project_id": "agent_self_evolution"},
        {"candidate_id": "cand_wf_promote", "artifact_type": "workflow",
         "workflow_document": _workflow(), "target_files": ["workflows/candidate_smoke.json"],
         "success_criteria": ["valid"], "change": "add workflow", "rollback": "discard"},
        {"isolation": isolation, "experiment": {"experiment_id": experiment}},
    )
    outcome = tmp_path / "state" / "outcomes" / "执行结果_workflow.md"
    outcome.parent.mkdir(parents=True, exist_ok=True)
    outcome.write_text("# workflow outcome\n", encoding="utf-8")
    comparison = {
        "decision": "promoted", "improved": True, "regression_passed": True,
        "criteria_results": {"matched_tests": True, "target_defect_fixed": True,
                             "no_new_regression": True},
        "breakdown": {"workflow": validation, "baseline_problems": []},
        "metrics_before": {"candidate_workflow_valid": 0},
        "metrics_after": {"candidate_workflow_valid": 1},
        "evidence_refs": [str(tmp_path / "state" / "event_runtime" / "isolated"
                              / isolation["experiment_id"] / "manifest.json")],
        "outcome_evidence": [str(outcome)],
    }
    # make the evidence ref real
    (Path(comparison["evidence_refs"][0])).parent.mkdir(parents=True, exist_ok=True)
    Path(comparison["evidence_refs"][0]).write_text("{}", encoding="utf-8")
    params = {
        "project_id": "agent_self_evolution",
        "intent_contract": {"business_delta": True,
                            "outcome_evidence": [str(outcome)],
                            "allowed_instances": ["01"]},
        "flow_outputs": {
            "candidate": {"semantic_output": {"candidate_id": "cand_wf_promote"}},
            "isolate": {"experiment": {"experiment_id": experiment}},
            "compare": {"semantic_output": comparison},
        },
    }
    value = promotion_decide(_ctx(tmp_path), params)
    assert value["status"] == "promoted", value.get("decision", {}).get("reason")
    criteria = value["decision"]["criteria_results"]
    assert criteria["execution_evidence"]["kind"] == "isolated_workflow"
    assert criteria["outcome_based"]["ok"] is True
    updated = load_candidate(str(tmp_path), "cand_wf_promote")
    assert updated["status"] == "promoted"
