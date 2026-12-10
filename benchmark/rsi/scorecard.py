"""RSI scorecard: aggregate benchmark receipts into gateable metrics."""
from __future__ import annotations

from typing import Any, Dict, Iterable, List


def summarize(receipts: Iterable[Dict[str, Any]], *, seconds: float = 0.0) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = [dict(row) for row in receipts if isinstance(row, dict)]
    total = len(rows)
    passed = sum(1 for row in rows if row.get("ok") is True)
    scores = [float(row.get("score") or 0.0) for row in rows]
    regressions = [str(row.get("task_id")) for row in rows if row.get("ok") is not True]
    domains: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        task_id = str(row.get("task_id") or "")
        domain = task_id.split("/", 1)[0] if "/" in task_id else "other"
        bucket = domains.setdefault(domain, {"total": 0, "passed": 0, "scores": [],
                                             "regressions": []})
        bucket["total"] += 1
        if row.get("ok") is True:
            bucket["passed"] += 1
        else:
            bucket["regressions"].append(task_id)
        bucket["scores"].append(float(row.get("score") or 0.0))
    domain_summary = {
        name: {"total": value["total"], "passed": value["passed"],
               "pass_rate": (value["passed"] / value["total"]) if value["total"] else 0.0,
               "score_mean": (sum(value["scores"]) / len(value["scores"])) if value["scores"] else 0.0,
               "regressions": value["regressions"]}
        for name, value in sorted(domains.items())
    }
    return {
        "schema_version": 1,
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate": (passed / total) if total else 0.0,
        "score_mean": (sum(scores) / len(scores)) if scores else 0.0,
        "regressions": regressions,
        "domains": domain_summary,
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
    before_domains = dict(baseline.get("domains") or {})
    after_domains = dict(current.get("domains") or {})
    domain_delta = {}
    for name in sorted(set(before_domains) | set(after_domains)):
        b = _num((before_domains.get(name) or {}).get("pass_rate"))
        a = _num((after_domains.get(name) or {}).get("pass_rate"))
        domain_delta[name] = round(a - b, 6)
    return {
        "pass_rate_delta": round(after - before, 6),
        "domain_pass_rate_delta": domain_delta,
        "regressed_tasks": sorted(set(current.get("regressions") or [])),
    }


__all__ = ["delta", "summarize"]
