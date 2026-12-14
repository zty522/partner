"""Protected files need an explicit review marker or record."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from scripts.check_protected_files import (
    approval_from_messages,
    approval_from_records,
    evaluate_changed,
    load_config,
    main,
    match_protected,
    protected_paths,
)

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "scripts/protected_files.json"


def test_protected_categories_cover_gate_schema_eval_cua_and_secrets():
    config = load_config(CONFIG)
    assert match_protected("partner/components/evidence_gate/component.py", config)
    assert match_protected("partner/components/evidence_gate/verdict.schema.json", config)
    assert match_protected("partner/events/evidence_gate.py", config)
    assert match_protected("scripts/evolution/replay_code_copy_feature.py", config)
    assert match_protected("scripts/check_protected_files.py", config)
    assert match_protected("partner/cua/approval.py", config)
    assert match_protected("partner/web/cua_api.py", config)
    assert match_protected("partner/tools/approval.py", config)
    assert match_protected("partner/web/approvals.py", config)
    assert match_protected("config/api.json", config)
    assert match_protected("README.md", config) == []


def test_change_without_approval_is_rejected():
    config = load_config(CONFIG)
    changed = ["partner/components/evidence_gate/component.py", "partner/components/evidence_gate/contract.schema.json"]
    result = evaluate_changed(changed, [], [], config)
    assert result["ok"] is False
    assert set(result["protected"]) == set(changed)
    assert "Protected-Review" in result["reason"]


def test_commit_trailer_or_review_record_approves():
    config = load_config(CONFIG)
    changed = ["partner/components/evidence_gate/component.py"]
    trailer = ["feat: harden gate\n\nProtected-Review: reviewer-a — checked schema and tests"]
    assert evaluate_changed(changed, trailer, [], config)["ok"] is True
    mask = ["feat: harden gate\n\nProtected-Review: reviewer-a"]  # no reason
    assert evaluate_changed(changed, mask, [], config)["ok"] is False
    record = {"reviewer": "reviewer-b", "reason": "manual review", "approved_at": "2026-12-14T00:00:00Z",
              "files": ["partner/components/evidence_gate/**"]}
    assert evaluate_changed(changed, [], [record], config)["ok"] is True
    wrong = dict(record, files=["partner/web/**"])
    assert evaluate_changed(changed, [], [wrong], config)["ok"] is False


def test_approval_record_reader_requires_complete_fields(tmp_path):
    config = load_config(CONFIG)
    directory = tmp_path / "docs-local/protected_reviews"
    directory.mkdir(parents=True)
    (directory / "bad.json").write_text(json.dumps({"reviewer": "x"}), encoding="utf-8")
    (directory / "good.json").write_text(json.dumps({
        "reviewer": "alice", "reason": "reviewed", "approved_at": "2026-12-14T00:00:00Z",
        "files": ["partner/components/evidence_gate/**"]}), encoding="utf-8")
    protected = protected_paths(["partner/components/evidence_gate/component.py"], config)
    records = approval_from_records(tmp_path, config, protected)
    assert len(records) == 1 and records[0]["reviewer"] == "alice"


def test_cli_git_range_requires_trailer(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "scripts").mkdir()
    shutil.copy2(CONFIG, repo / "scripts/protected_files.json")
    rel = "partner/components/evidence_gate/component.py"
    (repo / rel).parent.mkdir(parents=True)
    (repo / rel).write_text("x = 1\n", encoding="utf-8")
    def git(*args):
        return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    git("init", "-q")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "test")
    git("add", ".")
    git("commit", "-qm", "initial")
    (repo / rel).write_text("x = 2\n", encoding="utf-8")
    git("add", rel)
    git("commit", "-qm", "change gate without review")
    rc = main(["--root", str(repo), "--config", str(repo / "scripts/protected_files.json"), "--base", "HEAD~1"])
    assert rc == 1
    assert "REVIEW REQUIRED" in capsys.readouterr().err
    (repo / rel).write_text("x = 3\n", encoding="utf-8")
    git("add", rel)
    git("commit", "-qm", "change gate\n\nProtected-Review: reviewer-a — checked")
    rc = main(["--root", str(repo), "--config", str(repo / "scripts/protected_files.json"), "--base", "HEAD~1"])
    assert rc == 0
    assert "protected files: OK" in capsys.readouterr().out
