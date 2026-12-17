"""Run / suite-version comparison and regression detection."""
from __future__ import annotations

from typing import Any, Mapping

from .models import COMPARE_FORMAT, now_iso


def _summary_of(run: Mapping[str, Any]) -> dict[str, Any]:
    summary = run.get("summary") if isinstance(run.get("summary"), Mapping) else {}
    return {
        "ok": bool(summary.get("ok")),
        "total": int(summary.get("total") or 0),
        "passed": int(summary.get("passed") or 0),
        "failed": int(summary.get("failed") or 0),
        "pass_rate": float(summary.get("pass_rate") or 0.0),
        "weighted_score": float(summary.get("weighted_score") or 0.0),
    }


def compare_runs(
    base_run: Mapping[str, Any],
    candidate_run: Mapping[str, Any],
    *,
    suite_diff: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare a candidate run against a base run.

    * same ``suite_id`` (any version) -> comparable; added/removed checks are
      reported explicitly and failing added checks count as regressions.
    * different ``suite_id`` -> ``comparable: false``, verdict ``incomparable``.
    """
    base_checks = {str(c.get("check_id")): c for c in (base_run.get("checks") or [])}
    cand_checks = {str(c.get("check_id")): c for c in (candidate_run.get("checks") or [])}
    comparable = str(base_run.get("suite_id") or "") == str(candidate_run.get("suite_id") or "")
    checks: list[dict[str, Any]] = []
    regressions: list[dict[str, Any]] = []
    improvements: list[dict[str, Any]] = []
    added: list[str] = []
    removed: list[str] = []
    new_failures: list[str] = []
    unchanged = 0
    for cid in sorted(set(base_checks) | set(cand_checks)):
        a, b = base_checks.get(cid), cand_checks.get(cid)
        if a is None and b is not None:
            added.append(cid)
            status = "added_pass" if b.get("ok") else "added_fail"
            row = {"check_id": cid, "status": status, "base_ok": None,
                   "candidate_ok": bool(b.get("ok")),
                   "base_detail_digest": "", "candidate_detail_digest": b.get("detail_digest") or ""}
            if not b.get("ok"):
                new_failures.append(cid)
                regressions.append({"check_id": cid, "kind": "new_check_failed",
                                    "base_ok": None, "candidate_ok": False})
            else:
                improvements.append({"check_id": cid, "kind": "new_check_passed"})
        elif b is None and a is not None:
            removed.append(cid)
            status = "removed"
            row = {"check_id": cid, "status": status, "base_ok": bool(a.get("ok")),
                   "candidate_ok": None,
                   "base_detail_digest": a.get("detail_digest") or "",
                   "candidate_detail_digest": ""}
            if not a.get("ok"):
                improvements.append({"check_id": cid, "kind": "failing_check_removed"})
        else:
            a_ok, b_ok = bool(a.get("ok")), bool(b.get("ok"))
            if a_ok and not b_ok:
                status = "regression"
                regressions.append({"check_id": cid, "kind": "pass_to_fail",
                                    "base_ok": True, "candidate_ok": False})
            elif not a_ok and b_ok:
                status = "fixed"
                improvements.append({"check_id": cid, "kind": "fail_to_pass"})
            elif a_ok and b_ok:
                status = "unchanged_pass"
                unchanged += 1
            else:
                status = "unchanged_fail"
                unchanged += 1
            row = {"check_id": cid, "status": status, "base_ok": a_ok, "candidate_ok": b_ok,
                   "base_detail_digest": a.get("detail_digest") or "",
                   "candidate_detail_digest": b.get("detail_digest") or "",
                   "detail_changed": (a.get("detail_digest") or "") != (b.get("detail_digest") or "")}
        checks.append(row)

    base_summary = _summary_of(base_run)
    cand_summary = _summary_of(candidate_run)
    base_cost = base_run.get("cost") if isinstance(base_run.get("cost"), Mapping) else {}
    cand_cost = candidate_run.get("cost") if isinstance(candidate_run.get("cost"), Mapping) else {}
    deltas = {
        "pass_rate": round(cand_summary["pass_rate"] - base_summary["pass_rate"], 6),
        "passed": cand_summary["passed"] - base_summary["passed"],
        "failed": cand_summary["failed"] - base_summary["failed"],
        "total": cand_summary["total"] - base_summary["total"],
        "duration_ms": round(float(candidate_run.get("duration_ms") or 0) - float(base_run.get("duration_ms") or 0), 3),
        "cost_usd": round(float(cand_cost.get("cost_usd") or 0) - float(base_cost.get("cost_usd") or 0), 6),
    }
    if not comparable:
        verdict = "incomparable"
    elif regressions:
        verdict = "regression"
    elif improvements:
        verdict = "improved"
    else:
        verdict = "unchanged"
    return {
        "format": COMPARE_FORMAT,
        "created_at": now_iso(),
        "comparable": comparable,
        "verdict": verdict,
        "base": {
            "run_id": base_run.get("run_id"),
            "suite_id": base_run.get("suite_id"),
            "suite_version": base_run.get("suite_version"),
            "suite_digest": base_run.get("suite_digest"),
            "checks_digest": base_run.get("checks_digest"),
            "created_at": base_run.get("created_at"),
            "summary": base_summary,
            "duration_ms": base_run.get("duration_ms"),
            "cost": dict(base_cost),
        },
        "candidate": {
            "run_id": candidate_run.get("run_id"),
            "suite_id": candidate_run.get("suite_id"),
            "suite_version": candidate_run.get("suite_version"),
            "suite_digest": candidate_run.get("suite_digest"),
            "checks_digest": candidate_run.get("checks_digest"),
            "created_at": candidate_run.get("created_at"),
            "summary": cand_summary,
            "duration_ms": candidate_run.get("duration_ms"),
            "cost": dict(cand_cost),
        },
        "deltas": deltas,
        "regressions": regressions,
        "new_failures": new_failures,
        "improvements": improvements,
        "added_checks": added,
        "removed_checks": removed,
        "unchanged": unchanged,
        "checks": checks,
        "suite_diff": dict(suite_diff) if isinstance(suite_diff, Mapping) else None,
    }


__all__ = ["compare_runs"]
