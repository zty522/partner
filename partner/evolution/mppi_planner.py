# -*- coding: utf-8 -*-
"""A1: plan-level 多候选加权前瞻（MPPI 风格，确定性、LLM-free）。

WorldEvolver 分工（single_step_foresight.py 注释）：A1=plan-level 多候选加权
前瞻（生成候选+权重），A2=foresight_filter（低置信过滤），F2=single_step_foresight
（单步账本）。本模块补 A1 空位：
  - 候选生成：从 world_dynamics 分组先验提取候选策略族（延续/执行-验证/检索沉淀/
    保守归档），加目标语义匹配；
  - 加权：候选权重 = 组成功率先验 × 目标匹配加成，归一化 → 加权选择；
  - 可审计：落盘 calibration/mppi_plan_records.jsonl（候选+权重，用户验收口径）。
不引入 GPU/外部服务；样本不足时回退全局先验。
"""
from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

FAMILIES: List[Dict[str, Any]] = [
    {"id": "flow_continue", "label": "延续当前流程执行", "match": ["继续", "推进", "执行", "进行", "完成", "continue", "execute"]},
    {"id": "execute_verify", "label": "执行-验证循环（先落盘中间产物再回读校验）", "match": ["验证", "测试", "核验", "校验", "回读", "verify", "test", "audit"]},
    {"id": "research_sink", "label": "检索-沉淀（外部资料与文档沉淀）", "match": ["调研", "检索", "搜索", "文献", "资料", "总结", "沉淀", "research", "search", "summary"]},
    {"id": "consolidate", "label": "保守推进（归档与一致性核验，避免新增变量）", "match": ["归档", "整理", "基线", "冻结", "收尾", "consolidate", "archive", "freeze"]},
]

KEY_FLOW = "project_iteration"


def _dynamics_path(workspace: str) -> Path:
    return Path(workspace) / "state" / "calibration" / "world_dynamics.json"


def _records_path(workspace: str) -> Path:
    return Path(workspace) / "state" / "calibration" / "mppi_plan_records.jsonl"


def _resolve_ws(workspace: str) -> str:
    ws = (workspace or "").strip()
    if not ws or not Path(ws).exists():
        ws = os.environ.get("PARTNER_WORKSPACE", "")
        if not ws or not Path(ws).exists():
            ws = str(Path.home() / "partner_workspace")
    return ws


def _load_dynamics(workspace: str) -> Dict[str, Any]:
    dp = _dynamics_path(workspace)
    if dp.exists():
        try:
            return json.loads(dp.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _family_success_rate(dyn: Dict[str, Any], project_id: str, family_id: str) -> float:
    """组先验：project::family 匹配，其次 ::family，最后全局回退。"""
    groups = dyn.get("groups", {})
    for key, g in groups.items():
        if key == f"{project_id}::{family_id}" and g.get("samples", 0) >= 2:
            return float(g.get("success_rate") or 0.5)
    for key, g in groups.items():
        if key.endswith(f"::{family_id}") and g.get("samples", 0) >= 3:
            return float(g.get("success_rate") or 0.5)
    fb = dyn.get("global_fallback", {})
    if fb.get("samples", 0) >= 5 and fb.get("success_rate") is not None:
        return float(fb["success_rate"])
    return 0.5


def _goal_match(family: Dict[str, Any], goal: str) -> float:
    g = (goal or "").lower()
    if not g:
        return 0.0
    hits = sum(1 for k in family["match"] if k in g)
    return min(0.2, 0.05 * hits)


def prior_hint(workspace: str = "", *, project_id: str = "", goal: str = "",
               n_candidates: int = 4) -> str:
    """供 plan_propose 注入的轨迹先验提示（weighted_choice 参考）。

    基于 world_dynamics 先验生成一行候选权重参考；样本不足（全部回退到
    无区分度）时返回空串，不干扰 LLM 加权。不落盘（record=False）。
    """
    try:
        rec = plan_lookahead(workspace, project_id=project_id, flow_type=KEY_FLOW,
                             goal=goal, n_candidates=n_candidates, record=False)
        wmap = rec.get("weights") or {}
        if not wmap:
            return ""
        items = "，".join("%s(%.2f)" % (str(c.get("id")), wmap.get(str(c.get("id")), 0.0))
                          for c in (rec.get("candidates") or []))
        return ("轨迹先验（世界模型加权前瞻参考）：" + items +
                "；weighted_choice 应结合先验成功率，倾向先验最高的候选族（除非用户目标/证据链明确反证）。")
    except Exception:
        return ""


def plan_lookahead(workspace: str = "", *, project_id: str = "", flow_type: str = "",
                   goal: str = "", n_candidates: int = 4, record: bool = True) -> Dict[str, Any]:
    """生成多候选并加权（plan-level weighted lookahead）。

    返回 {candidates, weights(归一化), selected_id, generated_at}，
    并落盘 calibration/mppi_plan_records.jsonl（候选+权重可审计）。
    """
    ws = _resolve_ws(workspace)
    dyn = _load_dynamics(ws)
    families = FAMILIES[:max(1, min(n_candidates, len(FAMILIES)))]
    cands: List[Dict[str, Any]] = []
    raw_weights: Dict[str, float] = {}
    for fam in families:
        cid = "c_" + fam["id"]
        base = _family_success_rate(dyn, project_id or "", fam["id"])
        bonus = _goal_match(fam, goal)
        w = min(0.95, max(0.05, 0.7 * base + 0.3 * min(0.5, bonus) + 0.15))
        w = round(w, 4)
        cands.append({
            "id": cid,
            "action": fam["label"] + ("：" + goal[:80] if goal else ""),
            "expected_observation": "flow 产出可回读的中间产物/文档，且 verify 双回读通过",
            "family": fam["id"],
            "success_likelihood": w,
        })
        raw_weights[cid] = w
    total = sum(raw_weights.values()) or 1.0
    weights = {k: round(v / total, 4) for k, v in raw_weights.items()}
    selected_id = max(cands, key=lambda c: raw_weights[c["id"]])["id"]
    rec = {
        "record_id": "a1_" + uuid.uuid4().hex[:10],
        "ts": datetime.now(timezone.utc).isoformat(),
        "project_id": project_id,
        "flow_type": flow_type or KEY_FLOW,
        "goal": (goal or "")[:200],
        "candidates": cands,
        "weights": weights,
        "selected_id": selected_id,
    }
    if record:
        pp = _records_path(ws)
        pp.parent.mkdir(parents=True, exist_ok=True)
        with pp.open("a", encoding="utf-8") as h:
            h.write(json.dumps(rec, ensure_ascii=False) + "\n")
    logger.info("[A1] plan_lookahead: %d candidates, selected=%s", len(cands), selected_id)
    return rec
