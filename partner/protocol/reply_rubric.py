"""Deterministic rubric judge for the too-brief reply class (T9).

Rubric draft (needs user approval): conclusion first, at least 3 sentences for
explanations, one reason/evidence/limitation, no internal mechanics.  The judge
is deterministic (no model), so T9 replay has 0 model calls and is reproducible.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from typing import Any

SENTENCE_SPLIT = re.compile(r"[。！？!?]+|\n+")
REASON_MARKERS = ("因为", "原因", "依据", "例如", "比如", "限制", "风险", "所以", "因此",
                  "前提", "取决于", "意味着", "也就是", "简单说", "换句话说")
INTERNAL_MARKERS = ("JSON", "mode=", "flow_type", "protocol_version", "job_", "event_id", "sha256")


@dataclass(frozen=True)
class RubricResult:
    label: str
    sentences: int
    length: int
    has_reason: bool
    has_internal: bool
    checks: dict[str, bool]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_reply(text: str, *, min_sentences: int = 3) -> dict[str, Any]:
    value = str(text or "").strip()
    parts = [p.strip() for p in SENTENCE_SPLIT.split(value) if p.strip()]
    sentences = len(parts)
    has_reason = any(marker in value for marker in REASON_MARKERS)
    has_internal = any(marker in value for marker in INTERNAL_MARKERS)
    checks = {
        "non_empty": bool(value),
        "conclusion_first": bool(parts),
        "min_sentences": sentences >= min_sentences,
        "has_reason_or_limitation": has_reason,
        "no_internal_mechanics": not has_internal,
    }
    adequate = checks["non_empty"] and checks["min_sentences"] and checks["has_reason_or_limitation"] and checks["no_internal_mechanics"]
    return RubricResult(
        label="adequate" if adequate else "brief",
        sentences=sentences, length=len(value), has_reason=has_reason,
        has_internal=has_internal, checks=checks,
    ).as_dict()


def evaluate_cases(cases: list[dict[str, Any]], *, min_sentences: int = 3) -> dict[str, Any]:
    rows = []
    for case in cases:
        result = evaluate_reply(str(case.get("reply") or case.get("snapshot", {}).get("reply") or ""),
                                min_sentences=min_sentences)
        rows.append({"case_id": case.get("case_id"), "user_label": case.get("user_label"),
                     "prelabel": (case.get("agent_prelabel") or {}).get("label"),
                     "observed": (case.get("observed") or [{}])[-1].get("value") if case.get("observed") else None,
                     "rubric": result})
    return {"n": len(rows), "rows": rows,
            "adequate": sum(1 for r in rows if r["rubric"]["label"] == "adequate"),
            "brief": sum(1 for r in rows if r["rubric"]["label"] == "brief")}


__all__ = ["evaluate_reply", "evaluate_cases", "REASON_MARKERS", "INTERNAL_MARKERS"]
