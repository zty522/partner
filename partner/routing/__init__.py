"""Turn routing: one place that decides mode, profile and plan shape.

Public surface:

    classify_request(text, recent_messages=()) -> TurnDecision
    needs_external_retrieval(text) -> bool
    profile_of(params) / is_quick(params)
    build_plan(text, profile) / precomputed_plan(text, decision)

Keyword tables and profile behaviour live in ``rules.json`` next to this file.
"""

from partner.routing.classifier import (
    DEEP,
    DIRECT_ANSWER,
    MODES,
    PROFILES,
    PROJECT_ITERATION,
    QUICK,
    RULES_PATH,
    TurnDecision,
    classify_request,
    intent_contract_of,
    is_quick,
    load_rules,
    needs_external_retrieval,
    research_fast_request,
    profile_of,
    quick_enabled_flag,
)
from partner.routing.planner import build_plan, plan_action, precomputed_plan

__all__ = [
    "DEEP", "DIRECT_ANSWER", "MODES", "PROFILES", "PROJECT_ITERATION", "QUICK",
    "RULES_PATH", "TurnDecision", "build_plan", "classify_request",
    "intent_contract_of", "is_quick", "load_rules", "needs_external_retrieval",
    "plan_action", "precomputed_plan", "profile_of", "quick_enabled_flag",
]
