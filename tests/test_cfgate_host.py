"""Host-side cf-gate integration tests (T3/T4/T5)."""
from __future__ import annotations

import json

import pytest

from partner.evolution import cfgate_adapter as cf


pytestmark = pytest.mark.skipif(not cf.cf_available(), reason="independent cf-gate package not installed")


def _design():
    return {
        "issue": {"id": "issue-ui-model"},
        "causal_hypothesis": "status bar lacks current model name",
        "change_design": "render current model in WorkBubble .work-model",
        "target_files": ["partner/web/frontend_src/src/components/WorkBubble.tsx"],
        "rival": {
            "name": "prop-not-passed", "arm": "B",
            "hypothesis": "the model prop is not passed; only rendering cannot fix it",
            "expected_direction": "lower",
            "scope": ["partner/web/frontend_src/src/pages/Chat.tsx"],
        },
    }


def test_build_contract_freezes_rival_scope_and_replay():
    contract = cf.build_intervention_contract(_design(), [{"test_name": "test_a"}, {"test_name": "test_b"}])
    assert contract["claim"]["arm"] == "A"
    assert contract["rival"]["arm"] == "B"
    assert contract["metric"] == {"name": "failure_rate", "direction": "lower_is_better", "unit": "ratio"}
    assert contract["replay"]["epsilon"] == 0.05
    assert contract["replay"]["min_effect"] == 0.05
    assert contract["replay"]["n"] == 2
    assert contract["arms"]["B"]["scope"] == ["partner/web/frontend_src/src/pages/Chat.tsx"]
    assert "partner/web/frontend_src/src/pages/Chat.tsx" in contract["change_scope"]
    assert "verdict" not in contract


def _arms(a_fail, b_fail, c_fail, n=20):
    def arm(name, fails, changed):
        return {"executed": True, "exit_code": 0, "tests_total": n, "tests_passed": n - fails,
                "samples": n, "metrics": {"failure_rate": fails / n}, "changed_files": changed}
    return {"A": arm("A", a_fail, ["partner/web/turn.py"]),
            "B": arm("B", b_fail, ["partner/web/turn.py"]),
            "C": arm("C", c_fail, [])}


def _contract():
    return {
        "claim_id": "claim",
        "metric": {"name": "failure_rate", "direction": "lower_is_better"},
        "claim": {"arm": "A"}, "rival": {"arm": "B"},
        "arms": {"A": {}, "B": {}, "C": {}},
        "replay": {"epsilon": 0.05, "min_effect": 0.05, "n": 20},
        "change_scope": ["partner/web/turn.py"],
    }


def test_verdict_supported_refuted_confounded_inconclusive():
    assert cf.evaluate_verdict(_contract(), _arms(0, 4, 4))["verdict"] == "supported"
    assert cf.evaluate_verdict(_contract(), _arms(4, 4, 4))["verdict"] == "refuted"
    assert cf.evaluate_verdict(_contract(), _arms(0, 0, 4))["verdict"] == "confounded"
    bad = _arms(0, 0, 4)
    bad["B"] = {"executed": False, "exit_code": None, "tests_total": 0, "tests_passed": 0}
    assert cf.evaluate_verdict(_contract(), bad)["verdict"] == "inconclusive"
    assert cf.evaluate_verdict(_contract(), _arms(0, 4, 4, n=5))["verdict"] == "inconclusive"
    dirty = _arms(0, 4, 4)
    dirty["A"]["changed_files"] = ["partner/other.py"]
    out = cf.evaluate_verdict(_contract(), dirty)
    assert out["verdict"] == "inconclusive" and out["dirty_arm"] is True


def test_receipt_mapping_treats_pytest_exit_1_as_measured_failure():
    receipt = {"executed": True, "exit_code": 1, "cases": [
        {"name": "a", "failed": True}, {"name": "b", "failed": False}, {"name": "c", "failed": False}],
        "started_at": 10.0, "finished_at": 12.5}
    arm = cf.arm_result_from_receipt(receipt, "C", "failure_rate")
    assert arm["executed"] is True and arm["exit_code"] == 0
    assert arm["pytest_exit_code"] == 1
    assert arm["tests_total"] == 3 and arm["tests_passed"] == 2
    assert arm["metrics"]["failure_rate"] == pytest.approx(1 / 3)
    assert arm["duration_seconds"] == 2.5


def test_counterfactual_label_written_to_existing_ledger_and_negative_knowledge(tmp_path):
    from partner.evolution.ledger import read_events, verify_chain

    label = cf.record_counterfactual(tmp_path, _contract(), _arms(4, 4, 4))
    assert label["verdict"] == "refuted"
    events = read_events(tmp_path, event_type_prefix="evolution.counterfactual")
    assert len(events) == 1 and events[0]["payload"]["claim_id"] == "claim"
    assert verify_chain(tmp_path)["ok"] is True
    rows = [json.loads(line) for line in (tmp_path / "state/evolution/negative_knowledge.jsonl").read_text().splitlines()]
    assert rows and rows[-1]["verdict"] == "refuted" and rows[-1]["kind"] == "counterfactual"


def test_design_accepts_rival_and_rejects_invalid_rival():
    from partner.events.improvement.autonomous_evolution import parse_design

    raw = {
        "no_change": False,
        "target_files": ["partner/web/frontend_src/src/components/WorkBubble.tsx"],
        "verification_files": [],
        "expectations": [{"description": "显示模型", "kind": "repair", "test_name": "test_x"}],
        "rival": {"name": "r", "arm": "B", "hypothesis": "prop missing", "expected_direction": "lower"},
    }
    assert parse_design(json.dumps(raw))["rival"]["hypothesis"] == "prop missing"
    bad = dict(raw, rival={"name": "r", "arm": "A", "hypothesis": "x"})
    with pytest.raises(ValueError):
        parse_design(json.dumps(bad))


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
    import json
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


def test_run_contract_rejects_contract_cf_gate_rejects(tmp_path):
    from partner.evolution import cfgate_experiment as exp

    contract = cf.build_intervention_contract(_design(), [{"test_name": "test_a"}], tests={
        "test_code": "def test_a():\n    assert True\n",
        "reproducer_names": ["test_a"], "expectations": [{"test_name": "test_a"}]})
    contract["replay"]["epsilon"] = 0.2
    contract["replay"]["min_effect"] = 0.05
    with pytest.raises(ValueError, match="epsilon"):
        exp.run_contract(tmp_path, contract, claim_patch="x", rival_patch="y",
                         trace_tests=["benchmark/t.py::test_a"],
                         regression_tests=["benchmark/t.py::test_b"], out_dir=tmp_path)


def test_validate_contract_accepts_rival_scope_from_design():
    contract = cf.build_intervention_contract(_design(), [{"test_name": "test_a"}, {"test_name": "test_b"}])
    assert cf.validate_contract(contract)["rival"]["scope"] == [
        "partner/web/frontend_src/src/pages/Chat.tsx"]
