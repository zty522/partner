"""Automatic feedback observer: infer, write docs-local, route, idempotent."""
from __future__ import annotations

import json
from pathlib import Path


def _conversation(workspace: Path, user_text: str, *, conversation_id="conv_abcdef123456"):
    root = workspace / "conversations"
    root.mkdir(parents=True, exist_ok=True)
    data = {"conversation_id": conversation_id, "title": "t",
            "messages": [
                {"message_id": "msg_a1", "role": "assistant", "text": "结果如下...",
                 "status": "done", "ts": "2026-12-11T00:00:00"},
                {"message_id": "msg_u1", "role": "user", "text": user_text,
                 "status": "done", "ts": "2026-12-11T00:01:00"},
            ]}
    (root / f"{conversation_id}.json").write_text(json.dumps(data), encoding="utf-8")


def test_detect_feedback_categories():
    from partner.evolution.feedback_observer import detect_feedback

    assert detect_feedback("这个结果不对，重来")["kind"] == "outcome_feedback"
    assert detect_feedback("以后回答简短一点")["kind"] == "preference"
    assert detect_feedback("希望能支持 docx 导出")["kind"] == "need"
    assert detect_feedback("谢谢，很好")["sentiment"] == "positive"
    assert detect_feedback("今天天气怎么样") is None


def test_tick_writes_local_docs_signal_and_proposal(tmp_path):
    from partner.evolution.feedback_observer import tick
    from partner.evolution.user_signals import list_signals

    _conversation(tmp_path, "这个结果不对，我需要的是 docx 导出")
    result = tick(tmp_path, now=1_700_000_000)
    assert result["signals"] == 1 and result["proposals"] == 1
    signals = list_signals(tmp_path)
    assert signals[-1]["source"] == "feedback_observer"
    assert signals[-1]["metadata"]["conversation_id"] == "conv_abcdef123456"
    observation_files = list((tmp_path / "docs-local/observations").glob("observer-*.md"))
    assert observation_files and "导出" in observation_files[0].read_text(encoding="utf-8")
    assert (tmp_path / "state/evolution/change_proposals.jsonl").is_file()

    second = tick(tmp_path, now=1_700_000_100)
    assert second["signals"] == 0 and second["processed"] == 0


def test_observer_ignores_plain_chat(tmp_path):
    from partner.evolution.feedback_observer import tick

    _conversation(tmp_path, "你好，介绍一下你自己")
    result = tick(tmp_path)
    assert result["signals"] == 0
    assert not list((tmp_path / "docs-local/observations").glob("*.md"))


def test_observed_style_preference_is_personalizable(tmp_path):
    from partner.evolution.feedback_observer import tick
    from partner.evolution.user_signals import list_signals

    _conversation(tmp_path, "以后回答简短一点")
    result = tick(tmp_path)
    assert result["signals"] == 1
    signal = list_signals(tmp_path)[-1]
    assert signal["kind"] == "preference"
    assert signal["consent_personalize"] is True
