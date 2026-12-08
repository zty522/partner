import json
from pathlib import Path

from partner.governance.portfolio_improvement import (
    assess_sprint27,
    effective_trajectories,
    option_health,
)
from partner.governance.real_action_contract import assess
from partner.governance.manual_runtime import _native_business_measurement


def _append(root: Path, row: dict) -> None:
    path = root / "share/mind/governance/experience_guided_policy/trajectories.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")


def test_effective_projection_uses_latest_append_only_revision(tmp_path):
    base = {"trajectory_id": "t1", "project_id": "molecular_generation",
            "action": {"native_action_id": "a"},
            "outcome": {"business_progress": False}, "reward": -0.1}
    _append(tmp_path, base)
    _append(tmp_path, {**base, "revision": 2,
                       "outcome": {"business_progress": True}, "reward": 0.8})
    rows = effective_trajectories(tmp_path)
    assert len(rows) == 1
    assert rows[0]["reward"] == 0.8


def test_two_nonpositive_results_suppress_stagnant_arm(tmp_path):
    for index in range(2):
        _append(tmp_path, {
            "trajectory_id": f"t{index}", "project_id": "p",
            "action": {"native_action_id": "repeat"},
            "outcome": {"business_progress": False, "duplicate_outcome": True},
            "reward": -0.1,
        })
    health = option_health(tmp_path, "p", ["repeat", "new"])
    assert health["eligible_arm_ids"] == ["new"]
    assert health["suppressed_arm_ids"] == ["repeat"]


def test_all_stagnant_arms_keep_one_bounded_escape_hatch(tmp_path):
    for arm in ("a", "b"):
        for index in range(2):
            _append(tmp_path, {
                "trajectory_id": f"{arm}{index}", "project_id": "p",
                "action": {"native_action_id": arm},
                "outcome": {"business_progress": False}, "reward": -0.1,
            })
    health = option_health(tmp_path, "p", ["a", "b"])
    assert health["eligible_arm_ids"] == ["a"]
    assert health["fail_open_reason"].startswith("all_known_arms_stagnant")


def test_sprint27_does_not_confuse_activity_with_maturity(tmp_path):
    for project in (
        "xiaohongshu_operations", "molecular_generation", "molecular_dynamics_study",
        "literature_github_learning", "hermes_partner_explore",
    ):
        _append(tmp_path, {
            "trajectory_id": project, "project_id": project,
            "action": {"native_action_id": "busy"},
            "outcome": {"business_progress": False, "learning_progress": False,
                        "false_success": False, "artifacts": [f"/{project}.json"]},
            "reward": 0.0,
        })
    result = assess_sprint27(tmp_path)
    assert result["ok"] is False
    assert result["project_progress"]["ok"] is False
    assert result["external_active_learning"]["ok"] is False
    assert result["partner_self_evolution"]["ok"] is False


def test_active_learning_requires_matched_downstream_business_uplift(tmp_path):
    base = tmp_path / "share/mind/governance/experiment_observations/e1"
    base.mkdir(parents=True)
    common = {"experiment_id": "e1", "match_key": "m1",
              "adoption_candidate_id": "knowledge_candidate_1"}
    (base / "baseline.json").write_text(json.dumps({
        **common, "policy_arm": "baseline", "downstream_business_reward": 0.2,
    }), encoding="utf-8")
    (base / "candidate.json").write_text(json.dumps({
        **common, "policy_arm": "candidate", "downstream_business_reward": 0.8,
        "truth_audit": {"passed": True},
        "outcome": {"business_progress": True},
    }), encoding="utf-8")
    result = assess_sprint27(tmp_path)
    assert result["external_active_learning"]["checks"][
        "matched_downstream_business_uplift"] is True
    assert result["external_active_learning"]["verified_uplifts"][0]["delta"] == 0.6


def test_research_adoption_artifact_is_a_real_bounded_action(tmp_path):
    artifact = tmp_path / "instances/04/state/tasks/t/research_adoption_context.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text('{"production_effective":false}', encoding="utf-8")
    result = assess(
        workspace_root_path=tmp_path, project_id="literature_github_learning",
        findings=["Receipt、轨迹与两条直接来源进入有界上下文"],
        actions_executed=["research_adoption_context_shadow"],
        artifacts=[str(artifact)],
    )
    assert result["ok"] is True


def test_native_measurement_rejects_fact_check_when_no_source_was_reached(tmp_path):
    task = tmp_path / "state/tasks/t1"
    task.mkdir(parents=True)
    (task / "_step_native_project_action.result.json").write_text(json.dumps({
        "result": {"result": {"ok": True, "strategy_id": "01_source_fact_check",
                               "business_metrics": {"sources_checked": 1,
                                                    "sources_reachable": 0}}}
    }), encoding="utf-8")
    measured = _native_business_measurement(str(tmp_path), "t1", "01_source_fact_check")
    assert measured["applicable"] is True
    assert measured["passed"] is False


def test_native_measurement_accepts_matched_md_integrator_result(tmp_path):
    task = tmp_path / "state/tasks/t2"
    task.mkdir(parents=True)
    (task / "_step_native_project_action.result.json").write_text(json.dumps({
        "result": {"result": {"ok": True, "strategy_id": "03_md_integrator_comparison",
                               "business_metrics": {"integrators_compared": 2,
                                                    "stable_simulations": 4}}}
    }), encoding="utf-8")
    measured = _native_business_measurement(str(tmp_path), "t2", "03_md_integrator_comparison")
    assert measured["passed"] is True


def test_native_measurement_rejects_falsified_llm_greedy_candidate(tmp_path):
    task = tmp_path / "state/tasks/t3"
    task.mkdir(parents=True)
    (task / "_step_native_project_action.result.json").write_text(json.dumps({
        "result": {"result": {
            "ok": True,
            "strategy_id": "molecular_llm_greedy_dsl",
            "business_metrics": {
                "candidate_improved": 0,
                "scaffold_count_delta": 0,
                "fingerprint_diversity_delta": -0.01,
            },
        }},
    }), encoding="utf-8")
    measured = _native_business_measurement(
        str(tmp_path), "t3", "molecular_llm_greedy_dsl"
    )
    assert measured["applicable"] is True
    assert measured["passed"] is False
    assert measured["reason"] == "candidate_must_beat_frozen_molecular_baseline"
