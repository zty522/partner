"""Production apply for promoted candidates: apply -> tests -> keep/revert."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from partner.evolution.production_apply import apply_promoted_candidate


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                          text=True, check=True).stdout


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "mod.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_ok.py").write_text(
        "from mod import VALUE\n\ndef test_ok():\n    assert VALUE == 2\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "init")
    return repo


def _patch_for(repo: Path, new_content: str) -> str:
    (repo / "mod.py").write_text(new_content, encoding="utf-8")
    diff = _git(repo, "diff", "--", "mod.py")
    _git(repo, "checkout", "--", "mod.py")
    return diff


def _bench_ok(*args, **kwargs):
    return {"ok": True, "reason": "", "summary": {"pass_rate": 1.0},
            "task_ids": ["tool_use/basic_tool"], "report": ""}


def _bench_fail(*args, **kwargs):
    return {"ok": False, "reason": "fast suite pass_rate 0.5 < 1.0",
            "summary": {"pass_rate": 0.5}, "task_ids": ["tool_use/basic_tool"],
            "report": ""}


def test_apply_commits_and_keeps_candidate_when_tests_pass(tmp_path):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    candidate = {
        "candidate_id": "cand_apply_ok",
        "unified_diff": _patch_for(repo, "VALUE = 2\n"),
        "target_files": ["mod.py"],
        "reproducer_tests": ["tests/test_ok.py::test_ok"],
        "regression_tests": [],
    }
    receipt = apply_promoted_candidate(str(workspace), candidate, repo_root=repo,
                                       benchmark_runner=_bench_ok)
    assert receipt["applied"] is True
    assert receipt["rolled_back"] is False
    assert receipt["production_effective"] is True
    assert receipt["tests"]["ok"] is True
    assert (repo / "mod.py").read_text(encoding="utf-8").strip() == "VALUE = 2"
    assert _git(repo, "rev-parse", "HEAD").strip() == receipt["applied_commit"]
    outcome_path = workspace / "state" / "evolution" / "applied" / "cand_apply_ok" / "apply.json"
    assert outcome_path.is_file()
    saved = json.loads(outcome_path.read_text(encoding="utf-8"))
    assert saved["production_effective"] is True
    assert saved["business"]["status"] == "deferred"


def test_apply_reverts_when_post_apply_tests_fail(tmp_path):
    repo = _repo(tmp_path)
    # This test expects the OLD value, so it fails once the candidate is applied.
    (repo / "tests" / "test_ok.py").write_text(
        "from mod import VALUE\n\ndef test_ok():\n    assert VALUE == 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "test expects old value")
    workspace = tmp_path / "ws"
    candidate = {
        "candidate_id": "cand_apply_fail",
        "unified_diff": _patch_for(repo, "VALUE = 2\n"),
        "target_files": ["mod.py"],
        "reproducer_tests": ["tests/test_ok.py::test_ok"],
    }
    receipt = apply_promoted_candidate(str(workspace), candidate, repo_root=repo,
                                       benchmark_runner=_bench_ok)
    assert receipt["applied"] is True
    assert receipt["rolled_back"] is True
    assert receipt["production_effective"] is False
    assert receipt["tests"]["ok"] is False
    assert (repo / "mod.py").read_text(encoding="utf-8").strip() == "VALUE = 1"


def test_apply_refuses_dirty_targets_and_missing_patch(tmp_path):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    (repo / "mod.py").write_text("VALUE = 99\n", encoding="utf-8")
    receipt = apply_promoted_candidate(str(workspace), {
        "candidate_id": "cand_dirty",
        "unified_diff": "diff --git a/mod.py b/mod.py\n",
        "target_files": ["mod.py"],
    }, repo_root=repo, benchmark_runner=_bench_ok)
    assert receipt["applied"] is False
    assert "dirty" in receipt["reason"]

    receipt = apply_promoted_candidate(str(workspace), {"candidate_id": "cand_nopatch"},
                                      repo_root=repo, benchmark_runner=_bench_ok)
    assert receipt["applied"] is False
    assert "unified_diff" in receipt["reason"]


def test_apply_refuses_when_benchmark_preflight_fails(tmp_path):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    receipt = apply_promoted_candidate(str(workspace), {
        "candidate_id": "cand_gate",
        "unified_diff": _patch_for(repo, "VALUE = 2\n"),
        "target_files": ["mod.py"],
        "reproducer_tests": ["tests/test_ok.py::test_ok"],
    }, repo_root=repo, benchmark_runner=_bench_fail)
    assert receipt["applied"] is False
    assert "benchmark preflight failed" in receipt["reason"]
    assert (repo / "mod.py").read_text(encoding="utf-8").strip() == "VALUE = 1"


def test_apply_reverts_when_candidate_benchmark_fails(tmp_path):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    def gate(phase_root, workspace, candidate_id, phase):
        return _bench_ok() if phase == "preflight" else _bench_fail()
    receipt = apply_promoted_candidate(str(workspace), {
        "candidate_id": "cand_post_gate",
        "unified_diff": _patch_for(repo, "VALUE = 2\n"),
        "target_files": ["mod.py"],
        "reproducer_tests": ["tests/test_ok.py::test_ok"],
    }, repo_root=repo, benchmark_runner=gate)
    assert receipt["applied"] is True
    assert receipt["rolled_back"] is True
    assert receipt["production_effective"] is False
    assert "benchmark gate failed" in receipt["reason"]
    assert (repo / "mod.py").read_text(encoding="utf-8").strip() == "VALUE = 1"
