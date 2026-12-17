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
    # User approved missing_attachment on 2026-12-16: 5 active / 3 proposed.
    assert d["counts"]["checks_active"] == 5 and d["counts"]["checks_proposed"] == 3
    active_ids = {c["check_id"] for c in d["views"]["checks"] if c["kind"] == "check" and c["status"] == "active"}
    assert "missing_attachment" in active_ids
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
    # missing_attachment is already user-approved (kept active); exercise the
    # write paths on proposed checks so the test never rolls back user data.
    r = web.post("/api/improve/checks/overlong_reply/approve", json={"note": "试标"})
    assert r.status_code == 200, r.data
    body = r.get_json()
    assert body["ok"] is True and body["check"]["status"] == "active"
    assert body["check"]["trial"]["required"] == 20
    assert body["board"]["counts"]["checks_proposed"] == 2
    r2 = web.post("/api/improve/checks/premature_stop/reject", json={"reason": "暂不需要"})
    assert r2.status_code == 200 and r2.get_json()["ok"] is True
    assert r2.get_json()["board"]["counts"]["checks_proposed"] == 1
    r3 = web.post("/api/improve/checks/overlong_reply/retire", json={"reason": "先停"})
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


def test_external_propose_button_injects_bounded_fetcher(web, monkeypatch):
    import partner.evolution.review_curiosity as _cur

    captured = {}

    def fake_external(ws, *, reason="internal_exhausted", sources=None, budget=3, provider=None, fetcher=None):
        captured["fetcher"] = fetcher
        captured["reason"] = reason
        return {"ok": True, "proposals": [], "mode": "external"}

    monkeypatch.setattr(_cur, "propose_from_external", fake_external)
    r = web.post("/api/improve/checks/propose", json={"mode": "external", "reason": "user_ask"})
    assert r.status_code == 200 and r.get_json()["ok"] is True
    assert callable(captured["fetcher"]) and captured["reason"] == "user_ask"


def test_external_fetcher_rejects_untrusted_before_network():
    from partner.evolution.review_external_fetch import fetch_text

    try:
        fetch_text("https://evil.example.invalid/readme")
        raise AssertionError("expected untrusted URL rejection")
    except ValueError as exc:
        assert "untrusted" in str(exc)


def test_system_summary(web):
    r = web.get("/api/improve/system")
    assert r.status_code == 200
    d = r.get_json()
    assert d["protocol_version"] == 0 and d["health"]["ok"] is True
    assert d["review"]["audit_ok"] is True


def test_discuss_retry_and_reval_routes(web, tmp_path, monkeypatch):
    import partner.evolution.review_discuss as _rd

    called = {}
    monkeypatch.setattr(_rd, "spawn_reply", lambda ws, item: called.setdefault("item", item) or True)
    r = web.post("/api/improve/discuss/retry", json={"item": "item:case_misattached_artifact_0"})
    assert r.status_code == 200 and r.get_json()["ok"] is True and called["item"].startswith("item:")
    r = web.post("/api/improve/items/case_misattached_artifact_0/label", json={"label": "no_attach"})
    assert r.status_code == 200
    one = web.post("/api/improve/items/case_misattached_artifact_0/reval", json={})
    assert one.status_code == 200 and one.get_json()["ok"] is True
    item = one.get_json()["item_id"]
    assert item == "case_misattached_artifact_0"
    batch = web.post("/api/improve/reval", json={"check_id": "misattached_artifact"})
    assert batch.status_code == 200 and batch.get_json()["ok"] is True
    assert batch.get_json()["replayed"] >= 1


def test_pair_generate_and_choose_routes(web, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from partner.evolution import review_items

    class FakeLLM:
        async def chat(self, *a, **k):
            return SimpleNamespace(content="先给结论。这是改进版。因为原版缺少依据，所以补一句依据。")

    import partner.llm.seam as _seam

    monkeypatch.setattr(_seam, "build_provider", lambda *a, **k: FakeLLM())
    review_items.append_or_update_item(tmp_path, {
        "item_id": "item_brief_api", "check_id": "too_brief_reply", "class_id": "too_brief_reply",
        "user_msg": "解释递归", "reply": "就是函数调用自身。", "label_kind": "preference",
        "user_label": "", "observed": [], "status": "pending_label",
    })
    r = web.post("/api/improve/items/item_brief_api/pair", json={"reason": "user_ask"})
    assert r.status_code == 200, r.data
    pair = r.get_json()["pair"]
    assert pair["pair_id"] and pair["b"]["text"].startswith("先给结论")
    chosen = web.post(f"/api/improve/pairs/{pair['pair_id']}/choose", json={"choice": "B"})
    assert chosen.status_code == 200 and chosen.get_json()["pair"]["choice"] == "B"
    again = web.post(f"/api/improve/pairs/{pair['pair_id']}/choose", json={"choice": "A"})
    assert again.status_code == 409


def test_review_redirects_to_improve_and_legacy_alias(web):
    r = web.get("/review")
    assert r.status_code == 302 and r.headers["Location"].endswith("/improve")
    assert web.get("/review/legacy").status_code == 200
    assert web.get("/review/round_x").status_code == 302


def _shell(web):
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    index = (root / "partner/web/static/index.html").read_text(encoding="utf-8")
    match = re.search(r"assets/index-[A-Za-z0-9_-]+\.js", index)
    assert match, "built shell bundle missing from index.html"
    return index, (root / "partner/web/static" / match.group(0)).read_text(encoding="utf-8")


def test_spa_shell_serves_all_navigation_routes(web):
    """只对话 release: every entry route serves the same chat-only React shell."""
    index, js = _shell(web)
    root_html = web.get("/").get_data(as_text=True)
    for path in ("/", "/todo", "/improve", "/improve/todo", "/improve/items", "/improve/checks",
                 "/improve/experiments", "/improve/history", "/improve/evolution",
                 "/improve?view=checks", "/system", "/agents", "/bases"):
        r = web.get(path)
        assert r.status_code == 200, path
        assert r.get_data(as_text=True) == root_html, path
    assert "assets/index-" in root_html
    for token in ("新对话", "对话记录", "API 设置", "win-controls", "partner-window", "__PARTNER_APP__"):
        assert token in js, token
    # The left navigation has only 对话: old navigation entries and embed panels
    # must not ship in the shell bundle anymore.
    for gone in ("待办", "改进项", "检查项", "/embed/improve", "/embed/system"):
        assert gone not in js, gone


def test_embed_resources_keep_migrated_panels(web):
    """Old static panels are now embed resources (inside the fixed shell)."""
    imp = web.get("/embed/improve").get_data(as_text=True)
    assert "现在要你做什么" in imp and "自进化" in imp and "给自进化的要求" in imp
    assert "embed" in imp and "partner-improve" in imp
    # v3: self-evolution runs/steps, history cards, experiments, technical records
    for keyword in ("/api/improve/evolution/runs", "运行步骤", "对照实验", "技术记录", "evo-hist-card",
                    "data-act=\"evo-toggle\"", "data-act=\"evo-tech\"", "实验运行中", "批准中…",
                    "if (!state.board) return;"):
        assert keyword in imp, keyword
    sys = web.get("/embed/system").get_data(as_text=True)
    for keyword in ("架构", "运行架构检查", "组件", "契约", "最近团队"):
        assert keyword in sys, keyword
    assert "embed" in sys


def test_partner_app_window_chrome_markup_and_bundle(web):
    """PartnerApp shell support: controls/drag in the shell bundle + embed pages."""
    markup = ('win-controls', 'data-win="minimize"', 'data-win="maximize"', 'data-win="close"',
              '__PARTNER_APP__', 'aria-label="最小化"', 'aria-label="最大化"', 'aria-label="关闭"')
    for path in ("/embed/improve", "/embed/system"):
        html = web.get(path).get_data(as_text=True)
        for token in markup:
            assert token in html, (path, token)
    _index, js = _shell(web)
    for token in ("win-controls", "minimize", "maximize", "close", "partner-window", "__PARTNER_APP__"):
        assert token in js, token


def test_improve_page_round3_tokens_and_check_examples_api(web):
    """2026-12-17: no protocol version/rubric/modal, criterion merged, samples API."""
    imp = web.get("/embed/improve").get_data(as_text=True)
    for token in ("待批准判定标准", "criterion-block", "rubric-approve", "rubric-reject",
                  "card-details", "check-examples", "展开完整回复", "暂无已发现样例",
                  'data-role="thread-input"', 'data-act="confirm-label"',
                  'data-act="rule-reject"', 'data-act="check-reject"'):
        assert token in imp, token
    for banned in ('id="modal"', "thread-btn", "data-act=\"toggle-thread\"", "确认前会再问一次",
                   "选 A/B 前会再确认一次", "确认后不可更改",
                   "待批准 rubric", "太简略 rubric"):
        assert banned not in imp, banned
    # 协议版本/协议 v may exist only inside the JS display-mapping helper, never
    # as static visible copy (visible-text guard: tests/test_improve_page_v3.py).
    import html as _html_lib
    import re as _re
    for path in ("/embed/system", "/review/legacy"):
        raw = web.get(path).get_data(as_text=True)
        visible = _re.sub(r"<script\b[^>]*>.*?</script>|<style\b[^>]*>.*?</style>", " ", raw, flags=_re.S | _re.I)
        visible = _html_lib.unescape(_re.sub(r"<[^>]+>", " ", visible))
        for banned in ("协议 v", "协议版本", "协议", "rubric"):
            assert banned.lower() not in visible.lower(), (path, banned)
    r = web.get("/api/improve/check-examples")
    assert r.status_code == 200, r.data
    data = r.get_json()
    assert set(data) >= {"generated_at", "cache", "checks", "total"}
    assert "overlong_reply" in data["checks"]
    for cid, entry in data["checks"].items():
        assert set(entry) >= {"check_id", "name", "version", "rule", "examples"}
        assert entry["check_id"] == cid and isinstance(entry["examples"], list)
    # refresh=1 is accepted and rebuilds; unknown check filter returns empty checks.
    again = web.get("/api/improve/check-examples?refresh=1")
    assert again.status_code == 200 and again.get_json()["cache"] == "rebuilt"
    one = web.get("/api/improve/check-examples?check_id=overlong_reply")
    assert one.status_code == 200 and set(one.get_json()["checks"]) <= {"overlong_reply"}
