"""T10: rule/rubric approval is user-only, bumps version and writes ledger."""
from __future__ import annotations

import json
from pathlib import Path

from partner.evolution import protocol_approval as pa
from partner.protocol import rules as R


def _rules(tmp_path: Path) -> Path:
    root = tmp_path / "rules"
    root.mkdir()
    for rid in ("artifact_policy", "reply_shape"):
        (root / f"{rid}.md").write_text(
            f"---\nid: {rid}\ntitle: {rid}\nversion: 1\nstatus: proposed\n"
            f"approved_by: null\napproved_at: null\nscope: [direct_answer]\n---\n\n正文 {rid}\n",
            encoding="utf-8")
    (root / "protocol.json").write_text(json.dumps({"protocol_version": 0, "approved_rules": []}))
    return root


def test_approve_rules_bumps_version_and_writes_ledger(tmp_path):
    root = _rules(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    result = pa.approve_rules(ws, ["reply_shape"], approver="user", note="ok", directory=root)
    assert result["ok"] is True and result["protocol_version"] == 1
    assert result["changed"] == ["reply_shape"]
    assert R.protocol_version(root) == 1
    active = R.active_rules(root)
    assert [r.id for r in active] == ["reply_shape"]
    assert active[0].status == "approved" and active[0].approved_by == "user"
    assert "已批准交互协议 v1" in R.render_rules_block(directory=root)
    # second approval is idempotent (no version bump)
    again = pa.approve_rules(ws, ["reply_shape"], directory=root)
    assert again["ok"] is False and again["protocol_version"] == 1
    audit = (ws / "share/review/audit.jsonl").read_text(encoding="utf-8")
    assert "protocol.rules_approved" in audit and "reply_shape" in audit
    # ledger chain and hash-chained review audit both verify
    from partner.evolution.ledger import verify_chain
    from partner.evolution.review_store import verify_audit_chain
    assert verify_chain(ws)["ok"] is True
    assert verify_audit_chain(ws)["ok"] is True


def test_approve_rubric_and_rule_count_limit(tmp_path):
    root = _rules(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    state = pa.ensure_rubric(ws)
    assert state["status"] == "proposed"
    res = pa.approve_rubric(ws, approver="user")
    assert res["ok"] is True and res["rubric"]["status"] == "approved"
    assert pa.ensure_rubric(ws)["status"] == "approved"
    # too many rules rejected before approval
    for i in range(35):
        (root / f"x{i}.md").write_text(f"---\nid: x{i}\ntitle: x\nversion: 1\nstatus: proposed\n---\n\nx\n", encoding="utf-8")
    try:
        pa.approve_rules(ws, ["reply_shape"], directory=root)
        raise AssertionError("expected max-rules rejection")
    except ValueError as exc:
        assert "max 30" in str(exc)


def test_anchor_regression_blocks_rule_approval(tmp_path):
    root = _rules(tmp_path)
    ws = tmp_path / "ws"
    cs = ws / "share/review/case_sets"
    cs.mkdir(parents=True)
    (cs / "misattached_artifact-v1.jsonl").write_text(json.dumps({
        "case_id": "anchor_fixed_bad", "user_msg": "你好", "reply": "你好！",
        "artifacts": [], "observed": [{"value": "attach"}],
        "user_label": "no_attach", "ever_fixed": True,
    }) + "\n", encoding="utf-8")
    try:
        pa.approve_rules(ws, ["reply_shape"], directory=root)
        raise AssertionError("expected anchor block")
    except ValueError as exc:
        assert "anchor regression" in str(exc)
    # approval was refused: rule stays proposed and version unchanged
    assert R.protocol_version(root) == 0
    assert [r.status for r in R.active_rules(root)] == []
