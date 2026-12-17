"""Minimal tests for the web chat API, the in-process executor and Job views.

No real LLM and no real event flow: ``partner.adapters.direct_api.chat`` is
monkeypatched and ``/api/submit`` is tested by capturing the orchestrator call.
The Flask test client exercises the real session/CSRF path (loopback
auto-login), not a bypass.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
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


def _fake_chat(answer: str):
    calls: list[str] = []

    def fake(prompt, **kwargs):
        calls.append(prompt)
        return answer

    fake.calls = calls  # type: ignore[attr-defined]
    return fake


def _wait_for_reply(client, conversation_id: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/chat/{conversation_id}")
        assert response.status_code == 200, response.data
        last = response.get_json()
        messages = last.get("messages") or []
        if messages and messages[-1]["role"] == "assistant" and messages[-1]["status"] in {"done", "error"}:
            return last
        time.sleep(0.05)
    raise AssertionError(f"assistant reply did not finish in time: {last}")


# ---------------------------------------------------------------------------
# chat API
# ---------------------------------------------------------------------------
def test_healthz(web):
    response = web.client.get("/healthz")
    assert response.status_code == 200
    assert response.get_json()["ok"] is True


def test_chat_rejects_missing_message(web):
    response = web.client.post("/api/chat", json={"message": "   "})
    assert response.status_code == 400


def test_chat_requires_auth_but_loopback_autologin_is_used(web):
    # Sanity check on the test harness itself: the session subject exists.
    assert web.client.get("/api/session").get_json()["subject"]["subject_id"]


def test_chat_roundtrip_is_fast_and_reply_is_stored(web, monkeypatch):
    fake = _fake_chat("收到，这是测试回答。")
    monkeypatch.setattr("partner.adapters.direct_api.chat", fake)

    started = time.monotonic()
    response = web.client.post("/api/chat", json={"message": "你好，介绍一下你自己"})
    elapsed_ms = (time.monotonic() - started) * 1000.0
    assert response.status_code == 200, response.data
    payload = response.get_json()
    assert payload["status"] == "thinking"
    assert payload["conversation_id"].startswith("conv_")
    assert payload["message_id"].startswith("msg_")
    # The request must not wait for the LLM.
    assert elapsed_ms < 1500.0, f"POST /api/chat took {elapsed_ms:.0f}ms"

    conversation = _wait_for_reply(web.client, payload["conversation_id"])
    messages = conversation["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["text"] == "你好，介绍一下你自己"
    assert messages[1]["text"] == "收到，这是测试回答。"
    assert messages[1]["status"] == "done"
    assert conversation["title"]
    # The system prompt is used and the history is passed to the model.
    assert any("Partner 研究助手" in call for call in fake.calls)
    assert "你好，介绍一下你自己" in fake.calls[0]

    # The conversation file lives where the contract says.
    path = web.workspace / "conversations" / f"{payload['conversation_id']}.json"
    assert path.exists()
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["conversation_id"] == payload["conversation_id"]
    assert stored["updated_at"] >= stored["created_at"]


def test_chat_continues_existing_conversation(web, monkeypatch):
    fake = _fake_chat("第二个回答")
    monkeypatch.setattr("partner.adapters.direct_api.chat", fake)
    first = web.client.post("/api/chat", json={"message": "第一个问题"}).get_json()
    _wait_for_reply(web.client, first["conversation_id"])
    second = web.client.post("/api/chat", json={
        "message": "第二个问题", "conversation_id": first["conversation_id"]}).get_json()
    assert second["conversation_id"] == first["conversation_id"]
    conversation = _wait_for_reply(web.client, first["conversation_id"])
    assert len(conversation["messages"]) == 4
    assert "第一个问题" in fake.calls[-1] and "第二个问题" in fake.calls[-1]


def test_chat_reply_failure_is_recorded_as_error(web, monkeypatch):
    monkeypatch.setattr("partner.adapters.direct_api.chat", lambda *a, **k: "")
    payload = web.client.post("/api/chat", json={"message": "会失败的问题"}).get_json()
    conversation = _wait_for_reply(web.client, payload["conversation_id"])
    assert conversation["messages"][-1]["status"] == "error"
    assert conversation["messages"][-1]["text"]


def test_chat_unknown_conversation_is_404(web):
    assert web.client.get("/api/chat/conv_000000000000").status_code == 404


def test_chat_invalid_conversation_id_is_400(web):
    response = web.client.post("/api/chat", json={
        "message": "hi", "conversation_id": "not-a-conversation"})
    assert response.status_code == 400


def test_conversations_list_is_sorted_newest_first(web, monkeypatch):
    monkeypatch.setattr("partner.adapters.direct_api.chat", _fake_chat("ok"))
    first = web.client.post("/api/chat", json={"message": "旧对话"}).get_json()
    _wait_for_reply(web.client, first["conversation_id"])
    second = web.client.post("/api/chat", json={"message": "新对话"}).get_json()
    _wait_for_reply(web.client, second["conversation_id"])

    response = web.client.get("/api/conversations")
    assert response.status_code == 200
    rows = response.get_json()["conversations"]
    assert len(rows) == 2
    assert rows[0]["conversation_id"] == second["conversation_id"]
    for row in rows:
        assert set(row) >= {"conversation_id", "title", "updated_at", "last_message"}
        assert row["last_message"]


# ---------------------------------------------------------------------------
# /api/submit contract (no real orchestrator / no LLM)
# ---------------------------------------------------------------------------
def _capture_submit(monkeypatch):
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


def test_submit_requires_mode(web):
    response = web.client.post("/api/submit", json={"message": "没有 mode"})
    assert response.status_code == 400
    assert "/api/turn" in response.get_data(as_text=True)


def test_submit_passes_minimal_intent_contract(web, monkeypatch):
    captured = _capture_submit(monkeypatch)
    started = time.monotonic()
    response = web.client.post("/api/submit", json={
        "mode": "project_iteration", "message": "连通性冒烟：请回复收到"})
    elapsed_ms = (time.monotonic() - started) * 1000.0
    assert response.status_code == 200, response.data
    payload = response.get_json()
    assert payload["job_id"] == "job_test0000000000"
    assert elapsed_ms < 2000.0
    assert payload["elapsed_ms"] >= 0
    contract = captured["intent_contract"]
    # The contract names the bounded-work flow so the service never calls the
    # intent LLM (the reason /api/submit used to take 1-2 minutes).
    assert contract["route"] == "project_iteration"
    assert contract["dispatch_target"] == "project_iteration"
    assert contract["workstream_type"] == "project_research"
    assert contract["warm_reply"]
    assert contract["goal"] == ["连通性冒烟：请回复收到"]
    assert captured["mode"] == "project_iteration"


def test_submit_direct_answer_contract(web, monkeypatch):
    captured = _capture_submit(monkeypatch)
    response = web.client.post("/api/submit", json={
        "mode": "direct_answer", "message": "你好"})
    assert response.status_code == 200
    contract = captured["intent_contract"]
    assert contract["route"] == "direct_answer"
    assert contract["dispatch_target"] == "direct_answer"
    assert captured["mode"] == "direct_answer"


def test_submit_rejects_legacy_modes(web):
    for legacy in ("self_improvement", "learning_improvement",
                   "active_learning", "benchmark", "project_research"):
        response = web.client.post("/api/submit", json={
            "mode": legacy, "message": "旧模式"})
        assert response.status_code == 400, legacy
        body = response.get_data(as_text=True)
        assert "unsupported mode" in body
        assert "direct_answer" in body and "project_iteration" in body


def test_submit_rejects_non_primary_instance(web):
    response = web.client.post("/api/submit", json={
        "instance": "03", "mode": "project_iteration", "message": "旧实例"})
    assert response.status_code == 400
    assert "instance is fixed" in response.get_data(as_text=True)


# ---------------------------------------------------------------------------
# job list / job messages views
# ---------------------------------------------------------------------------
def _seed_completed_job(workspace: Path) -> str:
    from partner.index.job_repository import init as init_repo

    repo = init_repo(workspace)
    job_id = repo.submit(
        project_id="", request="连通性冒烟：请回复收到",
        origin_instance="01", assigned_instance="01",
        flow_type="self_improvement_cycle",
    )
    claimed = repo.claim_job(job_id, owner="test-owner", instance_id="01")
    assert claimed and claimed.get("fencing_token") is not None
    repo.finalize(job_id, owner="test-owner",
                  fencing_token=claimed["fencing_token"], final_status="completed")

    run_dir = workspace / "state" / "run_logs" / job_id
    run_dir.mkdir(parents=True, exist_ok=True)
    events = [
        # Acknowledged lifecycle receipt — must be skipped by the view.
        {"job_id": job_id, "phase": "finished", "flow_id": "notify_abc",
         "event_type": "delivery.send_text", "node_id": "send",
         "output": {"message": "已收到，开始执行。"}},
        # The real delivery.
        {"job_id": job_id, "phase": "finished", "flow_id": "flow_real",
         "event_type": "delivery.send_text", "node_id": "send_message",
         "output": {"message": "收到。这是最终交付文本。"}},
    ]
    (run_dir / "events.jsonl").write_text(
        "\n".join(json.dumps(event, ensure_ascii=False) for event in events) + "\n",
        encoding="utf-8")
    return job_id


def test_jobs_list_projects_full_record(web):
    job_id = _seed_completed_job(web.workspace)
    response = web.client.get("/api/jobs?limit=50")
    assert response.status_code == 200, response.data
    jobs = response.get_json()["jobs"]
    row = next(item for item in jobs if item["job_id"] == job_id)
    assert row["status"] == "completed"
    assert row["mode"] == "self_improvement_cycle"
    assert row["request"] == "连通性冒烟：请回复收到"
    assert set(row) >= {"job_id", "status", "mode", "created_at", "updated_at",
                        "current_event_id", "request"}


def test_job_messages_returns_request_and_final_delivery(web):
    job_id = _seed_completed_job(web.workspace)
    response = web.client.get(f"/api/jobs/{job_id}/messages")
    assert response.status_code == 200, response.data
    messages = response.get_json()["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["text"] == "连通性冒烟：请回复收到"
    assert messages[1]["text"] == "收到。这是最终交付文本。"


def test_job_messages_unknown_job_is_404(web):
    assert web.client.get("/api/jobs/job_doesnotexist/messages").status_code == 404


# ---------------------------------------------------------------------------
# in-process executor configuration (no threads started)
# ---------------------------------------------------------------------------
def test_executor_defaults_to_two_workers(tmp_path, monkeypatch):
    monkeypatch.delenv("PARTNER_WEB_WORKER_COUNT", raising=False)
    from partner.web.executor import WebExecutor
    assert WebExecutor(tmp_path).worker_count == 2


def test_executor_reads_configured_worker_count(tmp_path, monkeypatch):
    monkeypatch.delenv("PARTNER_WEB_WORKER_COUNT", raising=False)
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "partner_config.json").write_text(
        json.dumps({"runtime": {"web_worker_count": 3}}), encoding="utf-8")
    from partner.web.executor import WebExecutor
    assert WebExecutor(tmp_path).worker_count == 3


def test_executor_env_can_disable_workers(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_WORKER_COUNT", "0")
    from partner.web.executor import WebExecutor
    executor = WebExecutor(tmp_path)
    assert executor.worker_count == 0
    executor.start()
    assert executor.running
    executor.stop()
    assert not executor.running


def test_runtime_flags_and_feedback_endpoints(web):
    from partner.evolution.rollout import set_flag
    from partner.evolution.user_signals import list_signals

    set_flag(web.workspace, "new_docx", enabled=True, rollout_percent=100)
    flags = web.client.get("/api/runtime/flags")
    assert flags.status_code == 200
    body = flags.get_json()
    assert body["ok"] is True
    assert body["flags"]["new_docx"]["enabled_for_cohort"] is True

    response = web.client.post("/api/feedback", json={
        "message": "想要 docx 导出", "kind": "capability_gap",
        "consent": "improve", "privacy": "private"})
    assert response.status_code == 200
    assert response.get_json()["signal_id"].startswith("sig_")
    rows = list_signals(web.workspace)
    assert rows[-1]["source"] == "web_feedback"
    assert rows[-1]["consent_improve"] is True


def test_runtime_observer_endpoint(web):
    from partner.evolution.user_signals import record_signal

    record_signal(web.workspace, "need", "希望支持 docx", consent="improve",
                  source="feedback_observer")
    response = web.client.get("/api/runtime/observer")
    assert response.status_code == 200
    body = response.get_json()
    assert body["ok"] is True
    assert body["feed"]["signals"]


def test_turn_accepts_multipart_file_upload(web, monkeypatch):
    import io

    captured = {}

    def fake_start_work(workspace, conversation_id, message_id, text, model="",
                        provider="", attachments=None, entry_route="", cua_approval_mode="manual"):
        captured.update({"text": text, "attachments": attachments,
                         "conversation_id": conversation_id})
        return "job_upload_test"

    monkeypatch.setattr("partner.web.turn.start_work", fake_start_work)
    response = web.client.post(
        "/api/turn",
        data={"message": "读取附件并总结", "files": (io.BytesIO(b"hello attachment"), "notes.txt")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body["job_id"] == "job_upload_test"
    assert len(body["attachments"]) == 1
    saved = Path(body["attachments"][0]["path"])
    assert saved.is_file() and saved.read_bytes() == b"hello attachment"
    assert captured["attachments"][0]["name"] == "notes.txt"
