"""Original conversation tracks self-evolution queue until terminal."""
from __future__ import annotations

import json


def _conversation(tmp_path):
    cid = "conv_abcdef123456"
    root = tmp_path / "conversations"
    root.mkdir()
    payload = {
        "conversation_id": cid, "title": "t",
        "created_at": "2026-12-14T00:00:00+00:00",
        "updated_at": "2026-12-14T00:00:00+00:00",
        "messages": [
            {"message_id": "msg_user", "role": "user", "text": "自进化",
             "ts": "2026-12-14T00:00:00+00:00", "status": "done"},
            {"message_id": "msg_work", "role": "assistant", "text": "工作已完成",
             "ts": "2026-12-14T00:01:00+00:00", "status": "done",
             "extra": {"kind": "work", "job_id": "job_old"}},
        ],
    }
    (root / f"{cid}.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return cid, payload


def _write_queue(tmp_path, *, status, summary=""):
    folder = tmp_path / "state/evolution"
    folder.mkdir(parents=True)
    jobs = tmp_path / "state/application/jobs"
    jobs.mkdir(parents=True)
    (jobs / "job_evo.json").write_text(json.dumps({
        "job_id": "job_evo", "status": "running", "current_event_id": "candidate",
        "flow_id": "", "updated_at": "2026-12-14T00:03:00+00:00",
    }), encoding="utf-8")
    (folder / "queue.json").write_text(json.dumps({
        "schema_version": 1,
        "entries": [{
            "id": "q1", "at": "2026-12-14T00:02:00+00:00",
            "text": "优化气泡", "origin": "auto", "status": status,
            "job_id": "job_evo", "conversation_id": "conv_abcdef123456",
            "message_id": "msg_user", "summary": summary,
            "production_effective": True,
        }],
    }), encoding="utf-8")


def test_running_queue_projects_pending_evolution_bubble(tmp_path):
    cid, payload = _conversation(tmp_path)
    _write_queue(tmp_path, status="running")
    from partner.web import chat

    chat.project_evolution_queue(tmp_path, payload)
    assert payload["_evolution_pending"] is True
    last = payload["messages"][-1]
    assert last["extra"]["kind"] == "evolution"
    assert last["status"] == "running"
    assert "正在生成候选改动" in last["text"]
    assert "最后进展" in last["text"]


def test_terminal_queue_projects_result_and_clears_pending(tmp_path):
    cid, payload = _conversation(tmp_path)
    _write_queue(tmp_path, status="done", summary="已修改代码块")
    from partner.web import chat

    chat.project_evolution_queue(tmp_path, payload)
    assert payload["_evolution_pending"] is False
    last = payload["messages"][-1]
    assert last["status"] == "done"
    assert "已修改代码块" in last["text"]
