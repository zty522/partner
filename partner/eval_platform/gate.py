"""CI gate for evaluation runs.

A gate decision is mechanical and fail-closed:

* an empty/malformed run is an **error** (exit 2), never a pass;
* every requirement must hold for **pass** (exit 0);
* any failed requirement is **fail** (exit 1);
* when a base run is supplied, regressions are counted from
  :func:`partner.eval_platform.compare.compare_runs` and must stay within
  ``max_regressions`` (default 0).

Evidence JSON is separate from the decision and always records the
evidence-gate adapter boundary (empty slot in this version), so a reader can
tell which verdicts came from deterministic eval-platform checks.
"""
from __future__ import annotations

import platform as _platform
import time
import uuid
from typing import Any, Mapping

from .gate_adapter import EvidenceGateAdapter
from .compare import compare_runs
from .models import (
    EVAL_SCHEMA_VERSION,
    EVIDENCE_FORMAT,
    EXIT_GATE_ERROR,
    EXIT_GATE_FAIL,
    EXIT_GATE_PASS,
    GATE_ERROR,
    GATE_FAIL,
    GATE_FORMAT,
    GATE_PASS,
    now_iso,
)

DEFAULT_THRESHOLDS: dict[str, Any] = {
    "min_pass_rate": 1.0,
    "max_failures": 0,
    "max_duration_ms": None,
    "max_cost_usd": None,
    "max_regressions": 0,
    "required_checks": [],
}


def merge_thresholds(
    suite: Mapping[str, Any] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    thresholds = dict(DEFAULT_THRESHOLDS)
    if isinstance(suite, Mapping) and isinstance(suite.get("gate"), Mapping):
        for key, value in suite["gate"].items():
            if key in thresholds:
                thresholds[key] = value
    if isinstance(overrides, Mapping):
        for key, value in overrides.items():
            if key in thresholds and value is not None:
                thresholds[key] = value
    if thresholds.get("required_checks") is None:
        thresholds["required_checks"] = []
    return thresholds


def evaluate_gate(
    run: Mapping[str, Any] | None,
    *,
    suite: Mapping[str, Any] | None = None,
    base_run: Mapping[str, Any] | None = None,
    thresholds: Mapping[str, Any] | None = None,
    comparison: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate gate requirements; returns a decision dict with exit_code."""
    active = merge_thresholds(suite, thresholds)
    requirements: list[dict[str, Any]] = []
    reasons: list[str] = []

    def require(name: str, ok: bool, actual: Any = None, expected: Any = None,
                detail: str = "") -> None:
        requirements.append({"name": name, "ok": bool(ok), "actual": actual,
                             "expected": expected, "detail": detail})
        if not ok:
            reasons.append(f"{name}: expected {expected!r}, got {actual!r}" + (f" ({detail})" if detail else ""))

    if not isinstance(run, Mapping) or not isinstance(run.get("summary"), Mapping):
        require("run_valid", False, actual="missing/empty run", expected="run result with summary")
        return _decision(run, active, requirements, reasons, comparison, error=True)

    summary = run["summary"]
    total = int(summary.get("total") or 0)
    passed = int(summary.get("passed") or 0)
    failed = int(summary.get("failed") or 0)
    pass_rate = float(summary.get("pass_rate") or 0.0)
    cost = run.get("cost") if isinstance(run.get("cost"), Mapping) else {}
    duration_ms = float(run.get("duration_ms") or 0.0)
    cost_usd = float(cost.get("cost_usd") or 0.0)
    checks = {str(c.get("check_id")): c for c in (run.get("checks") or [])}

    require("evidence_present", total > 0, actual=total, expected=">=1 check",
            detail="a gate cannot pass on an empty run")
    if total == 0:
        # Empty/malformed evidence is an infrastructure error (exit 2), never a
        # plain threshold failure and never a pass.
        return _decision(run, active, requirements, reasons, comparison, error=True)
    require("run_ok", bool(summary.get("ok")) and failed == 0, actual={"ok": summary.get("ok"), "failed": failed},
            expected={"ok": True, "failed": 0})
    min_rate = active.get("min_pass_rate")
    if min_rate is not None:
        require("min_pass_rate", pass_rate >= float(min_rate), actual=round(pass_rate, 6),
                expected=f">={float(min_rate)}")
    max_failures = active.get("max_failures")
    if max_failures is not None:
        require("max_failures", failed <= int(max_failures), actual=failed,
                expected=f"<={int(max_failures)}")
    max_duration = active.get("max_duration_ms")
    if max_duration is not None:
        require("max_duration_ms", duration_ms <= float(max_duration), actual=round(duration_ms, 3),
                expected=f"<={float(max_duration)}")
    max_cost = active.get("max_cost_usd")
    if max_cost is not None:
        require("max_cost_usd", cost_usd <= float(max_cost), actual=round(cost_usd, 6),
                expected=f"<={float(max_cost)}")
    required_checks = list(active.get("required_checks") or [])
    if required_checks:
        missing = [cid for cid in required_checks if cid not in checks]
        failing = [cid for cid in required_checks if cid in checks and not checks[cid].get("ok")]
        require("required_checks", not missing and not failing,
                actual={"missing": missing, "failing": failing},
                expected={"missing": [], "failing": []})

    if base_run is not None:
        active_comparison = comparison if isinstance(comparison, Mapping) else compare_runs(base_run, run)
        max_regressions = int(active.get("max_regressions") or 0)
        regressions = list(active_comparison.get("regressions") or [])
        require("comparison_comparable", bool(active_comparison.get("comparable")),
                actual=active_comparison.get("comparable"), expected=True,
                detail=f"base={base_run.get('suite_id')} candidate={run.get('suite_id')}")
        require("max_regressions", len(regressions) <= max_regressions, actual=len(regressions),
                expected=f"<={max_regressions}",
                detail=", ".join(str(r.get("check_id")) for r in regressions[:10]))
        comparison = active_comparison

    return _decision(run, active, requirements, reasons, comparison, error=False)


def _decision(
    run: Mapping[str, Any] | None,
    thresholds: Mapping[str, Any],
    requirements: list[dict[str, Any]],
    reasons: list[str],
    comparison: Mapping[str, Any] | None,
    *,
    error: bool,
) -> dict[str, Any]:
    if error:
        verdict, exit_code = GATE_ERROR, EXIT_GATE_ERROR
    elif any(not req["ok"] for req in requirements):
        verdict, exit_code = GATE_FAIL, EXIT_GATE_FAIL
    else:
        verdict, exit_code = GATE_PASS, EXIT_GATE_PASS
    run = run if isinstance(run, Mapping) else {}
    return {
        "format": GATE_FORMAT,
        "created_at": now_iso(),
        "verdict": verdict,
        "exit_code": exit_code,
        "run_id": run.get("run_id"),
        "suite_id": run.get("suite_id"),
        "suite_version": run.get("suite_version"),
        "base_run_id": (comparison or {}).get("base", {}).get("run_id") if isinstance(comparison, Mapping) else None,
        "requirements": requirements,
        "reasons": reasons,
        "thresholds": dict(thresholds),
        "comparison_verdict": (comparison or {}).get("verdict") if isinstance(comparison, Mapping) else None,
        "regressions": len((comparison or {}).get("regressions") or []) if isinstance(comparison, Mapping) else None,
    }


def build_evidence(
    run: Mapping[str, Any],
    decision: Mapping[str, Any],
    *,
    suite: Mapping[str, Any] | None = None,
    comparison: Mapping[str, Any] | None = None,
    gate_adapter: EvidenceGateAdapter | None = None,
) -> dict[str, Any]:
    """Build a self-contained evidence JSON for one gate decision."""
    adapter = gate_adapter or EvidenceGateAdapter()
    evidence_id = f"ev_gate_{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}_{uuid.uuid4().hex[:6]}"
    checks = [
        {k: c.get(k) for k in (
            "check_id", "impl", "kind", "ok", "severity", "weight", "duration_ms",
            "detail_digest", "error",
        )}
        for c in (run.get("checks") or [])
    ]
    evidence = {
        "format": EVIDENCE_FORMAT,
        "evidence_id": evidence_id,
        "created_at": now_iso(),
        "gate": dict(decision),
        "run": {
            "run_id": run.get("run_id"),
            "suite_id": run.get("suite_id"),
            "suite_version": run.get("suite_version"),
            "suite_digest": run.get("suite_digest"),
            "checks_digest": run.get("checks_digest"),
            "result_sha256": run.get("result_sha256"),
            "created_at": run.get("created_at"),
            "seed": run.get("seed"),
            "config": run.get("config") or {},
            "summary": run.get("summary") or {},
            "duration_ms": run.get("duration_ms"),
            "cost": run.get("cost") or {},
        },
        "checks": checks,
        "comparison": dict(comparison) if isinstance(comparison, Mapping) else None,
        "suite": {
            "suite_id": (suite or {}).get("suite_id") or run.get("suite_id"),
            "suite_version": (suite or {}).get("suite_version") or run.get("suite_version"),
            "digest": (suite or {}).get("_digest") or run.get("suite_digest"),
            "checks_digest": (suite or {}).get("_checks_digest") or "",
        } if suite else None,
        "gate_adapter": adapter.boundary_info(),
        "environment": {
            "eval_platform_schema": EVAL_SCHEMA_VERSION,
            "python": _platform.python_version(),
            "platform": _platform.system(),
        },
        "reproduce": {
            "run": f"python -m partner.eval_platform run {run.get('suite_id')} --version {run.get('suite_version')} --gate --json",
            "report": f"python -m partner.eval_platform report --run {run.get('run_id')}",
            "gate": f"python -m partner.eval_platform gate --run {run.get('run_id')} --json",
            "replay": f"python -m partner.eval_platform replay --run {run.get('run_id')}",
        },
    }
    return evidence


__all__ = [
    "DEFAULT_THRESHOLDS",
    "build_evidence",
    "evaluate_gate",
    "merge_thresholds",
]
