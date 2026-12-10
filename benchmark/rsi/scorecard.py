"""RSI scorecard: aggregate benchmark receipts into gateable metrics."""
from __future__ import annotations

from typing import Any, Dict, Iterable, List


def summarize(receipts: Iterable[Dict[str, Any]], *, seconds: float = 0.0) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = [dict(row) for row in receipts if isinstance(row, dict)]
    total = len(rows)
    passed = sum(1 for row in rows if row.get("ok") is True)
    scores = [float(row.get("score") or 0.0) for row in rows]
    regressions = [str(row.get("task_id")) for row in rows if row.get("ok") is not True]
    return {
        "schema_version": 1,
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate": (passed / total) if total else 0.0,
        "score_mean": (sum(scores) / len(scores)) if scores else 0.0,
        "regressions": regressions,
        "seconds": round(float(seconds), 3),
    }


def delta(baseline: Dict[str, Any], current: Dict[str, Any]) -> Dict[str, Any]:
    def _num(value: Any) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    before = _num(baseline.get("pass_rate"))
    after = _num(current.get("pass_rate"))
    return {
        "pass_rate_delta": round(after - before, 6),
        "regressed_tasks": sorted(set(current.get("regressions") or [])),
    }


__all__ = ["delta", "summarize"]
