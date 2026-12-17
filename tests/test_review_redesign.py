"""2026-12-16 /review redesign: unified card board, per-item discussion, reject paths.

Covers:
- ``/api/review/board``: one card per item, grouped only by todo/done/rejected.
- User reject / revoke for rules (draft: no version bump; approved: revoke + version+1),
  rubric reject/re-approve, patch reject (target untouched, no version bump).
- Per-item discussion threads: post, persist, auto-reply (LLM mocked), retry.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest


@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    # Isolated temp rules folder (the production repo rules/ must never be touched by tests).
    rules = tmp_path / "rules"
    rules.mkdir()
    for rid in ("artifact_policy", "reply_shape", "when_to_ask"):
        (rules / f"{rid}.md").write_text(
            f"---\nid: {rid}\ntitle: {rid} 标题\nversion: 1\nstatus: proposed\n"
            f"approved_by: null\napproved_at: null\nscope: [direct_answer]\n---\n\n"
            f"{rid} 正文：第 1 条；第 2 条；第 3 条。\n",
            encoding="utf-8")
    (rules / "protocol.json").write_text(json.dumps({"protocol_version": 0, "approved_rules": []}))
    monkeypatch.setenv("PARTNER_RULES_DIR", str(rules))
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

    # Never call a real LLM / spawn background threads from these tests: the
    # console's POST route asks review_discuss.spawn_reply for an auto-reply.
    from partner.evolution import review_discuss
    monkeypatch.setattr(review_discuss, "spawn_reply", lambda *a, **k: False)

    from partner.web.app import create_app
    app = create_app(workspace_root=str(tmp_path))
    app.config["TESTING"] = True
    client = app.test_client()
    session = client.get("/api/session")
    assert session.status_code == 200
    client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
    return SimpleNamespace(app=app, client=client, workspace=tmp_path)


def _board(client):
    r = client.get("/api/review/board")
    assert r.status_code == 200, r.data
    return r.get_json()


def _find(board, key):
    for group in ("todo", "done", "rejected"):
        for item in board["groups"][group]:
            if item["key"] == key:
                return item
    return None


# ---------------------------------------------------------------- board

def test_board_is_one_card_stream_grouped_only_by_completion(web):
    data = _board(web.client)
    assert set(data["groups"]) == {"todo", "done", "rejected"}
    assert data["counts"] == {k: len(v) for k, v in data["groups"].items()}
    # no separate kind sections: rules, rubric and cases share the same todo stream
    todo_keys = {i["key"] for i in data["groups"]["todo"]}
    assert {"rule:artifact_policy", "rule:reply_shape", "rule:when_to_ask", "rubric"} <= todo_keys
    case_items = [i for i in data["groups"]["todo"] if i["kind"] == "case"]
    assert len(case_items) >= 20
    for group, items in data["groups"].items():
        for item in items:
            assert item["group"] == group
            assert item["kind"] in {"rule", "rubric", "patch", "case"}
            assert item["key"] and item["badge"] and item["title"]
            assert item["actions"]  # every card carries its own actions
    rule = _find(data, "rule:artifact_policy")
    assert rule["body"].strip() and rule["effect"]
    assert rule["actions"] == {"approve": True, "reject": True, "revoke": False}
    assert rule["discussion"] == {"thread": 0, "pending": False, "last_role": "", "last_ts": ""}
    case = case_items[0]
    assert case["meta"]["user_msg"] and case["meta"]["reply"] and case["meta"]["options"]
    assert case["actions"]["confirm_label"] is True


def test_board_moves_cards_after_user_actions(web):
    # confirm one case → moves done→todo; approve a rule → moves todo→done
    case = next(i for i in _board(web.client)["groups"]["todo"] if i["kind"] == "case")
    label = case["meta"]["options"][0]
    r = web.client.post("/api/review/labels", json={"items": [
        {"case_id": case["ident"], "label": label}]})
    assert r.status_code == 200, r.data
    r = web.client.post("/api/review/rules/approve", json={"rule_ids": ["artifact_policy"]})
    assert r.status_code == 200, r.data
    board = _board(web.client)
    moved = _find(board, case["key"])
    assert moved["group"] == "done" and moved["actions"]["confirm_label"] is False
    rule = _find(board, "rule:artifact_policy")
    assert rule["group"] == "done" and rule["status"] == "approved"
    assert rule["actions"]["revoke"] is True and rule["actions"]["approve"] is False


# ---------------------------------------------------------------- rule reject / revoke

def test_rule_reject_draft_keeps_version_and_text_then_reapprove(web):
    r = web.client.post("/api/review/rules/reject",
                        json={"rule_ids": ["when_to_ask"], "reason": "第 2 条还不够清楚"})
    assert r.status_code == 200, r.data
    body = r.get_json()
    assert body["ok"] is True and body["revoked"] == [] and body["protocol_version"] == 0
    rules = web.client.get("/api/review/rules").get_json()
    rule = next(x for x in rules["rules"] if x["id"] == "when_to_ask")
    assert rule["status"] == "rejected" and rule["reject_reason"] == "第 2 条还不够清楚"
    assert rule["body"].strip()  # text retained
    assert "when_to_ask" not in rules["approved_rules"]
    board = _board(web.client)
    assert _find(board, "rule:when_to_ask")["group"] == "rejected"
    # user changes mind later: re-approve works and bumps the protocol version
    r = web.client.post("/api/review/rules/approve", json={"rule_ids": ["when_to_ask"]})
    assert r.status_code == 200, r.data
    body = r.get_json()
    assert body["ok"] and body["protocol_version"] == 1 and "when_to_ask" in body["approved_rules"]
    assert _find(_board(web.client), "rule:when_to_ask")["group"] == "done"


def test_rule_revoke_approved_bumps_version_and_ledger_and_audit_chain(web):
    approve = web.client.post("/api/review/rules/approve", json={"rule_ids": ["artifact_policy"]})
    assert approve.status_code == 200, approve.data
    assert approve.get_json()["protocol_version"] == 1
    revoke = web.client.post("/api/review/rules/reject",
                             json={"rule_ids": ["artifact_policy"], "reason": "先停用，改完再批准"})
    assert revoke.status_code == 200, revoke.data
    body = revoke.get_json()
    assert body["ok"] and body["revoked"] == ["artifact_policy"] and body["protocol_version"] == 2
    assert "artifact_policy" not in body["approved_rules"]
    rules = web.client.get("/api/review/rules").get_json()
    rule = next(x for x in rules["rules"] if x["id"] == "artifact_policy")
    assert rule["status"] == "rejected" and rule["body"].strip()
    state = json.loads((web.workspace / "rules/protocol.json").read_text(encoding="utf-8"))
    assert state["protocol_version"] == 2
    assert state["history"][-1]["revoked_rules"] == ["artifact_policy"]
    # T11 anchor gate runs on revocation too and records its (non-blocking) status
    assert state["history"][-1]["anchor_regression"]["status"] == "no_user_labels"
    assert body["anchor_regression"]["status"] == "no_user_labels"
    from partner.evolution import review_store
    assert review_store.verify_audit_chain(web.workspace)["ok"] is True


def test_rule_revoke_runs_anchor_gate_and_blocks_on_regression(web):
    """Revoking an approved rule must pass the same T11 anchor gate as approving."""
    approve = web.client.post("/api/review/rules/approve", json={"rule_ids": ["artifact_policy"]})
    assert approve.status_code == 200, approve.data
    assert approve.get_json()["anchor_regression"]["status"] == "no_user_labels"
    # Fabricate a previously-fixed anchor case: user confirmed no_attach, replay observed attach.
    case_dir = web.workspace / "share/review/case_sets"
    case_dir.mkdir(parents=True, exist_ok=True)
    anchor = {
        "case_id": "case_misattached_artifact_anchor001", "class_id": "misattached_artifact",
        "user_label": "no_attach", "ever_fixed": True, "status": "fixed",
        "observed": [{"value": "attach"}],
    }
    (case_dir / "misattached_artifact-v1.jsonl").write_text(
        json.dumps(anchor, ensure_ascii=False) + "\n", encoding="utf-8")
    revoke = web.client.post("/api/review/rules/reject",
                             json={"rule_ids": ["artifact_policy"], "reason": "试试撤销"})
    assert revoke.status_code == 400, revoke.data
    assert "anchor regression" in revoke.get_json()["error"]
    state = json.loads((web.workspace / "rules/protocol.json").read_text(encoding="utf-8"))
    assert state["protocol_version"] == 1 and state["approved_rules"] == ["artifact_policy"]
    rules = web.client.get("/api/review/rules").get_json()
    assert next(x for x in rules["rules"] if x["id"] == "artifact_policy")["status"] == "approved"
    audit = [json.loads(line) for line in
             (web.workspace / "share/review/audit.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(e.get("event") == "protocol.rules_rejection_blocked" for e in audit)


def test_rule_reject_unknown_and_empty_are_400(web):
    assert web.client.post("/api/review/rules/reject", json={"rule_ids": []}).status_code == 400
    assert web.client.post("/api/review/rules/reject", json={"rule_ids": ["nope"]}).status_code == 400


# ---------------------------------------------------------------- rubric / patch reject

def test_rubric_reject_and_reapprove(web):
    r = web.client.post("/api/review/rubric/reject", json={"reason": "判据太粗"})
    assert r.status_code == 200, r.data
    assert r.get_json()["rubric"]["status"] == "rejected"
    board = _board(web.client)
    item = _find(board, "rubric")
    assert item["group"] == "rejected" and item["actions"]["approve"] is True
    again = web.client.post("/api/review/rubric/reject", json={"reason": "再点一次"})
    assert again.status_code == 200 and again.get_json()["ok"] is False
    r2 = web.client.post("/api/review/rubric/approve", json={})
    assert r2.status_code == 200 and r2.get_json()["rubric"]["status"] == "approved"
    assert _find(_board(web.client), "rubric")["group"] == "done"


def test_patch_reject_keeps_target_and_version_untouched(web):
    from partner.evolution import protocol_patch
    target = web.workspace / "rules" / "artifact_policy.md"
    before = target.read_text(encoding="utf-8")
    proposed = protocol_patch.propose_rule_patch(web.workspace, {
        "verdict": {"verdict": "supported", "effect": {"improvement": 0.18}},
        "label": {"claim_id": "misattached-artifact-v1", "final": True},
    })
    assert proposed["status"] == "proposed"
    patch_id = proposed["patch_id"]
    board = _board(web.client)
    item = _find(board, f"patch:{patch_id}")
    assert item["group"] == "todo" and item["actions"]["approve"] is True and item["actions"]["reject"] is True
    r = web.client.post(f"/api/review/patches/{patch_id}/reject", json={"reason": "先不改"})
    assert r.status_code == 200, r.data
    body = r.get_json()
    assert body["ok"] and body["status"] == "rejected" and body["patch"]["reject_reason"] == "先不改"
    assert target.read_text(encoding="utf-8") == before
    state = json.loads((web.workspace / "rules/protocol.json").read_text(encoding="utf-8"))
    assert state["protocol_version"] == 0
    listed = {p["patch_id"]: p for p in web.client.get("/api/review/patches").get_json()["patches"]}
    assert listed[patch_id]["status"] == "rejected"
    # rejected patch moves to rejected group; approving a rejected patch is still allowed
    board = _board(web.client)
    item = _find(board, f"patch:{patch_id}")
    assert item["group"] == "rejected" and item["actions"]["approve"] is True
    # unknown patch → 400
    assert web.client.post("/api/review/patches/nope/reject", json={}).status_code == 400


# ---------------------------------------------------------------- per-item discussion

class _FakeProvider:
    def __init__(self):
        self.calls = []

    async def chat(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        return SimpleNamespace(content="先给结论：这一条生效后只影响明确要文件的场景。\n\n依据：第 1、3 条写的是无产物时不得附产物；你可以要求把第 2 条改成「仅当用户明确说下载时才附」。\n\n建议：如果你不放心，先点「不批准」，写一句原因；之后想改再让我帮你重写第 2 条。")

    def chat_sync(self, messages, **kwargs):
        async def _run():
            return await self.chat(messages, **kwargs)
        import asyncio
        return asyncio.run(_run())


def test_discussion_post_and_thread_persistence_and_board_badge(web):
    r = web.client.post("/api/review/discuss",
                        json={"item": "rule:artifact_policy",
                              "message": "改了之后会怎样？我不想批准第 2 条。"})
    assert r.status_code == 200, r.data
    body = r.get_json()
    assert body["ok"] and body["item"] == "rule:artifact_policy"
    assert body["message"]["role"] == "user"
    th = web.client.get("/api/review/discuss?item=rule:artifact_policy").get_json()
    assert [m["role"] for m in th["messages"]] == ["user"]
    assert th["pending"] is True
    # persisted on disk under share/review/discussions
    path = web.workspace / "share/review/discussions/rule_artifact_policy.jsonl"
    assert path.is_file() and "第 2 条" in path.read_text(encoding="utf-8")
    # thread badge appears on the board card
    item = _find(_board(web.client), "rule:artifact_policy")
    assert item["discussion"]["thread"] == 1 and item["discussion"]["pending"] is True


def test_discussion_auto_reply_uses_llm_and_context(web, monkeypatch):
    from partner.evolution import review_discuss
    fake = _FakeProvider()
    monkeypatch.setattr("partner.llm.seam.build_provider", lambda *a, **k: fake)
    # Post only; the background auto-reply is generated explicitly below.
    monkeypatch.setattr(review_discuss, "spawn_reply", lambda *a, **k: False)
    user_text = "我不想批准第 2 条，它太绝对了。"
    web.client.post("/api/review/discuss",
                    json={"item": "rule:artifact_policy", "message": user_text})
    res = review_discuss.generate_reply(web.workspace, "rule:artifact_policy")
    assert res["ok"] is True and res["message"]["role"] == "assistant"
    th = web.client.get("/api/review/discuss?item=rule:artifact_policy").get_json()
    assert [m["role"] for m in th["messages"]] == ["user", "assistant"]
    assert th["pending"] is False
    assert "原则" in th["messages"][1]["text"] or "第" in th["messages"][1]["text"]
    # 2026-12-17 fix: item context is background in the system message and the
    # user's latest question is the final prompt message verbatim.
    msgs, kwargs = fake.calls[0]
    assert msgs[0]["role"] == "system"
    system = msgs[0]["content"]
    assert "artifact_policy" in system and "生效后" in system and "协议与数据背景" in system
    assert "那如果用户问1+1怎么办" in system or "直接回答用户最新" in system
    assert msgs[-1] == {"role": "user", "content": user_text}
    assert len(msgs) == 2  # system + latest user; no separate context-only user turn
    assert kwargs["purpose"] == "review_discuss"
    # audit chain records the discussion + reply
    events = [json.loads(line) for line in
              (web.workspace / "share/review/audit.jsonl").read_text(encoding="utf-8").splitlines()
              if line.strip()]
    names = [e.get("event") for e in events]
    assert "review.discussion_posted" in names and "review.discussion_replied" in names
    from partner.evolution import review_store
    assert review_store.verify_audit_chain(web.workspace)["ok"] is True


def test_discussion_retry_requires_pending_and_agent_message_is_accepted(web):
    # no pending user message → 409
    assert web.client.post("/api/review/discuss/retry",
                           json={"item": "rule:reply_shape"}).status_code == 409
    web.client.post("/api/review/discuss", json={"item": "rule:reply_shape", "message": "这条怎么改？"})
    r = web.client.post("/api/review/discuss/retry", json={"item": "rule:reply_shape"})
    assert r.status_code == 200 and r.get_json()["ok"] is True
    # bad item → 400
    assert web.client.get("/api/review/discuss?item=bogus").status_code == 400
    assert web.client.post("/api/review/discuss", json={"item": "rule:reply_shape",
                                                        "message": ""}).status_code == 400
    # protocol agent can append its own reply (role=agent) through the same store
    from partner.evolution import review_discuss
    review_discuss.post_message(web.workspace, "rule:reply_shape", "这是协议 agent 的补充说明。",
                                kind="reply", author="protocol-agent", role="agent")
    th = web.client.get("/api/review/discuss?item=rule:reply_shape").get_json()
    assert th["messages"][-1]["role"] == "agent"
    assert th["messages"][-1]["author"] == "protocol-agent"
