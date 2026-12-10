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


def fast_suite_passed(report: Dict[str, Any]) -> Tuple[bool, str]:
    """CI/daemon gate for the deterministic fast suite."""
    baselines = load_baselines().get("fast_suite") or {}
    min_pass_rate = float(baselines.get("min_pass_rate", 1.0))
    max_seconds = float(baselines.get("max_seconds", 180))
    summary = report.get("summary") or {}
    pass_rate = float(summary.get("pass_rate") or 0.0)
    seconds = float(summary.get("seconds") or 0.0)
    if pass_rate + 1e-9 < min_pass_rate:
        return False, f"fast suite pass_rate {pass_rate:.3f} < {min_pass_rate:.3f}"
    if seconds > max_seconds:
        return False, f"fast suite took {seconds:.1f}s > {max_seconds:.1f}s"
    return True, ""


__all__ = ["fast_suite_passed", "load_baselines"]
