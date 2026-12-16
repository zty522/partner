"""P3 API: unified improve board, check approval, one-shot item label, discuss, system."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO_RULES = Path(__file__).resolve().parents[1] / "rules"


@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules/checks.json").write_text((REPO_RULES / "checks.json").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "rules/protocol.json").write_text(json.dumps({"protocol_version": 0, "approved_rules": []}), encoding="utf-8")
    root = tmp_path / "share/review"
    (root / "case_sets").mkdir(parents=True)
    (root / "holdout").mkdir(parents=True)
    rows = [{
        "case_id": f"case_misattached_artifact_{i}", "class_id": "misattached_artifact",
        "turn_id": f"msg_{i}", "message_id": f"msg_{i}", "conversation_id": f"conv_{i}",
        "user_msg": "解释概念", "reply": "这是一个概念解释。", "artifacts": [],
        "agent_prelabel": {"label": "no_attach", "model": "heuristic-v1", "at": "2026-12-15T15:21:45"},
        "user_label": "", "observed": [{"value": "no_attach", "protocol_version": 0}],
        "status": "pending_label", "ever_fixed": False, "context_ref": "conversation:conv_0",
    } for i in range(3)]
    (root / "case_sets/misattached_artifact-v1.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    (root / "holdout/misattached_artifact-holdout-v1.jsonl").write_text("{}\n", encoding="utf-8")
    from partner.evolution import review_items

    review_items.migrate_items(tmp_path)
    from partner.web.app import create_app

    app = create_app(workspace_root=str(tmp_path))
    app.config["TESTING"] = True
    client = app.test_client()
    session = client.get("/api/session")
    assert session.status_code == 200
    client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
    return client


def test_board_counts_and_views(web):
    r = web.get("/api/improve/board")
    assert r.status_code == 200
    d = r.get_json()
    assert d["protocol_version"] == 0 and d["holdout_exposed"] is False
    assert d["counts"]["checks_active"] == 4 and d["counts"]["checks_proposed"] == 4
    assert d["counts"]["items_pending"] == 3 and d["counts"]["items_total"] == 3
    assert len(d["views"]["checks"]) == 8 and len(d["views"]["items"]) == 3
    assert {c["kind"] for c in d["todo"]} >= {"rubric", "check", "item"}
    assert d["prelabel_disclaimer"]


def test_item_label_one_shot_and_audit(web, tmp_path):
    r = web.post("/api/improve/items/case_misattached_artifact_0/label", json={"label": "no_attach"})
    assert r.status_code == 200, r.data
    d = r.get_json()
    assert d["ok"] is True and d["item"]["user_label"] == "no_attach"
    assert d["board"]["counts"]["items_pending"] == 2
    again = web.post("/api/improve/items/case_misattached_artifact_0/label", json={"label": "attach"})
    assert again.status_code == 409
    from partner.evolution import review_store

    assert review_store.verify_audit_chain(tmp_path)["ok"] is True
    events = [json.loads(l)["event"] for l in (tmp_path / "share/review/audit.jsonl").read_text().splitlines() if l.strip()]
    assert "review.item.labeled" in events and "label_confirmed" in events


def test_check_approve_reject_retire_paths(web, tmp_path):
    r = web.post("/api/improve/checks/missing_attachment/approve", json={"note": "试标"})
    assert r.status_code == 200, r.data
    body = r.get_json()
    assert body["ok"] is True and body["check"]["status"] == "active"
    assert body["check"]["trial"]["required"] == 20
    assert body["board"]["counts"]["checks_proposed"] == 3
    r2 = web.post("/api/improve/checks/overlong_reply/reject", json={"reason": "暂不需要"})
    assert r2.status_code == 200 and r2.get_json()["ok"] is True
    assert r2.get_json()["board"]["counts"]["checks_proposed"] == 2
    r3 = web.post("/api/improve/checks/missing_attachment/retire", json={"reason": "先停"})
    assert r3.status_code == 200 and r3.get_json()["check"]["status"] == "retired"
    from partner.evolution import review_store

    assert review_store.verify_audit_chain(tmp_path)["ok"] is True


def test_discuss_item_key_and_proposal_endpoint(web, tmp_path, monkeypatch):
    import partner.evolution.review_curiosity as _cur

    monkeypatch.setattr(_cur, "propose_from_curiosity", lambda *a, **k: {"ok": True, "proposals": [], "mode": "curiosity"})
    r = web.post("/api/improve/discuss", json={"item": "item:case_misattached_artifact_0", "text": "为什么预判不该附？"})
    assert r.status_code == 200, r.data
    thread = r.get_json()["thread"]
    assert len(thread) == 1 and thread[0]["role"] == "user"
    got = web.get("/api/improve/discuss?item=item:case_misattached_artifact_0")
    assert got.status_code == 200 and got.get_json()["thread"][0]["text"] == "为什么预判不该附？"
    # proposal endpoint never auto-activates checks; unavailable source reports honestly
    p = web.post("/api/improve/checks/propose", json={"mode": "curiosity", "reason": "user_ask"})
    assert p.status_code == 200
    body = p.get_json()
    assert body.get("mode") == "curiosity" and "board" in body


def test_system_summary(web):
    r = web.get("/api/improve/system")
    assert r.status_code == 200
    d = r.get_json()
    assert d["protocol_version"] == 0 and d["health"]["ok"] is True
    assert d["review"]["audit_ok"] is True
