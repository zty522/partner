"""Critic evidence must come from a source independent of candidate generation."""
from __future__ import annotations

from partner.evolution.review_policy import (
    RULES_SOURCE,
    independent_reviewer,
    review_allows_promotion,
    review_sources,
    rule_review,
)


def _generator(provider="adream", model="deepseek-flash"):
    return {"kind": "model", "provider": provider, "model": model}


def _review(source, accepted=True):
    return {"accepted": accepted, "reviewer_source": source,
            "problems": [], "auxiliary_source": {}}


def test_same_source_review_is_not_independent_and_cannot_promote():
    gen = _generator()
    same = {"kind": "model", "provider": "adream", "model": "deepseek-flash"}
    assert independent_reviewer(gen, same) is False
    ok, reason = review_allows_promotion(_review(same), gen)
    assert ok is False and "same-source" in reason


def test_different_model_review_is_independent_and_can_promote():
    gen = _generator()
    other = {"kind": "model", "provider": "deepseek", "model": "deepseek-v4-flash"}
    assert independent_reviewer(gen, other) is True
    ok, _ = review_allows_promotion(_review(other), gen)
    assert ok is True


def test_rules_reviewer_is_independent_and_records_source():
    gen = _generator()
    candidate = {"unified_diff": "diff --git a/x b/x", "target_files": ["partner/x.py"],
                 "success_criteria": ["test passes"], "rollback": "git revert"}
    result = review_sources(candidate, gen, gen)
    assert result["accepted"] is True
    assert result["reviewer_source"]["kind"] == "rules"
    assert result["reviewer_source"]["rule_set"]
    assert result["independent"] is True
    assert result["auxiliary_independent"] is False
    ok, _ = review_allows_promotion(result, gen)
    assert ok is True


def test_rules_reviewer_rejects_incomplete_candidate():
    candidate = {"unified_diff": "", "target_files": [], "success_criteria": []}
    rules = rule_review(candidate)
    assert rules["accepted"] is False and rules["problems"]
    ok, reason = review_allows_promotion(rules, _generator())
    assert ok is False


def test_missing_review_is_rejected():
    ok, reason = review_allows_promotion({}, _generator())
    assert ok is False and "missing" in reason
