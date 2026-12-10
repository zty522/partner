"""Probe: external learning license/security/evidence gate; no production writes."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path


def run(fixtures_dir: Path) -> dict:
    from partner.research.external_learning import ExternalLearner, LearningError

    with tempfile.TemporaryDirectory(prefix="bench-al-") as tmp:
        workspace = Path(tmp) / "ws"
        learner = ExternalLearner(workspace)
        result = learner.learn({
            "local_path": str(fixtures_dir / "mit_repo"),
            "url": "https://github.com/example/pattern",
            "commit": "abc123",
        })
        try:
            learner.learn({"local_path": str(fixtures_dir / "gpl_repo"),
                           "url": "https://github.com/example/gpl", "commit": "ddd"})
            gpl_rejected = False
        except LearningError:
            gpl_rejected = True
        checks = {
            "license_mit": result["evidence"]["license"] == "MIT",
            "manifest_sha": len(result["evidence"]["manifest_sha256"]) == 64,
            "commit_evidence": result["evidence"]["commit"] == "abc123",
            "candidates": bool(result["candidates"]),
            "candidate_gated": result["requires_approval"] is True
                              and result["production_effect"] is False,
            "gpl_rejected": gpl_rejected,
            "no_docs_write": not (workspace / "docs" / "rsi" / "knowledge").exists(),
        }
        passed = sum(1 for value in checks.values() if value)
        return {"ok": all(checks.values()), "score": passed / len(checks),
                "details": {"checks": checks, "candidates": result["candidate_ids"]}}
