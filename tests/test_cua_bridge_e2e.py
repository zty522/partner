"""Real HTTP CUA chain: pairing -> per-action approval -> bridge -> audit."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from PIL import Image
from werkzeug.serving import make_server

from partner.cua.approval import CuaApprovalProvider
from partner.cua.registration import register_cua_tool
from partner.cua.service import get_cua_service, reset_cua_services
from partner.evolution.ledger import read_events, verify_chain
from partner.session import SessionLog
from partner.tools import ToolCall, ToolPipeline, ToolRegistry, register_builtin_tools
from partner.tools.hooks import PathGuard, ReadOnlyGuard
from partner.web.app import create_app
from scripts.cua_bridge import BridgeClient, FakeBackend


def _enable(ws: Path, **overrides):
    (ws / "config").mkdir(parents=True, exist_ok=True)
    config = {
        "enabled": True,
        "allowed_apps": ["fake"],
        "approval_timeout_seconds": 3.0,
        "action_timeout_seconds": 3.0,
        "bridge_heartbeat_timeout_seconds": 1.0,
        "bridge_heartbeat_interval_seconds": 0.05,
        "poll_timeout_seconds": 0.2,
        "pairing_ttl_seconds": 10.0,
    }
    config.update(overrides)
    (ws / "config/cua.json").write_text(json.dumps(config), encoding="utf-8")


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_EVOLUTION_ANCHOR_DIR", str(tmp_path / "anchors"))
    reset_cua_services()
    yield
    reset_cua_services()


def _client(tmp_path: Path, *, enabled=True, **overrides):
    if enabled:
        _enable(tmp_path, **overrides)
    reset_cua_services()
    app = create_app(workspace_root=str(tmp_path))
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["subject"] = {"subject_id": "tester", "display_name": "Tester",
                           "allowed_instances": ["01"]}
        sess["csrf_token"] = "csrf-test"
    return app, client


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


def _pipeline(ws: Path, *, model: str = "test/model"):
    registry = ToolRegistry()
    register_builtin_tools(registry, str(ws))
    assert register_cua_tool(registry, ws)
    session = SessionLog.create(ws, title="cua", model=model)
    pipeline = ToolPipeline(
        registry, session_log=session,
        hooks=[PathGuard(ws), ReadOnlyGuard()],
        approval=CuaApprovalProvider(ws, model_fingerprint=model),
    )
    return pipeline, session


def _call(app="fake", action="type", params=None, *, call_id="call_1", session_id="s1"):
    return ToolCall(
        call_id=call_id, name="computer_use",
        arguments={"app": app, "action": action, "params": params or {},
                   "session_id": session_id},
        turn_id="turn_abcdef",
    )


def _run(pipeline, call):
    box: dict = {}

    def run():
        try:
            box["result"] = pipeline.call_sync(call)
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, box


def _wait_approvals(client, count=1, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        rows = client.get("/api/cua/approvals").json.get("approvals") or []
        if len(rows) >= count:
            return rows
        time.sleep(0.03)
    raise AssertionError("approval did not appear")


def _wait_status(client, action_id, statuses, timeout=4.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = client.get(f"/api/cua/actions/{action_id}").json.get("action") or {}
        if value.get("status") in statuses:
            return value
        time.sleep(0.03)
    raise AssertionError(f"action {action_id} did not reach {statuses}")


def test_disabled_endpoints_and_tool_are_unavailable(tmp_path):
    app, client = _client(tmp_path, enabled=False)
    status = client.get("/api/cua/status")
    assert status.status_code == 200 and status.get_json()["enabled"] is False
    assert client.post("/api/cua/pairing-token", headers={"X-CSRF": "csrf-test"}).status_code == 404
    assert client.post("/api/cua/bridge/register", json={"pairing_token": "x"}).status_code == 404
    assert "computer_use" not in [tool["name"] for tool in client.get("/api/agent/tools").get_json()["tools"]]


def test_enabled_tool_appears_in_existing_registry_and_pipeline(tmp_path):
    app, client = _client(tmp_path)
    names = [tool["name"] for tool in client.get("/api/agent/tools").get_json()["tools"]]
    assert "computer_use" in names
    pipeline, _ = _pipeline(tmp_path)
    assert "computer_use" in [tool["name"] for tool in pipeline.describe()]


def test_pairing_token_is_one_time_and_bridge_auth_is_required(tmp_path):
    app, client = _client(tmp_path)
    token = client.post("/api/cua/pairing-token", headers={"X-CSRF": "csrf-test"}).get_json()["pairing_token"]
    registered = client.post("/api/cua/bridge/register", json={"pairing_token": token, "apps": ["fake"]})
    assert registered.status_code == 201
    bridge_token = registered.get_json()["bridge_token"]
    assert client.post("/api/cua/bridge/register", json={"pairing_token": token}).status_code == 401
    assert client.post("/api/cua/bridge/heartbeat", json={}).status_code == 401
    assert client.post("/api/cua/bridge/heartbeat",
                       headers={"X-CUA-Bridge-Token": "wrong"}).status_code == 401
    hb = client.post("/api/cua/bridge/heartbeat", headers={"X-CUA-Bridge-Token": bridge_token})
    assert hb.status_code == 200 and hb.get_json()["ok"] is True


def test_full_flow_approval_bridge_audit_and_screenshot(tmp_path):
    app, client = _client(tmp_path)
    pipeline, session = _pipeline(tmp_path)
    with _live(app) as url:
        pairing = client.post("/api/cua/pairing-token", headers={"X-CSRF": "csrf-test"}).get_json()["pairing_token"]
        backend = FakeBackend()
        bridge = BridgeClient(url, pairing_token=pairing, apps=["fake"], backend=backend,
                              poll_wait=0.2, heartbeat_interval=0.05)
        bridge.register()
        bridge_token = bridge.bridge_token
        bridge_thread = threading.Thread(target=bridge.run, kwargs={"max_actions": 1}, daemon=True)
        bridge_thread.start()
        call = _call(action="type", params={"text": "hello token=SECRET a@b.com"})
        call = ToolCall(call_id=call.call_id, name="computer_use",
                        arguments={**call.arguments,
                                   "redact_regions": [{"x": 0, "y": 0, "w": 4, "h": 4}]},
                        turn_id=call.turn_id)
        tool_thread, box = _run(pipeline, call)
        pending = _wait_approvals(client, 1)
        action = pending[0]
        action_id = action["action_id"]
        assert action["app"] == "fake" and action["session_id"] == "s1"
        assert action["status"] == "pending_approval"
        assert "SECRET" not in json.dumps(action["params_summary"])
        assert action["model_fingerprint"] == "test/model"
        # app/session filters are real.
        assert [row["action_id"] for row in client.get("/api/cua/approvals?app=fake&session_id=s1").get_json()["approvals"]] == [action_id]
        assert client.get("/api/cua/approvals?app=other").get_json()["approvals"] == []
        # Bridge polling before approval must not execute anything.
        time.sleep(0.25)
        assert backend.executed == []
        # Bridge token alone cannot approve its own action.
        fresh = app.test_client()
        self_approve = fresh.post(
            f"/api/cua/approvals/{action_id}", json={"allow": True},
            headers={"X-CSRF": "csrf-test", "X-CUA-Bridge-Token": bridge_token,
                     "Authorization": f"Bearer {bridge_token}"})
        assert self_approve.status_code in (401, 403)
        assert "SECRET" not in self_approve.get_data(as_text=True)
        still = client.get(f"/api/cua/actions/{action_id}").get_json()["action"]
        assert still["status"] == "pending_approval"
        # Human approval wakes the pipeline; bridge executes exactly one action.
        approved = client.post(f"/api/cua/approvals/{action_id}",
                               json={"allow": True}, headers={"X-CSRF": "csrf-test"})
        assert approved.status_code == 200 and approved.get_json()["status"] == "approved"
        tool_thread.join(8)
        bridge_thread.join(6)
        assert not tool_thread.is_alive(), "tool did not finish"
        assert not bridge_thread.is_alive(), "bridge did not finish"
        result = box["result"]
        assert result.ok is True, result.error
        assert len(backend.executed) == 1
        payload = json.loads(result.content[0]["text"])
        assert payload["ok"] is True and payload["app"] == "fake"
        assert "SECRET" not in payload["result"] and "a@b.com" not in payload["result"]
        assert result.meta["approval"] == "granted"
        cua_meta = result.meta["cua"]
        assert cua_meta["model_fingerprint"] == "test/model"
        assert cua_meta["action_id"] == action_id
        assert cua_meta["screenshot_sha256"]
        # Audit fields on action detail.
        detail = client.get(f"/api/cua/actions/{action_id}").get_json()
        stored = detail["action"]
        for key in ("app", "action", "params_digest", "result", "screenshot_sha256",
                    "model_fingerprint", "elapsed_ms", "status", "decided_by"):
            assert key in stored
        assert stored["status"] == "done"
        assert stored["app"] == "fake" and stored["action"] == "type"
        assert len(stored["params_digest"]) == 64
        assert stored["decided_by"] == "Tester"
        assert "SECRET" not in stored["result"]
        assert isinstance(stored["elapsed_ms"], int)
        events = detail["events"]
        names = [row["event"] for row in events]
        assert "requested" in names and "approved" in names and "completed" in names
        completed = [row for row in events if row["event"] == "completed"][-1]
        assert completed["model_fingerprint"] == "test/model"
        assert completed["screenshot_sha256"] == stored["screenshot_sha256"]
        assert completed["params_digest"] == stored["params_digest"]
        # Screenshot artifact: file hash, record hash, redaction pixels.
        shot = stored["screenshot"]
        artifact = Path(shot["path"])
        raw = artifact.read_bytes()
        assert hashlib.sha256(raw).hexdigest() == shot["sha256"] == stored["screenshot_sha256"]
        assert artifact.is_file()
        image = Image.open(artifact).convert("RGB")
        assert image.getpixel((0, 0)) == (0, 0, 0)
        assert image.getpixel((7, 7)) == (240, 240, 240)
        downloaded = client.get(f"/api/cua/actions/{action_id}/screenshot")
        assert downloaded.status_code == 200 and downloaded.data == raw
        # Ledger chain + external anchor and CUA audit events.
        chain = verify_chain(tmp_path)
        assert chain["ok"] is True, chain
        ledger_rows = read_events(tmp_path, event_type_prefix="cua.")
        assert [row["event_type"] for row in ledger_rows if row["event_type"] == "cua.completed"]
        # Pipeline session log contains one tool/call and one tool/result.
        types = [event["type"] for event in session.events()]
        assert types.count("tool/call") == 1 and types.count("tool/result") == 1
        # Action list filters.
        listed = client.get("/api/cua/actions?app=fake&session_id=s1").get_json()["actions"]
        assert any(row["action_id"] == action_id for row in listed)
        audit_events = client.get(f"/api/cua/events?action_id={action_id}").get_json()["events"]
        assert audit_events and all(row["action_id"] == action_id for row in audit_events)


def test_unauthorized_app_is_denied_before_approval(tmp_path):
    app, client = _client(tmp_path, allowed_apps=["fake"])
    pipeline, _ = _pipeline(tmp_path)
    thread, box = _run(pipeline, _call(app="notepad", action="click", params={"x": 1}))
    thread.join(4)
    assert not thread.is_alive()
    result = box["result"]
    assert result.ok is False
    assert "app_not_allowed" in str(result.error)
    assert client.get("/api/cua/approvals").get_json()["approvals"] == []


def test_deny_approval_prevents_execution(tmp_path):
    app, client = _client(tmp_path)
    pipeline, _ = _pipeline(tmp_path)
    thread, box = _run(pipeline, _call(call_id="call_deny"))
    pending = _wait_approvals(client, 1)
    action_id = pending[0]["action_id"]
    denied = client.post(f"/api/cua/approvals/{action_id}", json={"allow": False},
                         headers={"X-CSRF": "csrf-test"})
    assert denied.status_code == 200 and denied.get_json()["status"] == "denied"
    thread.join(4)
    assert box["result"].ok is False
    stored = client.get(f"/api/cua/actions/{action_id}").get_json()["action"]
    assert stored["status"] == "denied"


def test_approval_timeout_expires_without_execution(tmp_path):
    """State-machine expiry still applies to actions created with a real expiry.

    2026-12-17: the web manual provider deliberately passes
    ``no_approval_expiry=True`` (manual approvals never auto-close), so the
    generic expiry path is exercised via ``CuaService.request_action`` directly.
    """
    app, client = _client(tmp_path, approval_timeout_seconds=0.25)
    service = get_cua_service(tmp_path)
    requested = service.request_action(
        call_id="call_approval_timeout", app="fake", action="type", params={},
        session_id="cua:expiry-test")
    action_id = requested["action_id"]
    assert requested["status"] == "pending_approval"
    assert service.wait_for_approval(action_id) is False
    stored = client.get(f"/api/cua/actions/{action_id}").get_json()["action"]
    assert stored["status"] == "expired" and stored["reason"] == "approval_timeout"
    assert client.post(f"/api/cua/approvals/{action_id}", json={"allow": True},
                       headers={"X-CSRF": "csrf-test"}).status_code == 409


def test_action_timeout_and_late_bridge_result_are_rejected(tmp_path):
    app, client = _client(tmp_path, action_timeout_seconds=0.35,
                          bridge_heartbeat_timeout_seconds=2.0)
    pipeline, _ = _pipeline(tmp_path)
    with _live(app) as url:
        pairing = client.post("/api/cua/pairing-token", headers={"X-CSRF": "csrf-test"}).get_json()["pairing_token"]
        bridge = BridgeClient(url, pairing_token=pairing, apps=["fake"], poll_wait=0.2,
                              heartbeat_interval=0.05)
        bridge.register()
        bridge.heartbeat()
        thread, box = _run(pipeline, _call(call_id="call_timeout"))
        pending = _wait_approvals(client, 1)
        action_id = pending[0]["action_id"]
        client.post(f"/api/cua/approvals/{action_id}", json={"allow": True},
                    headers={"X-CSRF": "csrf-test"})
        thread.join(6)
        result = box["result"]
        assert result.ok is False
        assert "ERR_TOOL_TIMEOUT" in str(result.error)
        stored = client.get(f"/api/cua/actions/{action_id}").get_json()["action"]
        assert stored["status"] == "timed_out"
        late = bridge.post_result(action_id, {"ok": True, "text": "too late"})
        assert late[0] == 409


def test_bridge_disconnect_fails_closed(tmp_path):
    app, client = _client(tmp_path, action_timeout_seconds=3.0,
                          bridge_heartbeat_timeout_seconds=0.25)
    pipeline, _ = _pipeline(tmp_path)
    with _live(app) as url:
        pairing = client.post("/api/cua/pairing-token", headers={"X-CSRF": "csrf-test"}).get_json()["pairing_token"]
        bridge = BridgeClient(url, pairing_token=pairing, apps=["fake"], poll_wait=0.2,
                              heartbeat_interval=0.05)
        bridge.register()
        bridge.heartbeat()
        thread, box = _run(pipeline, _call(call_id="call_disconnect"))
        pending = _wait_approvals(client, 1)
        action_id = pending[0]["action_id"]
        client.post(f"/api/cua/approvals/{action_id}", json={"allow": True},
                    headers={"X-CSRF": "csrf-test"})
        thread.join(6)
        result = box["result"]
        assert result.ok is False
        assert "bridge_disconnected" in str(result.error)
        stored = client.get(f"/api/cua/actions/{action_id}").get_json()["action"]
        assert stored["status"] == "failed" and stored["error"] == "bridge_disconnected"


def test_cancel_running_action_and_late_result(tmp_path):
    app, client = _client(tmp_path, action_timeout_seconds=3.0,
                          bridge_heartbeat_timeout_seconds=2.0)
    pipeline, _ = _pipeline(tmp_path)
    with _live(app) as url:
        pairing = client.post("/api/cua/pairing-token", headers={"X-CSRF": "csrf-test"}).get_json()["pairing_token"]
        bridge = BridgeClient(url, pairing_token=pairing, apps=["fake"], poll_wait=0.2,
                              heartbeat_interval=0.05)
        bridge.register()
        bridge_token = bridge.bridge_token
        bridge.heartbeat()
        thread, box = _run(pipeline, _call(call_id="call_cancel"))
        pending = _wait_approvals(client, 1)
        action_id = pending[0]["action_id"]
        client.post(f"/api/cua/approvals/{action_id}", json={"allow": True},
                    headers={"X-CSRF": "csrf-test"})
        # Wait until the bridge has actually dequeued the action (status running).
        deadline = time.time() + 3
        while time.time() < deadline:
            got = bridge.poll()
            if got:
                break
            time.sleep(0.03)
        else:
            raise AssertionError("bridge did not receive approved action")
        cancelled = client.post(f"/api/cua/actions/{action_id}/cancel", json={"reason": "test cancel"},
                                headers={"X-CSRF": "csrf-test"})
        assert cancelled.status_code == 200 and cancelled.get_json()["status"] == "cancelled"
        thread.join(4)
        assert box["result"].ok is False
        assert "cancelled" in str(box["result"].error)
        late = bridge.post_result(action_id, {"ok": True, "text": "late"})
        assert late[0] == 409
        stored = client.get(f"/api/cua/actions/{action_id}").get_json()["action"]
        assert stored["status"] == "cancelled"


def test_pairing_token_expires_and_cancel_pending_never_executes(tmp_path):
    app, client = _client(tmp_path, pairing_ttl_seconds=0.15, approval_timeout_seconds=3.0)
    pairing = client.post("/api/cua/pairing-token", headers={"X-CSRF": "csrf-test"}).get_json()["pairing_token"]
    time.sleep(0.2)
    expired = client.post("/api/cua/bridge/register", json={"pairing_token": pairing, "apps": ["fake"]})
    assert expired.status_code == 410
    pipeline, _ = _pipeline(tmp_path)
    thread, box = _run(pipeline, _call(call_id="call_cancel_pending"))
    pending = _wait_approvals(client, 1)
    action_id = pending[0]["action_id"]
    cancelled = client.post(f"/api/cua/actions/{action_id}/cancel", json={"reason": "pending cancel"},
                            headers={"X-CSRF": "csrf-test"})
    assert cancelled.status_code == 200 and cancelled.get_json()["status"] == "cancelled"
    thread.join(4)
    assert box["result"].ok is False
    stored = client.get(f"/api/cua/actions/{action_id}").get_json()["action"]
    assert stored["status"] == "cancelled"
    assert client.post(f"/api/cua/approvals/{action_id}", json={"allow": True},
                       headers={"X-CSRF": "csrf-test"}).status_code == 409


def test_web_session_action_is_queued_after_approval_and_bridge_delivers_it(tmp_path):
    """Operator API path: no in-process tool waiter still promotes approved -> queued."""
    app, client = _client(tmp_path)
    with _live(app) as url:
        pairing = client.post("/api/cua/pairing-token", headers={"X-CSRF": "csrf-test"}).get_json()["pairing_token"]
        backend = FakeBackend()
        bridge = BridgeClient(url, pairing_token=pairing, apps=["fake"], backend=backend,
                              poll_wait=0.2, heartbeat_interval=0.05)
        bridge.register()
        bridge_thread = threading.Thread(target=bridge.run, kwargs={"max_actions": 1}, daemon=True)
        bridge_thread.start()
        created = client.post("/api/cua/actions", headers={"X-CSRF": "csrf-test"}, json={
            "app": "fake", "action": "type", "params": {"text": "live token=SECRET"},
            "session_id": "web-session"})
        assert created.status_code == 201, created.get_data(as_text=True)
        action_id = created.get_json()["action_id"]
        time.sleep(0.25)
        assert backend.executed == []
        approved = client.post(f"/api/cua/approvals/{action_id}",
                               json={"allow": True}, headers={"X-CSRF": "csrf-test"})
        assert approved.status_code == 200
        bridge_thread.join(6)
        assert not bridge_thread.is_alive()
        final = client.get(f"/api/cua/actions/{action_id}").get_json()["action"]
        assert final["status"] == "done"
        assert backend.executed == [{"app": "fake", "action": "type",
                                     "params": {"text": "live token=SECRET"}}]
        assert "SECRET" not in json.dumps(final["params_summary"])
