import json
from pathlib import Path

from partner.benchmark.v5_protocol import ARMS, cohen_kappa, load_and_validate, resolve_metric, validate_study
from partner.event_fabric.catalog import build_catalog
from partner.event_flows.registry import build_flow_registry


ROOT = Path(__file__).parents[2]
STUDY = ROOT / "benchmark/studies/expected_runs/v5/v5_real_four_project_pilot.json"


def test_v5_flow_and_events_registered():
    flow = build_flow_registry().get("v5_research_study")
    assert len(flow.nodes) == 19
    catalog = build_catalog()
    assert catalog.get("v5.protocol_freeze")
    assert catalog.get("v5.knowledge_extract")
    assert catalog.get("v5.reproduction_bundle")


def test_v5_real_study_is_frozen_cross_project_ablation():
    value = load_and_validate(STUDY)
    assert len(value["tasks"]) == 4
    assert len({row["domain"] for row in value["tasks"]}) == 4
    assert all(row["arms"] == ARMS for row in value["tasks"])
    registry = json.loads(Path(value["corpus_registry_path"]).read_text())
    assert registry["counts"] == {"source_items": 20, "defect_items": 30, "domains": 4}
    assert not (set(value["holdout_policy"]["development_ids"]) &
                {row["holdout_id"] for row in value["tasks"]})
    for task in value["tasks"]:
        # 冻结的学习卡必须在；artifact 是否可达由 preflight 门判定（见下一个用例），
        # 因为其中三条指向作者本机的 WSL 路径，在本环境不存在是事实而非缺陷。
        assert Path(task["source_path"]).is_file()


def test_v5_artifacts_are_executable_or_explicitly_blocked():
    """不可达必须显式成 blocked+原因，而不是让断言猜。"""
    from partner.benchmark import v5_preflight
    gate = v5_preflight.preflight(STUDY)
    assert gate["coverage"]["total"] == 4
    assert gate["coverage"]["executable"] >= 1
    assert gate["coverage"]["executable"] + len(gate["blocked"]) == 4
    for row in gate["blocked"]:
        assert row["reason"] in v5_preflight.BLOCK_REASONS
        assert row["detail"]
    for row in gate["executable"]:
        assert row["artifact_sha256"].startswith("sha256:")
        assert row["learning_card_sha256"].startswith("sha256:")
        if row["direction"] == "higher_is_better":
            assert row["learned_value"] > row["baseline_value"]
        else:
            assert row["learned_value"] < row["baseline_value"]


def test_v5_validator_rejects_overlap_and_wrong_arms():
    value = json.loads(STUDY.read_text())
    value["holdout_policy"]["development_ids"].append(value["tasks"][0]["holdout_id"])
    value["tasks"][1]["arms"] = value["tasks"][1]["arms"][:-1]
    errors = validate_study(value)
    assert any("disjoint" in error for error in errors)
    assert any("arm contract" in error for error in errors)


def test_human_agreement_is_deterministic():
    assert cohen_kappa(["valid","invalid"],["valid","invalid"]) == 1.0
    assert cohen_kappa([],[]) is None


def test_v5_parent_keeps_frozen_benchmark_contract():
    source = (ROOT / "partner/runtime/event_worker.py").read_text()
    boundary = source[source.index('state.flow_type not in {"benchmark_experiment"'):
                      source.index('state.flow_type not in {"benchmark_experiment"') + 240]
    assert '"v5_research_study"' in boundary
