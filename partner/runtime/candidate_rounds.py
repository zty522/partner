"""Generic multi-candidate round helpers.

``round_plan`` may return multiple flows for one research round.  Instead of
treating them as advisory prose, the worker can fan them out as candidate Jobs,
wait for all candidates, then run one selector Job that compares them.  Nothing
here hard-codes a task topic or a specific flow name: candidates come from the
current round_plan output and are validated against the flow registry.
"""
from __future__ import annotations

import json
from typing import Any

MAX_CANDIDATES = 3


def planned_flows(round_plan_output: Any, limit: int = MAX_CANDIDATES) -> list[dict[str, Any]]:
    """Extract distinct candidate flow requests from a round_plan output."""

    if not isinstance(round_plan_output, dict):
        return []
    semantic = round_plan_output.get("semantic_output")
    semantic = semantic if isinstance(semantic, dict) else round_plan_output
    rows = semantic.get("flows") if isinstance(semantic.get("flows"), list) else []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if isinstance(row, str):
            row = {"flow": row, "goal": row}
        if not isinstance(row, dict):
            continue
        flow = str(row.get("flow") or "").strip()
        goal = str(row.get("goal") or "").strip()
        if not flow:
            continue
        key = f"{flow}\n{goal}"
        if key in seen:
            continue
        seen.add(key)
        acceptance = [str(value) for value in (row.get("acceptance") or []) if str(value).strip()]
        out.append({"flow": flow, "goal": goal, "acceptance": acceptance[:6],
                    "order": row.get("order")})
        if len(out) >= max(2, int(limit)):
            break
    return out


def candidate_request(original_request: str, round_number: int, index: int, count: int,
                      flow: dict[str, Any], followup: str = "",
                      prev_evidence: list[str] | None = None,
                      attachment_block: str = "") -> str:
    goal = str(flow.get("goal") or original_request)
    acceptance = "\n".join("  - " + item for item in (flow.get("acceptance") or []))
    evidence = "\n".join("  - " + item for item in (prev_evidence or [])[:5])
    return (
        f"【候选轮 · 第 {round_number} 轮 · 候选 {index + 1}/{count} · 必须产生可核验证据】"
        f"原始目标：{original_request}\n"
        f"本轮候选方向：{goal}\n"
        f"候选 flow：{flow.get('flow')}\n"
        + (f"候选验收标准：\n{acceptance}\n" if acceptance else "")
        + (f"上一轮证据：\n{evidence}\n" if evidence else "")
        + (f"父轮下一步建议：{followup}\n" if followup else "")
        + "【硬约束】这是候选方案，不是最终结论；必须产出真实文件、可复现命令与指标，"
          "结束后由选择器统一比较。不得把候选结果说成已定稿。"
        + attachment_block
    )


def selector_request(original_request: str, round_number: int,
                     candidates: list[dict[str, Any]],
                     attachment_block: str = "") -> str:
    def _row(row: dict[str, Any]) -> str:
        return (
            f"- job={row.get('job_id')} flow={row.get('flow_type')} status={row.get('status')} "
            f"summary={str(row.get('summary') or '')[:600]} "
            f"message={str(row.get('message') or '')[:800]} "
            f"files={json.dumps(row.get('files') or [], ensure_ascii=False)[:600]} "
            f"verify={json.dumps(row.get('verify') or {}, ensure_ascii=False)[:1000]}"
        )

    rows = "\n".join(_row(row) for row in candidates)
    return (
        f"【候选选择 · 第 {round_number} 轮】原始目标：{original_request}\n"
        "下面是本轮多个候选 flow 的真实执行回执。请比较它们，选择证据最强、最符合原始目标的一项；"
        "如果都不合格，明确拒绝并说明原因，不得编造。\n"
        f"{rows}\n"
        "【要求】输出最终结论（主要发现、关键证据、限制）；不要把候选清单直接当结论；"
        "候选证据不足时如实说明。"
        + attachment_block
    )


__all__ = ["MAX_CANDIDATES", "candidate_request", "planned_flows", "selector_request"]
