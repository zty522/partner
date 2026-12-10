"""G9: benchmark scorecard gates promotion decisions and domain regressions."""
from __future__ import annotations

import json
from pathlib import Path

from benchmark.rsi import gates, scorecard
from partner.evolution.benchmark_gate import apply_gate, evaluate_candidate

DOMAINS = ["active_learning", "code_patch", "deep_research", "domain", "evolution", "tool_use"]


def _report(*, fail_domain: str = "") -> dict:
    receipts = []
    for name in DOMAINS:
        ok = name != fail_domain
        receipts.append({"task_id": f"{name}/probe", "ok": ok, "score": 1.0 if ok else 0.0})
    return {"summary": scorecard.summarize(receipts, seconds=2.0), "tasks": receipts}


def test_scorecard_has_domain_breakdown():
    summary = scorecard.summarize([
        {"task_id": "tool_use/a", "ok": True, "score": 1.0},
        {"task_id": "domain/b", "ok": False, "score": 0.0},
    ], seconds=1.0)
    assert summary["domains"]["tool_use"]["passed"] == 1
    assert summary["domains"]["domain"]["regressions"] == ["domain/b"]
    delta = scorecard.delta({"domains": {"tool_use": {"pass_rate": 0.5}}}, summary)
    assert delta["domain_pass_rate_delta"]["tool_use"] == 0.5


def test_evaluate_report_passes_full_suite_and_rejects_domain_regression():
    good = gates.evaluate_report(_report())
    assert good["ok"] is True
    bad = gates.evaluate_report(_report(fail_domain="code_patch"))
    assert bad["ok"] is False
    assert any("domain code_patch" in reason for reason in bad["reasons"])


def test_apply_gate_downgrades_failed_or_missing_required_report():
    promoted = {"status": "promoted", "evolution_delta": True}
    failed = apply_gate(promoted, _report(fail_domain="evolution"))
    assert failed["status"] == "inconclusive" and failed["evolution_delta"] is False
    assert "benchmark gate failed" in failed["reason"]
    passed = apply_gate(promoted, _report())
    assert passed["status"] == "promoted" and passed["benchmark_gate"]["ok"] is True
    required_missing = apply_gate(promoted, None, require=True)
    assert required_missing["status"] == "inconclusive"
    # no report and not required: legacy shadow decisions are unchanged
    assert apply_gate(promoted, None)["status"] == "promoted"
    # non-promoted decisions are untouched
    assert apply_gate({"status": "rejected"}, _report())["status"] == "rejected"


def test_evaluate_candidate_fails_closed_without_report():
    gate = evaluate_candidate(None)
    assert gate["ok"] is False and gate["reasons"] == ["no benchmark report"]
