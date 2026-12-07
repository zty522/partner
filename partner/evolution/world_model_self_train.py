# -*- coding: utf-8 -*-
"""世界模型自训：从 rounds.jsonl 统计学习轻量先验 + 预测接口。

数据链路（已有）：runtime/trajectory.collect_round_triplet 在 flow 收尾把
(plan, execute, verify) 三元组 append 到 state/event_runtime/trajectories/rounds.jsonl。
本模块从真实轨迹统计学习（频率/贝叶斯式轻量先验，无需 GPU）：
  - 按 (project_id, flow_type) 分组的成功率先验、受阻率、execute 状态分布、
    verify 通过率、top 失败模式；
  - 全局回退先验（样本不足时的兜底）；
  - 状态转移统计（plan→execute、execute→verify）。
产出 state/calibration/world_dynamics.json（可审计），并支持
predict_round_outcome 预测下一轮结局（候选状态+概率+依据）。
样本达到 500-2000 条后可在此先验基础上升级参数化预测。
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

logger = logging.getLogger(__name__)


def rounds_path(workspace: str) -> Path:
    return Path(workspace) / "state" / "event_runtime" / "trajectories" / "rounds.jsonl"


def dynamics_path(workspace: str) -> Path:
    return Path(workspace) / "state" / "calibration" / "world_dynamics.json"


def predictions_path(workspace: str) -> Path:
    return Path(workspace) / "state" / "calibration" / "world_model_predictions.jsonl"


def _load_rows(workspace: str) -> list[dict]:
    rp = rounds_path(workspace)
    rows: list[dict] = []
    if not rp.exists():
        return rows
    for line in rp.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except Exception:
            continue
    return rows


def self_train(workspace: str) -> Dict[str, Any]:
    """从 rounds.jsonl 统计训练，写入 world_dynamics.json（幂等，可增量重训）。"""
    rows = _load_rows(workspace)
    groups: Dict[str, dict] = {}
    for r in rows:
        key = "{}::{}".format(r.get("project_id", "?"), r.get("flow_type", "?"))
        g = groups.setdefault(key, {
            "samples": 0, "success": 0, "blocked": 0,
            "execute_status": {}, "verified": 0, "verify_total": 0, "fail_errors": {},
        })
        g["samples"] += 1
        status = r.get("flow_status", "?")
        if status == "completed":
            g["success"] += 1
        else:
            g["blocked"] += 1
        ex = r.get("execute") or {}
        ex_status = str(ex.get("status") or "?")
        g["execute_status"][ex_status] = g["execute_status"].get(ex_status, 0) + 1
        err = ex.get("error") or ""
        if err:
            short = str(err)[:160]
            g["fail_errors"][short] = g["fail_errors"].get(short, 0) + 1
        v = r.get("verify") or {}
        g["verify_total"] += 1
        if v.get("verified") is True:
            g["verified"] += 1

    out_groups: Dict[str, dict] = {}
    for key, g in sorted(groups.items()):
        out_groups[key] = {
            "samples": g["samples"],
            "success_rate": round(g["success"] / g["samples"], 3),
            "blocked_rate": round(g["blocked"] / g["samples"], 3),
            "execute_status_dist": g["execute_status"],
            "verified_rate": round(g["verified"] / g["verify_total"], 3) if g["verify_total"] else None,
            "top_failure_modes": sorted(g["fail_errors"].items(), key=lambda x: -x[1])[:4],
        }

    total = len(rows)
    dyn = {
        "schema_version": 1,
        "source": "world_model_self_train.self_train(rounds.jsonl)",
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "total_rounds": total,
        "groups": out_groups,
        "global_fallback": {
            "samples": total,
            "success_rate": round(sum(1 for r in rows if r.get("flow_status") == "completed") / total, 3) if total else None,
        },
        "threshold_note": "样本<500 时为频率式轻量先验；达到 500-2000 条后可在该先验上叠加参数化预测。",
    }
    dp = dynamics_path(workspace)
    dp.parent.mkdir(parents=True, exist_ok=True)
    dp.write_text(json.dumps(dyn, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("[WM] self_train: %d rounds -> %s", total, dp)
    return dyn


def ensure_dynamics(workspace: str) -> Dict[str, Any]:
    """返回 world_dynamics.json；不存在或损坏时先自训。"""
    dp = dynamics_path(workspace)
    if dp.exists():
        try:
            return json.loads(dp.read_text(encoding="utf-8"))
        except Exception:
            pass
    return self_train(workspace)


def predict_round_outcome(workspace: str, *, project_id: str = "", flow_type: str = "",
                          plan_goal: str = "", record: bool = True) -> Dict[str, Any]:
    """预测一轮 flow 结局：组先验（样本>=3）优先，样本不足混全局回退。

    返回（候选状态 + 概率 + 依据），并落盘 calibration/world_model_predictions.jsonl
    作为可审计预测记录（与 A1 多候选加权前瞻同风格的候选+权重留痕）。
    """
    dyn = ensure_dynamics(workspace)
    key = "{}::{}".format(project_id or "?", flow_type or "?")
    g = dyn.get("groups", {}).get(key)
    fb = dyn.get("global_fallback", {})
    if g and g.get("samples", 0) >= 3:
        sr, basis, samples = g["success_rate"], "group:{}".format(key), g["samples"]
    elif g and g.get("samples", 0) > 0:
        gsr = g["success_rate"]; fbsr = fb.get("success_rate") or 0.5
        sr = round(0.6 * gsr + 0.4 * fbsr, 3)
        basis, samples = "group:{}(n={})+global".format(key, g["samples"]), g["samples"]
    else:
        sr = fb.get("success_rate")
        basis, samples = "global_fallback", fb.get("samples", 0)
    if sr is None:
        sr = 0.5
    if sr >= 0.6:
        state = "success"
    elif sr >= 0.4:
        state = "uncertain"
    else:
        state = "blocked"
    pred = {
        "prediction_id": "wm_" + uuid.uuid4().hex[:10],
        "ts": datetime.now(timezone.utc).isoformat(),
        "project_id": project_id,
        "flow_type": flow_type,
        "plan_goal": (plan_goal or "")[:200],
        "predicted_state": state,
        "probability": round(sr, 3),
        "basis": basis,
        "evidence_samples": samples,
    }
    if record:
        pp = predictions_path(workspace)
        pp.parent.mkdir(parents=True, exist_ok=True)
        with pp.open("a", encoding="utf-8") as h:
            h.write(json.dumps(pred, ensure_ascii=False) + "\n")
    return pred
