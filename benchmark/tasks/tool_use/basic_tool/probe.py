"""Probe: summary_found stays deterministic on reviewed cases."""
from __future__ import annotations

import json
from pathlib import Path


def run(fixtures_dir: Path) -> dict:
    from partner.quality.dod import summary_found

    cases = json.loads((fixtures_dir / "cases.json").read_text(encoding="utf-8"))
    passed = 0
    failures = []
    for case in cases:
        actual = bool(summary_found(str(case["text"])))
        if actual == bool(case["expected"]):
            passed += 1
        else:
            failures.append({"text": case["text"], "expected": case["expected"],
                             "actual": actual})
    total = len(cases)
    return {"ok": passed == total, "score": (passed / total) if total else 0.0,
            "details": {"passed": passed, "total": total, "failures": failures[:5]}}
