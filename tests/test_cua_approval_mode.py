"""CUA approval mode (manual/auto) + excel/open server-side guards.

2026-12-17: /api/turn gains cua_approval_mode; auto approves immediately with
decided_by="auto" while still writing audit; manual keeps the web dock flow.
2026-12-17 (later): auto writes the row already approved in the same locked
write (no pending flash for the dock); manual approvals never auto-expire or
auto-close (expires_at == 0 means "wait for the user").
Excel support server-side: allowed action "open" and validated params.path.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from partner.cua import approval as cua_approval
from partner.cua.config import DEFAULT_ALLOWED_ACTIONS, validate_action
from partner.cua.errors import CuaError
from partner.cua.service import get_cua_service


def _cua_workspace(tmp_path: Path, *, apps: list[str] | None = None) -> Path:
    ws = tmp_path / "ws"
    (ws / "config").mkdir(parents=True)
    (ws / "config/cua.json").write_text(json.dumps({
        "enabled": True,
        "allowed_apps": apps or ["notepad", "desktop", "excel", "local"],
        "allowed_actions": list(DEFAULT_ALLOWED_ACTIONS),
        "approval_timeout_seconds": 30,
        "action_timeout_seconds": 10,
    }), encoding="utf-8")
    return ws


def _fake_call(app: str, action: str, params: dict | None = None, call_id: str = "call-1"):
    return SimpleNamespace(
        name="computer_use",
        arguments={"app": app, "action": action, "params": params or {}},
        call_id=call_id,
        turn_id="turn-1",
    )


def test_default_actions_include_open_and_validate_open_path():
    assert "open" in DEFAULT_ALLOWED_ACTIONS
    config = {"enabled": True, "allowed_apps": ["excel"], "allowed_actions": list(DEFAULT_ALLOWED_ACTIONS)}
    validate_action(config, "excel", "open", {"path": "C:/Users/demo/Desktop/a.xlsx"})
    validate_action(config, "excel", "open", {})                 # path optional
    validate_action(config, "excel", "open", {"path": None})     # optional None
    with pytest.raises(CuaError) as exc:
        validate_action(config, "excel", "open", {"path": ["not", "a", "string"]})
    assert exc.value.code == "invalid_params"
    with pytest.raises(CuaError) as exc:
        validate_action({"enabled": True, "allowed_apps": ["desktop"], "allowed_actions": list(DEFAULT_ALLOWED_ACTIONS)},
                        "excel", "open", {"path": "x.xlsx"})
    assert exc.value.code == "app_not_allowed"


def test_auto_mode_immediately_approves_with_decided_by_auto_and_audit(tmp_path):
    ws = _cua_workspace(tmp_path)
    service = get_cua_service(ws)
    provider = cua_approval.CuaApprovalProvider(ws, approval_mode="auto", default_session_id="cua:msg_1")
    started = time.monotonic()
    approved = asyncio.run(provider.request(_fake_call("notepad", "screenshot")))
    elapsed = time.monotonic() - started
    assert approved is True
    assert elapsed < 2.0, "auto mode must not wait for a human"
    actions = service.list_actions(session_id="cua:msg_1")
    assert len(actions) == 1
    action = actions[0]
    assert action["status"] == "approved"
    assert action["decision"] == "approved"
    assert action["decided_by"] == "auto"
    assert action["reason"] == "自动审批模式"
    events = service.events(limit=50)
    approved_events = [e for e in events if e.get("event") == "approved" and e.get("action_id") == action["action_id"]]
    assert approved_events and approved_events[-1].get("decided_by") == "auto"
    # Auto mode must never expose a pending_approval state to the web dock.
    assert service.list_approvals(session_id="cua:msg_1") == []
    requested_events = [e for e in events
                        if e.get("event") == "requested" and e.get("action_id") == action["action_id"]]
    assert requested_events and requested_events[-1].get("status") == "approved"


def test_manual_mode_stays_pending_until_web_approval(tmp_path):
    ws = _cua_workspace(tmp_path)
    service = get_cua_service(ws)
    provider = cua_approval.CuaApprovalProvider(ws, approval_mode="manual", default_session_id="cua:msg_2")
    result: dict = {}

    def run() -> None:
        result["ok"] = asyncio.run(provider.request(_fake_call("desktop", "screenshot")))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    pending = []
    while time.monotonic() < deadline:
        pending = [a for a in service.list_actions(session_id="cua:msg_2")
                   if a.get("status") == "pending_approval"]
        if pending:
            break
        time.sleep(0.02)
    assert pending, "manual mode must leave the action pending for the web dock"
    assert pending[0]["decided_by"] == ""
    # Manual approval never auto-expires / auto-closes (sentinel expires_at == 0).
    assert pending[0]["expires_at"] == 0
    # Not auto-approved while waiting.
    time.sleep(0.15)
    assert any(a["status"] == "pending_approval" for a in service.list_actions(session_id="cua:msg_2"))
    service.approve(pending[0]["action_id"], True, decided_by="web", reason="网页手动批准")
    thread.join(timeout=5)
    assert result.get("ok") is True
    final = service.get_action(pending[0]["action_id"])
    assert final["decision"] == "approved" and final["decided_by"] == "web"
    assert final["reason"] == "网页手动批准"


def test_manual_approval_never_auto_expires_past_configured_timeout(tmp_path):
    ws = _cua_workspace(tmp_path)
    path = ws / "config/cua.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["approval_timeout_seconds"] = 0.2
    path.write_text(json.dumps(config), encoding="utf-8")
    service = get_cua_service(ws)
    provider = cua_approval.CuaApprovalProvider(ws, approval_mode="manual", default_session_id="cua:msg_exp")
    result: dict = {}
    thread = threading.Thread(target=lambda: result.setdefault(
        "ok", asyncio.run(provider.request(_fake_call("desktop", "screenshot")))), daemon=True)
    thread.start()
    pending = []
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        pending = [a for a in service.list_actions(session_id="cua:msg_exp")
                   if a.get("status") == "pending_approval"]
        if pending:
            break
        time.sleep(0.02)
    assert pending
    # Sleep well past the configured approval_timeout_seconds: the card must
    # still be waiting (no auto-close), and a late user decision still applies.
    time.sleep(0.6)
    still = service.get_action(pending[0]["action_id"])
    assert still["status"] == "pending_approval" and still["decision"] == "pending"
    service.approve(pending[0]["action_id"], True, decided_by="web", reason="网页手动批准")
    thread.join(timeout=5)
    assert result.get("ok") is True


def test_manual_mode_denial_returns_false(tmp_path):
    ws = _cua_workspace(tmp_path)
    service = get_cua_service(ws)
    provider = cua_approval.CuaApprovalProvider(ws, approval_mode="manual", default_session_id="cua:msg_3")
    result: dict = {}
    thread = threading.Thread(target=lambda: result.setdefault(
        "ok", asyncio.run(provider.request(_fake_call("desktop", "screenshot")))), daemon=True)
    thread.start()
    pending = []
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        pending = [a for a in service.list_actions(session_id="cua:msg_3")
                   if a.get("status") == "pending_approval"]
        if pending:
            break
        time.sleep(0.02)
    assert pending
    service.approve(pending[0]["action_id"], False, decided_by="web", reason="网页手动拒绝")
    thread.join(timeout=5)
    assert result.get("ok") is False
    final = service.get_action(pending[0]["action_id"])
    assert final["decision"] == "denied" and final["decided_by"] == "web"
    assert final["reason"] == "网页手动拒绝"


def test_wrap_approval_provider_passes_mode(tmp_path):
    ws = _cua_workspace(tmp_path)
    auto = cua_approval.wrap_approval_provider(ws, None, approval_mode="auto")
    manual = cua_approval.wrap_approval_provider(ws, None)
    assert isinstance(auto, cua_approval.CuaApprovalProvider) and auto.approval_mode == "auto"
    assert isinstance(manual, cua_approval.CuaApprovalProvider) and manual.approval_mode == "manual"
    weird = cua_approval.wrap_approval_provider(ws, None, approval_mode="whatever")
    assert weird.approval_mode == "manual"


def _start_work_ws(tmp_path: Path):
    from partner.web import chat as chat_store
    from partner.web import turn

    ws = tmp_path / "ws"
    (ws / "config").mkdir(parents=True)
    exchange = chat_store.append_exchange(
        workspace=ws, conversation_id="", user_text="帮我截图",
        assistant_text="", assistant_status="running",
        assistant_extra={"kind": "work", "job_id": "", "steps": [], "artifacts": [],
                         "elapsed_seconds": None,
                         "progress": {"status": "queued", "current_event_id": "",
                                      "completed_events": 0}},
    )
    return ws, turn, exchange["conversation_id"], exchange["message_id"]


def test_start_work_stores_cua_approval_mode_in_contract(tmp_path, monkeypatch):
    ws, turn, conversation_id, message_id = _start_work_ws(tmp_path)
    captured: list[dict] = []

    class _Result:
        job_id = "job_mode_test"

    def _fake_submit(**kwargs):
        captured.append(kwargs)
        return _Result()

    monkeypatch.setattr("partner.application.orchestrator.orchestrate_submit", _fake_submit)
    monkeypatch.setattr(turn, "_start_monitor", lambda *a: None)

    turn.start_work(ws, conversation_id, message_id, "帮我把 Excel 打开截张图")
    assert captured[-1]["intent_contract"]["cua_approval_mode"] == "manual"
    turn.start_work(ws, conversation_id, message_id, "帮我把 Excel 打开截张图", cua_approval_mode="auto")
    assert captured[-1]["intent_contract"]["cua_approval_mode"] == "auto"
    turn.start_work(ws, conversation_id, message_id, "帮我把 Excel 打开截张图", cua_approval_mode="AUTO")
    assert captured[-1]["intent_contract"]["cua_approval_mode"] == "auto"
    with pytest.raises(ValueError):
        turn.start_work(ws, conversation_id, message_id, "x", cua_approval_mode="bogus")


@pytest.fixture()
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_WEB_LOCAL_AUTOLOGIN", "1")
    monkeypatch.setenv("PARTNER_WORKSPACE", str(tmp_path))
    from partner.web.app import create_app

    app = create_app(workspace_root=str(tmp_path))
    app.config["TESTING"] = True
    client = app.test_client()
    session = client.get("/api/session")
    assert session.status_code == 200
    client.environ_base["HTTP_X_CSRF"] = session.get_json()["csrf_token"]
    return SimpleNamespace(app=app, client=client, workspace=tmp_path)


def test_api_turn_cua_approval_mode_pass_through_and_validation(web, monkeypatch):
    captured: dict = {}

    def fake_start_work(workspace, conversation_id, message_id, text, model="", provider="",
                        attachments=None, entry_route="", cua_approval_mode="manual"):
        captured.update({"cua_approval_mode": cua_approval_mode, "text": text})
        return "job_turn_mode"

    monkeypatch.setattr("partner.web.turn.start_work", fake_start_work)
    monkeypatch.setattr("partner.web.turn.path_for_model", lambda ws, model: "fake-provider")
    monkeypatch.setattr("partner.web.turn.model_catalog", lambda ws: {"default": "fake", "models": ["fake"]})

    r = web.client.post("/api/turn", json={"message": "帮我把 Excel 打开截张图", "model": "fake"})
    assert r.status_code == 200, r.data
    assert captured["cua_approval_mode"] == "manual"
    r = web.client.post("/api/turn", json={"message": "帮我把 Excel 打开截张图", "model": "fake",
                                           "cua_approval_mode": "auto"})
    assert r.status_code == 200, r.data
    assert captured["cua_approval_mode"] == "auto"
    r = web.client.post("/api/turn", json={"message": "x", "model": "fake", "cua_approval_mode": "bogus"})
    assert r.status_code == 400
    assert "cua_approval_mode" in r.get_json().get("error", "")
