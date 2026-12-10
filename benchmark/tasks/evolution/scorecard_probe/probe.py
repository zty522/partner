"""Probe: scorecard math and fast-suite gate behaviour."""
from __future__ import annotations

import json
from pathlib import Path


def run(fixtures_dir: Path) -> dict:
    from benchmark.rsi import gates, scorecard

    receipts = json.loads((fixtures_dir / "receipts.json").read_text(encoding="utf-8"))
    summary = scorecard.summarize(receipts, seconds=1.5)
    report = {"summary": summary, "tasks": receipts}
    gate_ok, _ = gates.fast_suite_passed(report)
    checks = {
        "math": summary["total"] == 3 and summary["passed"] == 2
                and abs(summary["pass_rate"] - 2 / 3) < 1e-9,
        "regressions": summary["regressions"] == ["evolution/broken"],
        "gate_rejects": gate_ok is False,
    }
    passed = sum(1 for value in checks.values() if value)
    return {"ok": all(checks.values()), "score": passed / len(checks),
            "details": {"summary": summary, "checks": checks}}
