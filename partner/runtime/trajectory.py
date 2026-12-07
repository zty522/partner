"""轨迹沉淀：把每轮 (plan, execute, verify) 结构化三元组被动落盘为训练集。

背景（2026-10-28 方向规划 #7）：自训前瞻世界模型需要 (plan 提议, execute 实际结果,
verify 判定) 三元组作为训练数据。数据唯一来源就是 Partner 自身每轮运行轨迹——
本模块在每个 flow 收尾时被动采集，不阻塞、不干预运行，从部署当天起零成本积累。

落盘：<workspace>/state/event_runtime/trajectories/rounds.jsonl（append，一行一条）。
仅沉淀同时有 execute 与 verify 节点输出的轮次；plan 可为空（无显式 plan 的轮次
仍保留 execute+verify，plan 字段留空供训练时标注）。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

PLAN_KEYS = ("round_plan", "plan", "project_plan_propose", "continuation",
             "hypothesis_propose", "project_hypothesis_propose")
EXECUTE_KEYS = ("execute", "agent_action", "action_execute", "project.agent_action",
                "action_execute_inline")
VERIFY_KEYS = ("verify", "outcome_verify", "project.outcome_verify", "matched_verify")


def _sem(node: Any) -> dict[str, Any]:
    if not isinstance(node, dict):
        return {}
    so = node.get("semantic_output")
    return so if isinstance(so, dict) else {}


def _first(outputs: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    for key in keys:
        value = outputs.get(key)
        if isinstance(value, dict):
            return value
    return {}


def _pick(src: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    picked = {key: src[key] for key in keys if key in src}
    # 大字段截断，避免训练集膨胀；验证判定/数值字段保留原样。
    for key, value in list(picked.items()):
        if isinstance(value, str) and len(value) > 2000:
            picked[key] = value[:2000]
        elif isinstance(value, list) and len(value) > 20:
            picked[key] = value[:20]
    return picked


def _collect_quality_audit(node_outputs: Any) -> dict[str, Any]:
    """(2026-10-30 P3/机制门2) 汇总裁定性的 DoD 双回读结果（消息/PDF）。

    从 flow 各节点输出中收集 quality_audit 字段并压平为紧凑标签，
    供自训前瞻世界模型学习"用户感知质量"（机器词/一句话总结/图类型对位）。
    返回空 dict 表示本轮无回读记录（旧 flow 或未经过新门）。
    """
    if not isinstance(node_outputs, dict):
        return {}
    collected: dict[str, Any] = {}
    for key, value in node_outputs.items():
        if not isinstance(value, dict):
            continue
        audit = value.get("quality_audit")
        if not isinstance(audit, dict):
            continue
        # 消息 DoD：机器词命中、认人锚点、一句话总结。
        if audit.get("machine_terms") or "summary_found" in audit:
            collected["message"] = {
                "ok": bool(audit.get("ok", True)),
                "machine_terms": (audit.get("machine_terms") or [])[:5],
                "summary_found": bool(audit.get("summary_found")),
            }
        # PDF DoD：页数、图数量、图注/对比图对位结果。
        if "pages" in audit or "figure_check" in audit:
            collected["pdf"] = {
                "pages": audit.get("pages", 0),
                "image_count": audit.get("image_count", 0),
                "figure_ok": bool((audit.get("figure_check") or {}).get("ok", True)),
                "figure_issues": ((audit.get("figure_check") or {}).get("issues") or [])[:5],
            }
    return collected


def collect_round_triplet(*, workspace: Any, job_id: str = "", project_id: str = "",
                          flow_id: str = "", flow_type: str = "", flow_status: str = "",
                          node_outputs: Any, request: str = "") -> dict[str, Any] | None:
    """在 flow 收尾时调用：从节点输出提取 (plan, execute, verify) 追加到 rounds.jsonl。

    失败绝不抛出（轨迹沉淀是尽力而为的旁路记录，不影响 flow 收尾）。
    """
    try:
        if not isinstance(node_outputs, dict) or not node_outputs:
            return None
        plan = _first(node_outputs, PLAN_KEYS)
        execute = _first(node_outputs, EXECUTE_KEYS)
        verify = _first(node_outputs, VERIFY_KEYS)
        # 只有 execute+verify 都存在才构成可训练三元组
        if not (execute and verify):
            return None
        plan_s, exec_s, ver_s = _sem(plan), _sem(execute), _sem(verify)
        # (2026-10-28 问题20) execute 产物在 files（真实产物路径）与
        # outcome（正文直出结果）字段；此前只查 declared_artifacts 导致
        # 有真实产物的轮次 exec_artifacts 误判 False。
        execute_has_artifacts = bool(
            exec_s.get("declared_artifacts") or exec_s.get("files")
            or exec_s.get("outcome") or exec_s.get("business_delta")
            or exec_s.get("execution_verified") or exec_s.get("metrics")
            or execute.get("files") or execute.get("evidence_refs"))
        if not execute_has_artifacts and not ver_s:
            return None  # 双空轮次无训练价值
        triplet = {
            "kind": "agent_round_triplet",
            "schema_version": 2,
            "ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
            "job_id": job_id,
            "flow_id": flow_id,
            "project_id": project_id,
            "flow_type": flow_type,
            "flow_status": flow_status,
            "plan": _pick(plan_s, ("goal", "actions", "next_actions", "done_when",
                                   "hypotheses", "expected_observation", "action",
                                   "next_goal", "question")),
            "execute": _pick(exec_s, ("business_delta", "declared_artifacts", "files",
                                      "verified_artifacts", "execution_verified",
                                      "evidence", "metrics", "text", "outcome", "error",
                                      "status", "child_flow_id", "child_status",
                                      "summary")),
            "verify": _pick(ver_s, ("decision", "verified", "execution_verified",
                                    "gap_report", "reason", "falsified", "verdict",
                                    "conclusion", "business_delta", "supported",
                                    "rejected")),
            "quality": _collect_quality_audit(node_outputs),
            "request_excerpt": str(request or "")[:1000],
        }
        root = Path(workspace).resolve()
        if root.parent.name == "instances":
            root = root.parent.parent
        directory = root / "state/event_runtime/trajectories"
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "rounds.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(triplet, ensure_ascii=False) + "\n")
        return triplet
    except Exception:
        return None
