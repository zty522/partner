"""End-to-end tests for the minimal RSI prototype.

candidate -> deterministic verifier (isolated temp copy, real commands)
          -> explicit human approval bound to candidate/evidence hashes
          -> promotion gate with durable ledger lineage and rollback pointer

All workspaces/repos are temporary; verification never mutates the live tree.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from partner.evolution import ledger
from partner.evolution import rsi_candidate as rc
from partner.evolution import rsi_gate as rg
from partner.evolution import rsi_verify as rv

ORIGINAL = "def add(a, b):\n    return a - b\n"
GOOD = "def add(a, b):\n    return a + b\n"
GOOD_WITH_DOCSTRING = 'def add(a, b):\n    """Return the sum."""\n    return a + b\n'
BAD = "def add(a, b):\n    return a * b\n"


@pytest.fixture(autouse=True)
def _isolated_ledger_anchor(tmp_path, monkeypatch):
    # The evolution ledger writes an external anchor; never touch the real one.
    monkeypatch.setenv(ledger.ANCHOR_DIR_ENV, str(tmp_path / "anchors"))


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "calc.py").write_text(ORIGINAL, encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_calc.py").write_text(
        "from pkg.calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    return root


def _pytest_checks() -> list[dict]:
    return [{"name": "calc-tests",
             "argv": [sys.executable, "-m", "pytest", "-q", "tests/test_calc.py"],
             "timeout": 120}]


def _python_checks() -> list[dict]:
    return [{"name": "calc-import",
             "argv": [sys.executable, "-c",
                      "from pkg.calc import add; assert add(2, 3) == 5"],
             "timeout": 30}]


def _direct_checks() -> list[dict]:
    return [{"name": "calc-direct",
             "argv": [sys.executable, "tests/test_calc.py"],
             "timeout": 30}]


def _build(repo: Path, *, candidate_id: str = "fix-add", content: str = GOOD) -> rc.RsiCandidate:
    return rc.build_candidate(
        candidate_id=candidate_id, kind="code_patch",
        changes=[{"path": "pkg/calc.py", "content": content}],
        hypothesis="add() returns the sum, not the difference",
        evidence_refs=("tests/test_calc.py",), author="agent-b2", source_root=repo, risk="low",
    )


def _verify(repo: Path, workspace: Path, candidate: rc.RsiCandidate, checks=None) -> dict:
    return rv.verify_candidate(candidate, workspace=workspace, source_root=repo,
                               checks=checks if checks is not None else _python_checks())


def _prepare(tmp_path: Path, *, candidate_id: str = "fix-add", content: str = GOOD,
             checks=None) -> tuple[Path, Path, rc.RsiCandidate, dict]:
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    candidate = _build(repo, candidate_id=candidate_id, content=content)
    rc.save_candidate(candidate, workspace)
    verification = _verify(repo, workspace, candidate, checks=checks)
    return repo, workspace, candidate, verification


def _approve(workspace: Path, candidate: rc.RsiCandidate, evidence_hash: str,
             decision: str = "approve", reviewer: str = "human-reviewer") -> dict:
    return rg.record_approval(workspace, candidate, evidence_hash, reviewer=reviewer,
                              decision=decision, reason="reviewed against the hypothesis")


def test_happy_path_promotes_with_evidence_and_ledger_lineage(tmp_path):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    candidate = _build(repo)
    rc.save_candidate(candidate, workspace)

    verification = rv.verify_candidate(
        candidate, workspace=workspace, source_root=repo, checks=_pytest_checks(),
        artifact_paths=("pkg/calc.py",))
    assert verification["status"] == "verified" and verification["passed"] is True
    evidence = verification["evidence"]
    assert evidence["candidate_hash"] == candidate.content_hash
    assert evidence["base_hashes"] == candidate.base_hash_map
    assert evidence["after_hashes"]["pkg/calc.py"] == hashlib.sha256(GOOD.encode()).hexdigest()
    assert evidence["artifacts"]["before"]["pkg/calc.py"] == (
        hashlib.sha256(ORIGINAL.encode()).hexdigest())
    assert evidence["artifacts"]["after"]["pkg/calc.py"] == hashlib.sha256(GOOD.encode()).hexdigest()
    row = evidence["results"][0]
    assert row["before"]["exit_code"] != 0
    assert row["after"]["exit_code"] == 0
    assert row["after"]["stdout_sha256"] and row["after"]["stderr_sha256"]
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == ORIGINAL  # live tree untouched

    approval = rg.record_approval(workspace, candidate, verification["evidence_hash"],
                                  reviewer="human-reviewer", decision="approve",
                                  reason="verified and scoped")
    result = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert result["decision"] == "promote" and result["promoted"] is True
    promotion = result["promotion"]
    assert promotion["lineage"]["candidate_hash"] == candidate.content_hash
    assert promotion["lineage"]["evidence_hash"] == verification["evidence_hash"]
    assert promotion["lineage"]["approval_hash"] == approval["approval_hash"]
    assert promotion["promotion_id"].startswith("promo-")
    assert promotion["applied"] == ["pkg/calc.py"]
    assert promotion["rollback"]["backup_dir"]
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == GOOD

    events = ledger.read_events(workspace, subject_id=f"rsi:{candidate.candidate_id}")
    types = [event["event_type"] for event in events]
    assert "evolution.rsi_approval" in types
    assert "evolution.rsi_promotion" in types
    promotion_event = next(event for event in events
                           if event["event_type"] == "evolution.rsi_promotion")
    assert promotion_event["payload"]["decision"] == "promote"
    assert promotion_event["payload"]["evidence_hash"] == verification["evidence_hash"]
    assert ledger.verify_chain(workspace)["ok"] is True

    lookup = rg.rollback_lookup(workspace, candidate_id=candidate.candidate_id)
    assert lookup["found"] is True and lookup["status"] == "promoted"
    assert lookup["promotion"]["promotion_id"] == promotion["promotion_id"]
    assert lookup["parent_promotion_id"] == ""


def test_verifier_failure_is_rejected_and_recorded(tmp_path):
    repo, workspace, candidate, verification = _prepare(tmp_path, content=BAD)
    assert verification["status"] == "rejected" and verification["passed"] is False
    assert "candidate verification command failed" in verification["reason"]
    assert Path(verification["evidence_path"]).is_file()

    result = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert result["decision"] == "reject" and result["promoted"] is False
    assert "verifier rejected candidate" in result["reason"]
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == ORIGINAL
    events = ledger.read_events(workspace, subject_id=f"rsi:{candidate.candidate_id}")
    assert any(event["event_type"] == "evolution.rsi_promotion"
               and event["payload"]["decision"] == "reject" for event in events)


def test_human_rejection_blocks_promotion(tmp_path):
    repo, workspace, candidate, verification = _prepare(tmp_path)
    assert verification["status"] == "verified"
    rg.record_approval(workspace, candidate, verification["evidence_hash"],
                       reviewer="reviewer-b", decision="reject", reason="scope too broad")
    result = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert result["decision"] == "reject" and result["promoted"] is False
    assert "reviewer-b" in result["reason"] and "scope too broad" in result["reason"]
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == ORIGINAL
    events = ledger.read_events(workspace, subject_id=f"rsi:{candidate.candidate_id}")
    assert any(event["event_type"] == "evolution.rsi_approval"
               and event["payload"]["decision"] == "reject" for event in events)


def test_missing_human_approval_blocks_promotion(tmp_path):
    repo, workspace, candidate, verification = _prepare(tmp_path)
    assert verification["status"] == "verified"
    result = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert result["decision"] == "inconclusive" and result["promoted"] is False
    assert "human approval missing" in result["reason"]
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == ORIGINAL
    lookup = rg.rollback_lookup(workspace, candidate_id=candidate.candidate_id)
    assert lookup["found"] is False and lookup["status"] == "none"


def test_tampered_candidate_hash_is_blocked(tmp_path):
    repo, workspace, candidate, verification = _prepare(tmp_path)
    _approve(workspace, candidate, verification["evidence_hash"])
    path = rc.candidate_path(workspace, candidate.candidate_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["changes"][0]["content"] = BAD
    path.write_text(json.dumps(data), encoding="utf-8")

    result = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert result["decision"] == "reject" and result["promoted"] is False
    assert "candidate integrity check failed" in result["reason"]
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == ORIGINAL


def test_tampered_evidence_hash_is_blocked(tmp_path):
    repo, workspace, candidate, verification = _prepare(tmp_path)
    _approve(workspace, candidate, verification["evidence_hash"])
    evidence_path = Path(verification["evidence_path"])
    data = json.loads(evidence_path.read_text(encoding="utf-8"))
    data["status"] = "inconclusive"
    data["passed"] = False
    evidence_path.write_text(json.dumps(data), encoding="utf-8")

    result = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert result["decision"] == "reject" and result["promoted"] is False
    assert "verification evidence integrity check failed" in result["reason"]
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == ORIGINAL


def test_approval_bound_to_old_evidence_blocks_promotion(tmp_path):
    repo, workspace, candidate, verification = _prepare(tmp_path)
    _approve(workspace, candidate, verification["evidence_hash"])
    # Re-running the verifier replaces the evidence file for this candidate hash;
    # the approval still names the older evidence hash and must not carry over.
    rerun = _verify(repo, workspace, candidate)
    assert rerun["evidence_hash"] != verification["evidence_hash"]

    result = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert result["decision"] == "reject" and result["promoted"] is False
    assert "approval is not bound" in result["reason"]
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == ORIGINAL


def test_immutable_core_candidate_is_rejected(tmp_path):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    (repo / "partner" / "evolution").mkdir(parents=True)
    (repo / "partner" / "evolution" / "ledger.py").write_text("# ledger\n", encoding="utf-8")

    with pytest.raises(rc.ImmutableCoreError):
        rc.build_candidate(
            candidate_id="touch-ledger", kind="code_patch",
            changes=[{"path": "partner/evolution/ledger.py", "content": "# tampered\n"}],
            hypothesis="change the judge", evidence_refs=("tests/test_calc.py",),
            author="agent-b2", source_root=repo,
        )
    candidate = rc.build_candidate(
        candidate_id="touch-ledger", kind="code_patch",
        changes=[{"path": "partner/evolution/ledger.py", "content": "# tampered\n"}],
        hypothesis="change the judge", evidence_refs=("tests/test_calc.py",),
        author="agent-b2", source_root=repo, allow_immutable=True,
    )
    assert candidate.immutable_core_ok is False
    rc.save_candidate(candidate, workspace)
    verification = rv.verify_candidate(candidate, workspace=workspace, source_root=repo,
                                       checks=_python_checks())
    assert verification["status"] == "rejected"
    assert "immutable core rejected" in verification["reason"]
    result = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert result["decision"] == "reject" and result["promoted"] is False
    assert "immutable core rejected" in result["reason"]
    assert (repo / "partner" / "evolution" / "ledger.py").read_text(encoding="utf-8") == "# ledger\n"


def test_candidate_input_validation_and_path_safety(tmp_path):
    repo = _repo(tmp_path)
    with pytest.raises(ValueError):
        rc.build_candidate(
            candidate_id="bad", kind="code_patch",
            changes=[{"path": "pkg/calc.py", "content": GOOD}],
            hypothesis=" ", evidence_refs=("tests/test_calc.py",), author="a", source_root=repo)
    with pytest.raises(ValueError):
        rc.build_candidate(
            candidate_id="bad", kind="code_patch",
            changes=[{"path": "pkg/calc.py", "content": GOOD}],
            hypothesis="h", evidence_refs=(), author="a", source_root=repo)
    with pytest.raises(ValueError):
        rc.build_candidate(
            candidate_id="bad", kind="code_patch",
            changes=[{"path": "../escape.py", "content": "x"}],
            hypothesis="h", evidence_refs=("e",), author="a", source_root=repo)
    with pytest.raises(ValueError):
        rc.normalize_target("/absolute/path.py")
    with pytest.raises(ValueError):
        rc.RsiChange("pkg/calc.py", content="x", diff="y")
    assert rc.immutable_violations(["scripts/ci.sh", "partner/cua/safety.py"]) == [
        "partner/cua/safety.py", "scripts/ci.sh"]
    assert rc.protected_review_paths(["rules/example.md", "pkg/calc.py"]) == ["rules/example.md"]


def test_protected_file_requires_protected_review(tmp_path):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    (repo / "rules").mkdir()
    (repo / "rules" / "example.md").write_text("old rule\n", encoding="utf-8")
    candidate = rc.build_candidate(
        candidate_id="rule-change", kind="config_patch",
        changes=[{"path": "rules/example.md", "content": "new rule\n"}],
        hypothesis="the rule text should say new rule",
        evidence_refs=("rules/example.md",), author="agent-b2", source_root=repo,
    )
    assert candidate.protected_paths == ("rules/example.md",)
    rc.save_candidate(candidate, workspace)
    checks = [{"name": "rule-content", "timeout": 30,
               "argv": [sys.executable, "-c",
                        "from pathlib import Path; assert Path('rules/example.md')"
                        ".read_text() == 'new rule\\n'"]}]
    verification = _verify(repo, workspace, candidate, checks=checks)
    assert verification["status"] == "verified"
    _approve(workspace, candidate, verification["evidence_hash"])

    blocked = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert blocked["decision"] == "inconclusive" and blocked["promoted"] is False
    assert "protected-file review missing" in blocked["reason"]
    assert (repo / "rules" / "example.md").read_text(encoding="utf-8") == "old rule\n"

    review = rg.record_protected_review(workspace, candidate, verification["evidence_hash"],
                                        reviewer="owner", reason="rules change reviewed")
    assert review["protected_review_hash"]
    promoted = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert promoted["decision"] == "promote" and promoted["promoted"] is True
    assert promoted["promotion"]["lineage"]["protected_review_hash"] == review["protected_review_hash"]
    assert (repo / "rules" / "example.md").read_text(encoding="utf-8") == "new rule\n"


def test_inconclusive_when_evidence_is_missing_or_incomplete(tmp_path):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    candidate = _build(repo)
    rc.save_candidate(candidate, workspace)

    no_evidence = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert no_evidence["decision"] == "inconclusive" and no_evidence["promoted"] is False
    assert "verification evidence missing" in no_evidence["reason"]
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == ORIGINAL

    verification = rv.verify_candidate(candidate, workspace=workspace, source_root=repo,
                                       checks=[])
    assert verification["status"] == "inconclusive" and verification["passed"] is False
    assert "no verification commands" in verification["reason"]
    assert Path(verification["evidence_path"]).is_file()
    _approve(workspace, candidate, verification["evidence_hash"])

    incomplete = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert incomplete["decision"] == "inconclusive" and incomplete["promoted"] is False
    assert "verification incomplete" in incomplete["reason"]
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == ORIGINAL


def test_rollback_lineage_pointer_and_restore(tmp_path):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    first = _build(repo)
    rc.save_candidate(first, workspace)
    first_verification = _verify(repo, workspace, first)
    _approve(workspace, first, first_verification["evidence_hash"])
    first_result = rg.promote_candidate(workspace, first.candidate_id, repo_root=repo)
    first_promotion = first_result["promotion"]
    assert first_promotion["parent_promotion_id"] == ""

    second = _build(repo, candidate_id="fix-add-docstring", content=GOOD_WITH_DOCSTRING)
    rc.save_candidate(second, workspace)
    second_verification = _verify(repo, workspace, second)
    assert second_verification["status"] == "verified"
    _approve(workspace, second, second_verification["evidence_hash"])
    second_result = rg.promote_candidate(workspace, second.candidate_id, repo_root=repo)
    assert second_result["decision"] == "promote"
    assert second_result["promotion"]["parent_promotion_id"] == first_promotion["promotion_id"]
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == GOOD_WITH_DOCSTRING

    lookup = rg.rollback_lookup(workspace, candidate_id=second.candidate_id)
    assert lookup["status"] == "promoted"
    assert lookup["promotion"]["rollback"]["targets"]["pkg/calc.py"]["pre_sha256"] == (
        hashlib.sha256(GOOD.encode()).hexdigest())

    rolled_back_second = rg.rollback_promotion(workspace, second.candidate_id, repo_root=repo)
    assert rolled_back_second["ok"] is True
    assert rolled_back_second["restored"] == ["pkg/calc.py"]
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == GOOD
    assert rg.rollback_lookup(workspace, target="pkg/calc.py")["status"] == "rolled_back"

    rolled_back_first = rg.rollback_promotion(workspace, first_promotion["promotion_id"],
                                              repo_root=repo)
    assert rolled_back_first["ok"] is True
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == ORIGINAL
    assert rg.rollback_lookup(workspace, candidate_id=first.candidate_id)["status"] == "rolled_back"

    events = ledger.read_events(workspace, subject_id=f"rsi:{second.candidate_id}")
    assert any(event["event_type"] == "evolution.rsi_rollback" for event in events)
    assert ledger.verify_chain(workspace)["ok"] is True


def test_cli_approve_drives_the_same_gate(tmp_path, capsys):
    repo, workspace, candidate, verification = _prepare(tmp_path)
    code = rg.main([
        "approve", "--workspace", str(workspace), "--candidate", candidate.candidate_id,
        "--evidence-hash", verification["evidence_hash"], "--reviewer", "cli-human",
        "--reason", "approved via CLI", "--decision", "approve",
    ])
    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["approval"]["decision"] == "approve"
    assert output["approval"]["candidate_hash"] == candidate.content_hash
    assert rg.latest_approval(workspace, candidate.candidate_id)["reviewer"] == "cli-human"

    result = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert result["decision"] == "promote" and result["promoted"] is True
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == GOOD


def test_unified_diff_candidate_is_applied_and_verified(tmp_path):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    diff = (
        "--- a/pkg/calc.py\n"
        "+++ b/pkg/calc.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def add(a, b):\n"
        "-    return a - b\n"
        "+    return a + b\n"
    )
    candidate = rc.build_candidate(
        candidate_id="diff-fix-add", kind="code_patch",
        changes=[{"path": "pkg/calc.py", "diff": diff}],
        hypothesis="fix the operator via a unified diff",
        evidence_refs=("tests/test_calc.py",), author="agent-b2", source_root=repo,
    )
    rc.save_candidate(candidate, workspace)
    verification = _verify(repo, workspace, candidate)
    assert verification["status"] == "verified"
    assert verification["evidence"]["after_hashes"]["pkg/calc.py"] == (
        hashlib.sha256(GOOD.encode()).hexdigest())
    _approve(workspace, candidate, verification["evidence_hash"])
    result = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert result["decision"] == "promote"
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == GOOD


def test_verifier_allowlist_refuses_non_python_commands(tmp_path):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    candidate = _build(repo)
    rc.save_candidate(candidate, workspace)
    verification = rv.verify_candidate(
        candidate, workspace=workspace, source_root=repo,
        checks=[{"name": "shell", "argv": ["sh", "-c", "echo nope"], "timeout": 10}])
    assert verification["status"] == "rejected"
    assert "executable allowlist" in verification["reason"]
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == ORIGINAL


def test_stale_candidate_base_is_rejected(tmp_path):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    candidate = _build(repo)
    rc.save_candidate(candidate, workspace)
    # The live target changed after the candidate was proposed.
    (repo / "pkg" / "calc.py").write_text(GOOD_WITH_DOCSTRING, encoding="utf-8")
    verification = _verify(repo, workspace, candidate)
    assert verification["status"] == "rejected"
    assert "stale candidate" in verification["reason"]

@pytest.mark.parametrize("check_factory", [_pytest_checks, _direct_checks],
                         ids=["pytest-module", "direct-file"])
def test_candidate_cannot_modify_test_file_used_by_its_check(tmp_path, check_factory):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    candidate = rc.build_candidate(
        candidate_id="self-grade", kind="code_patch",
        changes=[{"path": "tests/test_calc.py",
                  "content": "def test_add():\n    assert True\n"}],
        hypothesis="make the check pass by weakening the test",
        evidence_refs=("tests/test_calc.py",), author="agent-b2", source_root=repo,
    )
    rc.save_candidate(candidate, workspace)
    verification = rv.verify_candidate(
        candidate, workspace=workspace, source_root=repo, checks=check_factory())
    assert verification["status"] == "rejected" and verification["passed"] is False
    assert "candidate modifies verification check test/config paths" in verification["reason"]
    integrity = verification["evidence"]["test_integrity"]
    assert integrity["ok"] is False
    assert integrity["blocked_targets"] == ["tests/test_calc.py"]
    assert "tests/test_calc.py" in integrity["frozen_paths"]

    # Even a human approval of this evidence cannot promote a self-graded check.
    rg.record_approval(workspace, candidate, verification["evidence_hash"],
                       reviewer="human-reviewer", decision="approve",
                       reason="approved despite the rejected check")
    result = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert result["decision"] == "reject" and result["promoted"] is False
    assert "verifier rejected candidate" in result["reason"]
    assert (repo / "tests" / "test_calc.py").read_text(encoding="utf-8").startswith(
        "from pkg.calc import add")


def test_unreferenced_test_file_edit_is_not_frozen(tmp_path):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    (repo / "tests" / "test_extra.py").write_text(
        "def test_placeholder():\n    assert True\n", encoding="utf-8")
    candidate = rc.build_candidate(
        candidate_id="fix-add-plus-unused-test", kind="code_patch",
        changes=[
            {"path": "pkg/calc.py", "content": GOOD},
            {"path": "tests/test_extra.py",
             "content": "def test_placeholder():\n    assert 1 == 1\n"},
        ],
        hypothesis="fix add() without changing the check's own test file",
        evidence_refs=("tests/test_calc.py",), author="agent-b2", source_root=repo,
    )
    rc.save_candidate(candidate, workspace)
    verification = rv.verify_candidate(
        candidate, workspace=workspace, source_root=repo, checks=_pytest_checks())
    assert verification["status"] == "verified" and verification["passed"] is True
    integrity = verification["evidence"]["test_integrity"]
    assert integrity["ok"] is True and integrity["blocked_targets"] == []
    assert "tests/test_calc.py" in integrity["frozen_paths"]
    assert "tests/test_extra.py" not in integrity["frozen_paths"]


def test_promotion_rejects_when_ledger_chain_is_broken(tmp_path):
    repo, workspace, candidate, verification = _prepare(tmp_path)
    _approve(workspace, candidate, verification["evidence_hash"])
    path = ledger.ledger_path(workspace)
    lines = path.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0])
    record["payload"]["reason"] = "tampered"
    lines[0] = json.dumps(record, ensure_ascii=False)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert ledger.verify_chain(workspace)["ok"] is False

    result = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert result["decision"] == "reject" and result["promoted"] is False
    assert "ledger chain check failed" in result["reason"]
    assert result["ledger"] is None
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == ORIGINAL
    decision = json.loads(
        (rc.candidate_dir(workspace, candidate.candidate_id) / "decision.json")
        .read_text(encoding="utf-8"))
    assert decision["decision"] == "reject" and decision["ledger_chain"]["ok"] is False
    assert ledger.verify_chain(workspace)["ok"] is False


def test_promotion_rejects_when_ledger_anchor_is_missing(tmp_path):
    repo, workspace, candidate, verification = _prepare(tmp_path)
    _approve(workspace, candidate, verification["evidence_hash"])
    anchor = ledger.anchor_path(workspace)
    assert anchor.is_file()
    anchor.unlink()
    assert ledger.verify_chain(workspace)["ok"] is False

    result = rg.promote_candidate(workspace, candidate.candidate_id, repo_root=repo)
    assert result["decision"] == "reject" and result["promoted"] is False
    assert "external anchor missing" in result["reason"]
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == ORIGINAL


def test_cli_propose_verify_approve_promote_rollback_end_to_end(tmp_path, capsys):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    spec = {
        "candidate_id": "cli-fix-add",
        "kind": "code_patch",
        "changes": [{"path": "pkg/calc.py", "content": GOOD}],
        "hypothesis": "add() returns the sum, not the difference",
        "evidence_refs": ["tests/test_calc.py"],
        "author": "agent-b2",
        "risk": "low",
    }
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    checks_path = tmp_path / "checks.json"
    checks_path.write_text(json.dumps(_pytest_checks()), encoding="utf-8")

    assert rg.main([
        "propose", "--workspace", str(workspace), "--repo", str(repo),
        "--spec", str(spec_path), "--base-revision", "test-base",
    ]) == 0
    proposed = json.loads(capsys.readouterr().out)
    assert proposed["candidate_id"] == "cli-fix-add"
    assert proposed["candidate"]["base_revision"] == "test-base"
    assert Path(proposed["candidate_path"]).is_file()
    candidate = rc.load_candidate(proposed["candidate_path"])
    assert candidate.content_hash == proposed["content_hash"]

    assert rg.main([
        "verify", "--workspace", str(workspace), "--candidate", "cli-fix-add",
        "--source", str(repo), "--checks", str(checks_path),
    ]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["status"] == "verified" and verified["passed"] is True
    evidence_hash = verified["evidence_hash"]

    assert rg.main([
        "approve", "--workspace", str(workspace), "--candidate", "cli-fix-add",
        "--evidence-hash", evidence_hash, "--reviewer", "cli-human",
        "--reason", "reviewed the diff and the verification evidence",
        "--decision", "approve",
    ]) == 0
    capsys.readouterr()

    assert rg.main([
        "promote", "--workspace", str(workspace), "--candidate", "cli-fix-add",
        "--repo", str(repo),
    ]) == 0
    promoted = json.loads(capsys.readouterr().out)
    assert promoted["decision"] == "promote" and promoted["promoted"] is True
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == GOOD

    assert rg.main([
        "rollback", "--workspace", str(workspace), "--candidate", "cli-fix-add",
        "--repo", str(repo),
    ]) == 0
    rolled_back = json.loads(capsys.readouterr().out)
    assert rolled_back["ok"] is True
    assert (repo / "pkg" / "calc.py").read_text(encoding="utf-8") == ORIGINAL
    assert ledger.verify_chain(workspace)["ok"] is True


def test_propose_rejects_unknown_spec_fields(tmp_path):
    repo = _repo(tmp_path)
    workspace = tmp_path / "ws"
    spec = {
        "candidate_id": "unknown-field", "kind": "code_patch",
        "changes": [{"path": "pkg/calc.py", "content": GOOD}],
        "hypothesis": "h", "evidence_refs": ["tests/test_calc.py"],
        "author": "agent-b2", "command": "rm -rf /",
    }
    with pytest.raises(ValueError, match="unknown candidate spec fields: command"):
        rg.propose_candidate(workspace, repo, spec)
    assert not (workspace / "state").exists()
