"""Direct-answer path: AgentLoop + session log (fully fake, zero network).

Covers the contract of ``POST /api/turn`` after the switch to
``partner.web.chat_loop``:

* a direct message runs exactly one ``AgentLoop`` turn, which appends
  ``turn/started`` / ``message/user`` / ``message/assistant`` to the session;
* ``chat_bubbles`` projects the two bubbles and the conversation JSON is updated
  with the answer + the new ``session_id`` (frontend shape unchanged);
* an old conversation (created by ``/api/chat``) is backfilled into a session on
  its first direct turn without calling the model again;
* a work message is still routed to a job (``mode=project_iteration``), returns
  the existing ``{conversation_id, message_id, status}`` shape and never calls
  the AgentLoop;
* ``GET /api/chat/<conv>/events`` is read-only and 404s for unknown conversations.
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from partner.llm.seam import LLMError, LLMResponse
from partner.session.projection import chat_bubbles


# ---------------------------------------------------------------------------
# harness
# ---------------------------------------------------------------------------
class FakeLLM:
    name = "fake"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def chat(self, messages, **kwargs):
        self.calls.append({"messages": [dict(m) for m in messages], **kwargs})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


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


def _fake_router(answer: str):
    calls: list[str] = []

    def fake(prompt, **kwargs):
        calls.append(prompt)
        return answer

    fake.calls = calls  # type: ignore[attr-defined]
    return fake


def _install_loop(monkeypatch, answer: str = "你好，我是 Partner 研究助手。",
                  responses=None) -> FakeLLM:
    llm = FakeLLM(responses if responses is not None else [LLMResponse(content=answer)])
    monkeypatch.setattr("partner.web.chat_loop.build_provider", lambda *a, **k: llm)
    return llm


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


def _wait_for_job(client, conversation_id: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/chat/{conversation_id}")
        assert response.status_code == 200, response.data
        last = response.get_json()
        messages = last.get("messages") or []
        if messages and messages[-1]["role"] == "assistant":
            extra = messages[-1].get("extra") or {}
            if extra.get("kind") == "work" and extra.get("job_id"):
                return last
        time.sleep(0.05)
    raise AssertionError(f"work bubble did not appear in time: {last}")


def _conversation_path(web, conversation_id: str):
    return web.workspace / "conversations" / f"{conversation_id}.json"


def _stored(web, conversation_id: str) -> dict:
    return json.loads(_conversation_path(web, conversation_id).read_text(encoding="utf-8"))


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


# ---------------------------------------------------------------------------
# direct answer through the loop
# ---------------------------------------------------------------------------
def test_direct_turn_runs_one_agent_loop_and_projects_bubbles(web, monkeypatch):
    llm = _install_loop(monkeypatch, "你好，我是 Partner 研究助手。")
    monkeypatch.setattr("partner.adapters.direct_api.chat",
                        _fake_router("（路由判定：直接回答）"))

    started = time.monotonic()
    response = web.client.post("/api/turn", json={"message": "用一句话介绍你自己"})
    elapsed_ms = (time.monotonic() - started) * 1000.0
    assert response.status_code == 200, response.data
    payload = response.get_json()
    # Response shape of POST /api/turn is unchanged.
    assert set(payload) == {"conversation_id", "message_id", "status", "model"}
    assert payload["status"] == "thinking"
    assert payload["conversation_id"].startswith("conv_")
    assert payload["message_id"].startswith("msg_")
    assert elapsed_ms < 3000.0, f"POST /api/turn took {elapsed_ms:.0f}ms"

    conversation = _wait_for_reply(web.client, payload["conversation_id"])
    messages = conversation["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["text"] == "用一句话介绍你自己"
    assert messages[1]["text"] == "你好，我是 Partner 研究助手。"
    assert messages[1]["status"] == "done"
    # Frontend contract keeps its old per-message fields.
    assert set(messages[1]) >= {"message_id", "role", "text", "ts", "status", "extra"}

    # The conversation now owns a session id.
    stored = _stored(web, payload["conversation_id"])
    session_id = stored["session_id"]
    assert session_id.startswith("sess_")

    # One AgentLoop turn, with the built-in tool descriptors offered.
    assert len(llm.calls) == 1
    call = llm.calls[0]
    assert call["messages"][0]["role"] == "system"
    assert any(m.get("content") == "用一句话介绍你自己" for m in call["messages"])
    tool_names = {tool["name"] for tool in call.get("tools") or []}
    assert {"fs_read", "fs_list", "fs_write", "shell_exec", "http_get"} <= tool_names

    # Read-only events endpoint: session log contains the turn and projects 2 bubbles.
    events_response = web.client.get(f"/api/chat/{payload['conversation_id']}/events")
    assert events_response.status_code == 200, events_response.data
    events_payload = events_response.get_json()
    assert events_payload["session_id"] == session_id
    event_types = [event["type"] for event in events_payload["events"]]
    assert "turn/started" in event_types
    assert "message/user" in event_types
    assert "message/assistant" in event_types
    assert event_types.index("turn/started") < event_types.index("message/assistant")
    assert event_types[-1] == "turn/ended"

    bubbles = chat_bubbles(events_payload["events"])
    assert [(bubble["role"], bubble["kind"]) for bubble in bubbles] == [
        ("user", "message"), ("assistant", "message"),
    ]
    assert bubbles[-1]["text"] == "你好，我是 Partner 研究助手。"
    assert bubbles[-1]["status"] == "done"


def test_legacy_conversation_is_backfilled_on_first_loop_turn(web, monkeypatch):
    # 1. An old conversation, answered by the legacy /api/chat path (no session).
    legacy_router = _fake_router("旧回答")
    monkeypatch.setattr("partner.adapters.direct_api.chat", legacy_router)
    legacy = web.client.post("/api/chat", json={"message": "旧问题"}).get_json()
    legacy_id = legacy["conversation_id"]
    _wait_for_reply(web.client, legacy_id)
    assert "session_id" not in _stored(web, legacy_id)

    # No session means the events view is empty, not an error.
    empty = web.client.get(f"/api/chat/{legacy_id}/events")
    assert empty.status_code == 200
    assert empty.get_json() == {"conversation_id": legacy_id, "session_id": "", "events": []}

    # 2. First /api/turn on it upgrades the conversation to the AgentLoop path.
    llm = _install_loop(monkeypatch, "新回答")
    monkeypatch.setattr("partner.adapters.direct_api.chat",
                        _fake_router("（路由判定：直接回答）"))
    payload = web.client.post("/api/turn", json={
        "message": "新问题", "conversation_id": legacy_id}).get_json()
    assert payload["conversation_id"] == legacy_id

    conversation = _wait_for_reply(web.client, legacy_id)
    messages = conversation["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant"]
    assert [m["text"] for m in messages] == ["旧问题", "旧回答", "新问题", "新回答"]

    stored = _stored(web, legacy_id)
    assert stored["session_id"].startswith("sess_")

    events = web.client.get(f"/api/chat/{legacy_id}/events").get_json()["events"]
    bubbles = chat_bubbles(events)
    assert [bubble["role"] for bubble in bubbles] == ["user", "assistant", "user", "assistant"]
    assert [bubble["text"] for bubble in bubbles] == ["旧问题", "旧回答", "新问题", "新回答"]

    # The backfilled history reached the model without another legacy call.
    assert len(llm.calls) == 1
    contents = [str(message.get("content") or "") for message in llm.calls[0]["messages"]]
    assert "旧问题" in contents
    assert "旧回答" in contents


def test_second_loop_turn_reuses_the_same_session(web, monkeypatch):
    llm = _install_loop(monkeypatch, "第一答", responses=[
        LLMResponse(content="第一答"), LLMResponse(content="第二答"),
    ])
    monkeypatch.setattr("partner.adapters.direct_api.chat",
                        _fake_router("（路由判定：直接回答）"))
    first = web.client.post("/api/turn", json={"message": "问题一"}).get_json()
    _wait_for_reply(web.client, first["conversation_id"])
    session_id = _stored(web, first["conversation_id"])["session_id"]

    second = web.client.post("/api/turn", json={
        "message": "问题二", "conversation_id": first["conversation_id"]}).get_json()
    assert second["conversation_id"] == first["conversation_id"]
    conversation = _wait_for_reply(web.client, second["conversation_id"])
    assert [m["text"] for m in conversation["messages"]] == ["问题一", "第一答", "问题二", "第二答"]
    assert _stored(web, first["conversation_id"])["session_id"] == session_id

    events = web.client.get(f"/api/chat/{first['conversation_id']}/events").get_json()["events"]
    assert len([event for event in events if event["type"] == "message/user"]) == 2
    assert len([event for event in events if event["type"] == "turn/started"]) == 2
    # The second turn saw the first answer in its model history.
    second_call = llm.calls[1]
    roles = [message["role"] for message in second_call["messages"]]
    assert roles == ["system", "user", "assistant", "user"]


def test_model_failure_is_recorded_as_error_bubble(web, monkeypatch):
    _install_loop(monkeypatch, responses=[
        LLMError("network down", code="ERR_LLM_NETWORK"),
    ])
    monkeypatch.setattr("partner.adapters.direct_api.chat",
                        _fake_router("（路由判定：直接回答）"))
    payload = web.client.post("/api/turn", json={"message": "会失败的问题"}).get_json()
    assert payload["status"] == "thinking"

    conversation = _wait_for_reply(web.client, payload["conversation_id"])
    last = conversation["messages"][-1]
    assert last["role"] == "assistant"
    assert last["status"] == "error"
    assert last["text"]

    events = web.client.get(f"/api/chat/{payload['conversation_id']}/events").get_json()["events"]
    assert any(event["type"] == "error" for event in events)
    assistant = [event for event in events if event["type"] == "message/assistant"][-1]
    assert assistant["data"]["status"] == "error"


# ---------------------------------------------------------------------------
# work messages keep the old behaviour
# ---------------------------------------------------------------------------
def test_work_message_still_creates_a_job_bubble(web, monkeypatch):
    llm = FakeLLM([])
    monkeypatch.setattr("partner.web.chat_loop.build_provider", lambda *a, **k: llm)
    monkeypatch.setattr("partner.adapters.direct_api.chat",
                        _fake_router("WORK_REQUIRED"))
    captured = _capture_submit(monkeypatch)
    monkeypatch.setattr("partner.web.turn._start_monitor", lambda *a, **k: None)
    monkeypatch.setattr("partner.web.turn._record",
                        lambda workspace, job_id: {"status": "queued", "job_id": job_id})

    response = web.client.post("/api/turn", json={"message": "检查 web 是否健康"})
    assert response.status_code == 200, response.data
    payload = response.get_json()
    assert set(payload) == {"conversation_id", "message_id", "status", "model"}

    conversation = _wait_for_job(web.client, payload["conversation_id"])
    message = conversation["messages"][-1]
    assert message["role"] == "assistant"
    assert message["extra"]["kind"] == "work"
    assert message["extra"]["job_id"] == "job_test0000000000"
    assert message["extra"]["steps"]

    # The orchestrator still receives the project_iteration contract.
    assert captured["mode"] == "project_iteration"
    assert captured["channel"] == "web"
    assert captured["report_policy"] == "none"

    # A routed work message does not create a session / AgentLoop turn.
    assert llm.calls == []
    assert not _stored(web, payload["conversation_id"]).get("session_id")
    assert web.client.get(
        f"/api/chat/{payload['conversation_id']}/events").get_json()["events"] == []


def test_events_endpoint_404_for_unknown_conversation(web):
    response = web.client.get("/api/chat/conv_000000000000/events")
    assert response.status_code == 404
    assert response.get_json()["error"]
