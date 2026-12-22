"""Round2 live CUA console API contract tests."""
from __future__ import annotations

import base64
import json
from types import SimpleNamespace

import pytest


@pytest.fixture()
def live_web(tmp_path, monkeypatch):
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


def test_live_page_and_state_require_session(live_web):
    response = live_web.client.get("/cua-live")
    assert response.status_code == 200
    assert b"cua-live" in response.data or b"CUA" in response.data
    state = live_web.client.get("/api/cua/live/state")
    assert state.status_code == 200
    payload = state.get_json()
    assert {"session_id", "model", "engine", "mode", "status", "actions", "last_frame"} <= set(payload)
    assert payload["status"] == "idle"


def test_live_frame_accepts_synthetic_jpeg_and_keeps_latest_in_memory(live_web):
    jpeg = b"\xff\xd8\xff\xe0synthetic\xff\xd9"
    data = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
    response = live_web.client.post("/api/cua/live/frame", json={"data_url": data, "source": "fake-bridge"})
    assert response.status_code == 200, response.data
    state = live_web.client.get("/api/cua/live/state").get_json()
    assert state["last_frame"]["source"] == "fake-bridge"
    assert state["last_frame"]["data_url"].startswith("data:image/jpeg;base64,")


def test_live_frame_rejects_invalid_and_oversize_payloads(live_web):
    bad = base64.b64encode(b"not-an-image").decode()
    response = live_web.client.post("/api/cua/live/frame", json={"jpeg_base64": bad})
    assert response.status_code == 400
    huge = base64.b64encode(b"\xff\xd8" + b"x" * (2 * 1024 * 1024) + b"\xff\xd9").decode()
    response = live_web.client.post("/api/cua/live/frame", json={"jpeg_base64": huge})
    assert response.status_code == 413


def test_live_cancel_requires_csrf_and_returns_cancelled_list(live_web):
    client = live_web.client
    client.environ_base.pop("HTTP_X_CSRF", None)
    denied = client.post("/api/cua/live/cancel", json={"reason": "test"})
    assert denied.status_code == 403
    session = client.get("/api/session").get_json()
    client.environ_base["HTTP_X_CSRF"] = session["csrf_token"]
    response = client.post("/api/cua/live/cancel", json={"reason": "test cancellation"})
    assert response.status_code == 200
    assert response.get_json()["ok"] is True
    assert isinstance(response.get_json()["cancelled"], list)



def test_bridge_frame_endpoint_rejects_missing_bridge_token(live_web):
    jpeg = base64.b64encode(b"\xff\xd8\xff\xd9").decode()
    response = live_web.client.post("/api/cua/bridge/live/frame", json={"jpeg_base64": jpeg})
    assert response.status_code == 401


def test_sse_state_event_is_valid_json_and_heartbeat_format():
    from partner.web.cua_live_api import _sse
    payload = {"status": "running", "actions": [{"action": "screenshot"}]}
    wire = _sse(payload)
    assert wire.startswith("event: state\ndata: ") and wire.endswith("\n\n")
    body = wire.split("data: ", 1)[1].split("\n", 1)[0]
    assert json.loads(body) == payload
