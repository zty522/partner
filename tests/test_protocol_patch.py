"""T10: supported experiment -> proposed rule patch -> user approval -> version+1."""
from __future__ import annotations

import json
from pathlib import Path

from partner.evolution import protocol_patch as pp
from partner.protocol import rules as R


def _rules(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "artifact_policy.md").write_text(
        "---\nid: artifact_policy\ntitle: 产物附件策略\nversion: 1\nstatus: approved\n"
        "approved_by: user\napproved_at: 2026-12-15\nscope: [direct_answer]\n---\n\n"
        "# 产物附件策略\n1. 用户没有明确要求时不附产物。\n", encoding="utf-8")
    (root / "protocol.json").write_text(json.dumps({"protocol_version": 1, "approved_rules": ["artifact_policy"]}))


def _exp(final: bool = True, verdict: str = "supported") -> dict:
    return {"verdict": {"verdict": verdict, "effect": {"A": 0.0, "B": 0.1, "C": 0.2}},
            "label": {"claim_id": "misattached-artifact-v1", "final": final,
                      "label_source": "user" if final else "agent_prelabel_smoke",
                      "n": 32, "arms": {"A": 0.0, "B": 0.1, "C": 0.2}, "cost": {}},
            "contract": {"claim_id": "misattached-artifact-v1"}}


def test_supported_experiment_proposes_patch_but_does_not_apply(tmp_path):
    root = tmp_path / "rules"; _rules(root)
    ws = tmp_path / "ws"; ws.mkdir()
    before = (root / "artifact_policy.md").read_text(encoding="utf-8")
    patch = pp.propose_rule_patch(ws, _exp(), rule_dir=root)
    assert patch["status"] == "proposed" and "仅" in patch["diff"]
    assert (root / "artifact_policy.md").read_text(encoding="utf-8") == before
    assert pp.list_patches(ws)[0]["patch_id"] == patch["patch_id"]
    # non-supported / non-final never proposes
    assert pp.propose_rule_patch(ws, _exp(verdict="confounded"), rule_dir=root)["status"] == "no_patch"
    assert pp.propose_rule_patch(ws, _exp(final=False), rule_dir=root)["status"] == "no_patch"


def test_user_approval_applies_patch_bumps_version_and_writes_ledger(tmp_path):
    root = tmp_path / "rules"; _rules(root)
    ws = tmp_path / "ws"; ws.mkdir()
    patch = pp.propose_rule_patch(ws, _exp(), rule_dir=root)
    result = pp.approve_patch(ws, patch["patch_id"], approver="user", rule_dir=root)
    assert result["ok"] is True and result["protocol_version"] == 2
    assert R.protocol_version(root) == 2
    text = (root / "artifact_policy.md").read_text(encoding="utf-8")
    assert "外部检索/调研本身不自动附产物" in text
    again = pp.approve_patch(ws, patch["patch_id"], rule_dir=root)
    assert again["ok"] is False and R.protocol_version(root) == 2
    from partner.evolution.ledger import verify_chain
    assert verify_chain(ws)["ok"] is True


def test_anchor_regression_blocks_patch_approval(tmp_path):
    root = tmp_path / "rules"; _rules(root)
    ws = tmp_path / "ws"; cs = ws / "share/review/case_sets"; cs.mkdir(parents=True)
    (cs / "misattached_artifact-v1.jsonl").write_text(json.dumps({
        "case_id": "fixed_bad", "user_msg": "你好", "reply": "你好", "artifacts": [],
        "observed": [{"value": "attach"}], "user_label": "no_attach", "ever_fixed": True}) + "\n")
    patch = pp.propose_rule_patch(ws, _exp(), rule_dir=root)
    try:
        pp.approve_patch(ws, patch["patch_id"], rule_dir=root)
        raise AssertionError("expected anchor block")
    except ValueError as exc:
        assert "anchor regression" in str(exc)
    assert R.protocol_version(root) == 1
    assert "外部检索/调研本身不自动附产物" not in (root / "artifact_policy.md").read_text(encoding="utf-8")
