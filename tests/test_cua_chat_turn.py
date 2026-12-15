"""Single-entry /api/turn CUA chat loop: AgentLoop + approval + bridge + screenshot."""
from __future__ import annotations

import asyncio
import copy
import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from partner.agent.loop import AgentLoop
from partner.cua.service import reset_cua_services
from partner.llm.seam import LLMResponse, ToolCallRequest
from partner.web import chat as chat_store
from partner.web import turn as turn_module


class ScriptedProvider:
    """Deterministic provider: emits one computer_use call, then a final answer."""

    name = "scripted"
    model = "scripted-vision"

    def __init__(self, *, final_text="截图里显示的是 fake 后端的测试画面。",
                 second_call_checks=None, deny_text="用户拒绝了这次电脑操作，我没有执行。"):
        self.final_text = final_text
        self.deny_text = deny_text
        self.second_call_checks = second_call_checks
        self.calls: list[list[dict]] = []
        self._n = 0

    async def chat(self, messages, **kwargs):
        self.calls.append(copy.deepcopy(list(messages)))
        self._n += 1
        if self._n == 1:
            return LLMResponse(content="", tool_calls=[ToolCallRequest(
                call_id="call_cua_1", name="computer_use",
                arguments={"app": "fake", "action": "screenshot", "params": {},
                           "session_id": "chat-cua-session"})],
                model=self.model, provider=self.name)
        has_error = any(
            isinstance(m, dict) and m.get("role") == "tool" and "ERR_" in str(m.get("content") or "")
            for m in messages
        )
        return LLMResponse(content=(self.deny_text if has_error else self.final_text),
                           model=self.model, provider=self.name)


def _enable(ws: Path, **overrides):
    (ws / "config").mkdir(parents=True, exist_ok=True)
    config = {
        "enabled": True, "allowed_apps": ["fake"],
        "approval_timeout_seconds": 4.0, "action_timeout_seconds": 4.0,
        "bridge_heartbeat_timeout_seconds": 1.0, "bridge_heartbeat_interval_seconds": 0.05,
        "poll_timeout_seconds": 0.2, "pairing_ttl_seconds": 10.0,
        "model_fingerprint": "chat-cua-fp",
    }
    config.update(overrides)
    (ws / "config/cua.json").write_text(json.dumps(config), encoding="utf-8")


@contextmanager
def _live(app):
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    reset_cua_services()
    _enable(tmp_path)
    from partner.web.app import create_app

    app = create_app(workspace_root=str(tmp_path))
    app.config["TESTING"] = True
    client = app.test_client()
    session = client.get("/api/session")
    csrf = session.get_json()["csrf_token"]
    client.environ_base["HTTP_X_CSRF"] = csrf
    yield {"app": app, "client": client, "ws": tmp_path, "csrf": csrf}
    reset_cua_services()


def _wait(fn, timeout=8.0, interval=0.03):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("condition not reached before timeout")


def _conversation(ws: Path):
    files = sorted((ws / "conversations").glob("conv_*.json"))
    assert files, "no conversation written"
    return json.loads(files[-1].read_text(encoding="utf-8"))


def _start_bridge(live_url, ws, client):
    from scripts.cua_bridge import BridgeClient, FakeBackend

    pairing = client.post("/api/cua/pairing-token").get_json()["pairing_token"]
    backend = FakeBackend()
    bridge = BridgeClient(live_url, pairing_token=pairing, apps=["fake"], backend=backend,
                          poll_wait=0.15, heartbeat_interval=0.05)
    bridge.register()
    thread = threading.Thread(target=bridge.run, kwargs={"max_actions": 1}, daemon=True)
    thread.start()
    _wait(lambda: (client.get("/api/cua/status").get_json().get("bridge") or None))
    return bridge, thread, backend


def test_turn_cua_closed_is_safe_and_does_not_create_job(web, monkeypatch):
    _enable(web["ws"], enabled=False)
    called = {"job": 0}
    monkeypatch.setattr(turn_module, "start_work", lambda *a, **k: called.__setitem__("job", called["job"] + 1))
    value = web["client"].post("/api/turn", json={"message": "帮我截取一下桌面截图"})
    assert value.status_code == 200, value.data
    body = value.get_json()
    assert body["status"] == "done" and body["cua_disabled"] is True
    assert body["job_id"] == "" and called["job"] == 0
    conv = _conversation(web["ws"])
    assert "电脑操作能力当前未开启" in conv["messages"][-1]["text"]


def test_turn_cua_requires_approval_runs_bridge_and_feeds_screenshot_to_model(web, monkeypatch):
    from partner.web import chat_loop

    provider = ScriptedProvider()
    monkeypatch.setattr(chat_loop, "build_provider", lambda *a, **k: provider)
    with _live(web["app"]) as url:
        bridge, bridge_thread, backend = _start_bridge(url, web["ws"], web["client"])
        response = web["client"].post("/api/turn", json={"message": "帮我截取一下桌面截图"})
        assert response.status_code == 200, response.data
        body = response.get_json()
        assert body["route"] == "computer_use" and body["job_id"] == ""
        pending = _wait(lambda: (web["client"].get("/api/cua/approvals").get_json().get("approvals") or []))
        action = pending[0]
        assert action["app"] == "fake" and action["status"] == "pending_approval"
        # Before approval the bridge must not execute anything.
        time.sleep(0.25)
        assert backend.executed == []
        approved = web["client"].post(
            f"/api/cua/approvals/{action['action_id']}",
            json={"allow": True, "reason": "night test approval"})
        assert approved.status_code == 200
        bridge_thread.join(8)
        assert not bridge_thread.is_alive() and len(backend.executed) == 1
        done = _wait(lambda: next((m for m in _conversation(web["ws"])["messages"]
                                   if m.get("role") == "assistant" and m.get("status") == "done"), None))
        assert "fake 后端的测试画面" in done["text"]
        # The screenshot was fed back as image_url content before the final answer.
        assert len(provider.calls) >= 2
        second = provider.calls[1]
        image_blocks = [block for msg in second if isinstance(msg.get("content"), list)
                        for block in msg["content"] if isinstance(block, dict)
                        and block.get("type") == "image_url"]
        assert image_blocks and image_blocks[0]["image_url"]["url"].startswith("data:image/")
        # D11: audit fingerprint uses the configured value consistently.
        audit = [json.loads(line) for line in
                 (web["ws"] / "state/cua/audit.jsonl").read_text(encoding="utf-8").splitlines()
                 if line.strip()]
        action_rows = [row for row in audit if row.get("action_id") == action["action_id"]]
        assert action_rows and all(row["model_fingerprint"] == "chat-cua-fp" for row in action_rows)
        assert (web["ws"] / "state/cua/artifacts" / f"{action['action_id']}.png").is_file()
        # No worker Job was created for the CUA chat turn.
        jobs = web["ws"] / "state/application/jobs"
        assert not list(jobs.glob("job_*.json")) if jobs.is_dir() else True


def test_turn_cua_denial_fails_closed_and_no_action_executes(web, monkeypatch):
    from partner.web import chat_loop

    provider = ScriptedProvider()
    monkeypatch.setattr(chat_loop, "build_provider", lambda *a, **k: provider)
    with _live(web["app"]) as url:
        bridge, bridge_thread, backend = _start_bridge(url, web["ws"], web["client"])
        web["client"].post("/api/turn", json={"message": "帮我点击桌面上的确定按钮"})
        pending = _wait(lambda: (web["client"].get("/api/cua/approvals").get_json().get("approvals") or []))
        action_id = pending[0]["action_id"]
        denied = web["client"].post(f"/api/cua/approvals/{action_id}",
                                    json={"allow": False, "reason": "not now"})
        assert denied.status_code == 200
        done = _wait(lambda: next((m for m in _conversation(web["ws"])["messages"]
                                   if m.get("role") == "assistant" and m.get("status") == "done"), None))
        assert "拒绝" in done["text"]
        time.sleep(0.25)
        assert backend.executed == []
        final = web["client"].get(f"/api/cua/actions/{action_id}").get_json()["action"]
        assert final["status"] == "denied"
    bridge_thread.join(3)


def test_turn_cua_approval_timeout_fails_closed(web, monkeypatch):
    from partner.web import chat_loop

    _enable(web["ws"], approval_timeout_seconds=0.3)
    provider = ScriptedProvider()
    monkeypatch.setattr(chat_loop, "build_provider", lambda *a, **k: provider)
    with _live(web["app"]) as url:
        bridge, bridge_thread, backend = _start_bridge(url, web["ws"], web["client"])
        web["client"].post("/api/turn", json={"message": "帮我截取一下桌面截图"})
        pending = _wait(lambda: (web["client"].get("/api/cua/approvals").get_json().get("approvals") or []))
        action_id = pending[0]["action_id"]
        expired = _wait(lambda: (web["client"].get(f"/api/cua/actions/{action_id}").get_json()["action"]
                                 if web["client"].get(f"/api/cua/actions/{action_id}").get_json()["action"]["status"] == "expired" else None))
        assert expired["status"] == "expired"
        done = _wait(lambda: next((m for m in _conversation(web["ws"])["messages"]
                                   if m.get("role") == "assistant" and m.get("status") == "done"), None))
        assert "拒绝" in done["text"] or "超时" in done["text"]
        assert backend.executed == []
    bridge_thread.join(3)


def test_turn_self_change_is_guarded_and_handed_to_observer(web, monkeypatch):
    import partner.evolution.feedback_observer as observer

    calls = []
    monkeypatch.setattr(observer, "tick", lambda *a, **k: calls.append(k))
    monkeypatch.setattr(turn_module, "start_work", lambda *a, **k: (_ for _ in ()).throw(AssertionError("job must not start")))
    value = web["client"].post("/api/turn", json={
        "message": "请对 Partner 自身做一次自进化，优化工作台气泡呈现。"})
    assert value.status_code == 200, value.data
    body = value.get_json()
    assert body["status"] == "done" and body["route"] == "self_evolution_guard"
    assert body["job_id"] == ""
    assert calls, "feedback_observer.tick must receive the request"
    conv = _conversation(web["ws"])
    assert "不会直接修改生产代码" in conv["messages"][-1]["text"]
    assert not (web["ws"] / "state/application/jobs").exists() or not list(
        (web["ws"] / "state/application/jobs").glob("job_*.json"))
