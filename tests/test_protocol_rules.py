"""T1: rules/ are first-class, user-approved only, and change prompt text."""
from __future__ import annotations

import json
from pathlib import Path

from partner.protocol import rules as R


def _write_rule(root: Path, rule_id: str, status: str = "proposed", body: str = "默认正文") -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{rule_id}.md").write_text(
        f"---\nid: {rule_id}\ntitle: {rule_id} title\nversion: 2\nstatus: {status}\n"
        f"approved_by: user\nauthorized: true\nscope: [direct_answer]\n---\n\n{body}\n",
        encoding="utf-8")


def test_proposed_rules_are_not_injected(tmp_path):
    _write_rule(tmp_path, "artifact_policy")
    (tmp_path / "protocol.json").write_text(json.dumps({"protocol_version": 0, "approved_rules": []}))
    assert R.load_rules(tmp_path)[0].status == "proposed"
    assert R.active_rules(tmp_path) == []
    assert R.render_rules_block(directory=tmp_path) == ""


def test_approved_rule_is_rendered_and_body_change_changes_hash(tmp_path):
    _write_rule(tmp_path, "artifact_policy", "approved", "不附产物。")
    (tmp_path / "protocol.json").write_text(json.dumps({"protocol_version": 3, "approved_rules": ["artifact_policy"]}))
    rules = R.active_rules(tmp_path)
    assert [r.id for r in rules] == ["artifact_policy"]
    block = R.render_rules_block(directory=tmp_path)
    assert "v3" in block and "不附产物。" in block
    old_hash = rules[0].sha256
    _write_rule(tmp_path, "artifact_policy", "approved", "只有用户要文件才附产物。")
    new_hash = R.active_rules(tmp_path)[0].sha256
    assert new_hash != old_hash
    assert "只有用户要文件才附产物。" in R.render_rules_block(directory=tmp_path)


def test_repository_rules_are_proposed_and_version_zero():
    root = Path(__file__).resolve().parents[1] / "rules"
    rules = R.load_rules(root)
    assert {r.id for r in rules} >= {"artifact_policy", "reply_shape", "when_to_ask"}
    assert all(r.status == "proposed" for r in rules)
    assert R.protocol_version(root) == 0
    assert R.active_rules(root) == []


def test_approved_rule_changes_entry_decision_prompt(tmp_path):
    from partner.runtime.entry_decision import build_prompt

    ws = tmp_path
    rules = ws / "rules"
    _write_rule(rules, "reply_shape", "approved", "先给结论，再给一句理由。")
    (rules / "protocol.json").write_text(json.dumps({
        "protocol_version": 4, "approved_rules": ["reply_shape"]}))
    prompt = build_prompt("解释一下这个概念", [], workspace=ws)
    assert "已批准交互协议 v4" in prompt
    assert "先给结论，再给一句理由。" in prompt
    _write_rule(rules, "reply_shape", "approved", "先给结论，再给两句理由。")
    prompt2 = build_prompt("解释一下这个概念", [], workspace=ws)
    assert "先给结论，再给两句理由。" in prompt2
    assert "先给结论，再给一句理由。" not in prompt2


def test_proposed_rule_does_not_change_entry_prompt(tmp_path):
    from partner.runtime.entry_decision import build_prompt

    ws = tmp_path
    rules = ws / "rules"
    _write_rule(rules, "reply_shape", "proposed", "不该注入的草案内容")
    (rules / "protocol.json").write_text(json.dumps({
        "protocol_version": 0, "approved_rules": []}))
    prompt = build_prompt("你好", [], workspace=ws)
    assert "不该注入的草案内容" not in prompt
