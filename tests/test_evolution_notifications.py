"""Self-evolution results are appended back to the originating conversation."""
from __future__ import annotations

import json


def test_conversation_consumes_pending_evolution_notification(tmp_path):
    from partner.web import chat

    cid = "conv_abcdef123456"
    root = tmp_path / "conversations"
    root.mkdir()
    (root / f"{cid}.json").write_text(json.dumps({
        "conversation_id": cid, "title": "t", "messages": [],
        "created_at": "2026-12-14T00:00:00+00:00", "updated_at": "2026-12-14T00:00:00+00:00",
    }), encoding="utf-8")
    folder = tmp_path / "state/evolution/notifications"
    folder.mkdir(parents=True)
    (folder / "n1.json").write_text(json.dumps({
        "conversation_id": cid, "text": "自进化任务已完成。", "queue_id": "q1",
        "job_id": "job_1", "production_effective": True,
    }), encoding="utf-8")
    conversation = chat.get_conversation(tmp_path, cid)
    assert conversation["messages"]
    message = conversation["messages"][-1]
    assert message["role"] == "assistant"
    assert message["text"].startswith("自进化任务")
    assert message["extra"]["kind"] == "evolution"
    assert not (folder / "n1.json").exists()
