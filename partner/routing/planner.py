"""Deterministic plan builders for the two execution profiles.

The entry decision either asks the model for a plan (deep) or takes the plan
from here (quick and every rule-classified local action).  Keeping the builder
next to the classifier means the plan format lives with the routing rules
instead of inside an event handler.
"""

from __future__ import annotations

from typing import Any, Mapping

from partner.routing.classifier import DEEP, QUICK, TurnDecision, load_rules

MAX_STEP_CHARS = 400
MAX_STEPS = 8


def _clean_step(value: Any, limit: int = MAX_STEP_CHARS) -> str:
    return " ".join(str(value or "").split())[:limit]


def build_plan(text: str, profile: str = DEEP, *, research_intent: bool = False,
               rules: Mapping[str, Any] | None = None) -> list[str]:
    """Return a bounded plan for one message."""
    rules = rules or load_rules()
    request = _clean_step(text)
    templates = ((rules.get("profiles") or {}).get(profile) or {}).get("plan_steps") or []
    if profile == QUICK:
        template = [str(row) for row in templates] or ["执行并核验：{request}"]
        steps = [row.format(request=request) for row in template if str(row).strip()]
        return [_clean_step(step) for step in steps if _clean_step(step)] or [f"执行并核验：{request}"]
    steps: list[str] = []
    if research_intent:
        steps.append("检索并记录外部资料，标注来源")
    steps.extend(str(row).format(request=request) for row in templates if str(row).strip())
    if not steps:
        steps = [
            "理解请求并确认边界",
            f"收集完成这份请求所需的证据：{request}",
            "执行核心动作并记录回执",
            "核验结果与证据",
            "形成结论并交付",
        ]
    return [_clean_step(step) for step in steps[:MAX_STEPS] if _clean_step(step)]


def plan_action(plan: list[str] | tuple[str, ...]) -> str:
    """Flatten a plan into the ``action`` string used by the flow."""
    rows = [_clean_step(step, 400) for step in (plan or []) if _clean_step(step, 400)]
    return "；".join(rows)[:2000]


def precomputed_plan(text: str, decision: TurnDecision | Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Payload for ``intent_contract["precomputed_plan"]`` blocks."""
    if isinstance(decision, TurnDecision):
        profile, research = decision.profile, decision.research_intent
    else:
        data = decision or {}
        profile = str(data.get("profile") or DEEP)
        research = bool(data.get("research_intent"))
    profile = profile if profile in (QUICK, DEEP) else DEEP
    steps = build_plan(text, profile, research_intent=research)
    return {
        "steps": steps,
        "action": plan_action(steps),
        "profile": profile,
        "research_intent": research,
        "source": "routing.plan",
    }


__all__ = ["build_plan", "plan_action", "precomputed_plan"]
