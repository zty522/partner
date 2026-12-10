"""Probe: closing-summary repair is idempotent and never duplicates footers."""
from __future__ import annotations

import json
from pathlib import Path


def run(fixtures_dir: Path) -> dict:
    from partner.quality.dod import ensure_closing_summary, summary_found

    cases = json.loads((fixtures_dir / "cases.json").read_text(encoding="utf-8"))
    results = []
    passed = 0
    for case in cases:
        repaired = ensure_closing_summary(case["text"])
        again = ensure_closing_summary(repaired)
        ok = summary_found(repaired) == bool(case.get("expect_summary", True)) and again == repaired
        if case.get("must_not_contain"):
            ok = ok and case["must_not_contain"] not in repaired
        passed += 1 if ok else 0
        results.append({"text": case["text"], "repaired": repaired, "ok": ok})
    total = len(cases)
    return {"ok": passed == total, "score": (passed / total) if total else 0.0,
            "details": {"cases": results}}
