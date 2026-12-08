"""Canonical Events forming the Partner Core v1 decision spine.

The latent-forecast world model and the typed JEV shadow judge were removed on
2026-12-07 (product decision).  The spine now goes state -> freeze -> settle ->
route, and the removed advisory stages are recorded explicitly instead of
emitting fabricated forecast/judgment rows.
"""
from __future__ import annotations

from typing import Any, Mapping

from partner.event_fabric.catalog import EventDefinition
from partner.core_v1.policy import TriggerEvidence, route_next
from partner.core_v1.service import (
    build_state, candidate_from_dict, freeze_decision,
    settle_and_learn, state_from_dict,
)
from partner.core_v1.store import CoreStore

REMOVED_ADVISORY_STAGES = "世界模型前瞻预测与JEV影子评价已于2026-12-07移除，不再产出预测/判断结果"


def _outputs(params: Mapping[str, Any]) -> dict[str, Any]:
    return dict(params.get("flow_outputs") or {}) if isinstance(params.get("flow_outputs"), dict) else {}


def _semantic(params: Mapping[str, Any], node: str) -> dict[str, Any]:
    row = _outputs(params).get(node)
    if not isinstance(row, dict) or not isinstance(row.get("semantic_output"), dict):
        return {}
    return dict(row["semantic_output"])


def state_build(_ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    domain = str(params.get("domain") or "project")
    state, candidates, selected_id = build_state(params, domain=domain)
    return {"ok": True, "status": "completed", "summary": f"Core v1 state {state.state_id}",
            "semantic_output": {"state": state.to_dict(),
                                "candidates": [c.to_dict() for c in candidates],
                                "selected_id": selected_id}}


def commitment_freeze(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    source = _semantic(params, "core_state")
    if not source:
        return {"ok": False, "status": "failed", "error": "missing core_state"}
    state = state_from_dict(source["state"])
    candidates = tuple(candidate_from_dict(v) for v in source.get("candidates") or [])
    record = freeze_decision(state=state, candidates=candidates,
                             selected_id=str(source.get("selected_id") or ""),
                             workspace=ctx.workspace)
    path = CoreStore(ctx.workspace).save_decision(record)
    return {"ok": True, "status": "completed", "summary": f"frozen {record.decision_id}",
            "evidence_refs": [str(path)],
            "semantic_output": {"decision": record.to_dict(), "decision_id": record.decision_id,
                                "commitment_path": str(path),
                                "removed_advisory_stages": REMOVED_ADVISORY_STAGES}}


def settlement(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    state_row = _semantic(params, "core_state").get("state") or {}
    record = _semantic(params, "core_commit").get("decision") or {}
    evaluated_node = str(params.get("evaluated_node") or "verify")
    evaluated = _outputs(params).get(evaluated_node)
    if not state_row or not record or not isinstance(evaluated, dict):
        return {"ok": False, "status": "failed",
                "error": f"settlement missing state, commitment or evaluator node {evaluated_node}"}
    settled, trigger, learning = settle_and_learn(
        record=record, state=state_from_dict(state_row), evaluated=evaluated,
        params=params, workspace=ctx.workspace)
    return {"ok": True, "status": "completed", "summary": settled.reason,
            "evidence_refs": list(settled.evidence_refs),
            "semantic_output": {"settlement": settled.to_dict(),
                                "trigger_evidence": trigger.__dict__,
                                "recommended_route": learning["route"],
                                "route_reason": learning["reason"],
                                "model_update": learning}}


def route(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    settled = _semantic(params, "core_settlement")
    raw = settled.get("trigger_evidence") if isinstance(settled.get("trigger_evidence"), dict) else {}
    outputs = _outputs(params)
    reflect = outputs.get("reflect") if isinstance(outputs.get("reflect"), dict) else {}
    sem = reflect.get("semantic_output") if isinstance(reflect.get("semantic_output"), dict) else {}
    next_candidates = []
    if sem.get("next_question"):
        next_candidates.append({"goal": str(sem["next_question"]), "source": "verified_reflection"})
    # 单入口设计（2026-12-08）：route 输出只保留 continue / complete 两个语义值。
    # 旧 policy 的四类触发合同（CONTINUE_PROJECT / SELF_EVOLUTION / ACTIVE_LEARNING
    # / WAITING）仍作为证据解释保留在 legacy_route 里：凡有具体可执行下一步的
    # （迭代、学习检索、机制修复）都映射为 continue，由下一轮 cycle 的 plan/flow
    # 执行；没有可执行下一步的（WAITING）映射为 complete 结束本轮。
    legacy = "waiting"
    reason = "Core settlement supplied no trigger evidence"
    if raw:
        fields = TriggerEvidence.__dataclass_fields__
        evidence = TriggerEvidence(**{name: bool(raw.get(name)) for name in fields})
        decision = route_next(evidence)
        legacy = decision.route.value
        reason = decision.reason
    canonical = _CANONICAL_ROUTE.get(str(legacy).upper(), "complete")
    return {"ok": True, "status": "completed", "summary": reason,
            "semantic_output": {"primary_route": canonical, "legacy_route": legacy,
                                "side_routes": [], "reason": reason,
                                "next_event_candidates": next_candidates},
            "next_event_candidates": next_candidates}


_CANONICAL_ROUTE = {
    "COMPLETE": "complete",
    "CONTINUE_PROJECT": "continue",
    "SELF_EVOLUTION": "continue",
    "ACTIVE_LEARNING": "continue",
    "WAITING": "complete",
}



DEFINITIONS = [
    EventDefinition("core.state_build", "core", "构建统一的冻结前决策状态", state_build),
    EventDefinition("core.commitment_freeze", "core", "冻结选择、预期、评价器、预算和失败条件",
                    commitment_freeze, produces_artifact=True),
    EventDefinition("core.settlement", "core", "依据真实执行和独立评价裁决冻结决策",
                    settlement, produces_artifact=True, reads_existing_artifact=True),
    EventDefinition("core.route_next", "core", "按确定性触发合同判定本轮是否结束（continue / complete）",
                    route),
]
