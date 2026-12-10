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


def _tarball(files: dict[str, bytes]) -> bytes:
    import io
    import tarfile

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name="repo-main/" + name)
            info.size = len(data)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_fetch_github_source_downloads_and_extracts(tmp_path, monkeypatch):
    from partner.research.external_learning import fetch_github_source

    archive = _tarball({
        "LICENSE": b"MIT License\nPermission is hereby granted, free of charge.\n",
        "README.md": b"# Pattern\n\n## Contract\n\nA capability contract should expose a protocol.\n",
        "src/a.py": b'"""doc."""\n\ndef f():\n    """A pattern should keep facts append-only."""\n',
    })
    calls = []

    def download(url, timeout=30, max_bytes=40_000_000):
        calls.append(url)
        return archive

    fetched = fetch_github_source("https://github.com/example/repo", ref="main",
                                  download=download)
    assert calls and calls[0].startswith("https://codeload.github.com/example/repo/tar.gz/main")
    root = Path(fetched["root"])
    assert (root / "LICENSE").is_file() and (root / "README.md").is_file()
    assert (root / "src/a.py").is_file()
    assert len(fetched["tarball_sha256"]) == 64
    import shutil

    shutil.rmtree(root, ignore_errors=True)


def test_fetch_rejects_unsafe_archive_and_bad_url(tmp_path):
    import io
    import tarfile

    from partner.research.external_learning import (LearningNetworkError,
                                                    fetch_github_source)

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo(name="../escape.txt")
        data = b"x"
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    with pytest.raises(LearningNetworkError):
        fetch_github_source("https://github.com/example/repo",
                            download=lambda *a, **k: buffer.getvalue())
    with pytest.raises(LearningNetworkError):
        fetch_github_source("https://gitlab.com/example/repo",
                            download=lambda *a, **k: b"")


def test_learn_from_url_end_to_end_with_injected_download(tmp_path):
    archive = _tarball({
        "LICENSE": b"MIT License\nPermission is hereby granted, free of charge.\n",
        "README.md": b"# Guide\n\n## Reusable pattern\n\nEvery capability interface must expose a "
                     b"structural protocol; consumers depend on the contract.\n",
    })
    learner = ExternalLearner(tmp_path)
    result = learner.learn_from_url("https://github.com/example/guide", ref="main",
                                    download=lambda *a, **k: archive)
    assert result["ok"] is True
    assert result["fetched"]["network"] is True
    assert result["fetched"]["commit"] in {"", "main"} or len(result["fetched"]["commit"]) == 40
    assert result["evidence"]["license"] == "MIT"
    assert result["candidates"]
    index = json.loads((tmp_path / "state/active_learning/index.json").read_text())
    assert result["fetched"] in index["sources"]
