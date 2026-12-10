"""Benchmark gates shared by promotion and the evolution daemon."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Tuple

BASELINES = Path(__file__).resolve().parent / "baselines.json"


def load_baselines() -> Dict[str, Any]:
    try:
        return json.loads(BASELINES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def evaluate_report(report: Dict[str, Any]) -> Dict[str, Any]:
    """Scorecard gate: overall pass rate/time + every declared domain threshold."""

    baselines = load_baselines().get("fast_suite") or {}
    min_pass_rate = float(baselines.get("min_pass_rate", 1.0))
    max_seconds = float(baselines.get("max_seconds", 180))
    domain_min = {str(k): float(v) for k, v in (baselines.get("domains") or {}).items()}
    summary = report.get("summary") or {}
    pass_rate = float(summary.get("pass_rate") or 0.0)
    seconds = float(summary.get("seconds") or 0.0)
    reasons: list[str] = []
    if pass_rate + 1e-9 < min_pass_rate:
        reasons.append(f"fast suite pass_rate {pass_rate:.3f} < {min_pass_rate:.3f}")
    if seconds > max_seconds:
        reasons.append(f"fast suite took {seconds:.1f}s > {max_seconds:.1f}s")
    domain_results: Dict[str, Dict[str, Any]] = {}
    for name, minimum in sorted(domain_min.items()):
        row = (summary.get("domains") or {}).get(name) or {}
        actual = float(row.get("pass_rate") or 0.0)
        ok = actual + 1e-9 >= minimum
        domain_results[name] = {"pass_rate": actual, "min_pass_rate": minimum, "ok": ok}
        if not ok:
            reasons.append(f"domain {name} pass_rate {actual:.3f} < {minimum:.3f}")
    return {"ok": not reasons, "reasons": reasons, "pass_rate": pass_rate,
            "seconds": seconds, "domains": domain_results,
            "baselines": {"min_pass_rate": min_pass_rate, "max_seconds": max_seconds}}


def fast_suite_passed(report: Dict[str, Any]) -> Tuple[bool, str]:
    """CI/daemon gate for the deterministic fast suite (backwards-compatible)."""
    result = evaluate_report(report)
    return bool(result["ok"]), "; ".join(result["reasons"])


__all__ = ["evaluate_report", "fast_suite_passed", "load_baselines"]
