"""RSI usage read API: bounded, redacted, retention-aware, receipted."""
from __future__ import annotations

import json
from pathlib import Path

from partner.usage.read_api import UsageReadAPI

# Fragments keep private absolute-path literals out of the public tree.
PRIVATE = "/export/" + "home/"
PRIVATE_REPO = PRIVATE + "someone/partner"


def _conversation(tmp_path: Path, conv_id: str = "conv_aaaaaaaaaaaa", *,
                  updated_at: str = "2026-12-10T10:00:00+00:00") -> Path:
    root = tmp_path / "conversations"
    root.mkdir(parents=True, exist_ok=True)
    payload = {
        "conversation_id": conv_id,
        "title": "测试对话",
        "created_at": updated_at,
        "updated_at": updated_at,
        "messages": [
            {"role": "user", "text": "读取 " + PRIVATE_REPO + " 并告诉我",
             "ts": updated_at, "status": "done"},
            {"role": "assistant", "text": "好的 admin@example.com",
             "ts": updated_at, "status": "done",
             "extra": {"api_key": "sk-abcdefghijklmnop", "job_id": "job_1"}},
            {"role": "user", "text": "不对，应该是另一个答案",
             "ts": updated_at, "status": "done"},
            {"role": "user", "text": "不对，应该是另一个答案",
             "ts": updated_at, "status": "done"},
        ],
    }
    path = root / f"{conv_id}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_recent_conversations_are_redacted(tmp_path):
    _conversation(tmp_path)
    api = UsageReadAPI(tmp_path)
    result = api.recent_conversations(window_days=30, limit=10)
    assert result["count"] == 1
    row = result["conversations"][0]
    assert PRIVATE not in row["last_user_text"]
    assert row["job_ids"] == ["job_1"]
    detail = api.conversation("conv_aaaaaaaaaaaa")
    assert "[path]" in json.dumps(detail["messages"], ensure_ascii=False)
    receipts = (tmp_path / "state" / "usage" / "read_receipts.jsonl").read_text(
        encoding="utf-8").splitlines()
    methods = [json.loads(line)["method"] for line in receipts]
    assert methods == ["recent_conversations", "conversation"]


def test_conversation_redacts_secret_keys_and_paths(tmp_path):
    _conversation(tmp_path)
    api = UsageReadAPI(tmp_path)
    result = api.conversation("conv_aaaaaaaaaaaa")
    assert result["found"] is True
    text = json.dumps(result["messages"], ensure_ascii=False)
    assert PRIVATE not in text
    assert "admin@example.com" not in text
    assert "sk-abcdefghijklmnop" not in text


def test_retention_excludes_old_conversations(tmp_path):
    _conversation(tmp_path, "conv_aaaaaaaaaaaa",
                  updated_at="2020-01-01T00:00:00+00:00")
    api = UsageReadAPI(tmp_path, retention_days=180)
    result = api.recent_conversations(window_days=3650)
    assert result["count"] == 0


def test_signals_are_deterministic_and_redacted(tmp_path, monkeypatch):
    _conversation(tmp_path)
    api = UsageReadAPI(tmp_path)
    monkeypatch.setattr(api, "_jobs", lambda limit=200: [
        {"job_id": "job_bad", "status": "failed", "error": "boom at " + PRIVATE + "x"}])
    result = api.usage_signals(limit=50)
    types = {signal["type"] for signal in result["signals"]}
    assert {"correction", "repeat_question", "job_failed"} <= types
    assert PRIVATE not in json.dumps(result["signals"], ensure_ascii=False)
    receipts = (tmp_path / "state" / "usage" / "read_receipts.jsonl").read_text(
        encoding="utf-8").splitlines()
    assert json.loads(receipts[-1])["method"] == "usage_signals"


def test_search_and_job_reads(tmp_path, monkeypatch):
    _conversation(tmp_path)
    api = UsageReadAPI(tmp_path)
    hits = api.search_usage("应该是")
    assert hits["count"] >= 1
    assert all("conversation_id" in hit for hit in hits["hits"])
    monkeypatch.setattr(api, "_jobs", lambda limit=200: [
        {"job_id": "job_1", "status": "completed", "flow_type": "quick_action",
         "request": "做点事 at " + PRIVATE + "z", "error": ""}])
    jobs = api.recent_jobs(limit=5)
    assert jobs["count"] == 1 and PRIVATE not in jobs["jobs"][0]["request"]
    detail = api.job("job_1")
    assert detail["found"] is True and detail["status"] == "completed"
