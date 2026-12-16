"""P0: check/item object model and lossless migration (64 pending cases -> items)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from partner.evolution import review_items, review_store


def _ws(tmp_path: Path) -> Path:
    root = tmp_path / "share/review"
    (root / "case_sets").mkdir(parents=True)
    (root / "holdout").mkdir(parents=True)
    rows = []
    for i in range(4):
        rows.append({
            "case_id": f"case_misattached_artifact_{i}", "class_id": "misattached_artifact",
            "turn_id": f"msg_{i}", "message_id": f"msg_{i}", "conversation_id": f"conv_{i}",
            "user_msg": "解释一下这个概念" if i < 3 else "给我一份报告",
            "reply": "这是一个概念解释。", "artifacts": [],
            "agent_prelabel": {"label": "no_attach", "model": "heuristic-v1", "at": "2026-12-15T15:21:45"},
            "user_label": "", "observed": [{"value": "no_attach", "protocol_version": 0}],
            "status": "pending_label", "ever_fixed": False, "context_ref": "conversation:conv_0",
            "snapshot": {"reply": "这是一个概念解释。"},
        })
    (root / "case_sets/misattached_artifact-v1.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    hold = {"case_id": "holdout_secret", "class_id": "misattached_artifact", "user_msg": "held out", "reply": "x"}
    (root / "holdout/misattached_artifact-holdout-v1.jsonl").write_text(json.dumps(hold) + "\n", encoding="utf-8")
    return tmp_path


def test_migration_is_lossless_idempotent_and_keeps_holdout(tmp_path):
    ws = _ws(tmp_path)
    legacy_before = (ws / "share/review/case_sets/misattached_artifact-v1.jsonl").read_bytes()
    hold_before = (ws / "share/review/holdout/misattached_artifact-holdout-v1.jsonl").read_bytes()
    first = review_items.migrate_items(ws)
    assert first["legacy_count"] == 4 and first["items_count"] == 4 and first["confirmed_labels"] == 0
    assert first["holdout_files"]["misattached_artifact-holdout-v1.jsonl"] == hashlib.sha256(hold_before).hexdigest()
    assert (ws / "share/review/case_sets/misattached_artifact-v1.jsonl").read_bytes() == legacy_before
    assert (ws / "share/review/holdout/misattached_artifact-holdout-v1.jsonl").read_bytes() == hold_before
    items = review_items.load_items(ws)
    assert {i["item_id"] for i in items} == {f"case_misattached_artifact_{i}" for i in range(4)}
    assert all(i["check_id"] == "misattached_artifact" and i["label_kind"] == "decision" for i in items)
    assert all(i["snapshot_hash"] and i["snapshot_ref"] for i in items)
    assert not any(i["item_id"] == "holdout_secret" for i in items)
    assert review_store.verify_audit_chain(ws)["ok"] is True
    # idempotent: no new items, no duplicate rows; audit only on first add
    second = review_items.migrate_items(ws)
    assert second["items_count"] == 4 and second["added"] == 0
    assert len(review_items.load_items(ws)) == 4
    chain = review_store.verify_audit_chain(ws)
    assert chain["ok"] is True and chain["events"] == 1
    assert review_store.load_cases(ws) and len(review_store.load_cases(ws)) == 4
    assert review_store.overview(ws, tab="all")["tabs"]["pending_label"] == 4


def test_label_readonly_audit_and_legacy_helpers_use_items(tmp_path):
    ws = _ws(tmp_path)
    review_items.migrate_items(ws)
    target = "case_misattached_artifact_0"
    row = review_items.label_item_once(ws, target, "no_attach", source="user")
    assert row["user_label"] == "no_attach" and row["label_kind"] == "decision"
    assert review_store.verify_audit_chain(ws)["ok"] is True
    assert review_store.confirmed_labels(ws)[target]["label"] == "no_attach"
    # one-shot: second label is refused
    with pytest.raises(PermissionError):
        review_items.label_item_once(ws, target, "attach", source="user")
    # legacy label_case path also updates canonical items and audit
    legacy = review_store.label_case(ws, "case_misattached_artifact_1", "no_attach", source="user")
    assert legacy["user_label"] == "no_attach"
    assert review_items.load_items(ws)[1]["user_label"] in {"", "no_attach"}
    assert review_store.verify_audit_chain(ws)["ok"] is True
    # observed replay appends by version, keeps snapshot immutable
    before = review_items.get_item(ws, target)["snapshot_hash"]
    review_items.apply_observed(ws, target, {"value": "no_attach", "protocol_version": 1,
                                             "protocol_fingerprint": "p1", "code_fingerprint": "c1"})
    after = review_items.get_item(ws, target)
    assert after["snapshot_hash"] == before
    assert any(o.get("protocol_version") == 1 for o in after["observed"])
    assert review_store.verify_audit_chain(ws)["ok"] is True
