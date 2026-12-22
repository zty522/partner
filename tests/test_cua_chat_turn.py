"""Unified entry: CUA is a real computer_use flow under one Job (U1/U3)."""
from __future__ import annotations

import copy
import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from werkzeug.serving import make_server

from partner.cua.service import reset_cua_services
from partner.events import entry as entry_events
from partner.llm.seam import LLMResponse, ToolCallRequest
from partner.web import turn as turn_module


class ScriptedProvider:
    """Deterministic provider: one computer_use call, then a final answer."""

    name = "scripted"
    model = "scripted-vision"

    def __init__(self, *, final_text="截图里显示的是 fake 后端的测试画面。",
                 deny_text="用户拒绝了这次电脑操作，我没有执行。"):
        self.final_text = final_text
        self.deny_text = deny_text
        self.calls: list[list[dict]] = []
        self._n = 0

    async def chat(self, messages, **kwargs):
        self.calls.append(copy.deepcopy(list(messages)))
        self._n += 1
        if self._n == 1:
            return LLMResponse(content="", tool_calls=[ToolCallRequest(
                call_id="call_cua_1", name="computer_use",
                arguments={"app": "fake", "action": "screenshot", "params": {},
                           "session_id": "model-tried-to-override"})],
                model=self.model, provider=self.name)
        has_error = any(
            isinstance(m, dict) and m.get("role") == "tool" and "ERR_" in str(m.get("content") or "")
            for m in messages)
        return LLMResponse(content=(self.deny_text if has_error else self.final_text),
                           model=self.model, provider=self.name)


def _enable(ws: Path, **overrides):
    (ws / "config").mkdir(parents=True, exist_ok=True)
    config = {
        "enabled": True, "allowed_apps": ["fake"],
        # Scripted providers below answer with native computer_use tool calls
        # and this file verifies the unified entry over the legacy AgentLoop
        # (the planner has its own e2e tests).  Pin the engine explicitly.
        "engine": "tool",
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
    csrf = client.get("/api/session").get_json()["csrf_token"]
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


def _job(ws: Path, job_id: str):
    path = ws / "state/application/jobs" / f"{job_id}.json"
    assert path.is_file(), f"job projection missing: {path}"
    return json.loads(path.read_text(encoding="utf-8"))


def _ctx(ws: Path, job_id: str):
    return SimpleNamespace(workspace=str(ws), job_id=job_id, instance_id="01")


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


def test_turn_cua_routes_to_job_and_computer_use_flow(web):
    response = web["client"].post("/api/turn", json={"message": "帮我截取一下桌面截图"})
    assert response.status_code == 200, response.data
    body = response.get_json()
    assert body["status"] == "queued" and body["job_id"]
    assert body["route"] == "computer_use"
    job = _job(web["ws"], body["job_id"])
    assert job["flow_type"] == "computer_use"
    assert job["flow_id"]
    conv = _conversation(web["ws"])
    assistant = conv["messages"][-1]
    assert assistant["status"] == "running"
    assert assistant["extra"]["kind"] == "chat"
    assert assistant["extra"]["flow_type"] == "computer_use"


def test_turn_cua_closed_flow_is_deterministic(web):
    _enable(web["ws"], enabled=False)
    body = web["client"].post("/api/turn", json={"message": "帮我截取一下桌面截图"}).get_json()
    job = _job(web["ws"], body["job_id"])
    assert job["flow_type"] == "computer_use"
    contract = job["intent_contract"]
    ctx = _ctx(web["ws"], body["job_id"])
    prepared = entry_events.cua_prepare(ctx, {"intent_contract": contract})
    assert prepared["enabled"] is False
    run = entry_events.cua_run(ctx, {"intent_contract": contract, "request": job["request"],
                                     "flow_outputs": {"understand": prepared}})
    assert run["ok"] is True and run["disabled"] is True
    assert run["actions"] == [] and "电脑操作能力当前未开启" in run["answer"]
    verify = entry_events.cua_verify(ctx, {"flow_outputs": {"computer_use": run}})
    assert verify["ok"] is True and verify["disabled"] is True
    compose = entry_events.cua_compose(ctx, {"flow_outputs": {"computer_use": run}})
    assert "电脑操作能力当前未开启" in compose["message"]
    assert not (web["ws"] / "state/cua/audit.jsonl").exists()


def _run_cua(web, provider):
    body = web["client"].post("/api/turn", json={"message": "帮我截取一下桌面截图"}).get_json()
    job = _job(web["ws"], body["job_id"])
    contract = job["intent_contract"]
    ctx = _ctx(web["ws"], body["job_id"])
    prepared = entry_events.cua_prepare(ctx, {"intent_contract": contract})
    out: dict = {}
    thread = threading.Thread(target=lambda: out.update(entry_events.cua_run(
        ctx, {"intent_contract": contract, "request": job["request"],
              "flow_outputs": {"understand": prepared}})), daemon=True)
    thread.start()
    return body, job, contract, ctx, prepared, thread, out


def test_cua_flow_approval_bridge_and_screenshot(web, monkeypatch):
    from partner.cua import chat_runner

    provider = ScriptedProvider()
    monkeypatch.setattr(chat_runner, "build_provider", lambda *a, **k: provider)
    with _live(web["app"]) as url:
        bridge, bridge_thread, backend = _start_bridge(url, web["ws"], web["client"])
        body, job, contract, ctx, prepared, thread, out = _run_cua(web, provider)
        pending = _wait(lambda: (web["client"].get("/api/cua/approvals").get_json().get("approvals") or []))
        action = pending[0]
        # Per-bubble label wins over the model-supplied session_id.
        assert action["session_id"] == f"cua:{body['message_id']}"
        assert action["app"] == "fake" and action["status"] == "pending_approval"
        time.sleep(0.2)
        assert backend.executed == []
        approved = web["client"].post(f"/api/cua/approvals/{action['action_id']}",
                                      json={"allow": True, "reason": "unified flow approval"})
        assert approved.status_code == 200
        bridge_thread.join(8)
        thread.join(8)
        assert not thread.is_alive()
        assert len(backend.executed) == 1
        run = out
        assert run["ok"] is True and "fake 后端的测试画面" in run["answer"]
        assert [row["action_id"] for row in run["actions"]] == [action["action_id"]]
        assert len(provider.calls) >= 2
        second = provider.calls[1]
        image_blocks = [block for msg in second if isinstance(msg.get("content"), list)
                        for block in msg["content"] if isinstance(block, dict)
                        and block.get("type") == "image_url"]
        assert image_blocks and image_blocks[0]["image_url"]["url"].startswith("data:image/")
        audit = [json.loads(line) for line in
                 (web["ws"] / "state/cua/audit.jsonl").read_text(encoding="utf-8").splitlines()
                 if line.strip()]
        action_rows = [row for row in audit if row.get("action_id") == action["action_id"]]
        assert action_rows and all(row["model_fingerprint"] == "chat-cua-fp" for row in action_rows)
        assert (web["ws"] / "state/cua/artifacts" / f"{action['action_id']}.png").is_file()
        # Each CUA action is projected as a step with kind=cua by the web layer
        # (finalize_work_message calls this helper from the cua metadata).
        turn_module._append_cua_action_steps(web["ws"], body["conversation_id"],
                                             body["message_id"], run["cua"])
        conv = _conversation(web["ws"])
        msg = next(m for m in conv["messages"] if m.get("message_id") == body["message_id"])
        cua_steps = [step for step in (msg["extra"].get("steps") or []) if step.get("kind") == "cua"]
        assert cua_steps and cua_steps[0]["event_id"] == f"cua:{action['action_id']}"
        assert msg["extra"]["flow_type"] == "computer_use"
    bridge_thread.join(3)


def test_cua_flow_denial_fails_closed(web, monkeypatch):
    from partner.cua import chat_runner

    provider = ScriptedProvider()
    monkeypatch.setattr(chat_runner, "build_provider", lambda *a, **k: provider)
    with _live(web["app"]) as url:
        bridge, bridge_thread, backend = _start_bridge(url, web["ws"], web["client"])
        body, job, contract, ctx, prepared, thread, out = _run_cua(web, provider)
        pending = _wait(lambda: (web["client"].get("/api/cua/approvals").get_json().get("approvals") or []))
        action_id = pending[0]["action_id"]
        denied = web["client"].post(f"/api/cua/approvals/{action_id}",
                                    json={"allow": False, "reason": "not now"})
        assert denied.status_code == 200
        thread.join(8)
        # The denial is a measured CUA outcome: no bridge execution; the model
        # answers honestly (the run may still complete with that honest answer).
        assert "拒绝" in out["answer"]
        time.sleep(0.2)
        assert backend.executed == []
        final = web["client"].get(f"/api/cua/actions/{action_id}").get_json()["action"]
        assert final["status"] == "denied"
    bridge_thread.join(3)


def test_turn_self_change_is_unified_flow_and_hands_to_observer(web, monkeypatch):
    import partner.evolution.feedback_observer as observer

    calls = []
    monkeypatch.setattr(observer, "tick", lambda *a, **k: calls.append(k))
    value = web["client"].post("/api/turn", json={
        "message": "请对 Partner 自身做一次自进化，优化工作台气泡呈现。"})
    assert value.status_code == 200, value.data
    body = value.get_json()
    assert body["status"] == "queued" and body["job_id"]
    assert body["route"] == "self_evolution_guard"
    assert calls, "feedback_observer.tick must receive the request"
    job = _job(web["ws"], body["job_id"])
    assert job["flow_type"] == "direct_answer"
    assert job["route"] == "self_evolution_guard"
    contract = job["intent_contract"]
    assert contract["entry_flow"] == "direct_answer"
    assert "不会直接修改生产代码" in contract["entry_reply"]
    # The deterministic notice is reused by the direct flow (0 extra model calls).
    answer = entry_events.entry_reply(_ctx(web["ws"], body["job_id"]),
                                      {"intent_contract": contract})
    assert "不会直接修改生产代码" in answer["answer"]
    conv = _conversation(web["ws"])
    assert conv["messages"][-1]["status"] == "running"
