"""Unified entry: every /api/turn message creates one Job.

Covered contract after the 2026-12-09 single-entry change:

* ``POST /api/turn`` appends the user turn + pending assistant bubble, creates
  one Job with ``intent_contract.entry == "turn"`` and returns immediately
  (``status=queued``, ``job_id``); the web process never calls the model;
* the executor's one-call entry decision completes the job with
  ``metadata.turn_reply`` for a conversation, and ``finalize_work_message``
  writes that reply into the bubble with ``extra.kind == "chat"``;
* ``GET /api/chat/<conv>`` lazily finalizes a finished job after a web restart;
* ``GET /api/chat/<conv>/events`` still 404s for unknown conversations.
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest


@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    from partner.web.app import create_app

    app = create_app(workspace_root=str(tmp_path))
    app.config["TESTING"] = True
    client = app.test_client()
    session = client.get("/api/session")
    assert session.status_code == 200, session.data
    client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
    return SimpleNamespace(app=app, client=client, workspace=tmp_path)


def _capture_submit(monkeypatch) -> dict:
    captured: dict = {}

    def fake_orchestrate_submit(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            job_id="job_test0000000000",
            assigned_instance=kwargs.get("persona_hint") or "01",
            persona_hint=kwargs.get("persona_hint") or "01",
            request_id=kwargs.get("request_id"),
            fingerprint="fp",
            owner_token="owner",
            was_idempotent_hit=False,
            status="queued",
        )

    import partner.application.orchestrator as orchestrator
    monkeypatch.setattr(orchestrator, "orchestrate_submit", fake_orchestrate_submit)
    return captured


def _conversation(web, conversation_id: str) -> dict:
    path = web.workspace / "conversations" / f"{conversation_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _write_terminal_job(web, job_id: str, reply: str) -> None:
    """Persist a completed direct-answer job in the indexed job repository."""
    from partner.index.job_repository import init as init_repo
    from partner.kernel.jobs import JobRecord

    created = "2026-12-09T00:00:00+00:00"
    record = JobRecord(
        job_id=job_id,
        status="completed",
        route="project_iteration",
        flow_type="direct_answer",
        request="你好",
        channel="web",
        created_at=created,
        updated_at="2026-12-09T00:00:01+00:00",
        finished_at="2026-12-09T00:00:01+00:00",
        metadata={"turn_reply": reply, "turn_mode": "direct_answer"},
    )
    init_repo(web.workspace).upsert_from_record(record.to_dict(), actor="test")


def test_turn_creates_one_entry_job(web, monkeypatch):
    captured = _capture_submit(monkeypatch)
    response = web.client.post("/api/turn", json={
        "message": "你好，介绍一下你自己"})
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body["status"] == "queued"
    assert body["job_id"] == "job_test0000000000"
    assert body["conversation_id"].startswith("conv_")

    contract = captured["intent_contract"]
    assert contract["entry"] == "turn"
    assert isinstance(contract["recent_messages"], list)
    assert captured["mode"] == "project_iteration"
    assert str(captured["request_id"]).startswith("turn_")

    conversation = _conversation(web, body["conversation_id"])
    messages = conversation["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["status"] == "running"
    extra = messages[1].get("extra") or {}
    assert extra.get("job_id") == "job_test0000000000"


def test_direct_answer_job_finalizes_to_a_chat_bubble(web, monkeypatch):
    _capture_submit(monkeypatch)
    body = web.client.post("/api/turn", json={"message": "你好"}).get_json()
    conversation_id = body["conversation_id"]
    message_id = body["message_id"]

    _write_terminal_job(web, "job_test0000000000", "你好，我是 Partner 研究助手。")
    response = web.client.post("/api/turn/finalize", json={
        "conversation_id": conversation_id, "message_id": message_id})
    assert response.status_code == 200, response.data
    payload = response.get_json()
    assert payload["status"] == "finalized"
    message = payload["message"]
    assert message["status"] == "done"
    assert message["text"] == "你好，我是 Partner 研究助手。"
    assert (message.get("extra") or {}).get("kind") == "chat"


def test_chat_get_lazily_finalizes_a_finished_job(web, monkeypatch):
    _capture_submit(monkeypatch)
    body = web.client.post("/api/turn", json={"message": "你好"}).get_json()
    _write_terminal_job(web, "job_test0000000000", "懒收尾回复")

    deadline = time.monotonic() + 5.0
    last = None
    while time.monotonic() < deadline:
        last = web.client.get(f"/api/chat/{body['conversation_id']}").get_json()
        messages = last.get("messages") or []
        if messages and messages[-1]["status"] == "done":
            break
        time.sleep(0.05)
    assert messages[-1]["text"] == "懒收尾回复"
    assert (messages[-1].get("extra") or {}).get("kind") == "chat"


def test_unknown_model_is_rejected(web):
    response = web.client.post("/api/turn", json={"message": "你好", "model": "gpt-unknown"})
    assert response.status_code == 400
    assert "unknown model" in response.get_data(as_text=True)


def test_events_endpoint_404_for_unknown_conversation(web):
    response = web.client.get("/api/chat/conv_doesnotexist/events")
    assert response.status_code == 404
