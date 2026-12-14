"""Independent review policy for self-evolution candidates.

Generation and review must not be the same source of judgment.  A deterministic
rule reviewer is always independent of a model-generated candidate; an LLM
critic is recorded as an auxiliary signal.  The promotion gate refuses to rely
on a review whose source equals the candidate generator's source.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

RULES_SOURCE = {
    "kind": "rules",
    "provider": "rules",
    "model": "deterministic-review-v1",
    "rule_set": "critic-rules-v1",
}


def _default_provider_from_workspace(workspace: str | Path | None) -> str:
    if not workspace:
        return ""
    try:
        data = json.loads((Path(workspace) / "config/api.json").read_text(encoding="utf-8"))
        return str(data.get("default_provider") or "")
    except (OSError, ValueError):
        return ""


def model_source(ctx: Any, workspace: str | Path | None = None) -> dict[str, str]:
    adapter = getattr(ctx, "adapter", None) or getattr(ctx, "model", None)
    model = str(getattr(adapter, "model", "") or "")
    provider = (os.environ.get("PARTNER_REVIEWER_PROVIDER")
                or os.environ.get("PARTNER_DEFAULT_PROVIDER")
                or _default_provider_from_workspace(workspace or getattr(ctx, "workspace", None)))
    return {"kind": "model", "provider": provider or "unknown", "model": model or "unknown"}


def same_source(left: Mapping[str, Any] | None, right: Mapping[str, Any] | None) -> bool:
    if not isinstance(left, Mapping) or not isinstance(right, Mapping):
        return False
    if str(left.get("kind") or "") != str(right.get("kind") or ""):
        return False
    return (str(left.get("provider") or "") == str(right.get("provider") or "")
            and str(left.get("model") or "") == str(right.get("model") or ""))


def independent_reviewer(generator_source: Mapping[str, Any] | None,
                         reviewer_source: Mapping[str, Any] | None) -> bool:
    if not isinstance(reviewer_source, Mapping) or not reviewer_source:
        return False
    if same_source(generator_source, reviewer_source):
        return False
    if str(reviewer_source.get("kind") or "") == "rules":
        return bool(reviewer_source.get("rule_set"))
    return True


def rule_review(candidate: Mapping[str, Any] | None) -> dict[str, Any]:
    candidate = candidate if isinstance(candidate, Mapping) else {}
    problems: list[str] = []
    diff = str(candidate.get("unified_diff") or "").strip()
    artifact = str(candidate.get("artifact_type") or "")
    workflow = candidate.get("workflow_document")
    if not diff and not (isinstance(workflow, Mapping) and workflow):
        problems.append("candidate has no unified_diff or workflow_document")
    targets = list(candidate.get("target_files") or [])
    if not targets and artifact != "workflow":
        problems.append("candidate declares no target_files")
    if not list(candidate.get("success_criteria") or []):
        problems.append("candidate declares no success_criteria")
    return {
        "accepted": not problems,
        "problems": problems,
        "missing_evidence": [],
        "required_changes": [],
        "rollback_trigger": str(candidate.get("rollback") or "git revert candidate patch"),
        "reviewer_source": dict(RULES_SOURCE),
        "independent": True,
    }


def review_sources(candidate: Mapping[str, Any] | None,
                   generator: Mapping[str, Any] | None,
                   auxiliary: Mapping[str, Any] | None) -> dict[str, Any]:
    """Build reviewer evidence: independent rules + auxiliary model signal."""

    rules = rule_review(candidate)
    return {
        "accepted": rules["accepted"],
        "problems": rules["problems"],
        "reviewer_source": dict(RULES_SOURCE),
        "independent": independent_reviewer(generator, RULES_SOURCE),
        "auxiliary_source": dict(auxiliary) if isinstance(auxiliary, Mapping) else {},
        "auxiliary_independent": independent_reviewer(generator, auxiliary),
    }


def review_allows_promotion(review: Mapping[str, Any] | None,
                            generator_source: Mapping[str, Any] | None) -> tuple[bool, str]:
    if not isinstance(review, Mapping) or not review:
        return False, "independent review evidence missing"
    source = review.get("reviewer_source")
    if not independent_reviewer(generator_source, source):
        return False, ("reviewer is same-source as candidate generator; "
                       "same-source review is only an auxiliary signal")
    if str(source.get("kind") or "") == "model" and review.get("accepted") is not True:
        return False, "independent reviewer did not accept the candidate"
    if str(source.get("kind") or "") == "rules" and review.get("accepted") is not True:
        return False, "deterministic reviewer rejected the candidate"
    return True, ""


__all__ = ["RULES_SOURCE", "model_source", "same_source", "independent_reviewer",
           "rule_review", "review_sources", "review_allows_promotion"]
