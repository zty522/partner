"""Probe: scorecard domain gate accepts full pass and rejects a domain regression."""
from __future__ import annotations

from pathlib import Path


def run(fixtures_dir: Path) -> dict:
    from benchmark.rsi import gates, scorecard

    domains = ["active_learning", "code_patch", "deep_research", "domain",
               "evolution", "tool_use"]
    receipts = [{"task_id": f"{name}/probe", "ok": True, "score": 1.0} for name in domains]
    good = {"summary": scorecard.summarize(receipts, seconds=1.0)}
    good_gate = gates.evaluate_report(good)
    bad_receipts = [dict(row) for row in receipts]
    bad_receipts[3] = {**bad_receipts[3], "ok": False, "score": 0.0}
    bad = {"summary": scorecard.summarize(bad_receipts, seconds=1.0)}
    bad_gate = gates.evaluate_report(bad)
    checks = {"good_passes": good_gate["ok"] is True,
              "bad_fails": bad_gate["ok"] is False,
              "domain_reason": any("domain" in reason for reason in bad_gate["reasons"]),
              "domains_present": set(good_gate["domains"]) >= {"tool_use", "deep_research", "domain"}}
    passed = sum(1 for value in checks.values() if value)
    return {"ok": all(checks.values()), "score": passed / len(checks),
            "details": {"checks": checks, "reasons": bad_gate["reasons"]}}
