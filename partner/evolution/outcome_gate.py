"""Outcome-based promotion gate (arXiv 2604.18131).

Training LLM Agents for Spontaneous, Reward-Free Self-Evolution via World
Knowledge Exploration (2026-04) uses an outcome-based reward mechanism: the
reward measures how much the agent's self-generated change improves the success
rate on downstream tasks, rather than rewarding intermediate/process signals.

Here the "downstream task" is the real business run of a self-evolution
candidate: promotion must be judged by outcome evidence (actual business
artifacts + business_delta), not by process evidence (tests / intermediate
files) alone.

Deterministic and LLM-free.
"""
from __future__ import annotations

from typing import Any

# Filenames that count as downstream outcome artifacts (business result files),
# as opposed to pure process/test files.
_OUTCOME_NAME_MARKS = (
    "grouped_metrics", "comparison", "执行结果", "调研结论", "execution_contract",
    "prediction_vs_actual", "error_comparison", "result", "report",
)


def _is_outcome_ref(ref: str) -> bool:
    name = str(ref or "").lower()
    if name.endswith((".csv", ".json", ".md")) and any(m in name for m in _OUTCOME_NAME_MARKS):
        return True
    return False


def outcome_gate(business_delta: Any, outcome_refs: list[str]) -> tuple[bool, str]:
    """Return (ok, reason).  Promote requires both a confirmed business delta
    and at least one downstream outcome artifact; tests alone are not enough.
    """
    refs = list(outcome_refs or [])
    has_delta = bool(business_delta)
    outcome_evidence = [r for r in refs if _is_outcome_ref(r)]
    if not has_delta:
        return False, "outcome_based: business_delta 未确认（True），不能以过程信号晋升"
    if not outcome_evidence:
        return False, ("outcome_based: 仅有过程/测试证据，无下游 outcome 产物"
                       "（business_delta=True 但 outcome_evidence 为空）")
    return True, ""


def outcome_gate_for(comparison: dict[str, Any], business_delta: Any,
                     evidence_refs: list[str]) -> tuple[bool, str]:
    """Convenience wrapper: outcome evidence = comparison.outcome_evidence or
    business artifacts inside evidence_refs."""
    refs = list(comparison.get("outcome_evidence") or []) + list(evidence_refs or [])
    return outcome_gate(business_delta, refs)
