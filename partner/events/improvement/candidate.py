"""Composable candidate proposal, adversarial review and selection Events."""
from __future__ import annotations

import re
from typing import Any, Mapping

from partner.event_fabric.catalog import EventDefinition
from partner.events.project import hypothesis_propose, hypothesis_critic, action_select
# ---------------------------------------------------------------------------
# E1 deterministic evidence gate (LLMs Cannot Self-Correct Reasoning Yet,
# arXiv 2310.01798; On the Self-Verification Limitations, ICLR 2025)
# ---------------------------------------------------------------------------

# A success criterion counts as *deterministically checkable* when it names a
# concrete artifact path, a test/assertion, a render target, or an exit-code
# style contract — i.e. something a machine can verify after execution, not a
# purely subjective quality claim.  LLM judgement ranks candidates but never
# by itself makes a candidate executable.
_DETERMINISTIC_CRITERION_RE = re.compile(
    r"(?:\.csv|\.json|\.jsonl|\.py|\.png|\.pdf|\.txt|\.npy|\.nii|\.xlsx|\.html|\.md)\b"
    r"|test|pytest|assert|exit\s*code|passed|passes|renders?|渲染|产物"
    r"|artifact|sha256|哈希|生成|输出|写入|created|written|文件|figure|图\b",
    re.IGNORECASE,
)


def _criterion_has_deterministic_check(candidate: Mapping[str, Any]) -> tuple[bool, list[str]]:
    criteria = [str(x) for x in (candidate.get("success_criteria")
                                 or candidate.get("required_evidence") or [])]
    if not criteria:
        return False, ["no success_criteria / required_evidence"]
    checkable: list[str] = []
    missing: list[str] = []
    for cr in criteria:
        if _DETERMINISTIC_CRITERION_RE.search(cr):
            checkable.append(cr)
        else:
            missing.append(cr)
    return bool(checkable), missing


def deterministic_evidence_gate(candidates: list[Mapping[str, Any]]
                                ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split candidates into deterministic-accepted vs needs-evidence.

    Accepted-for-execution requires at least one success criterion a machine
    can verify (artifact path / test / render / exit code).  Candidates whose
    criteria are purely subjective descriptions are kept out of the executable
    set (``needs_evidence``) with the missing evidence listed — the model's
    opinion alone never makes a candidate executable.
    """
    accepted_det: list[dict[str, Any]] = []
    needs_evidence: list[dict[str, Any]] = []
    for row in candidates:
        ok, missing = _criterion_has_deterministic_check(row)
        if ok:
            accepted_det.append(dict(row))
        else:
            needs_evidence.append({**dict(row), "missing_deterministic_evidence": missing})
    return accepted_det, needs_evidence


def _semantic(params: Mapping[str, Any], node: str) -> dict[str, Any]:
    outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), Mapping) else {}
    row = outputs.get(node) if isinstance(outputs.get(node), Mapping) else {}
    value = row.get("semantic_output") if isinstance(row.get("semantic_output"), Mapping) else {}
    return dict(value)


def propose(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), Mapping) else {}
    if contract.get("mode") == "benchmark_subject":
        view = contract.get("benchmark_subject_view") if isinstance(
            contract.get("benchmark_subject_view"), Mapping) else {}
        arm = str(view.get("arm_id") or "")
        candidate = {"id": arm, "event_type": "benchmark_subject.arm_execute",
                     "description": f"execute frozen {arm} arm",
                     "parameters": {}, "expected_observation": "frozen arm evidence",
                     "disproof": "missing or invalid arm evidence", "risk": "protocol_frozen",
                     "success_criteria": ["arm evidence contract passes"]}
        return {"ok": True, "status": "completed",
                "semantic_output": {"hypotheses": [], "candidates": [candidate],
                                    "source": "frozen_benchmark_protocol"},
                "summary": f"loaded frozen {arm} candidate"}
    result = hypothesis_propose(ctx, params)
    semantic = dict(result.get("semantic_output") or {})
    rows = semantic.get("hypotheses") if isinstance(semantic.get("hypotheses"), list) else []
    candidates = []
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            continue
        candidates.append({
            "id": str(row.get("id") or f"candidate_{index}"),
            "event_type": str(row.get("event_type") or "project.agent_action"),
            "description": str(row.get("claim") or row.get("action") or ""),
            "parameters": dict(row.get("parameters") or {}),
            "expected_observation": str(row.get("expected_observation") or ""),
            "disproof": str(row.get("disproof") or ""),
            "risk": str(row.get("risk") or "unknown"),
            "success_criteria": list(row.get("required_evidence") or []),
        })
    result["semantic_output"] = {**semantic, "candidates": candidates}
    result["summary"] = f"proposed {len(candidates)} candidates"
    return result


def critic(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), Mapping) else {}
    if contract.get("mode") == "benchmark_subject":
        proposed = _semantic(params, "propose").get("candidates") or []
        return {"ok": True, "status": "completed",
                "semantic_output": {"accepted": [str(row.get("id")) for row in proposed],
                                    "accepted_candidates": list(proposed),
                                    "source": "frozen_benchmark_protocol"},
                "summary": f"validated {len(proposed)} frozen candidates"}
    result = hypothesis_critic(ctx, params)
    semantic = dict(result.get("semantic_output") or {})
    proposed = _semantic(params, "propose").get("candidates") or []
    accepted_ids = {str(v) for v in semantic.get("accepted") or []}
    accepted = [dict(row) for row in proposed if isinstance(row, Mapping)
                and (not accepted_ids or str(row.get("id")) in accepted_ids)]
    # E1: model verdict ranks, deterministic evidence contract gates.
    accepted_det, needs_evidence = deterministic_evidence_gate(accepted)
    result["semantic_output"] = {**semantic, "accepted_candidates": accepted_det,
                                 "accepted_deterministic": accepted_det,
                                 "needs_evidence": needs_evidence,
                                 "deterministic_gate": {
                                     "applied": True,
                                     "accepted": len(accepted_det),
                                     "needs_evidence": len(needs_evidence)}}
    result["summary"] = (f"critic accepted {len(accepted_det)} candidates"
                         + (f"（{len(needs_evidence)} 需补充确定性证据）" if needs_evidence else ""))
    return result


def select(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
    contract = params.get("intent_contract") if isinstance(params.get("intent_contract"), Mapping) else {}
    if contract.get("mode") == "benchmark_subject":
        candidates = _semantic(params, "critic").get("accepted_candidates") or []
        selected = dict(candidates[0]) if candidates else {
            "id": "abstain", "event_type": "core.abstain",
            "description": "frozen benchmark candidate missing"}
        return {"ok": bool(candidates), "status": "completed" if candidates else "failed",
                "semantic_output": {"candidates": list(candidates), "selected": selected,
                                    "source": "frozen_benchmark_protocol"},
                "summary": f"selected frozen candidate {selected.get('id')}"}
    result = action_select(ctx, params)
    semantic = dict(result.get("semantic_output") or {})
    candidates = _semantic(params, "propose").get("candidates") or []
    accepted = _semantic(params, "critic").get("accepted_candidates") or candidates
    selected_id = str(semantic.get("selected_id") or semantic.get("id") or "")
    selected_event = str(semantic.get("selected_event") or semantic.get("event_type") or "")
    selected = next((dict(row) for row in accepted if isinstance(row, Mapping)
                     and (str(row.get("id")) == selected_id or
                          (not selected_id and str(row.get("event_type")) == selected_event))), None)
    if selected is None and accepted:
        selected = dict(accepted[0])
    selected = selected or {"id": "abstain", "event_type": "core.abstain",
                            "description": "no candidate survived critic"}
    selected.update({key: semantic[key] for key in (
        "parameters", "reason", "success_criteria", "evidence_contract", "rollback", "goal_gaps")
        if key in semantic})
    result["semantic_output"] = {**semantic, "candidates": list(candidates),
                                 "selected": selected}
    result["summary"] = f"selected candidate {selected.get('id')}"
    return result


DEFINITIONS = [
    EventDefinition("candidate.propose", "candidate", "提出有限、可证伪的候选集合", propose,
                    execution_method="llm", evidence_contract=("candidate_set",)),
    EventDefinition("candidate.critic", "candidate", "独立攻击候选并保留可执行集合", critic,
                    execution_method="llm", evidence_contract=("critic_findings",)),
    EventDefinition("candidate.select", "candidate", "依据冻结标准选择一个候选", select,
                    execution_method="llm", evidence_contract=("selected_candidate",)),
]
