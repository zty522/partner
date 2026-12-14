"""Probe: structured outcome contracts accept verified actuals and reject fakes."""
from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path


def run(fixtures_dir: Path) -> dict:
    from partner.evolution.outcome_gate import outcome_gate

    with tempfile.TemporaryDirectory() as tmp:
        artifact = Path(tmp) / "metrics.json"
        artifact.write_text(json.dumps({"metrics": {"pass_rate": 1.0}}), encoding="utf-8")
        sha = hashlib.sha256(artifact.read_bytes()).hexdigest()
        good = {
            "metric": "pass_rate", "predicted": 1.0,
            "criterion": {"op": "gte", "target": 0.9}, "actual": 1.0,
            "artifact": {"path": str(artifact), "sha256": sha},
            "value_path": "metrics.pass_rate",
        }
        ok_contract = outcome_gate(True, [], outcome_contract=good)
        missing = outcome_gate(True, [str(artifact)])
        bad_hash = dict(good, artifact={"path": str(artifact), "sha256": "0" * 64})
        tampered = outcome_gate(True, [], outcome_contract=bad_hash)
    checks = {"accept": ok_contract[0] is True,
              "reject_missing_contract": missing[0] is False,
              "reject_bad_hash": tampered[0] is False}
    passed = sum(1 for value in checks.values() if value)
    return {"ok": all(checks.values()), "score": passed / len(checks),
            "details": {"checks": checks}}
