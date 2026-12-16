"""T4/T5: /review page and API (Flask test client, temp workspace)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest


@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    # Keep protocol rules isolated from the production repo rules: seed a temp
    # rules folder and point PARTNER_RULES_DIR at it.
    rules = tmp_path / "rules"
    rules.mkdir()
    for rid in ("artifact_policy", "reply_shape", "when_to_ask"):
        (rules / f"{rid}.md").write_text(
            f"---\nid: {rid}\ntitle: {rid}\nversion: 1\nstatus: proposed\n"
            f"approved_by: null\napproved_at: null\nscope: [direct_answer]\n---\n\n正文 {rid}\n",
            encoding="utf-8")
    (rules / "protocol.json").write_text(json.dumps({"protocol_version": 0, "approved_rules": []}))
    monkeypatch.setenv("PARTNER_RULES_DIR", str(rules))
    # seed before boot so recover/startup sees nothing unusual
    conv = tmp_path / "conversations"
    conv.mkdir(parents=True)
    for idx in range(24):
        cid = f"conv_case{idx:03d}"
        (conv / f"{cid}.json").write_text(json.dumps({
            "conversation_id": cid,
            "messages": [
                {"message_id": f"u{idx}", "role": "user", "text": f"请解释第 {idx} 个概念。"},
                {"message_id": f"a{idx}", "role": "assistant", "status": "done",
                 "text": f"第 {idx} 个概念是用于把用户问题变成可验证步骤的机制。它先定义目标，再选指标，最后留下证据。",
                 "extra": {"kind": "chat", "artifacts": ([{"name": "x.json"}] if idx == 3 else [])}},
            ]}, ensure_ascii=False), encoding="utf-8")
    from partner.evolution import review_store
    review_store.ensure_config(tmp_path)
    review_store.scan_history(tmp_path, limit_per_class=40)

    from partner.web.app import create_app
    app = create_app(workspace_root=str(tmp_path))
    app.config["TESTING"] = True
    client = app.test_client()
    session = client.get("/api/session")
    assert session.status_code == 200
    client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
    return SimpleNamespace(app=app, client=client, workspace=tmp_path)


def test_review_redirects_to_improve_and_legacy_page_serves_tabs(web):
    r = web.client.get("/review")
    assert r.status_code == 302 and r.headers["Location"].endswith("/improve")
    legacy = web.client.get("/review/legacy")
    assert legacy.status_code == 200
    r = legacy
    assert r.status_code == 200 and "评审台" in r.get_data(as_text=True)
    html = r.get_data(as_text=True)
    # 2026-12-16 redesign: one card per item, grouped only by completion state;
    # per-item approve/reject/discuss actions live on the card itself.
    for token in ("未完成", "已完成", "已不批准", "讨论", "不批准", "确认本条",
                  "/api/review/board", "/api/review/discuss"):
        assert token in html


def test_overview_shows_pending_prelabels_and_hides_holdout(web):
    r = web.client.get("/api/review/overview?tab=pending_label")
    assert r.status_code == 200, r.data
    data = r.get_json()
    assert data["tabs"]["pending_label"] >= 20
    assert data["prelabel_disclaimer"]
    assert data["holdout_exposed"] is False
    assert isinstance(data["protocol"]["protocol_version"], int)
    ids = {c["case_id"] for c in data["cases"]}
    from partner.evolution import review_store as store
    holdout = {c["case_id"] for c in store.load_holdout(web.workspace)}
    assert ids and not (ids & holdout)
    assert all(c["agent_prelabel"]["label"] in ("attach", "no_attach", "brief", "adequate") for c in data["cases"])


def test_one_shot_label_submit_and_locked_resubmit(web):
    data = web.client.get("/api/review/overview?tab=pending_label&class_id=misattached_artifact").get_json()
    cases = data["cases"]
    picks = cases[:2]
    items = [{"case_id": picks[0]["case_id"], "label": "no_attach"},
             {"case_id": picks[1]["case_id"], "label": "attach"}]
    r = web.client.post("/api/review/labels", json={"items": items})
    assert r.status_code == 200, r.data
    body = r.get_json()
    assert body["ok"] and len(body["updated"]) == 2
    again = web.client.post("/api/review/labels", json={"items": [items[0]]})
    assert again.status_code == 409 and again.get_json()["errors"][0]["code"] == 409
    # labels persist across reload
    overview = web.client.get("/api/review/overview?tab=all").get_json()
    by_id = {c["case_id"]: c for c in overview["cases"]}
    assert by_id[picks[0]["case_id"]]["user_label"] == "no_attach"
    assert by_id[picks[0]["case_id"]]["label_source"] == "user"


def test_replay_and_tabs_and_export_and_scan_and_run(web):
    data = web.client.get("/api/review/overview?tab=pending_label&class_id=misattached_artifact").get_json()
    case = next(c for c in data["cases"] if c["agent_prelabel"]["stratum"] == "clear_no_attach")
    web.client.post("/api/review/labels", json={"items": [{"case_id": case["case_id"], "label": "no_attach"}]})
    r = web.client.post("/api/review/replay", json={"class_id": "misattached_artifact"})
    assert r.status_code == 200, r.data
    assert r.get_json()["protocol_version"] >= 0
    after = web.client.get("/api/review/overview?tab=all&class_id=misattached_artifact").get_json()
    marked = {c["case_id"]: c for c in after["cases"]}[case["case_id"]]
    assert marked["observed"] and marked["status"] in ("open", "fixed", "regressed")
    assert after["last_reviewed_at"]
    # scan is additive: labels preserved
    scan = web.client.post("/api/review/scan", json={"limit_per_class": 40})
    assert scan.status_code == 200 and scan.get_json()["ok"]
    after_scan = web.client.get("/api/review/overview?tab=all").get_json()
    assert {c["case_id"]: c for c in after_scan["cases"]}[case["case_id"]]["user_label"] == "no_attach"
    # export excludes holdout
    exp = web.client.get("/api/review/export?class_id=misattached_artifact")
    assert exp.status_code == 200 and exp.mimetype.startswith("application/x-ndjson")
    text = exp.get_data(as_text=True)
    from partner.evolution import review_store as store
    holdout = {c["case_id"] for c in store.load_holdout(web.workspace, class_id="misattached_artifact")}
    assert not any(cid in text for cid in holdout)
    assert case["case_id"] in text
    # run once records request and returns gate; class selection limit 3
    run = web.client.post("/api/review/run", json={})
    assert run.status_code == 200 and "trigger" in run.get_json()
    bad = web.client.post("/api/review/classes/select", json={"classes": [
        "misattached_artifact", "too_brief_reply", "missing_confirmation", "unnecessary_clarification"]})
    assert bad.status_code == 400
    unknown = web.client.post("/api/review/classes/select", json={"classes": ["not_a_class"]})
    assert unknown.status_code == 400
    ok = web.client.post("/api/review/classes/select", json={"classes": ["misattached_artifact", "too_brief_reply"]})
    assert ok.status_code == 200 and ok.get_json()["selected_classes"] == ["misattached_artifact", "too_brief_reply"]


def test_review_page_only_local_route_no_new_service(web):
    # Same Flask app/port; page registered in app.url_map; no separate server started.
    rules = [rule.rule for rule in web.app.url_map.iter_rules()]
    assert "/review" in rules and "/api/review/overview" in rules and "/api/review/labels" in rules


def test_review_rules_approval_panel_and_metrics(web):
    rules = web.client.get("/api/review/rules")
    assert rules.status_code == 200
    payload = rules.get_json()
    assert {r["id"] for r in payload["rules"]} >= {"artifact_policy", "reply_shape"}
    assert payload["rubric"]["status"] in {"proposed", "approved"}
    metrics = web.client.get("/api/review/metrics")
    assert metrics.status_code == 200
    data = metrics.get_json()
    assert "misattached_artifact" in {c["class_id"] for c in data["classes"]}
    assert "smoke_note" in data and "labels_export" in data


def test_review_patches_endpoint_and_panel(web):
    r = web.client.get("/api/review/patches")
    assert r.status_code == 200 and "patches" in r.get_json()
