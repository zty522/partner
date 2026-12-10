"""Probe: adoption execution contract requires real operation/targets/rollback."""
from __future__ import annotations

from pathlib import Path


def run(fixtures_dir: Path) -> dict:
    from partner.governance.candidate_execution import validate_execution_contract

    good, _ = validate_execution_contract({
        "ready": True, "kind": "event", "event_type": "notes.promote",
        "allowed_instances": ["01"], "default_params": {},
    })
    missing = validate_execution_contract({"operation": "modify_corpus"})
    checks = {"good_ok": good is True, "missing_rejected": missing[0] is False}
    passed = sum(1 for value in checks.values() if value)
    return {"ok": all(checks.values()), "score": passed / len(checks),
            "details": {"checks": checks, "missing_reason": str(missing[1])[:200]}}
