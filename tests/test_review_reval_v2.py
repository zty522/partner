"""C: version change -> needs_review -> deterministic reval -> fixed/regressed."""
from __future__ import annotations

import json
from pathlib import Path

from partner.evolution import protocol_approval, review_checks, review_items, review_store

REPO_CHECKS = Path(__file__).resolve().parents[1] / "rules/checks.json"


def _ws(tmp_path: Path) -> Path:
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules/checks.json").write_text(REPO_CHECKS.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "rules/protocol.json").write_text(json.dumps({"protocol_version": 0, "approved_rules": []}), encoding="utf-8")
    (tmp_path / "share/review").mkdir(parents=True)
    review_items.save_items(tmp_path, [
        {"item_id": "item_fixed", "check_id": "misattached_artifact", "class_id": "misattached_artifact",
         "user_msg": "解释概念", "reply": "这是一个概念解释。", "artifacts": [], "user_label": "no_attach",
         "user_label_at": "2026-12-15T15:30:00", "label_source": "user",
         "observed": [{"value": "attach", "protocol_version": 0}], "ever_fixed": True, "status": "fixed"},
        {"item_id": "item_regress", "check_id": "misattached_artifact", "class_id": "misattached_artifact",
         "user_msg": "给我一份报告", "reply": "好的，报告已生成。", "artifacts": [],
         "user_label": "no_attach", "user_label_at": "2026-12-15T15:31:00", "label_source": "user",
         "observed": [{"value": "no_attach", "protocol_version": 0}], "ever_fixed": True, "status": "fixed"},
        {"item_id": "item_pending", "check_id": "misattached_artifact", "class_id": "misattached_artifact",
         "user_msg": "解释", "reply": "解释。", "artifacts": [], "user_label": "",
         "observed": [], "ever_fixed": False, "status": "pending_label"},
    ])
    return tmp_path


def test_version_change_marks_needs_review_and_reval_regresses_fixed(tmp_path):
    ws = _ws(tmp_path)
    (ws / "rules/protocol.json").write_text(json.dumps({"protocol_version": 1, "approved_rules": []}), encoding="utf-8")
    n = protocol_approval._mark_items_needs_review(ws, 1, reason="test")
    assert n == 2
    assert all(i["status"] == "needs_review" for i in review_items.load_items(ws) if i["user_label"])
    events = [json.loads(l)["event"] for l in (ws / "share/review/audit.jsonl").read_text().splitlines() if l.strip()]
    assert "review.reval_requested" in events
    report = review_checks.revalidate_items(ws)
    assert report["replayed"] == 2 and report["skipped"] == 0
    fixed = review_items.get_item(ws, "item_fixed")
    regress = review_items.get_item(ws, "item_regress")
    assert fixed["status"] == "fixed" and fixed["observed"][-1]["protocol_version"] == 1
    assert regress["status"] == "regressed"
    assert regress["observed"][-1]["value"] == "attach"
    # snapshot hash never changes across reval
    assert fixed["snapshot_hash"] == review_items.snapshot_hash(fixed)
    pending = review_items.get_item(ws, "item_pending")
    assert pending["user_label"] in (None, "") and pending["status"] == "pending_label"
    assert review_store.verify_audit_chain(ws)["ok"] is True


def test_reval_single_item_and_unknown(tmp_path):
    ws = _ws(tmp_path)
    (ws / "rules/protocol.json").write_text(json.dumps({"protocol_version": 3, "approved_rules": []}), encoding="utf-8")
    out = review_checks.replay_item(ws, "item_fixed")
    assert out["ok"] is True and out["value"] == "no_attach"
    assert review_items.get_item(ws, "item_fixed")["observed"][-1]["protocol_version"] == 3
    try:
        review_checks.replay_item(ws, "nope")
        raise AssertionError("expected KeyError")
    except KeyError:
        pass
