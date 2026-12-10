"""G13: Active Learning external source -> knowledge candidates (gated)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from partner.research.external_learning import (ExternalLearner, LearningError,
                                                LearningSource, detect_license)

FIXTURES = Path(__file__).parent / "fixtures" / "active_learning"
URL = "https://github.com/example/agent-memory"


def _source(name: str = "mit_repo", **overrides):
    value = {"local_path": str(FIXTURES / name), "url": URL,
             "commit": "abc123def456", "license": "", "kind": "github"}
    value.update(overrides)
    return value


def test_mit_fixture_learning_produces_evidence_and_candidates(tmp_path):
    learner = ExternalLearner(tmp_path)
    result = learner.learn(_source())
    assert result["ok"] is True
    assert result["production_effect"] is False and result["requires_approval"] is True
    evidence = result["evidence"]
    assert evidence["license"] == "MIT"
    assert evidence["url"] == URL and evidence["commit"] == "abc123def456"
    assert len(evidence["manifest_sha256"]) == 64
    assert evidence["files"] and all(len(row["sha256"]) == 64 for row in evidence["files"])
    assert result["candidates"]
    candidate = result["candidates"][0]
    assert candidate["status"] == "candidate"
    assert candidate["knowledge"]["source"].startswith(URL + "@")
    assert "license=MIT" in candidate["knowledge"]["evaluation"]
    saved = tmp_path / "state" / "active_learning" / "candidates" / f"{candidate['candidate_id']}.json"
    assert saved.is_file()
    index = json.loads((tmp_path / "state" / "active_learning" / "index.json").read_text())
    assert index["candidates"] == result["candidate_ids"]
    # learning never writes the public knowledge tree
    assert not (tmp_path / "docs" / "rsi" / "knowledge").exists()


def test_promotion_requires_approval_then_goes_through_knowledge_gate(tmp_path):
    learner = ExternalLearner(tmp_path)
    result = learner.learn(_source(commit="cafebabe1234"))
    candidate_id = result["candidate_ids"][0]
    with pytest.raises(LearningError):
        learner.promote_candidate(candidate_id, approved=False)
    repo = tmp_path / "repo"
    published = learner.promote_candidate(candidate_id, approved=True, repo_root=repo)
    assert published["ok"] is True
    path = repo / published["published"]["path"]
    assert path.is_file()
    index = json.loads((repo / "docs" / "rsi" / "knowledge" / "index.json").read_text())
    assert index["entries"][0]["id"] == candidate_id


def test_license_rejected_for_copyleft_and_mismatch(tmp_path):
    learner = ExternalLearner(tmp_path)
    with pytest.raises(LearningError, match="license rejected"):
        learner.learn(_source("gpl_repo"))
    with pytest.raises(LearningError, match="declared license"):
        learner.learn(_source(license="Apache-2.0"))
    assert detect_license(FIXTURES / "gpl_repo")[0] == ""


def test_security_scan_rejects_secret_content(tmp_path):
    learner = ExternalLearner(tmp_path)
    with pytest.raises(LearningError, match="no learnable text files"):
        learner.learn(_source("secret_repo"))


def test_source_must_be_https_directory(tmp_path):
    learner = ExternalLearner(tmp_path)
    with pytest.raises(LearningError):
        learner.learn(_source(url="ftp://example.com/x"))
    with pytest.raises(LearningError):
        learner.learn(_source(local_path=str(tmp_path / "missing")))
