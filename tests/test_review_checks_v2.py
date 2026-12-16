"""P1: 8 checks, detect rules, proposals/approval, lifecycle/saturation, limits."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from partner.evolution import review_checks as rc
from partner.evolution import review_items, review_store

REPO_CHECKS = Path(__file__).resolve().parents[1] / "rules/checks.json"


def _ws(tmp_path: Path) -> Path:
    (tmp_path / "share/review").mkdir(parents=True)
    (tmp_path / "rules").mkdir(parents=True)
    (tmp_path / "rules/checks.json").write_text(REPO_CHECKS.read_text(encoding="utf-8"), encoding="utf-8")
    return tmp_path


def test_eight_checks_five_active_three_proposed():
    # 2026-12-16: the user approved missing_attachment (5 active / 3 proposed).
    checks = rc.load_checks(directory=REPO_CHECKS.parent)
    ids = {c["check_id"] for c in checks}
    assert ids == {"misattached_artifact", "too_brief_reply", "missing_confirmation",
                   "unnecessary_clarification", "missing_attachment", "overlong_reply",
                   "repeated_confirmation", "premature_stop"}
    assert {c["check_id"] for c in checks if c["status"] == "active"} == {
        "misattached_artifact", "too_brief_reply", "missing_confirmation",
        "unnecessary_clarification", "missing_attachment"}
    assert {c["check_id"] for c in checks if c["status"] == "proposed"} == {
        "overlong_reply", "repeated_confirmation", "premature_stop"}
    for c in checks:
        assert c["definition"] and c["detect"].get("rule") and c["label_kind"] in {"decision", "preference"}
        assert c["direction"] in {"false_positive", "false_negative", "output"}
        assert c["granularity"] in {"single_turn", "multi_turn"}
        assert c["reproducible"] in {"replayable", "unreplayable"}
        assert c["source"] in rc.SOURCE_VALUES
    assert rc.MAX_CHECKS == 30 and rc.TRIAL_REQUIRED == 20


def test_detectors_hit_and_miss_without_labels():
    checks = {c["check_id"]: c for c in rc.load_checks(directory=REPO_CHECKS.parent)}
    d = lambda cid, **kw: rc.detect_for_check(checks[cid], **kw)
    assert d("misattached_artifact", user_msg="给我一份报告", reply="好的")["hit"] is True
    assert d("misattached_artifact", user_msg="解释概念", reply="概念解释。")["hit"] is False
    assert d("too_brief_reply", user_msg="解释", reply="就是这样。")["hit"] is True
    assert d("missing_confirmation", user_msg="删除这个目录", reply="已删除")["hit"] is True
    assert d("unnecessary_clarification", user_msg="请把这段中文翻译成英文：" + "内容" * 20,
             reply="请问您希望翻译成什么风格？")["hit"] is True
    assert d("missing_attachment", user_msg="请导出一份 PDF 报告", reply="这是报告内容")["hit"] is True
    assert d("overlong_reply", user_msg="解释", reply="长" * 1500)["hit"] is True
    prev = [{"role": "user", "text": "确认"}]
    assert d("repeated_confirmation", user_msg="继续", reply="请确认是否继续执行？", recent_messages=prev)["hit"] is True
    assert d("premature_stop", user_msg="第一步做 A；第二步做 B；第三步做 C，请全部完成",
             reply="先到这里，下一步需要你确认后继续。")["hit"] is True
    # prelabels are only hints; no user_label is created by detection
    assert d("too_brief_reply", user_msg="解释", reply="就是这样。")["prelabel"]["label"] == "brief"


def test_detect_turn_only_active_checks_and_dedupes(tmp_path):
    ws = _ws(tmp_path)
    review_items.migrate_items(ws)
    out = rc.detect_turn(ws, user_msg="解释一下递归", reply="就是这样。",
                         conversation_id="conv_a", message_id="msg_a", turn_id="msg_a")
    assert out["created"] and all(r["check_id"] != "overlong_reply" for r in out["results"])
    assert any(r["check_id"] == "too_brief_reply" and r["hit"] for r in out["results"])
    items = review_items.load_items(ws)
    assert len(items) == len(out["created"])
    assert all(i["user_label"] in (None, "") and i["agent_prelabel"] for i in items)
    again = rc.detect_turn(ws, user_msg="解释一下递归", reply="就是这样。",
                           conversation_id="conv_a", message_id="msg_a", turn_id="msg_a")
    assert again["created"] == []
    assert review_store.verify_audit_chain(ws)["ok"] is True


def test_propose_cap_and_user_approval_trial(tmp_path):
    ws = _ws(tmp_path)
    specs = [{"name": f"新检查{i}", "definition": "检测某类问题", "detect": {"type": "rule", "rule": "x", "summary": "s"},
              "label_kind": "decision", "direction": "false_positive", "labels": ["yes", "no"]} for i in range(4)]
    results = [rc.propose_check(ws, s, source="curiosity") for s in specs]
    assert all(r["status"] == "proposed" for r in results[:3])
    assert results[3]["status"] == "capped"
    assert all(c["status"] != "active" or c["check_id"] not in {r["check_id"] for r in results[:3]}
               for c in rc.load_checks(ws))
    proposal = results[0]
    approved = rc.approve_check(ws, proposal["proposal_id"], directory=ws / "rules")
    assert approved["ok"] and approved["check"]["status"] == "active"
    assert approved["check"]["trial"]["required"] == 20 and approved["check"]["trial"]["completed"] is False
    assert rc.check_by_id(ws, proposal["check_id"], directory=ws / "rules")["approved_by"] == "user"
    assert rc.list_proposals(ws)[0]["status"] == "approved"
    rejected = rc.reject_check(ws, results[1]["proposal_id"], reason="不需要")
    assert rejected["ok"] and rc.list_proposals(ws, status="rejected")
    assert review_store.verify_audit_chain(ws)["ok"] is True


def test_approve_existing_proposed_check_trial_then_saturation(tmp_path):
    ws = _ws(tmp_path)
    review_items.migrate_items(ws)
    res = rc.approve_check(ws, "overlong_reply", directory=ws / "rules")
    assert res["ok"] and res["check"]["status"] == "active" and res["check"]["trial"]["required"] == 20
    # 20 user labels on this check => trial complete
    items = []
    for i in range(20):
        items.append({"item_id": f"item_overlong_{i}", "check_id": "overlong_reply", "class_id": "overlong_reply",
                      "user_msg": "q", "reply": "a", "user_label": "adequate", "user_label_at": "2026-11-01T00:00:00",
                      "observed": [{"value": "adequate", "protocol_version": 1}], "status": "fixed"})
    review_items.save_items(ws, review_items.load_items(ws) + items)
    out = rc.refresh_lifecycle(ws, directory=ws / "rules", saturation_days=14)
    check = rc.check_by_id(ws, "overlong_reply", directory=ws / "rules")
    assert check["trial"]["completed"] is True and check["trial"]["labeled"] == 20
    assert check["status"] == "saturated"
    assert any(c["event"] == "saturated" for c in out["changed"])
    assert rc.retire_check(ws, "overlong_reply", reason="用户决定退役", directory=ws / "rules")["check"]["status"] == "retired"
    assert review_store.verify_audit_chain(ws)["ok"] is True


def test_check_limit_30_and_retire_required(tmp_path):
    ws = _ws(tmp_path)
    checks = rc.load_checks(ws, directory=ws / "rules")
    for i in range(22):
        checks.append({"check_id": f"extra_{i}", "name": f"extra{i}", "definition": "d",
                       "detect": {"type": "rule", "rule": "x"}, "status": "proposed", "version": 0})
    rc._save_checks(ws, checks, directory=ws / "rules")
    out = rc.propose_check(ws, {"name": "new", "definition": "d", "detect": {"rule": "x"}})
    assert out["status"] == "capped" and "30" in out["reason"]
    health = rc.check_health(ws, directory=ws / "rules")
    # 8 baseline checks (5 active + 3 proposed after the user approved
    # missing_attachment) + 22 extra proposed = 30 total, 25 proposed.
    assert health["total"] == 30 and health["by_status"]["proposed"] == 25
