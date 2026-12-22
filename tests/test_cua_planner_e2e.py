"""Planner end-to-end over the real HTTP CUA bridge with a scripted LLM.

screenshot -> click -> say/done, each action through per-action approval and
the fake bridge; no Windows needed.
"""
from __future__ import annotations

import copy
import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from partner.cua import chat_runner
from partner.cua import planner as planner_module
from partner.cua.service import reset_cua_services
from partner.llm.seam import LLMResponse
from partner.session.log import SessionLog
from partner.session.projection import chat_bubbles


class ScriptedPlannerLLM:
    """Round 1: screenshot; round 2: click + say; round 3: done."""

    name = "scripted"
    model = "scripted-model"

    def __init__(self):
        self.calls: list = []

    async def chat(self, messages, **kwargs):
        self.calls.append(copy.deepcopy(list(messages)))
        index = len(self.calls)
        if index == 1:
            return LLMResponse(content="screenshot", model=self.model, provider=self.name)
        if index == 2:
            return LLMResponse(content='click 120 240\nsay "看到画面了"',
                               model=self.model, provider=self.name)
        return LLMResponse(content='done "已截图并点击 (120, 240)。"',
                           model=self.model, provider=self.name)


def _enable(ws: Path, **overrides):
    (ws / "config").mkdir(parents=True, exist_ok=True)
    config = {
        "enabled": True,
        # The planner's default action app is "desktop" (the whole screen), so
        # an e2e that emits bare click/type lines must allow it explicitly.
        # Production safety is unchanged: desktop is never implicitly allowed.
        "allowed_apps": ["fake", "desktop"],
        "engine": "freefall",
        "engine_mode": "drive",
        "approval_timeout_seconds": 4.0,
        "action_timeout_seconds": 4.0,
        "bridge_heartbeat_timeout_seconds": 1.0,
        "bridge_heartbeat_interval_seconds": 0.05,
        "poll_timeout_seconds": 0.2,
        "pairing_ttl_seconds": 10.0,
        "model_fingerprint": "planner-e2e-fp",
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


def _wait(fn, timeout=10.0, interval=0.03):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("condition not reached before timeout")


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
    yield {"app": app, "client": client, "ws": tmp_path}
    reset_cua_services()


def _start_bridge(live_url, client, *, actions: int = 2):
    from scripts.cua_bridge import BridgeClient, FakeBackend

    pairing = client.post("/api/cua/pairing-token").get_json()["pairing_token"]
    backend = FakeBackend()
    bridge = BridgeClient(live_url, pairing_token=pairing, apps=["fake", "desktop"],
                          backend=backend, poll_wait=0.15, heartbeat_interval=0.05)
    bridge.register()
    thread = threading.Thread(target=bridge.run, kwargs={"max_actions": actions}, daemon=True)
    thread.start()
    _wait(lambda: (client.get("/api/cua/status").get_json().get("bridge") or None))
    return bridge, thread, backend


def test_planner_turn_through_approval_and_fake_bridge(web, monkeypatch):
    llm = ScriptedPlannerLLM()
    monkeypatch.setattr(chat_runner, "build_provider", lambda *a, **k: llm)
    # The A2 risk classifier runs concurrently; this test isolates the
    # approval/bridge path, so treat every action as "allow".
    monkeypatch.setattr(planner_module, "assess_action", lambda *a, **k: None)

    with _live(web["app"]) as url:
        bridge, bridge_thread, backend = _start_bridge(url, web["client"], actions=2)
        session = SessionLog.create(web["ws"], title="planner-e2e", model="scripted-model")
        out: dict = {}

        def run():
            out["result"] = chat_runner.run_agent_turn(
                session, web["ws"], "fake", "先截图，再点 (120, 240)",
                model="scripted-model", cua=True, cua_session_id="cua:msg_planner",
                approval_mode="manual", engine="freefall", stream=False)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        approved: set[str] = set()
        deadline = time.time() + 20
        while thread.is_alive() and time.time() < deadline:
            rows = (web["client"].get("/api/cua/approvals").get_json() or {}).get("approvals") or []
            for row in rows:
                action_id = row.get("action_id")
                if action_id and action_id not in approved:
                    if not approved:
                        time.sleep(0.15)
                        # Nothing may reach the bridge before the user approves.
                        assert backend.executed == []
                    response = web["client"].post(
                        f"/api/cua/approvals/{action_id}",
                        json={"allow": True, "reason": "planner e2e"})
                    if response.status_code == 200:
                        approved.add(action_id)
            time.sleep(0.03)
        thread.join(10)
        assert not thread.is_alive(), "planner turn did not finish"
        bridge_thread.join(10)

    result = out["result"]
    assert result.status == "done"
    assert result.text == "已截图并点击 (120, 240)。"
    assert len(approved) == 2
    assert [row["action"] for row in backend.executed] == ["screenshot", "click"]
    click = backend.executed[1]
    assert click["params"]["x"] == 120 and click["params"]["y"] == 240
    assert click["app"] == "desktop"

    # The planner's three rounds: the click round saw the screenshot image.
    assert len(llm.calls) == 3
    second = llm.calls[1]
    image_blocks = [
        block for message in second if isinstance(message.get("content"), list)
        for block in message["content"]
        if isinstance(block, dict) and block.get("type") == "image_url"
    ]
    assert image_blocks and image_blocks[0]["image_url"]["url"].startswith("data:image/")
    # The screenshot action was fed back as history/feedback to the next round.
    context = ""
    for message in reversed(second):
        if message.get("role") == "user":
            content = message.get("content")
            context = ("\n".join(str(part.get("text") or "") for part in content
                                 if isinstance(part, dict))
                       if isinstance(content, list) else str(content))
            break
    assert "screenshot" in context

    events = session.events()
    types = [event.get("type") for event in events]
    assert types.count("tool/call") == 2 and types.count("tool/result") == 2
    bubbles = chat_bubbles(events)
    assistant = [b for b in bubbles if b["role"] == "assistant" and b["text"] == result.text]
    assert assistant and assistant[-1]["status"] == "done"

    # Audit + artifact written by the real CUA service.
    audit_path = web["ws"] / "state/cua/audit.jsonl"
    assert audit_path.is_file()
    rows = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()
            if line.strip()]
    action_ids = {row.get("action_id") for row in rows if row.get("action_id")}
    assert len(action_ids) >= 2
    assert any(row.get("model_fingerprint") == "planner-e2e-fp" for row in rows)
    artifacts = list((web["ws"] / "state/cua/artifacts").glob("*.png"))
    assert artifacts

    from partner.cua.chat_runner import projected_answer

    assert projected_answer(session, result) == (result.text, "done")


def test_instant_fast_path_uses_manual_dock_and_fake_bridge(web, monkeypatch):
    """An enabled instant command still waits in the normal approval dock."""
    llm = ScriptedPlannerLLM()
    monkeypatch.setattr(chat_runner, "build_provider", lambda *a, **k: llm)
    monkeypatch.setattr(planner_module, "assess_action", lambda *a, **k: None)
    _enable(web["ws"], instant=True)
    with _live(web["app"]) as url:
        bridge, bridge_thread, backend = _start_bridge(url, web["client"], actions=1)
        session = SessionLog.create(web["ws"], title="instant", model="scripted-model")
        out: dict = {}

        def run():
            out["result"] = chat_runner.run_agent_turn(
                session, web["ws"], "fake", "screenshot", model="scripted-model",
                cua=True, cua_session_id="cua:instant", approval_mode="manual",
                engine="freefall", stream=False)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        approval = _wait(lambda: (web["client"].get("/api/cua/approvals").get_json() or {}).get("approvals"))
        assert backend.executed == []
        action_id = approval[0]["action_id"]
        response = web["client"].post(f"/api/cua/approvals/{action_id}",
                                       json={"allow": True, "reason": "instant test"})
        assert response.status_code == 200
        thread.join(15)
        assert not thread.is_alive()
        bridge_thread.join(10)
    result = out["result"]
    assert result.status == "done"
    assert [row["action"] for row in backend.executed] == ["screenshot"]
    assert llm.calls == []


def test_planner_auto_approval_still_uses_the_service(web, monkeypatch):
    """Auto mode approves through CuaApprovalProvider then the bridge executes."""

    class AutoLLM:
        name = "scripted"
        model = "scripted-model"

        def __init__(self):
            self.calls = 0

        async def chat(self, messages, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(content='screenshot\ndone "ok"',
                                   model=self.model, provider=self.name)
            return LLMResponse(content="", model=self.model, provider=self.name)

    monkeypatch.setattr(chat_runner, "build_provider", lambda *a, **k: AutoLLM())
    monkeypatch.setattr(planner_module, "assess_action", lambda *a, **k: None)
    with _live(web["app"]) as url:
        bridge, bridge_thread, backend = _start_bridge(url, web["client"], actions=1)
        session = SessionLog.create(web["ws"], title="planner-auto", model="scripted-model")
        result = chat_runner.run_agent_turn(
            session, web["ws"], "fake", "截图", model="scripted-model", cua=True,
            cua_session_id="cua:msg_auto", approval_mode="auto", engine="freefall",
            stream=False)
        bridge_thread.join(10)
    assert result.status == "done" and result.text == "ok"
    assert [row["action"] for row in backend.executed] == ["screenshot"]
    # No pending approval dock in auto mode; the action row exists and is audited.
    actions = (web["client"].get("/api/cua/actions").get_json() or {}).get("actions") or []
    assert any(row.get("action") == "screenshot" for row in actions)
    rows = [json.loads(line) for line in
            (web["ws"] / "state/cua/audit.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]
    assert any(row.get("decided_by") == "auto" for row in rows)


def test_risk_confirm_forces_manual_approval_even_in_auto_mode(web, monkeypatch):
    """A risk-gate confirm must reach the web dock despite approval_mode=auto."""

    class ConfirmLLM:
        name = "scripted"
        model = "scripted-model"

        def __init__(self):
            self.calls = 0

        async def chat(self, messages, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(content='type "password=hunter2"',
                                   model=self.model, provider=self.name)
            return LLMResponse(content='done "typed"',
                               model=self.model, provider=self.name)

    monkeypatch.setattr(chat_runner, "build_provider", lambda *a, **k: ConfirmLLM())
    # Do NOT stub assess_action: this test exercises the real risk classifier.
    with _live(web["app"]) as url:
        bridge, bridge_thread, backend = _start_bridge(url, web["client"], actions=1)
        session = SessionLog.create(web["ws"], title="planner-confirm", model="scripted-model")
        out: dict = {}

        def run():
            out["result"] = chat_runner.run_agent_turn(
                session, web["ws"], "fake", "输入密码字段的值", model="scripted-model",
                cua=True, cua_session_id="cua:msg_confirm", approval_mode="auto",
                engine="freefall", stream=False)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        approval = _wait(
            lambda: (web["client"].get("/api/cua/approvals").get_json() or {}).get("approvals"))
        assert backend.executed == [], "auto mode must not execute a risk-confirm action"
        action_id = approval[0]["action_id"]
        response = web["client"].post(
            f"/api/cua/approvals/{action_id}", json={"allow": True, "reason": "confirm ok"})
        assert response.status_code == 200
        thread.join(15)
        assert not thread.is_alive(), "planner turn did not finish"
        bridge_thread.join(10)

    result = out["result"]
    assert result.status == "done" and result.text == "typed"
    assert [row["action"] for row in backend.executed] == ["type"]
    rows = [json.loads(line) for line in
            (web["ws"] / "state/cua/audit.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()]
    decided = [row for row in rows if row.get("action_id") == action_id]
    assert any(row.get("event") == "approved" and row.get("reason") == "confirm ok"
               for row in decided)
    assert not any(row.get("decided_by") == "auto" for row in decided)
