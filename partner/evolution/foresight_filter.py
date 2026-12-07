"""Selective Foresight confidence filter (WorldEvolver, EMNLP 2026 Findings).

WORLDEVOLVER (Zhang et al., 2026.findings-emnlp.2221, arXiv 2606.30639) revises
its deployment-time context from real experience and, in its Selective
Foresight module, **filters low-confidence predictions before integrating them
into agent reasoning context** — unreliable foresight is ignored/misused and
can degrade downstream decisions.

Here the "agent reasoning context" is the lookahead baseline injected into the
reflect node (partner/events/project.py _lookahead_expected_block): only
predictions with a usable confidence (explicit success_likelihood/confidence/
probability, or an evidence-completeness proxy) above a threshold enter the
prediction-vs-actual comparison; the rest are dropped and reported.

Deterministic and LLM-free.
"""
from __future__ import annotations

from typing import Any

DEFAULT_THRESHOLD = 0.7


def confidence(pred: dict[str, Any]) -> float:
    """Confidence of one prediction: explicit numeric field when present, else
    an evidence-completeness proxy in [0, 1] (expected_observation 0.4 +
    falsification condition 0.3 + required evidence 0.3)."""
    if not isinstance(pred, dict):
        return 0.0
    for key in ("success_likelihood", "confidence", "probability", "likelihood"):
        v = pred.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return min(max(float(v), 0.0), 1.0)
    score = 0.0
    if pred.get("expected_observation") or pred.get("expected_effect"):
        score += 0.4
    if pred.get("disproof") or pred.get("falsification") or pred.get("refute"):
        score += 0.3
    if pred.get("required_evidence") or pred.get("evidence"):
        score += 0.3
    return round(min(max(score, 0.0), 1.0), 6)


def filter_predictions(predictions: list[dict[str, Any]],
                       threshold: float = DEFAULT_THRESHOLD) -> dict[str, Any]:
    """Selective Foresight: keep only predictions with confidence >= threshold.

    Returns {kept, dropped, kept_count, dropped_count, threshold}.
    """
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for p in predictions or []:
        if not isinstance(p, dict):
            continue
        c = confidence(p)
        item = dict(p)
        item["_confidence"] = c
        if c >= threshold:
            kept.append(item)
        else:
            item["drop_reason"] = ("低置信预测（置信度 {} < {}）——Selective "
                                   "Foresight 过滤，不进入推理上下文").format(c, threshold)
            dropped.append(item)
    return {"kept": kept, "dropped": dropped,
            "kept_count": len(kept), "dropped_count": len(dropped),
            "threshold": threshold}


def summarize(predictions: list[dict[str, Any]],
              threshold: float = DEFAULT_THRESHOLD) -> str:
    """One-line/block summary for prompt injection: the kept predictions are
    listed, the filtered count is disclosed."""
    res = filter_predictions(predictions, threshold)
    if not res["kept"]:
        return ("【Selective Foresight】低置信预测全部过滤（{} 条，阈值 {}），"
                "无可靠前瞻进入对照基准。").format(res["dropped_count"], threshold)
    lines = ["【Selective Foresight】以下 {} 条预测置信度 ≥ {}，进入前瞻对照基准；"
             "另有 {} 条低置信预测已过滤不入上下文：".format(
                 res["kept_count"], threshold, res["dropped_count"])]
    for p in res["kept"]:
        cid = str(p.get("id") or p.get("name") or "?")
        act = str(p.get("action") or p.get("description") or "")[:150]
        expect = str(p.get("expected_observation") or p.get("expected_effect") or "")[:200]
        lines.append("- 候选[{}] 动作：{}；预期观察：{}（置信度 {}）".format(
            cid, act, expect, round(p["_confidence"], 3)))
    return "\n".join(lines[:10])
