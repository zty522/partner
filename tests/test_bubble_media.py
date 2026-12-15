"""Bubble media + per-bubble CUA trace/approval tagging (2026-12-15).

Covers the web bubble adaptation: uploaded files are exposed on the user
message (images render inline), the CUA trace is stored on the assistant
message that requested it, and CUA approvals/actions of a chat turn are tagged
with the per-bubble session label ``cua:<assistant message id>``.
"""
from __future__ import annotations

import asyncio
import json

from partner.cua import approval as cua_approval
from partner.cua.approval import CuaApprovalProvider, wrap_approval_provider
from partner.web import chat as chat_store
from partner.web import turn


def _ws(tmp_path):
    ws = tmp_path / "ws"
    (ws / "config").mkdir(parents=True)
    return ws


def test_user_bubble_carries_uploaded_attachments(tmp_path):
    ws = _ws(tmp_path)
    value = chat_store.post_pending_message(workspace=ws, conversation_id="", text="看这张图")
    cid, mid = value["conversation_id"], value["message_id"]
    user_mid = value["user_message_id"]
    upload_dir = ws / "state" / "uploads" / cid
    upload_dir.mkdir(parents=True)
    image_path = upload_dir / "abc123_shot.png"
    image_path.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    pdf_path = upload_dir / "abc123_doc.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")
    turn._record_user_attachments(ws, cid, user_mid, [
        {"path": str(image_path), "name": "shot.png", "size": 12, "content_type": "image/png"},
        {"path": str(pdf_path), "name": "doc.pdf", "size": 8, "content_type": "application/pdf"},
    ])
    public = chat_store.public_messages(chat_store.get_conversation(ws, cid))
    user_row = next(row for row in public if row["message_id"] == user_mid)
    rows = user_row["extra"]["attachments"]
    assert [row["name"] for row in rows] == ["shot.png", "doc.pdf"]
    assert rows[0]["is_image"] is True and rows[1]["is_image"] is False
    assert rows[0]["url"] == f"/api/chat/{cid}/uploads/abc123_shot.png"
    assert rows[0]["size"] == 12
    # the assistant bubble still has the stable empty shape
    assistant_row = next(row for row in public if row["message_id"] == mid)
    assert assistant_row["extra"]["attachments"] == []


def test_assistant_bubble_carries_cua_trace(tmp_path):
    ws = _ws(tmp_path)
    value = chat_store.post_pending_message(workspace=ws, conversation_id="", text="帮我截图")
    cid, mid = value["conversation_id"], value["message_id"]
    actions = [{"action_id": "act_1", "app": "desktop", "action": "screenshot",
                "status": "done", "screenshot_sha256": "abc", "finished_at": 100}]
    chat_store.update_message(workspace=ws, conversation_id=cid, message_id=mid,
                              text="已截图", status="done",
                              extra={"cua": {"session_id": f"cua:{mid}", "actions": actions}})
    public = chat_store.public_messages(chat_store.get_conversation(ws, cid))
    row = next(r for r in public if r["message_id"] == mid)
    extra = row["extra"]
    assert extra["cua"]["session_id"] == f"cua:{mid}"
    assert extra["cua"]["actions"][0]["action"] == "screenshot"
    other = next(r for r in public if r["message_id"] != mid)
    assert other["extra"]["cua"] == {} and other["extra"]["attachments"] == []


class _FakeService:
    def __init__(self):
        self.calls = []

    def request_action(self, **kwargs):
        self.calls.append(kwargs)
        return {"action_id": "act_fake"}

    def wait_for_approval(self, action_id):
        return True


def test_cua_approval_uses_per_bubble_session_label(tmp_path, monkeypatch):
    ws = _ws(tmp_path)
    (ws / "config" / "cua.json").write_text(json.dumps({
        "enabled": True, "allowed_apps": ["notepad"],
        "allowed_actions": ["type"], "model_fingerprint": "test-fp",
    }), encoding="utf-8")
    fake = _FakeService()
    monkeypatch.setattr(cua_approval, "get_cua_service", lambda workspace: fake)
    provider = CuaApprovalProvider(ws, fallback=None, model_fingerprint="test-fp",
                                   default_session_id="cua:msg_abc")
    call = {"name": "computer_use", "call_id": "call_1",
            "arguments": {"app": "notepad", "action": "type", "params": {"text": "hi"},
                          "session_id": "model-invented"}}
    assert asyncio.run(provider.request(call, None)) is True
    assert fake.calls and fake.calls[0]["session_id"] == "cua:msg_abc"
    assert fake.calls[0]["app"] == "notepad" and fake.calls[0]["action"] == "type"


def test_wrap_approval_provider_passes_default_session_id(tmp_path):
    ws = _ws(tmp_path)
    (ws / "config" / "cua.json").write_text(json.dumps({
        "enabled": True, "allowed_apps": ["notepad"], "allowed_actions": ["type"],
    }), encoding="utf-8")
    provider = wrap_approval_provider(ws, None, model_fingerprint="fp",
                                      default_session_id="cua:msg_xyz")
    assert isinstance(provider, CuaApprovalProvider)
    assert provider.default_session_id == "cua:msg_xyz"
