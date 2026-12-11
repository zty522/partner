"""Model-generated, schema-constrained multi-node flow candidates.

The deterministic proposal generator only makes bounded heuristic edits.  This
module lets a model design richer candidates (add/remove nodes, rewire deps,
change parameters) from run-log/benchmark/usage/knowledge evidence, while every
candidate still goes through the same schema validation, canary and promotion
gates.  The model never edits files directly.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from partner.evolution.flow_proposals import (
    _active_document,
    collect_proposal_evidence,
    propose_flow_with_operations,
)

MAX_MODEL_CANDIDATES = 4
MAX_NODES_IN_PROMPT = 40


def _compact_nodes(document: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = []
    for node in (document.get("nodes") or [])[:MAX_NODES_IN_PROMPT]:
        rows.append({
            "node_id": node.get("node_id"),
            "event_type": node.get("event_type"),
            "depends_on": list(node.get("depends_on") or []),
            "parameters": dict(node.get("parameters") or {}),
            "optional": bool(node.get("optional")),
            "continue_on_failure": bool(node.get("continue_on_failure")),
        })
    return rows


def build_design_prompt(flow_name: str, document: Dict[str, Any],
                        evidence: Dict[str, Any], count: int = 2) -> str:
    nodes = json.dumps(_compact_nodes(document), ensure_ascii=False)
    latency = json.dumps(evidence.get("nodes") or {}, ensure_ascii=False)[:2500]
    benchmark = json.dumps(evidence.get("benchmark") or {}, ensure_ascii=False)[:1000]
    usage = json.dumps(evidence.get("usage_backlog") or [], ensure_ascii=False)[:1000]
    knowledge = json.dumps(evidence.get("knowledge_refs") or [], ensure_ascii=False)[:1000]
    template = """你是 Event Flow 设计器。直接输出 JSON，不要输出思考过程/解释。

目标 flow：__FLOW__，当前版本 __VERSION__。
当前节点（只列关键字段）：
__NODES__

证据（按重要性）：
- run log 节点延迟：__LATENCY__
- benchmark：__BENCHMARK__
- usage backlog：__USAGE__
- knowledge/Active Learning：__KNOWLEDGE__

允许的 operation：
- {"op":"remove_node","node_id":"..."}
- {"op":"add_node","node":{"node_id":"...","event_type":"...","depends_on":[...],"parameters":{...}}}
- {"op":"set_depends_on","node_id":"...","depends_on":[...]}
- {"op":"set_parameters","node_id":"...","parameters":{...}}
- {"op":"set_event_type","node_id":"...","event_type":"..."}
- {"op":"set_continue_on_failure","node_id":"...","continue_on_failure":true|false}

硬约束：
1. 必须保留 delivery.send_text / delivery.verify 交付路径（send/delivery_verify 节点）；
2. 不能修改 evaluator、frozen 文件或流程外代码；
3. 不要为了速度删除质量/验证/交付节点；任何质量回退都会被 canary 拒绝；
4. event_type 必须是已注册事件；
5. 每个候选只允许 1-6 个 operation，版本由系统递增。

请给出 __COUNT__ 个候选，格式：
{"candidates":[{"name":"短名","hypothesis":"为什么能改善质量/时延","expected_effect":"...","operations":[...]}]}
只输出该 JSON。"""
    return (template
            .replace("__FLOW__", str(flow_name))
            .replace("__VERSION__", str(document.get("version")))
            .replace("__NODES__", nodes)
            .replace("__LATENCY__", latency)
            .replace("__BENCHMARK__", benchmark)
            .replace("__USAGE__", usage)
            .replace("__KNOWLEDGE__", knowledge)
            .replace("__COUNT__", str(max(1, min(int(count), MAX_MODEL_CANDIDATES)))))


def _rows_from_data(data: Any) -> List[Dict[str, Any]]:
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if not isinstance(data, dict):
        return []
    rows = data.get("candidates")
    if isinstance(rows, list):
        return [row for row in rows if isinstance(row, dict)]
    if isinstance(rows, dict):
        return [rows]
    if isinstance(data.get("operations"), list):
        return [data]
    for key in ("candidate", "result", "flow_candidate"):
        value = data.get(key)
        if isinstance(value, dict):
            return [value]
    return []


def parse_designs(raw: str) -> List[Dict[str, Any]]:
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    decoder = json.JSONDecoder()
    rows: List[Dict[str, Any]] = []
    index = 0
    while index < len(text) and len(rows) < MAX_MODEL_CANDIDATES * 2:
        start = text.find("{", index)
        if start < 0:
            break
        try:
            data, end = decoder.raw_decode(text[start:])
        except (TypeError, ValueError):
            index = start + 1
            continue
        found = _rows_from_data(data)
        if found:
            rows.extend(found)
            index = start + max(1, end)
        else:
            index = start + 1
    parsed: List[Dict[str, Any]] = []
    for row in rows[:MAX_MODEL_CANDIDATES]:
        operations = row.get("operations")
        if not isinstance(operations, list) or not operations:
            continue
        parsed.append({"name": str(row.get("name") or "candidate")[:60],
                       "hypothesis": str(row.get("hypothesis") or "")[:500],
                       "expected_effect": str(row.get("expected_effect") or "")[:300],
                       "operations": [op for op in operations if isinstance(op, dict)]})
    return parsed


def _default_chat(workspace: str | Path, prompt: str) -> str:
    from partner.kernel.ports import direct_api

    api = direct_api()
    return str(api.chat(
        prompt, max_tokens=6000, temperature=0.0,
        purpose="flow_design", workspace=str(workspace),
    ) or "")


def propose_candidates(repo_root: str | Path, workspace: str | Path,
                       flow_name: str, *, count: int = 2,
                       model_call: Optional[Callable[[str | Path, str], str]] = None,
                       evidence: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Ask the model for N multi-node candidates; validate each independently."""

    document = _active_document(flow_name)
    evidence = evidence or collect_proposal_evidence(repo_root, workspace, flow_name)
    prompt = build_design_prompt(flow_name, document, evidence, count=count)
    caller = model_call or _default_chat
    try:
        raw = caller(workspace, prompt)
    except Exception as exc:  # noqa: BLE001 - model failure is data
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "candidates": [], "rejected": [], "flow_name": flow_name}
    designs = parse_designs(raw)
    retry_prompt = prompt + "\n\n注意：上一次输出没有可解析 JSON。只输出 JSON，不要任何思考或解释。"
    for _attempt in range(1, 2):
        if designs:
            break
        try:
            raw = caller(workspace, retry_prompt)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                    "candidates": [], "rejected": [], "flow_name": flow_name}
        designs = parse_designs(raw)
    if not designs:
        return {"ok": False, "error": "model returned no parseable candidates",
                "raw_preview": str(raw)[:1200],
                "candidates": [], "rejected": [], "flow_name": flow_name}
    accepted: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    for design in designs:
        try:
            proposal = propose_flow_with_operations(
                repo_root, flow_name, design["operations"],
                evidence=evidence,
                rationale=design.get("hypothesis") or design.get("name") or "")
            proposal["designer"] = {"name": design.get("name"),
                                    "expected_effect": design.get("expected_effect"),
                                    "source": "model"}
            accepted.append(proposal)
        except Exception as exc:  # noqa: BLE001 - reject invalid candidate, keep others
            rejected.append({"name": design.get("name"),
                             "operations": design.get("operations"),
                             "error": f"{type(exc).__name__}: {exc}"[:500]})
    return {"ok": bool(accepted), "flow_name": flow_name,
            "candidates": accepted, "rejected": rejected,
            "evidence": evidence,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S")}


__all__ = ["build_design_prompt", "parse_designs", "propose_candidates"]
