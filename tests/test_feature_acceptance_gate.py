"""User-visible features require frozen behavior checks, not just builds."""
from __future__ import annotations

import json

from partner.evolution.feature_acceptance import (
    evaluate_feature_acceptance,
    feature_acceptance_contract,
)


def _plan(name="test_feature_copy_code"):
    return {"feature_acceptance": {
        "test_code": "it('copies code', () => {})",
        "test_file": "src/test/feature_acceptance.test.tsx",
        "checks": [{"id": "copy_code", "description": "copy code button",
                    "test_name": name}],
    }}


def _cases(*, baseline_failed, candidate_failed):
    return (
        {"cases": [{"name": "test_feature_copy_code", "failed": baseline_failed}]},
        {"cases": [{"name": "test_feature_copy_code", "failed": candidate_failed}]},
    )


def test_only_build_and_existing_tests_do_not_verify_feature():
    before = {"cases": [{"name": "test_frontend_build", "failed": False}]}
    after = {"cases": [{"name": "test_frontend_build", "failed": False}]}
    result = evaluate_feature_acceptance({}, {}, before, after)
    assert result["verified"] is False
    assert "no executable behavior acceptance" in result["reason"]


def test_prompt_text_only_change_fails_behavior_gate():
    # Baseline already satisfies the behavior check; no baseline-fail -> no verify.
    before, after = _cases(baseline_failed=False, candidate_failed=False)
    result = evaluate_feature_acceptance(_plan(), {}, before, after)
    assert result["verified"] is False
    assert result["checks"][0]["baseline_failed"] is False


def test_real_interaction_change_passes_behavior_gate():
    before, after = _cases(baseline_failed=True, candidate_failed=False)
    result = evaluate_feature_acceptance(_plan(), {}, before, after)
    assert result["verified"] is True
    assert result["checks"][0]["status"] == "met"


def test_candidate_failure_or_missing_case_fails_gate():
    before, after = _cases(baseline_failed=True, candidate_failed=True)
    assert evaluate_feature_acceptance(_plan(), {}, before, after)["verified"] is False
    after = {"cases": []}
    result = evaluate_feature_acceptance(_plan(), {}, before, after)
    assert result["verified"] is False and result["checks"][0]["candidate_ran"] is False


def test_contract_requires_test_code_and_checks():
    assert feature_acceptance_contract({}) is None
    contract = feature_acceptance_contract({"feature_acceptance": {
        "test_code": "it('x', () => {})",
        "checks": [{"id": "copy_code", "description": "copy code"}]}})
    assert contract["checks"][0]["test_name"] == "test_feature_copy_code"


def test_contract_parses_vitest_titles_in_order():
    contract = feature_acceptance_contract({"feature_acceptance": {
        "test_code": "it('shows current round model in .work-model', () => {});\n"
                     "it('does not render empty model chip', () => {});",
        "checks": [
            {"id": "shows_model", "description": "真实渲染 WorkBubble 后显示模型"},
            {"id": "no_empty", "description": "无模型时不渲染空标签"},
        ],
    }})
    assert contract["checks"][0]["test_title"] == "shows current round model in .work-model"
    assert contract["checks"][1]["test_title"] == "does not render empty model chip"
    assert contract["checks"][0]["test_name"] == "test_feature_shows_model"


def test_contract_without_matching_it_titles_is_rejected():
    assert feature_acceptance_contract({"feature_acceptance": {
        "test_code": "describe('x', () => { expect(1).toBe(1) })",
        "checks": [{"id": "shows_model", "description": "显示模型"}],
    }}) is None


def test_design_allows_frontend_verification_source():
    from partner.events.improvement.autonomous_evolution import parse_design

    raw = {
        "no_change": False,
        "target_files": ["partner/web/frontend_src/src/components/WorkBubble.tsx"],
        "verification_files": ["partner/web/frontend_src/src/test/WorkBubble.test.tsx"],
        "expectations": [{"description": "显示模型名", "kind": "repair",
                          "test_name": "test_feature_model"}],
        "feature_acceptance": {
            "test_code": "it('shows model', () => {})",
            "checks": [{"id": "model", "description": "显示模型", "test_title": "shows model"}],
        },
    }
    value = parse_design(json.dumps(raw))
    assert value["verification_files"] == raw["verification_files"]


def test_check_id_with_hyphens_produces_valid_python_test_name():
    contract = feature_acceptance_contract({"feature_acceptance": {
        "test_code": "it('shows model', () => {})",
        "checks": [{"id": "work-model-shows-current", "description": "显示模型"}],
    }})
    assert contract["checks"][0]["test_name"] == "test_feature_work_model_shows_current"
    compile("def " + contract["checks"][0]["test_name"] + "():\n    pass\n", "<test>", "exec")
