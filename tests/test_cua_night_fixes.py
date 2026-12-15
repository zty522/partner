"""Night-round CUA fixes: D9 audit trail, D11 fingerprint, cancel, image input."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from PIL import Image

from partner.cua.config import load_config
from partner.cua.fingerprint import model_fingerprint
from partner.cua.image_input import screenshot_content
from partner.cua.service import CuaService
from partner.evolution.ledger import read_events


def _enable(ws: Path):
    (ws / "config").mkdir(parents=True, exist_ok=True)
    (ws / "config/cua.json").write_text(json.dumps({
        "enabled": True, "allowed_apps": ["fake"], "model_fingerprint": "night-config-fp",
        "approval_timeout_seconds": 5.0, "action_timeout_seconds": 5.0,
        "bridge_heartbeat_timeout_seconds": 1.0, "bridge_heartbeat_interval_seconds": 0.05,
        "poll_timeout_seconds": 2.0, "pairing_ttl_seconds": 10.0,
    }), encoding="utf-8")


def test_d9_bridge_replaced_writes_failed_audit_and_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_EVOLUTION_ANCHOR_DIR", str(tmp_path / "anchors"))
    ws = tmp_path / "ws"
    _enable(ws)
    svc = CuaService(ws)
    first = svc.register_bridge(svc.create_pairing_token()["pairing_token"], {"apps": ["fake"]})
    action = svc.request_action(call_id="call_d9", app="fake", action="type",
                                params={"text": "x"}, session_id="s1",
                                model_fingerprint="night-config-fp")
    svc.approve(action["action_id"], True, decided_by="web")
    assert svc.get_action(action["action_id"])["status"] == "approved"
    # A new bridge replaces the old one: approved action must fail and be audited.
    svc.register_bridge(svc.create_pairing_token()["pairing_token"], {"apps": ["fake"]})
    row = svc.get_action(action["action_id"])
    assert row["status"] == "failed" and row["error"] == "bridge_replaced"
    events = [e["event"] for e in svc.events(action_id=action["action_id"])]
    assert events == ["requested", "approved", "failed"]
    ledger_rows = read_events(ws)
    assert any(e.get("event_type") == "cua.failed" and
               e.get("subject_id") == action["action_id"] for e in ledger_rows)
    assert first["bridge_id"] != row["bridge_id"]


def test_d11_fingerprint_prefers_explicit_config_then_model(tmp_path):
    ws = tmp_path / "ws"
    _enable(ws)
    assert model_fingerprint(ws, requested_model="deepseek-flash",
                             actual_model="deepseek-flash") == "night-config-fp"
    cfg = load_config(ws)
    assert model_fingerprint(ws, requested_model="qwen-x", config={**cfg, "model_fingerprint": "unknown"}) == "qwen-x"
    assert model_fingerprint(ws, actual_model="provider-model", config={**cfg, "model_fingerprint": ""}) == "provider-model"
    assert model_fingerprint(ws, config={**cfg, "model_fingerprint": ""}) == "unknown"


def test_pending_cua_action_can_be_cancelled_with_audit(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_EVOLUTION_ANCHOR_DIR", str(tmp_path / "anchors"))
    ws = tmp_path / "ws"
    _enable(ws)
    svc = CuaService(ws)
    action = svc.request_action(call_id="call_cancel", app="fake", action="click",
                                params={"x": 1, "y": 2}, session_id="s1")
    svc.cancel(action["action_id"], actor="web", reason="user cancelled")
    row = svc.get_action(action["action_id"])
    assert row["status"] == "cancelled" and row["reason"] == "user cancelled"
    assert [e["event"] for e in svc.events(action_id=action["action_id"])] == ["requested", "cancelled"]
    import pytest
    with pytest.raises(Exception) as caught:  # cancelled is no longer pending
        svc.approve(action["action_id"], True)
    assert "not_pending" in str(caught.value) or "cancelled" in str(caught.value)


def test_screenshot_content_downscales_and_limits(tmp_path):
    path = tmp_path / "shot.png"
    Image.new("RGB", (2400, 1400), (200, 30, 30)).save(path)
    blocks = screenshot_content({"path": str(path), "sha256": "x"})
    assert blocks and blocks[1]["type"] == "image_url"
    data_url = blocks[1]["image_url"]["url"]
    assert data_url.startswith("data:image/jpeg;base64,")
    import base64
    raw = base64.b64decode(data_url.split(",", 1)[1])
    with Image.open(__import__("io").BytesIO(raw)) as image:
        assert image.width == 1024 and image.height < 1400
    assert screenshot_content({"path": str(tmp_path / "missing.png")}) == []
    assert screenshot_content({"path": str(path)}, max_bytes=10) == []
