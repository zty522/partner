"""Append-only work bubbles, startup recovery, and Origin allow-list tests.

The chat page keeps every work bubble and every step it produced: progress is
*appended* (never rewritten), the text is written once when the job becomes
terminal, and a web restart appends whatever the dead process missed.
"""
from __future__ import annotations

import json

import pytest

from partner.index.job_repository import init as init_jobs
from partner.index.sqlite_base import get_connection
from partner.web import auth as web_auth
from partner.web import chat as chat_store
from partner.web import turn
from partner.web.executor import STALE_RUNNING_ERROR, recover_stale_jobs


def _workspace(tmp_path):
    ws = tmp_path / "ws"
    (ws / "config").mkdir(parents=True)
    return ws


def _work_bubble(ws, job_id="job_test_bubble", text="", status="running"):
    value = chat_store.append_exchange(
        workspace=ws, conversation_id="", user_text="检查 web 服务是否健康",
        assistant_text=text, assistant_status=status,
        assistant_extra={"kind": "work", "job_id": job_id, "steps": [],
                         "artifacts": [], "elapsed_seconds": None,
                         "progress": {"status": "queued",
                                      "current_event_id": "",
                                      "completed_events": 0}},
    )
    return value["conversation_id"], value["message_id"]


def _stored(ws, conversation_id, message_id):
    conversation = chat_store.get_conversation(ws, conversation_id)
    for message in conversation["messages"]:
        if message["message_id"] == message_id:
            return message
    raise AssertionError("bubble disappeared")


def _completed_record(job_id):
    return {
        "job_id": job_id, "status": "completed",
        "created_at": "2026-12-08T06:00:00+00:00",
        "updated_at": "2026-12-08T06:02:00+00:00",
    }


def _artifact_rows(workspace, job_id):
    return [{"artifact_id": "artifact_1",
             "path": "state/run_logs/结论报告.md",
             "kind": "report_markdown", "byte_size": 12}]


# ---------------------------------------------------------------------------
# append-only step model
# ---------------------------------------------------------------------------
def test_append_step_keeps_text_and_messages(tmp_path):
    ws = _workspace(tmp_path)
    conversation_id, message_id = _work_bubble(ws, text="")
    before = chat_store.get_conversation(ws, conversation_id)
    message_ids = [row["message_id"] for row in before["messages"]]

    assert turn.append_step(ws, conversation_id, message_id, "计划", "收到任务") is not None
    assert turn.append_step(ws, conversation_id, message_id, "路由", "任务已入队") is not None
    assert turn.append_step(ws, conversation_id, message_id, "执行", "action_execute") is not None

    after = chat_store.get_conversation(ws, conversation_id)
    assert [row["message_id"] for row in after["messages"]] == message_ids
    bubble = _stored(ws, conversation_id, message_id)
    assert bubble["text"] == ""  # append_step never writes text
    steps = bubble["extra"]["steps"]
    assert [step["label"] for step in steps] == ["计划", "路由", "执行"]
    assert [step["ts"] for step in steps] == sorted(step["ts"] for step in steps)
    assert all(step["ts"] for step in steps)
    # public projection exposes the append-only history
    public = chat_store.public_messages(after)
    assert len(public[1]["extra"]["steps"]) == 3


def test_append_step_is_idempotent_per_event(tmp_path):
    ws = _workspace(tmp_path)
    conversation_id, message_id = _work_bubble(ws)
    chat_store.append_step(workspace=ws, conversation_id=conversation_id,
                           message_id=message_id, label="执行",
                           detail="project.action_execute", event_id="evt_1")
    chat_store.append_step(workspace=ws, conversation_id=conversation_id,
                           message_id=message_id, label="执行",
                           detail="project.action_execute", event_id="evt_1")
    assert len(_stored(ws, conversation_id, message_id)["extra"]["steps"]) == 1


def test_steps_are_capped_to_the_last_forty(tmp_path):
    ws = _workspace(tmp_path)
    conversation_id, message_id = _work_bubble(ws)
    for index in range(45):
        turn.append_step(ws, conversation_id, message_id, "执行", f"step-{index}")
    steps = _stored(ws, conversation_id, message_id)["extra"]["steps"]
    assert len(steps) == chat_store.WORK_STEP_LIMIT == 40
    assert steps[0]["detail"] == "step-5"
    assert steps[-1]["detail"] == "step-44"


def test_step_detail_is_truncated(tmp_path):
    ws = _workspace(tmp_path)
    conversation_id, message_id = _work_bubble(ws)
    turn.append_step(ws, conversation_id, message_id, "执行", "x" * 500)
    step = _stored(ws, conversation_id, message_id)["extra"]["steps"][0]
    assert len(step["detail"]) == chat_store.WORK_STEP_DETAIL_LIMIT == 200


# ---------------------------------------------------------------------------
# terminal write happens exactly once
# ---------------------------------------------------------------------------
def test_finalize_writes_text_once_and_appends_final_step(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    conversation_id, message_id = _work_bubble(ws, text="", job_id="job_test_1")
    monkeypatch.setattr(turn, "_record", lambda workspace, job_id: _completed_record(job_id))
    monkeypatch.setattr(turn, "_artifact_rows", _artifact_rows)

    out = turn.finalize_work_message(ws, conversation_id, message_id)
    assert out is not None and out["status"] == "done"
    assert "工作已完成" in out["text"]
    bubble = _stored(ws, conversation_id, message_id)
    labels = [step["label"] for step in bubble["extra"]["steps"]]
    assert labels[-1] == "完成"
    assert bubble["extra"]["finalized"] is True
    assert bubble["extra"]["artifacts"]

    # second finalize is a no-op: text is not rewritten, no step is appended
    assert turn.finalize_work_message(ws, conversation_id, message_id) is None
    again = _stored(ws, conversation_id, message_id)
    assert again["text"] == bubble["text"]
    assert len(again["extra"]["steps"]) == len(bubble["extra"]["steps"])
    conversation = chat_store.get_conversation(ws, conversation_id)
    assert len(conversation["messages"]) == 2


def test_finalize_marks_interrupted_job_as_error(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    conversation_id, message_id = _work_bubble(ws, job_id="job_test_int")
    monkeypatch.setattr(turn, "_record", lambda workspace, job_id: {
        "job_id": job_id, "status": "failed",
        "error": "interrupted: worker lost",
        "created_at": "2026-12-08T06:00:00+00:00",
        "updated_at": "2026-12-08T06:01:00+00:00",
    })
    monkeypatch.setattr(turn, "_artifact_rows", lambda workspace, job_id: [])

    out = turn.finalize_work_message(ws, conversation_id, message_id)
    assert out["status"] == "error"
    bubble = _stored(ws, conversation_id, message_id)
    assert bubble["status"] == "error"
    last = bubble["extra"]["steps"][-1]
    assert last["label"] == "执行已中断"
    assert last["status"] == "error"


# ---------------------------------------------------------------------------
# startup recovery
# ---------------------------------------------------------------------------
def test_recover_interrupted_turns_appends_completed_result(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    conversation_id, message_id = _work_bubble(ws, job_id="job_test_recover")
    monkeypatch.setattr(turn, "_record", lambda workspace, job_id: _completed_record(job_id))
    monkeypatch.setattr(turn, "_artifact_rows", _artifact_rows)

    stats = turn.recover_interrupted_turns(ws)

    assert stats["scanned"] == 1
    assert stats["finalized"] == 1
    bubble = _stored(ws, conversation_id, message_id)
    assert bubble["status"] == "done"
    assert "工作已完成" in bubble["text"]
    assert bubble["extra"]["steps"][-1]["label"] == "完成"


def test_recover_interrupted_turns_resumes_live_job(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    conversation_id, message_id = _work_bubble(ws, job_id="job_test_live")
    monkeypatch.setattr(turn, "_record", lambda workspace, job_id: {
        "job_id": job_id, "status": "running", "current_event_id": "execute",
    })
    started: list[str] = []
    monkeypatch.setattr(turn, "_start_monitor",
                        lambda workspace, conversation_id, message_id, job_id:
                        started.append(job_id))

    stats = turn.recover_interrupted_turns(ws)

    assert stats["resumed"] == 1
    assert started == ["job_test_live"]
    assert _stored(ws, conversation_id, message_id)["status"] == "running"


def test_stale_job_is_failed_then_bubble_gets_error_step(tmp_path):
    ws = _workspace(tmp_path)
    repo = init_jobs(ws)
    job_id = repo.submit(project_id="proj", request="hello", channel="web")
    conn = get_connection(repo.db_path)
    conn.execute(
        "UPDATE jobs SET status='running', lease_owner='shared-0', "
        "lease_expiry=0, current_event_id='promote' WHERE job_id=?", (job_id,),
    )
    conn.commit()
    conversation_id, message_id = _work_bubble(ws, job_id=job_id)

    assert recover_stale_jobs(ws) == 1
    record = init_jobs(ws).get(job_id)
    assert record["status"] == "failed"
    assert record["error"] == STALE_RUNNING_ERROR == "interrupted: worker lost"

    stats = turn.recover_interrupted_turns(ws)
    assert stats["finalized"] == 1
    bubble = _stored(ws, conversation_id, message_id)
    assert bubble["status"] == "error"
    assert bubble["extra"]["steps"][-1]["label"] == "执行已中断"


def test_recover_is_a_noop_for_finished_bubbles(tmp_path):
    ws = _workspace(tmp_path)
    conversation_id, message_id = _work_bubble(ws, text="工作已完成", status="done")
    assert turn.recover_interrupted_turns(ws) == {
        "scanned": 1, "finalized": 0, "interrupted": 0, "resumed": 0}
    assert _stored(ws, conversation_id, message_id)["text"] == "工作已完成"


# ---------------------------------------------------------------------------
# submission path: no automatic report/PDF flow
# ---------------------------------------------------------------------------
def test_start_work_creates_append_only_bubble_without_auto_report(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    conversation_id, message_id = _work_bubble(ws, job_id="")
    captured: dict = {}

    class _Result:
        job_id = "job_test_submit"

    def _fake_submit(**kwargs):
        captured.update(kwargs)
        return _Result()

    monkeypatch.setattr(
        "partner.application.orchestrator.orchestrate_submit", _fake_submit)
    started: list = []
    monkeypatch.setattr(turn, "_start_monitor",
                        lambda *args: started.append(args))

    job_id = turn.start_work(ws, conversation_id, message_id, "检查服务是否健康")

    assert job_id == "job_test_submit"
    assert captured["report_policy"] == "none"  # report/PDF is opt-in, not default
    assert captured["channel"] == "web"
    bubble = _stored(ws, conversation_id, message_id)
    assert bubble["text"] == ""  # never pre-fills text
    assert bubble["extra"]["job_id"] == "job_test_submit"
    assert [step["label"] for step in bubble["extra"]["steps"]] == ["已收到消息", "路由"]
    assert bubble["extra"]["progress"]["completed_events"] == 0
    assert started and started[0][3] == "job_test_submit"


# ---------------------------------------------------------------------------
# /api/chat message contract
# ---------------------------------------------------------------------------
@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    ws = _workspace(tmp_path)
    monkeypatch.setenv("PARTNER_WORKSPACE", str(ws))
    from partner.web.app import create_app
    return ws, create_app(workspace_root=str(ws)).test_client()


def test_api_chat_messages_carry_bubble_fields(client):
    ws, http = client
    conversation_id, message_id = _work_bubble(ws, job_id="job_test_api")
    turn.append_step(ws, conversation_id, message_id, "执行", "project.action_execute")

    response = http.get(f"/api/chat/{conversation_id}")
    assert response.status_code == 200
    messages = response.get_json()["messages"]
    for row in messages:
        assert row["ts"]
        assert row["status"]
        assert isinstance(row["extra"], dict)
        assert isinstance(row["extra"]["steps"], list)
        assert "completed_events" in row["extra"]["progress"]
        assert "elapsed_seconds" in row["extra"]
    assistant = messages[-1]
    assert assistant["extra"]["steps"][0]["label"] == "执行"


def test_api_chat_backfills_legacy_messages(client):
    ws, http = client
    conversations = ws / "conversations"
    conversations.mkdir(parents=True, exist_ok=True)
    path = conversations / "conv_0123456789ab.json"
    path.write_text(json.dumps({
        "conversation_id": "conv_0123456789ab", "title": "旧对话",
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
        "messages": [
            {"message_id": "msg_000000000001", "role": "user",
             "text": "你好", "ts": "2026-01-01T00:00:00+00:00", "status": "done"},
            {"message_id": "msg_000000000002", "role": "assistant",
             "text": "你好呀", "ts": "2026-01-01T00:00:01+00:00", "status": "done"},
        ],
    }, ensure_ascii=False), encoding="utf-8")

    messages = http.get("/api/chat/conv_0123456789ab").get_json()["messages"]
    assert [row["message_id"] for row in messages] == [
        "msg_000000000001", "msg_000000000002"]
    assert messages[1]["extra"]["steps"] == []
    assert messages[1]["extra"]["progress"]["completed_events"] == 0
    assert messages[1]["extra"]["elapsed_seconds"] is None


# ---------------------------------------------------------------------------
# Origin allow-list
# ---------------------------------------------------------------------------
def test_origin_defaults_allow_loopback_on_any_port():
    assert web_auth.origin_allowed("http://127.0.0.1:9999")
    assert web_auth.origin_allowed("http://127.0.0.1:8765")
    assert web_auth.origin_allowed("http://localhost:5173")
    assert not web_auth.origin_allowed("http://evil.com")
    assert not web_auth.origin_allowed("http://127.0.0.1.evil.com:8765")


def test_origins_can_be_configured_with_wildcard(monkeypatch):
    monkeypatch.setenv(
        "PARTNER_WEB_ALLOWED_ORIGINS",
        "http://panel.test:9000,http://build.test:*, https://panel.test",
    )
    assert web_auth.origin_allowed("http://panel.test:9000")
    assert web_auth.origin_allowed("https://panel.test")
    assert web_auth.origin_allowed("http://build.test:1234")
    assert not web_auth.origin_allowed("http://panel.test:9999")
    assert not web_auth.origin_allowed("http://evil.com")
    # loopback defaults are replaced, not extended
    monkeypatch.setenv("PARTNER_WEB_ALLOWED_ORIGINS", "https://only.test")
    assert not web_auth.origin_allowed("http://127.0.0.1:8765")


def test_origin_parser_accepts_bare_host_port():
    assert web_auth.origin_allowed("http://box:8080", ("box:*",))
    assert web_auth.origin_allowed("http://box:8080", ("box:8080",))
    assert not web_auth.origin_allowed("http://box:8080", ("box:9999",))


def test_start_work_passes_attachments_to_submit(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    conversation_id, message_id = _work_bubble(ws, job_id="")
    captured: dict = {}

    class _Result:
        job_id = "job_attach"

    def _fake_submit(**kwargs):
        captured.update(kwargs)
        return _Result()

    monkeypatch.setattr("partner.application.orchestrator.orchestrate_submit", _fake_submit)
    monkeypatch.setattr(turn, "_start_monitor", lambda *args: None)
    attachments = [{"path": "/tmp/a.txt", "name": "a.txt", "size": 5}]
    job_id = turn.start_work(ws, conversation_id, message_id, "读取附件",
                             attachments=attachments)
    assert job_id == "job_attach"
    assert captured["attachments"] == attachments
    assert captured["attachments_signature"] == attachments
    assert captured["intent_contract"]["web_conversation_id"] == conversation_id
    assert captured["intent_contract"]["web_message_id"] == message_id
    bubble = _stored(ws, conversation_id, message_id)
    assert "附件 1 个" in bubble["extra"]["steps"][0]["detail"]


def test_save_uploaded_files_persists_and_limits(tmp_path):
    class Storage:
        filename = "../notes.txt"
        mimetype = "text/plain"

        def __init__(self, body=b"hello"):
            self.body = body

        def read(self):
            return self.body

    attachments = turn.save_uploaded_files(tmp_path, "conv_attach", [Storage()])
    assert len(attachments) == 1
    saved = __import__("pathlib").Path(attachments[0]["path"])
    assert saved.is_file() and saved.read_bytes() == b"hello"
    assert "notes.txt" in attachments[0]["name"]


def test_requested_round_budget_is_parsed():
    from partner.web.turn import requested_round_budget

    assert requested_round_budget("至少迭代3轮，每轮都要继续") == 3
    assert requested_round_budget("请连续跑2轮") == 2
    assert requested_round_budget("普通调研") is None
