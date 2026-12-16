"""v2 boundary: checks registry + items migration/holdout/auto-activation."""
from __future__ import annotations

import json
from pathlib import Path

from partner.evolution import review_items

REPO = Path(__file__).resolve().parents[1]


def _ws(tmp_path: Path) -> Path:
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules/checks.json").write_text((REPO / "rules/checks.json").read_text(encoding="utf-8"), encoding="utf-8")
    root = tmp_path / "share/review"
    (root / "case_sets").mkdir(parents=True)
    (root / "holdout").mkdir(parents=True)
    (root / "case_sets/misattached_artifact-v1.jsonl").write_text(json.dumps({
        "case_id": "case_misattached_artifact_x", "class_id": "misattached_artifact",
        "user_msg": "解释", "reply": "解释。", "artifacts": [], "agent_prelabel": {"label": "no_attach"},
        "user_label": "", "observed": [], "status": "pending_label", "ever_fixed": False,
        "turn_id": "m", "message_id": "m", "conversation_id": "c", "context_ref": "x"}) + "\n")
    (root / "holdout/misattached_artifact-holdout-v1.jsonl").write_text(json.dumps({
        "case_id": "holdout_x", "class_id": "misattached_artifact", "user_msg": "h", "reply": "h"}) + "\n")
    review_items.migrate_items(tmp_path)
    return tmp_path


def test_check_v2_passes_clean_and_catches_auto_active(tmp_path):
    from scripts.check_review_boundaries import check_v2

    ws = _ws(tmp_path)
    errors: list[str] = []
    info: dict = {}
    check_v2(ws, REPO, errors, info)
    # 2026-12-16: user approved missing_attachment -> 5 active checks.
    assert errors == [] and info["items_total"] == 1 and info["checks_by_status"]["active"] == 5
    # simulate an agent marking a proposed check active without user approval
    path = ws / "rules/checks.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for c in data["checks"]:
        if c["check_id"] == "overlong_reply":
            c["status"] = "active"  # no approved_by
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    errors2: list[str] = []
    check_v2(ws, REPO, errors2, {})
    assert any("active without approved_by" in e for e in errors2)


def test_check_v2_catches_holdout_in_items(tmp_path):
    from scripts.check_review_boundaries import check_v2

    ws = _ws(tmp_path)
    rows = review_items.load_items(ws)
    rows.append({"item_id": "holdout_x", "check_id": "misattached_artifact", "case_id": "holdout_x",
                 "user_msg": "h", "reply": "h", "user_label": "", "observed": []})
    review_items.save_items(ws, rows)
    errors: list[str] = []
    info: dict = {}
    check_v2(ws, REPO, errors, info)
    assert any("holdout ids present" in e for e in errors) and "holdout_x" in info.get("holdout_exposed_ids", [])
