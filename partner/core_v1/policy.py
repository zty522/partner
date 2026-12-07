"""Deterministic trigger policy for project, learning and self-evolution routes."""
from __future__ import annotations

from dataclasses import dataclass

from .models import Route, TypedJudgment


@dataclass(frozen=True)
class TriggerEvidence:
    user_authorized: bool = False
    objective_complete: bool = False
    settled: bool = False
    new_evidence: bool = False
    executable_next_action: bool = False
    budget_remaining: bool = False
    repeated_falsified_route: bool = False
    retry_execution: bool = False
    epistemic_gap: bool = False
    external_evidence_can_resolve: bool = False
    mechanism_defect: bool = False
    reproducible_defect: bool = False
    independent_evaluator: bool = False
    scientific_negative_result: bool = False
    data_scarcity: bool = False
    # (2026-10-25, 问题79 四性软编码) 批判/探索/创新由 LLM 在 reflect/continuation
    # 中软判定，代码只按优先级路由、不硬编码具体内容：
    critical_gap_remaining: bool = False   # 批判性：本轮最大缺陷未解 → 不得浅停
    exploration_needed: bool = False       # 探索性：存在需外部资料/新方法才能推进的方向
    novel_approach_available: bool = False # 创新性：已形成本轮未尝试过的新方法/新思路


@dataclass(frozen=True)
class RouteDecision:
    route: Route
    reason: str
    jev_agrees: bool | None = None


def _jev_route(judgment: TypedJudgment | None) -> str:
    if judgment is None or judgment.status != "completed":
        return ""
    answer = judgment.answers.get("route") if isinstance(judgment.answers, dict) else None
    return str(answer.get("choice") or "") if isinstance(answer, dict) else ""


def route_next(evidence: TriggerEvidence, judgment: TypedJudgment | None = None) -> RouteDecision:
    """Choose a route from measured facts; Jev is recorded only as agreement.

    (2026-10-25, 问题79 四性软编码) 浅停根因修复：此前 objective_complete 即
    COMPLETE——verify 一过就停，无批判驱动深挖。现在：
      - objective_complete 仅当 LLM 判定无批判性缺口（critical_gap_remaining=False）
        才真正完成；仍有未解缺陷 → 优先继续（坚持性）。
      - 探索性方向存在且外部证据可解 → ACTIVE_LEARNING 优先。
      - 已形成未尝试过的新方法（novel_approach_available）且可执行 → 继续（创新性）。
      - 批判缺口、探索方向、新方法全部由 LLM 软输出，代码不硬编码具体内容。

    The ordering is intentional.  Verified completion closes the goal.  A Partner
    defect may trigger self-evolution only with a reproducer and independent
    evaluator.  Missing knowledge may trigger active learning only when external
    evidence can resolve it.  Negative science and data scarcity never become a
    software self-repair request.
    """
    if evidence.objective_complete and evidence.settled:
        if not evidence.critical_gap_remaining:
            chosen = Route.COMPLETE
            reason = "objective has settlement-backed completion evidence and no critical gap remains"
        elif (evidence.executable_next_action and evidence.budget_remaining
              and not evidence.repeated_falsified_route
              and (evidence.new_evidence or evidence.novel_approach_available)):
            # 批判性：完成但仍有未解缺陷 → 不许浅停，必须带下一步继续（坚持性）
            chosen = Route.CONTINUE_PROJECT
            reason = ("objective looks complete but a critical gap remains; "
                      "continue with the next bounded step instead of stopping shallowly"
                      if evidence.novel_approach_available else
                      "objective looks complete but a critical gap remains; continue with a concrete next step")
        else:
            chosen = Route.COMPLETE
            reason = "objective has settlement-backed completion evidence; no executable bounded continuation available"
    elif (evidence.mechanism_defect and evidence.reproducible_defect
          and evidence.independent_evaluator
          and not evidence.scientific_negative_result and not evidence.data_scarcity):
        chosen = Route.SELF_EVOLUTION
        reason = "reproducible Partner mechanism defect has an independent evaluator"
    elif (evidence.epistemic_gap and evidence.external_evidence_can_resolve
          and not evidence.mechanism_defect):
        chosen = Route.ACTIVE_LEARNING
        reason = "external evidence can resolve the identified epistemic gap"
    elif (evidence.exploration_needed and evidence.external_evidence_can_resolve
          and not evidence.mechanism_defect):
        # 探索性：存在明确外部探索方向（文献/新方法）→ 主动学习检索
        chosen = Route.ACTIVE_LEARNING
        reason = "an exploration direction exists that external literature/methods can advance"
    elif (evidence.user_authorized and evidence.settled
          and evidence.executable_next_action and evidence.budget_remaining
          and not evidence.repeated_falsified_route
          and (evidence.new_evidence or evidence.retry_execution
               or evidence.novel_approach_available)):
        chosen = Route.CONTINUE_PROJECT
        reason = ("settled evidence supports one bounded executable project iteration"
                  if evidence.new_evidence else
                  "a novel untried approach is available; continue with a bounded execution"
                  if evidence.novel_approach_available else
                  "previous iteration failed with a concrete next step; retry a bounded execution")
    else:
        chosen = Route.WAITING
        reason = "no deterministic trigger contract is fully satisfied"
    advice = _jev_route(judgment)
    return RouteDecision(chosen, reason, None if not advice else advice == chosen.value)
