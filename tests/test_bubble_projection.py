"""Bubble projection fixes: legacy delivery fallback, human summary priority, repair."""
from __future__ import annotations

import json
from pathlib import Path


def test_delivery_text_falls_back_to_legacy_events(tmp_path, monkeypatch):
    from partner.projections import bubble

    monkeypatch.setattr(bubble, "all_events", lambda workspace, job_id: [])
    monkeypatch.setattr(bubble, "legacy_events", lambda workspace, job_id: [{
        "event_type": "delivery.send_text", "phase": "finished",
        "flow_id": "flow_x", "output": {"message": "真实交付文本"}}])
    assert bubble.delivery_text(tmp_path, "job_x") == "真实交付文本"


def test_summary_from_artifacts_prefers_markdown_and_rejects_machine_json(tmp_path):
    from partner.web import turn

    raw = tmp_path / "raw.json"
    raw.write_text(json.dumps({"sources": [], "claims": []}), encoding="utf-8")
    md = tmp_path / "report.md"
    md.write_text("# 人类可读结论\n\n这是结论。", encoding="utf-8")
    tool = tmp_path / "执行结果.md"
    tool.write_text('<tool_exec command="python3">...</tool_exec>', encoding="utf-8")
    rows = [
        {"kind": "result_summary", "path": str(raw)},
        {"kind": "report_markdown", "path": str(tool)},
        {"kind": "report_markdown", "path": str(md)},
    ]
    summary = turn._summary_from_artifacts(tmp_path, rows)
    assert summary == "# 人类可读结论\n\n这是结论。"


def test_get_conversation_repairs_raw_json_work_bubble_for_display(tmp_path, monkeypatch):
    from partner.web import chat, turn

    conversation_id = "conv_abcdef123456"
    root = tmp_path / "conversations"
    root.mkdir(parents=True)
    conversation = {
        "conversation_id": conversation_id, "title": "t",
        "created_at": "2026-12-11T00:00:00", "updated_at": "2026-12-11T00:00:00",
        "messages": [
            {"message_id": "msg_u", "role": "user", "text": "任务", "status": "done",
             "ts": "2026-12-11T00:00:00"},
            {"message_id": "msg_a", "role": "assistant",
             "text": "工作已完成（用时 1 分）\n\n{\"sources\": [], \"claims\": []}",
             "status": "done", "ts": "2026-12-11T00:01:00",
             "extra": {"kind": "work", "job_id": "job_x", "finalized": True}},
        ],
    }
    (root / f"{conversation_id}.json").write_text(json.dumps(conversation), encoding="utf-8")
    monkeypatch.setattr(turn, "work_result", lambda workspace, job_id: {
        "job_id": job_id, "kind": "work", "status": "completed",
        "summary": "这是修正后的真实回复。", "elapsed_seconds": 60.0,
        "artifacts": [], "reply": ""})
    projected = chat.get_conversation(tmp_path, conversation_id)
    assistant = projected["messages"][1]
    assert "这是修正后的真实回复" in assistant["text"]
    assert assistant["extra"]["projection_repaired"] is True


def test_research_message_has_room_for_findings():
    from partner.events.report.presentation.messages import _message_limit

    assert _message_limit({"flow_type": "project_iteration",
                           "intent_contract": {"research_intent": True}}) == 10**9
    assert _message_limit({"flow_type": "project_iteration",
                           "intent_contract": {}}) == 10**9
    assert _message_limit({"intent_contract": {}}) == 10**9
    assert _message_limit({"flow_outputs": {"answer": {"x": 1}},
                           "intent_contract": {}}) == 10**9


def test_continuation_outbox_is_projected_idempotently(tmp_path, monkeypatch):
    from partner.runtime.continuation_outbox import record
    from partner.web import chat, turn

    chat.append_exchange(workspace=tmp_path, conversation_id="", user_text="任务",
                         assistant_text="第一轮结果", assistant_status="done")
    conversations = list((tmp_path / "conversations").glob("*.json"))
    conversation_id = conversations[0].stem
    record(tmp_path, conversation_id, "job_round2", 2)
    monkeypatch.setattr(turn, "work_result", lambda workspace, job_id: {
        "job_id": job_id, "status": "completed", "kind": "work", "elapsed_seconds": 60,
        "summary": "第二轮发现：来源匹配，结论可核验。", "reply": "", "artifacts": []})
    monkeypatch.setattr(turn, "_event_rows", lambda workspace, job_id: [])
    first = chat.get_conversation(tmp_path, conversation_id)
    continued = [m for m in first["messages"] if (m.get("extra") or {}).get("continuation")]
    assert len(continued) == 1 and "第二轮发现" in continued[0]["text"]
    second = chat.get_conversation(tmp_path, conversation_id)
    assert len([m for m in second["messages"] if (m.get("extra") or {}).get("continuation")]) == 1


def test_bubble_artifacts_are_curated_by_default():
    from partner.web.turn import _bubble_artifacts

    rows = [
        {"name": "结论.md", "kind": "report_markdown", "path": "/tmp/结论.md"},
        {"name": "audit.json", "kind": "result_summary", "path": "/tmp/audit.json"},
        {"name": "table.csv", "kind": "table", "path": "/tmp/table.csv"},
    ]
    default = _bubble_artifacts(rows, "做个调研")
    assert [row["name"] for row in default] == ["结论.md"]
    explicit = _bubble_artifacts(rows, "导出报告和 table.csv 表格")
    assert [row["name"] for row in explicit] == ["结论.md", "table.csv"]


def test_conversation_page_has_no_total_cap(tmp_path):
    from partner.web import chat

    for index in range(3):
        chat.append_exchange(workspace=tmp_path, conversation_id="", user_text=f"任务{index}",
                             assistant_text=f"结果{index}", assistant_status="done")
    first = chat.conversation_page(tmp_path, limit=1, offset=0)
    assert first["total"] == 3 and len(first["conversations"]) == 1 and first["has_more"]
    middle = chat.conversation_page(tmp_path, limit=1, offset=1)
    assert middle["total"] == 3 and middle["offset"] == 1 and middle["has_more"]
    last = chat.conversation_page(tmp_path, limit=1, offset=2)
    assert last["total"] == 3 and last["has_more"] is False


def test_split_reply_sections_keeps_answer_findings_and_sources():
    from partner.web.turn import _split_reply_sections

    text = "正文结论。\n\n## 来源\n- [A](https://a.example/x)\n\n## 要点\n1. 发现一"
    sections = _split_reply_sections(text)
    assert sections["answer"] == "正文结论。"
    assert "A" in sections["source_text"]
    assert "发现一" in sections["findings"]
