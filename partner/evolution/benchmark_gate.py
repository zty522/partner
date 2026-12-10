"""Promotion-level benchmark gate (pure decision helper).

The production apply path enforces the benchmark gate itself; this helper also
lets ``self_evolution.promotion_decide`` downgrade a promotion when a benchmark
report is supplied (or when the caller requires one).  LLM-free.
"""
from __future__ import annotations

from typing import Any, Dict, Optional


def evaluate_candidate(report: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(report, dict) or not report:
        return {"ok": False, "reasons": ["no benchmark report"], "domains": {}}
    try:
        from benchmark.rsi import gates

        return gates.evaluate_report(report)
    except Exception as exc:  # noqa: BLE001 - gate failure must fail closed
        return {"ok": False, "reasons": [f"benchmark gate error: {type(exc).__name__}: {exc}"],
                "domains": {}}


def apply_gate(decision: Dict[str, Any], report: Optional[Dict[str, Any]], *,
               require: bool = False) -> Dict[str, Any]:
    """Attach the benchmark scorecard gate to a promotion decision.

    - non-promoted decisions are returned untouched;
    - promoted + report: keep promoted only when the gate passes;
    - promoted + no report: downgrade only when ``require`` is true.
    """

    value = dict(decision or {})
    if str(value.get("status") or "") != "promoted":
        return value
    gate = evaluate_candidate(report)
    value["benchmark_gate"] = gate
    if not gate.get("ok") and (report is not None or require):
        value["status"] = "inconclusive"
        value["evolution_delta"] = False
        value["reason"] = ("benchmark gate failed: "
                           + "; ".join(gate.get("reasons") or ["no benchmark report"]))
    return value


__all__ = ["apply_gate", "evaluate_candidate"]
