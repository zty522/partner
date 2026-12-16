"""Workspace rules directory: seed from repo, user writes never dirty the repo."""
from __future__ import annotations

import json
from pathlib import Path

from partner.evolution import review_checks
from partner.protocol import rules as protocol_rules

ROOT = Path(__file__).resolve().parents[1]


def test_rules_dir_seeds_workspace_copy_and_writes_stay_in_workspace(tmp_path, monkeypatch):
    monkeypatch.delenv("PARTNER_RULES_DIR", raising=False)
    ws = tmp_path / "partner_workspace"
    ws.mkdir()
    repo_checks = ROOT / "rules/checks.json"
    before = repo_checks.read_bytes()

    rules_root = protocol_rules.rules_dir(ws)
    assert rules_root == ws / "rules"
    assert (rules_root / "checks.json").is_file()
    assert (rules_root / "protocol.json").is_file()
    assert (rules_root / "reply_shape.md").is_file()

    # Approving a proposed check writes the workspace copy only; repo stays clean.
    checks = json.loads((rules_root / "checks.json").read_text(encoding="utf-8"))
    proposed = next(c for c in checks["checks"] if c.get("status") == "proposed")
    result = review_checks.approve_check(ws, proposed["check_id"], approver="user", note="test")
    assert result.get("ok") is True
    assert review_checks.checks_path(ws) == ws / "rules" / "checks.json"
    after = json.loads((ws / "rules" / "checks.json").read_text(encoding="utf-8"))
    assert next(c for c in after["checks"] if c["check_id"] == proposed["check_id"])["status"] == "active"
    assert repo_checks.read_bytes() == before, "approval must not modify repository rules/"


def test_rules_dir_keeps_existing_workspace_rules(tmp_path, monkeypatch):
    monkeypatch.delenv("PARTNER_RULES_DIR", raising=False)
    ws = tmp_path / "partner_workspace"
    (ws / "rules").mkdir(parents=True)
    (ws / "rules" / "checks.json").write_text('{"schema_version":1,"checks":[]}', encoding="utf-8")
    assert protocol_rules.rules_dir(ws) == ws / "rules"
    assert json.loads((ws / "rules" / "checks.json").read_text()) == {"schema_version": 1, "checks": []}
