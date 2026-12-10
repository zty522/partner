"""Probe: Active Learning license allowlist and provenance checks."""
from __future__ import annotations

import json
from pathlib import Path


def run(fixtures_dir: Path) -> dict:
    from benchmark.rsi.policy import license_allowed, provenance_ok

    cases = json.loads((fixtures_dir / "cases.json").read_text(encoding="utf-8"))
    checks = {
        "allow_allowed": all(license_allowed(item) for item in cases["allowed"]),
        "deny_denied": all(not license_allowed(item) for item in cases["denied"]),
        "provenance_ok": provenance_ok(cases["good_record"]),
        "provenance_missing": not provenance_ok(cases["bad_record"]),
    }
    passed = sum(1 for value in checks.values() if value)
    return {"ok": all(checks.values()), "score": passed / len(checks),
            "details": {"checks": checks}}
