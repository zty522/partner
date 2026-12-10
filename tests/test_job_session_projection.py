"""Session/job projections: one fact source, 10-turn replay, delegated web views."""
from __future__ import annotations

from partner.projections.history import history_from_events
from partner.session.log import SessionLog
from partner.session.projection import chat_bubbles, model_messages


def test_ten_turn_session_replays_model_history(tmp_path):
    log = SessionLog.create(tmp_path, title="replay")
    for turn in range(10):
        log.append("message/user", {"message_id": f"msg_u{turn}", "text": f"问题 {turn}"},
                   actor="user")
        log.append("message/assistant",
                   {"message_id": f"msg_a{turn}", "text": f"回答 {turn}", "status": "done"},
                   actor="assistant")
    events = log.events()
    history = model_messages(events)
    assert len(history) == 20
    assert [row["content"] for row in history[:2]] == ["问题 0", "回答 0"]
    assert history[-1]["content"] == "回答 9"
    delegated = history_from_events(events)
    assert [row["text"] for row in delegated] == [row["content"] for row in history]
    bubbles = chat_bubbles(events)
    assert len(bubbles) == 20


def test_thinking_draft_never_enters_history(tmp_path):
    log = SessionLog.create(tmp_path, title="thinking")
    log.append("message/user", {"message_id": "u1", "text": "问题"}, actor="user")
    log.append("message/assistant",
               {"message_id": "a1", "text": "草稿", "status": "thinking"},
               actor="assistant")
    history = model_messages(log.events())
    assert [row["content"] for row in history] == ["问题"]
