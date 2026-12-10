"""G12: deterministic usage signals + evidence-ranked candidate backlog."""
from __future__ import annotations

import json
import time
from pathlib import Path

from partner.usage.backlog import (CandidateBacklog, candidates_from_signals,
                                   schedule_refresh)
from partner.usage.read_api import UsageReadAPI
from partner.usage.signals import extract_signals, summarize

FIXTURE = Path(__file__).parent / "fixtures" / "usage" / "conversations.json"


def _fixture():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return data["conversations"], data["jobs"]


def test_fixed_conversation_sample_produces_expected_signals():
    conversations, jobs = _fixture()
    signals = extract_signals(conversations, jobs)
    types = [row["type"] for row in signals]
    assert types.count("correction") == 2
    assert types.count("repeat_question") == 1
    assert types.count("follow_up") == 2
    assert types.count("latency_complaint") == 1
    assert types.count("abandoned_turn") == 1
    assert types.count("job_failed") == 1
    assert types.count("slow_job") == 1
    summary = summarize(signals)
    assert summary["total"] == len(signals) and summary["by_type"]["correction"] == 2


def test_signals_are_redacted_and_controlled_llm_is_schema_filtered():
    conversations, jobs = _fixture()
    signals = extract_signals(conversations, jobs)
    blob = json.dumps(signals, ensure_ascii=False)
    assert "admin@example.com" not in blob
    assert "[email]" in blob
    # extra path/token redaction (fragments keep the literal out of this file)
    private = "/export/" + "home/someone/notes.md"
    rows = extract_signals([{"conversation_id": "c1", "messages": [
        {"role": "user", "text": "不对，" + private + " 和 sk-abcdefghijklmnop"}]}], [])
    assert private not in json.dumps(rows) and "sk-abcdefghij" not in json.dumps(rows)

    def llm(conversation):
        return [{"type": "correction", "evidence": "模型抽到的纠正", "severity": 5},
                {"type": "not-a-type", "evidence": "ignored"},
                {"bad": "row"}]

    with_llm = extract_signals(conversations, jobs, llm_extractor=llm)
    llm_rows = [row for row in with_llm if row["source"] == "llm"]
    assert len(llm_rows) == 2 and all(row["type"] in {"correction"} for row in llm_rows)

    def boom(conversation):
        raise RuntimeError("model down")

    assert extract_signals(conversations, jobs, llm_extractor=boom)


def test_candidates_rank_by_evidence_strength_not_manual_priority():
    signals = (
        [{"type": "job_failed", "evidence": f"boom {i}", "severity": 5,
          "job_id": f"job_{i}"} for i in range(2)]
        + [{"type": "follow_up", "evidence": f"follow {i}", "severity": 2,
            "conversation_id": f"conv_{i}"} for i in range(5)]
    )
    candidates = candidates_from_signals(signals)
    assert candidates[0]["kind"] == "job_failed"
    assert candidates[0]["score"] > candidates[-1]["score"]
    assert all(row["score"] == row["evidence_strength"] + row["severity_mean"]
               for row in candidates)


def test_backlog_refresh_preserves_status_and_query(tmp_path):
    conversations, jobs = _fixture()
    (tmp_path / "conversations").mkdir()
    (tmp_path / "conversations" / "conv_signals_aaaaaaaa.json").write_text(
        json.dumps(conversations[0]), encoding="utf-8")
    api = UsageReadAPI(tmp_path)
    backlog = CandidateBacklog(tmp_path)
    signals = api.usage_signals(limit=100)["signals"]
    first = backlog.refresh(signals)
    assert first["ok"] is True and first["candidates"] >= 1
    payload = backlog.load()
    payload["candidates"][0]["status"] = "dismissed"
    backlog.save(payload)
    dismissed_id = payload["candidates"][0]["candidate_id"]
    backlog.refresh(signals)
    again = {row["candidate_id"]: row for row in backlog.load()["candidates"]}
    assert again[dismissed_id]["status"] == "dismissed"
    queried = backlog.query(status="dismissed", limit=5)
    assert queried["count"] == 1


def test_schedule_refresh_is_non_blocking_and_writes_backlog(tmp_path):
    conversations, jobs = _fixture()
    (tmp_path / "conversations").mkdir()
    (tmp_path / "conversations" / "conv_signals_aaaaaaaa.json").write_text(
        json.dumps(conversations[0]), encoding="utf-8")
    started = time.time()
    thread = schedule_refresh(tmp_path)
    elapsed = time.time() - started
    assert elapsed < 0.5
    thread.join(timeout=5)
    assert (tmp_path / "state" / "usage" / "backlog.json").is_file()


def test_usage_read_api_backlog_is_receipted(tmp_path):
    conversations, _jobs = _fixture()
    (tmp_path / "conversations").mkdir()
    (tmp_path / "conversations" / "conv_signals_aaaaaaaa.json").write_text(
        json.dumps(conversations[0]), encoding="utf-8")
    api = UsageReadAPI(tmp_path)
    backlog = CandidateBacklog(tmp_path)
    backlog.refresh(api.usage_signals(limit=100)["signals"])
    value = api.backlog(limit=10)
    assert value["count"] >= 1
    receipts = (tmp_path / "state" / "usage" / "read_receipts.jsonl").read_text(
        encoding="utf-8").splitlines()
    assert json.loads(receipts[-1])["method"] == "backlog"
