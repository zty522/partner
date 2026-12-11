"""Feature composite candidates: required artifacts, frozen paths, isolated staging."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _new_file_diff(path: str, content: str) -> str:
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n"
            f"+++ b/{path}\n@@ -0,0 +1,{len(content.splitlines())} @@\n"
            + "\n".join("+" + line for line in content.splitlines()) + "\n")


def _feature(**overrides) -> dict:
    candidate = {
        "feature_id": "feature_test",
        "title": "测试功能",
        "artifacts": [
            {"artifact_type": "code_patch",
             "unified_diff": _new_file_diff("partner/events/feature_fixture.py",
                                            "FEATURE = True\n")},
            {"artifact_type": "docs_patch",
             "unified_diff": _new_file_diff("docs/rsi/evolution/feature-fixture.md",
                                            "# feature fixture\n")},
        ],
    }
    candidate.update(overrides)
    return candidate


def test_feature_requires_code_and_docs():
    from partner.evolution.feature_candidate import validate_feature_candidate

    assert validate_feature_candidate(ROOT, _feature())["ok"] is True
    missing_docs = _feature(artifacts=_feature()["artifacts"][:1])
    result = validate_feature_candidate(ROOT, missing_docs)
    assert result["ok"] is False
    assert any("docs" in problem for problem in result["problems"])


def test_feature_rejects_frozen_code_path():
    from partner.evolution.feature_candidate import validate_feature_candidate

    candidate = _feature()
    candidate["artifacts"][0]["unified_diff"] = _new_file_diff(
        "partner/governance/freeze_boundary.yaml", "x: 1\n")
    result = validate_feature_candidate(ROOT, candidate)
    assert result["ok"] is False
    assert any("frozen" in problem for problem in result["problems"])


def test_feature_stages_in_isolated_tree(tmp_path):
    from partner.evolution.feature_candidate import stage_feature_candidate

    receipt = stage_feature_candidate(tmp_path, ROOT, _feature(), run_checks=False)
    assert receipt["ok"] is True, receipt.get("reason")
    saved = tmp_path / "state/evolution/features" / "feature_test" / "feature.json"
    assert saved.is_file()
    assert json.loads(saved.read_text())["validation"]["ok"] is True
