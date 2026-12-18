"""Sidebar summary cache: repeated /api/conversations reads stay cheap and a
conversation write invalidates the cache immediately.

Regression: on a slow home filesystem the sidebar handler re-read every
conversation file per request (192 tiny reads measured at 16-18s under
concurrent polling), which made page loads hang.
"""
from __future__ import annotations

import json

from partner.web import chat


def _conv(conv_id: str, text: str, updated: str) -> dict:
    return {
        "conversation_id": conv_id,
        "title": "缓存测试",
        "created_at": updated,
        "updated_at": updated,
        "messages": [
            {"message_id": "msg_1", "role": "user", "text": text, "ts": updated, "status": "done"},
        ],
    }


def test_summary_cache_reuses_rows_and_invalidates_on_write(tmp_path) -> None:
    root = chat.conversations_root(tmp_path)
    first_path = root / "conv_0123456789ab.json"
    second_path = root / "conv_abcdef012345.json"
    chat._write(
        first_path,
        _conv("conv_0123456789ab", "first", "2026-12-18T01:00:00+00:00"),
    )

    page = chat.conversation_page(tmp_path)
    assert page["total"] == 1
    assert page["conversations"][0]["last_message"] == "first"

    # A cache hit does not re-read the file: writing behind the store's back is
    # invisible until the cache expires or a store write clears it.
    mutated = _conv("conv_0123456789ab", "mutated", "2026-12-18T01:00:00+00:00")
    first_path.write_text(json.dumps(mutated), encoding="utf-8")
    assert chat.conversation_page(tmp_path)["conversations"][0]["last_message"] == "first"

    # A store write invalidates the cache immediately: the next read sees the
    # externally mutated first file and the newly written second one.
    chat._write(
        second_path,
        _conv("conv_abcdef012345", "second", "2026-12-18T02:00:00+00:00"),
    )
    page = chat.conversation_page(tmp_path)
    assert page["total"] == 2
    assert page["conversations"][0]["last_message"] == "second"
    assert page["conversations"][1]["last_message"] == "mutated"


def test_summary_cache_is_per_workspace(tmp_path) -> None:
    one = tmp_path / "ws-one"
    two = tmp_path / "ws-two"
    chat._write(
        chat.conversations_root(one) / "conv_111111111111.json",
        _conv("conv_111111111111", "one", "2026-12-18T01:00:00+00:00"),
    )
    chat._write(
        chat.conversations_root(two) / "conv_222222222222.json",
        _conv("conv_222222222222", "two", "2026-12-18T01:00:00+00:00"),
    )
    assert chat.conversation_page(one)["conversations"][0]["last_message"] == "one"
    assert chat.conversation_page(two)["conversations"][0]["last_message"] == "two"
