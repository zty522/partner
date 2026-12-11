"""Change router: smallest correct artifact + risk/approval + persisted proposal."""
from __future__ import annotations

import json

from partner.evolution.user_signals import record_signal


def _signal(tmp_path, summary, kind="need", consent="improve"):
    result = record_signal(tmp_path, kind, summary, consent=consent)
    assert result["ok"] is True
    return result["signal"]


def test_heuristic_routes_choose_smallest_artifact():
    from partner.evolution.change_router import heuristic_artifact

    assert heuristic_artifact({"kind": "need", "summary": "更新接口文档说明"}) == "docs"
    assert heuristic_artifact({"kind": "outcome_feedback", "summary": "导出功能失败了，报错"}) == "code_patch"
    assert heuristic_artifact({"kind": "need", "summary": "希望支持飞书集成新入口"}) == "feature"
    assert heuristic_artifact({"kind": "capability_gap",
                               "summary": "用户多次需要把报告导出为 docx"}) == "feature"
    assert heuristic_artifact({"kind": "need", "summary": "每次都要手工整理，希望自动化流程"}) == "flow"
    assert heuristic_artifact({"kind": "preference", "summary": "回答语气正式一点"}) == "prompt"


def test_route_signal_requires_consent_and_persists(tmp_path):
    from partner.evolution.change_router import PROPOSAL_REL, route_signal

    unconsented = _signal(tmp_path, "需要新功能", consent="none")
    assert route_signal(tmp_path, unconsented)["ok"] is False
    signal = _signal(tmp_path, "更新接口文档说明")
    result = route_signal(tmp_path, signal, model_assist=False)
    assert result["ok"] is True
    proposal = result["proposal"]
    assert proposal["artifact_type"] == "docs"
    assert proposal["risk_level"] == "medium"
    assert proposal["requires_approval"] is True
    path = tmp_path / PROPOSAL_REL
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert rows[-1]["proposal_id"] == proposal["proposal_id"]
    assert rows[-1]["hash"]


def test_route_signal_model_override_is_validated(tmp_path):
    from partner.evolution.change_router import route_signal

    signal = _signal(tmp_path, "需要帮助")

    def fake_model(workspace, prompt):
        return json.dumps({"artifact_type": "knowledge", "scope": "workspace",
                           "rationale": "knowledge suffices",
                           "quality_criteria": ["answerable"]})

    result = route_signal(tmp_path, signal, model_call=fake_model)
    assert result["ok"] is True
    assert result["proposal"]["artifact_type"] == "knowledge"
    assert result["proposal"]["source"] == "model"
    assert result["proposal"]["requires_approval"] is False

    def bad_model(workspace, prompt):
        return json.dumps({"artifact_type": "not_allowed"})

    fallback = route_signal(tmp_path, signal, model_call=bad_model)
    assert fallback["proposal"]["artifact_type"] in {
        "knowledge", "docs", "skill", "prompt", "flow", "code_patch",
        "feature", "config", "ui"}


def test_route_pending_aggregates_consented_needs(tmp_path):
    from partner.evolution.change_router import route_pending

    for index in range(2):
        record_signal(tmp_path, "capability_gap", f"需要批量导出 {index}",
                      consent="improve", metadata={"need_key": "batch_export"})
    report = route_pending(tmp_path, min_count=2, model_assist=False)
    assert report["ok"] is True
    proposal = report["proposals"][0]
    assert proposal["signal_id"].startswith("agg_")
    assert proposal["artifact_type"] in {"feature", "flow", "docs", "code_patch", "knowledge"}
