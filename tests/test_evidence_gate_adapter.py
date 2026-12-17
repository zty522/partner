"""Evidence-gate adapter boundary tests (empty slot in this version) + partner helpers.

The external evidence-gate adapter is intentionally not wired in this version:
these tests prove the slot fails closed, that no external package or path is
touched, and that the partner-side contract/ledger helpers keep working.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from partner.evolution import evidence_gate_adapter as adapter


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


# ---------------------------------------------------------------------------
# empty adapter slot
# ---------------------------------------------------------------------------


def test_empty_slot_is_unavailable_and_fails_closed():
    assert adapter.gate_available() is False
    assert adapter.gate_source()["available"] is False
    assert adapter.gate_source()["reason"] == adapter.UNAVAILABLE_PREFIX
    assert adapter.gate_source()["root"] == ""
    assert adapter.gate_source()["source"] == ""

    out = adapter.evaluate_verdict(_contract(), _arms(0, 4, 4))
    assert out["verdict"] == "inconclusive"
    assert out["reason"] == adapter.UNAVAILABLE_PREFIX
    assert out["effect"] == {}
    assert out["dirty_arm"] is False and out["dirty_arms"] == {}
    assert out["checks"] == {}

    assert adapter.dirty_arm_details(_contract(), _arms(0, 4, 4)) == {}
    with pytest.raises(RuntimeError, match="evidence gate adapter unavailable"):
        adapter.validate_contract(_contract())


def test_adapter_module_contains_no_external_imports_or_paths():
    source = Path(adapter.__file__).read_text(encoding="utf-8")
    assert "import cf" not in source
    assert "from cf" not in source
    assert "os.environ" not in source
    assert "subprocess" not in source
    assert "importlib" not in source
    assert "Path.home" not in source


def test_run_contract_refuses_to_start_without_adapter(tmp_path):
    from partner.evolution import evidence_gate_experiment as exp

    contract = adapter.build_intervention_contract(
        _design(), [{"test_name": "test_a"}], tests={
            "test_code": "def test_a():\n    assert True\n",
            "reproducer_names": ["test_a"], "expectations": [{"test_name": "test_a"}]})
    with pytest.raises(RuntimeError, match="evidence gate adapter unavailable"):
        exp.run_contract(tmp_path, contract, claim_patch="x", rival_patch="y",
                         trace_tests=["benchmark/t.py::test_a"],
                         regression_tests=["benchmark/t.py::test_b"], out_dir=tmp_path)


# ---------------------------------------------------------------------------
# partner-side helpers (no verdict rules)
# ---------------------------------------------------------------------------


def test_build_contract_freezes_rival_scope_and_replay():
    contract = adapter.build_intervention_contract(_design(), [{"test_name": "test_a"}, {"test_name": "test_b"}])
    assert contract["claim"]["arm"] == "A"
    assert contract["rival"]["arm"] == "B"
    assert contract["metric"] == {"name": "failure_rate", "direction": "lower_is_better", "unit": "ratio"}
    assert contract["replay"]["epsilon"] == 0.05
    assert contract["replay"]["min_effect"] == 0.05
    assert contract["replay"]["n"] == 2
    assert contract["arms"]["B"]["scope"] == ["partner/web/frontend_src/src/pages/Chat.tsx"]
    assert "partner/web/frontend_src/src/pages/Chat.tsx" in contract["change_scope"]
    assert "verdict" not in contract


def test_validate_contract_is_unavailable_even_for_a_good_contract():
    contract = adapter.build_intervention_contract(_design(), [{"test_name": "test_a"}])
    with pytest.raises(RuntimeError, match=adapter.UNAVAILABLE_PREFIX):
        adapter.validate_contract(contract)


def test_receipt_mapping_treats_pytest_exit_1_as_measured_failure():
    receipt = {"executed": True, "exit_code": 1, "cases": [
        {"name": "a", "failed": True}, {"name": "b", "failed": False}, {"name": "c", "failed": False}],
        "started_at": 10.0, "finished_at": 12.5}
    arm = adapter.arm_result_from_receipt(receipt, "C", "failure_rate")
    assert arm["executed"] is True and arm["exit_code"] == 0
    assert arm["pytest_exit_code"] == 1
    assert arm["tests_total"] == 3 and arm["tests_passed"] == 2
    assert arm["metrics"]["failure_rate"] == pytest.approx(1 / 3)
    assert arm["duration_seconds"] == 2.5


def test_counterfactual_label_written_to_existing_ledger_and_negative_knowledge(tmp_path):
    from partner.evolution.ledger import read_events, verify_chain

    label = adapter.record_counterfactual(tmp_path, _contract(), _arms(4, 4, 4),
                                           verdict={"verdict": "refuted"})
    assert label["verdict"] == "refuted"
    events = read_events(tmp_path, event_type_prefix="evolution.counterfactual")
    assert len(events) == 1 and events[0]["payload"]["claim_id"] == "claim"
    assert events[0]["actor"] == "evidence-gate"
    assert verify_chain(tmp_path)["ok"] is True
    rows = [json.loads(line) for line in (tmp_path / "state/evolution/negative_knowledge.jsonl").read_text().splitlines()]
    assert rows and rows[-1]["verdict"] == "refuted" and rows[-1]["kind"] == "counterfactual"


def test_default_verdict_without_adapter_is_inconclusive_and_recorded(tmp_path):
    label = adapter.record_counterfactual(tmp_path, _contract(), _arms(0, 4, 4))
    assert label["verdict"] == "inconclusive"
    assert label["reason"] == adapter.UNAVAILABLE_PREFIX
    rows = [json.loads(line) for line in (tmp_path / "state/evolution/negative_knowledge.jsonl").read_text().splitlines()]
    assert rows and rows[-1]["verdict"] == "inconclusive" and rows[-1]["negative"] is True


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
