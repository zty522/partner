"""Bubble hard constraint: artifact points from the round must be quoted."""
from __future__ import annotations

import json

from partner.presentation.artifact_points import (
    artifact_points_for,
    enforce_artifact_points,
    extract_artifact_points,
)

REVIEW_MESSAGE = (
    "2026年RSI在coding agent上的检索已完成，三条要点："
    "一是用模型自产轨迹循环训练有提升，去掉历史轨迹后提升几乎消失；"
    "二是已有工作把自我改进做成提案、隔离试验、合并的闭环，并用评审把关；"
    "三是自动评分与人工判断一致性偏低，最终采纳仍需人工复核。相关产物已生成。"
)


def _params(message: str = REVIEW_MESSAGE) -> dict:
    return {"flow_outputs": {
        "message_critic": {"status": "completed", "semantic_output": {
            "accepted": True,
            "revised_message": "",
            "reviews": [{"accepted": False, "revised_message": message}],
        }},
    }}


def test_extract_points_from_critic_review():
    points = extract_artifact_points(_params()["flow_outputs"])
    assert len(points) == 3
    assert "自产轨迹" in points[0]
    assert "评审把关" in points[1]
    assert "人工复核" in points[2]


def test_extract_points_from_explicit_list_field():
    outputs = {"verify": {"semantic_output": {"key_points": [
        {"text": "第一条真实结论"}, "第二条真实结论", "第三条真实结论"]}}}
    points = extract_artifact_points(outputs)
    assert points == ["第一条真实结论", "第二条真实结论", "第三条真实结论"]


def test_missing_points_are_appended_not_replaced():
    text = "本轮调研已完成，三条要点见下。"
    out = enforce_artifact_points(text, extract_artifact_points(_params()["flow_outputs"]))
    assert out.startswith(text)
    assert "要点（来自本轮产物回读）" in out
    assert "自产轨迹" in out and "人工复核" in out
    # existing prose is preserved, nothing invented
    assert out.count("本轮调研已完成") == 1


def test_points_already_quoted_are_not_duplicated():
    text = "三条要点：一是用模型自产轨迹循环训练有提升，去掉历史轨迹后提升几乎消失；二是已有工作把自我改进做成提案、隔离试验、合并的闭环，并用评审把关；三是自动评分与人工判断一致性偏低，最终采纳仍需人工复核。"
    out = enforce_artifact_points(text, extract_artifact_points(_params()["flow_outputs"]))
    assert out == text


def test_short_round_is_unchanged():
    outputs = {"verify": {"semantic_output": {"key_points": ["one point"]}}}
    assert enforce_artifact_points("普通回答。", extract_artifact_points(outputs)) == "普通回答。"
    assert artifact_points_for({"flow_outputs": {}}) == []
    json.dumps({"ok": True})


def test_points_fall_back_to_job_deep_read(tmp_path):
    work = tmp_path / "state" / "event_runtime" / "work" / "job_deep"
    work.mkdir(parents=True)
    (work / "deep_read.json").write_text(json.dumps({"sources": {"src.txt": {"notes": {
        "findings": "独立采样多条轨迹会越来越冗余，早期轨迹可指导后续采集投入（依据：segment 1 points）。",
        "transferable": [
            "方法要点：历史不暴露给编码智能体，仅用于定位额外采集可能有用的状态（依据：segment 1）。",
            "实验要点：SWE-Trail 相比独立采样提升平均解决率 2.33 和 1.60 个百分点（依据：segment 1）。",
            "局限要点：将历史作为建议训练会使模型依赖测试时不可用的建议（依据：segment 1）。",
        ],
    }}}}, ensure_ascii=False), encoding="utf-8")
    points = extract_artifact_points({}, workspace=str(tmp_path), job_id="job_deep")
    assert len(points) == 3
    assert points[0].startswith("方法要点：历史不暴露")
    assert "（依据" not in points[0]
    out = enforce_artifact_points("本轮调研已完成。", points)
    assert "要点（来自本轮产物回读）" in out
    assert "方法要点" in out and "局限要点" in out
