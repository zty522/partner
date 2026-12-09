"""``eval`` task executor: run checks and record a promotion decision.

A task graph node of kind ``eval`` carries its request in ``task.input``::

    {"candidate_id": "cand_abc", "checks": ["frozen_contracts", "architecture", "tests"],
     "notes": "optional free text"}

The executor returns the scheduler's ``(status, output, evidence, error)``
quadruple.  A promoted candidate -> ``succeeded``; a rejected one -> ``failed``
with the gate reasons; an inconclusive evaluation -> ``failed`` too (a task that
cannot decide must not look successful), but the evidence records say
``inconclusive`` so a reader can tell the two apart.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Tuple, Union

from partner.eval.gate import INCONCLUSIVE, PROMOTE, PromotionGate


def run_eval_task(
    workspace: Union[str, Path],
    task_input: Dict[str, Any],
    *,
    gate: Any = None,
) -> Tuple[str, Dict[str, Any], Dict[str, Any], str]:
    """Execute one ``eval`` task and return ``(status, output, evidence, error)``."""
    payload = dict(task_input or {})
    candidate_id = str(payload.get("candidate_id") or "").strip()
    if not candidate_id:
        return ("failed", {}, {}, "eval task requires candidate_id")
    checks = payload.get("checks") or None
    active_gate = gate if gate is not None else PromotionGate(workspace)
    decision = active_gate.evaluate(
        candidate_id,
        required=checks,
        notes=str(payload.get("notes") or ""),
    )
    output = {
        "candidate_id": decision.candidate_id,
        "decision": decision.decision,
        "checks": decision.checks,
        "reasons": decision.reasons,
    }
    evidence = {
        "evidence_ids": list(decision.evidence_ids),
        "candidate_id": decision.candidate_id,
        "decision": decision.decision,
    }
    if decision.decision == PROMOTE:
        return ("succeeded", output, evidence, "")
    if decision.decision == INCONCLUSIVE:
        return ("failed", output, evidence, "evaluation inconclusive: " + "; ".join(decision.reasons)[:400])
    return ("failed", output, evidence, "candidate rejected: " + "; ".join(decision.reasons)[:400])


__all__ = ["run_eval_task"]
