"""Probe: outcome gate accepts real outcome artifacts + delta, rejects process-only."""
from __future__ import annotations

from pathlib import Path


def run(fixtures_dir: Path) -> dict:
    from partner.evolution.outcome_gate import outcome_gate

    ok_delta = outcome_gate(True, ["artifacts/执行结果.md"])
    no_delta = outcome_gate(False, ["artifacts/执行结果.md"])
    process_only = outcome_gate(True, ["tests/test_ok.py"])
    checks = {"accept": ok_delta[0] is True,
              "reject_missing_delta": no_delta[0] is False and "business_delta" in no_delta[1],
              "reject_process_only": process_only[0] is False}
    passed = sum(1 for value in checks.values() if value)
    return {"ok": all(checks.values()), "score": passed / len(checks),
            "details": {"checks": checks}}
