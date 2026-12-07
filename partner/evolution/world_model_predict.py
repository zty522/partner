# -*- coding: utf-8 -*-
"""世界模型预测集成 - 轨迹驱动版（替换旧 AETHER GUI 预测）。

旧版：截图(before) → AETHER 预测(修改后界面视频, POST localhost:8100/simulate) → 实际修改。
服务器无该服务，且用户方向为 Agent 前瞻规划器与世界模型（非像素/物理世界），
故替换为：从真实执行轨迹 rounds.jsonl 自训先验（world_model_self_train.self_train），
预测下一轮 flow 结局（成功/受阻/不确定 + 概率 + 依据），并落盘可审计预测记录。

兼容性：self_evolve_engine.py:1118 通过 world_model_predict_in_evolution 调用，
签名保持不变；predict_gui_change 保留为兼容 stub（明确不可用原因）。
"""
import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

try:
    from PIL import Image  # noqa: F401  仅兼容 import；未使用
except Exception:
    Image = None


async def predict_gui_change(
    before_screenshot_path: str,
    change_descriptions: List[str],
    session_tag: str = "",
    timeout: int = 180,
) -> Dict[str, Any]:
    """兼容 stub：服务器无 AETHER 世界模型服务，明确返回不可用原因。"""
    return {
        "status": "error",
        "error": "AETHER GUI world model unavailable on server; use predict_round_outcome "
                 "(trajectory-driven world model).",
    }


async def world_model_predict_in_evolution(
    workspace: str,
    before_screenshot: str,
    gaps: List[Dict],
    plans: List[Dict],
    output_dir: str = "",
    progress_callback=None,
) -> Dict[str, Any]:
    """自进化调用入口：用轨迹自训先验预测本轮 self_evolution 结局。

    保持原签名与返回形状（status/prediction），替代旧 AETHER 截图预测；
    prediction 中 outcome/probability/basis 为轨迹世界模型的预测留痕。
    """
    try:
        from partner.evolution.world_model_self_train import predict_round_outcome
        goal = json.dumps(gaps or plans, ensure_ascii=False)[:300] if (gaps or plans) else ""
        pred = predict_round_outcome(
            workspace, project_id="self_evolution", flow_type="self_evolution", plan_goal=goal)
        return {
            "status": "success",
            "prediction": {
                "video_path": "",
                "frames_generated": 0,
                "elapsed_seconds": 0,
                "session_dir": "",
                "outcome": pred["predicted_state"],
                "probability": pred["probability"],
                "basis": pred["basis"],
                "prediction_id": pred["prediction_id"],
            },
        }
    except Exception as e:
        logger.warning("[WM] predict_in_evolution failed: %s", e)
        return {"status": "error", "error": str(e)}


async def predict_round_outcome_async(
    workspace: str, *, project_id: str = "", flow_type: str = "",
    plan_goal: str = "", record: bool = True,
) -> Dict[str, Any]:
    """异步包装 predict_round_outcome（便于事件循环内直接 await）。"""
    from partner.evolution.world_model_self_train import predict_round_outcome
    return predict_round_outcome(workspace, project_id=project_id, flow_type=flow_type,
                                 plan_goal=plan_goal, record=record)
