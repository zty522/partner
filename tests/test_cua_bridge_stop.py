"""Bridge-authenticated stop/yield report and live viewer tracking (fix14)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest


def _enable(ws):
    (ws / "config").mkdir(parents=True, exist_ok=True)
    (ws / "config/cua.json").write_text(json.dumps({
        "enabled": True,
        "allowed_apps": ["fake", "desktop", "local"],
        "approval_timeout_seconds": 3.0,
        "action_timeout_seconds": 3.0,
        "bridge_heartbeat_timeout_seconds": 2.0,
        "bridge_heartbeat_interval_seconds": 0.05,
        "poll_timeout_seconds": 0.2,
        "pairing_ttl_seconds": 10.0,
    }), encoding="utf-8")


@pytest.fixture()
def live_web(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_EVOLUTION_ANCHOR_DIR", str(tmp_path / "anchors"))
    _enable(tmp_path)
    from partner.cua.service import reset_cua_services
    reset_cua_services()
    from partner.web.app import create_app
    app = create_app(workspace_root=str(tmp_path))
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["subject"] = {"subject_id": "tester", "display_name": "Tester",
                           "allowed_instances": ["01"]}
        sess["csrf_token"] = "csrf-test"
    yield SimpleNamespace(app=app, client=client, workspace=tmp_path)
    reset_cua_services()


def _bridge_headers(client) -> dict:
    token = client.post("/api/cua/pairing-token",
                        headers={"X-CSRF": "csrf-test"}).get_json()["pairing_token"]
    reg = client.post("/api/cua/bridge/register",
                      json={"pairing_token": token, "apps": ["fake"]})
    assert reg.status_code == 201, reg.data
    return {"X-CUA-Bridge-Token": reg.get_json()["bridge_token"]}


def test_bridge_stop_requires_bridge_token(live_web):
    res = live_web.client.post("/api/cua/bridge/stop", json={"kind": "stop"})
    assert res.status_code == 401


def test_bridge_stop_rejects_invalid_kind(live_web):
    headers = _bridge_headers(live_web.client)
    res = live_web.client.post("/api/cua/bridge/stop",
                               json={"kind": "explode"}, headers=headers)
    assert res.status_code == 400


def test_bridge_stop_accepts_stop_and_yield_without_active_actions(live_web):
    headers = _bridge_headers(live_web.client)
    for kind in ("stop", "yield"):
        res = live_web.client.post("/api/cua/bridge/stop",
                                   json={"kind": kind, "reason": "test"}, headers=headers)
        assert res.status_code == 200, res.data
        payload = res.get_json()
        assert payload["ok"] is True
        assert payload["kind"] == kind
        assert payload["cancelled"] == []
        assert "state" in payload


def test_bridge_state_accepts_bridge_token_and_reports_viewers(live_web):
    headers = _bridge_headers(live_web.client)
    res = live_web.client.get("/api/cua/live/state", headers=headers)
    assert res.status_code == 200, res.data
    payload = res.get_json()
    assert payload["viewers"] == 0


def test_job_for_cua_session_resolves_job_and_message_ids(tmp_path):
    from partner.web.cua_live_api import _job_for_cua_session

    assert _job_for_cua_session(tmp_path, "cua:job:job_abc") == "job_abc"
    conv = tmp_path / "conversations"
    conv.mkdir()
    (conv / "conv_0123456789ab.json").write_text(
        '{"messages": [{"message_id": "msg_0123abcd", "extra": {"job_id": "job_xyz"}}]}',
        encoding="utf-8")
    assert _job_for_cua_session(tmp_path, "cua:msg_0123abcd") == "job_xyz"
    assert _job_for_cua_session(tmp_path, "cua:msg_unknown") == ""
    assert _job_for_cua_session(tmp_path, "") == ""
