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
    local_evidence_paths,
    local_evidence_research,
    needs_external_retrieval,
    profile_of,
    quick_enabled_flag,
)
from partner.routing.planner import build_plan, plan_action, precomputed_plan
from partner.routing.read_intent import request_is_read_only

__all__ = [
    "DEEP", "DIRECT_ANSWER", "MODES", "PROFILES", "PROJECT_ITERATION", "QUICK",
    "RULES_PATH", "TurnDecision", "build_plan", "classify_request",
    "intent_contract_of", "is_quick", "load_rules", "needs_external_retrieval",
    "plan_action", "precomputed_plan", "profile_of", "quick_enabled_flag",
    "local_evidence_paths", "local_evidence_research", "request_is_read_only",
]
