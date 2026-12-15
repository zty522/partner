"""CUA bridge liveness must not be fooled by a stale active_polls counter."""
from __future__ import annotations

import json
import time
from pathlib import Path

from partner.cua.service import CuaService


def _ws(tmp_path: Path) -> Path:
    cfg = tmp_path / "config"
    cfg.mkdir(parents=True)
    (cfg / "cua.json").write_text(json.dumps({
        "enabled": True, "allowed_apps": ["fake", "desktop"],
        "allowed_actions": ["screenshot"],
        "bridge_heartbeat_timeout_seconds": 10,
        "pairing_ttl_seconds": 300,
    }), encoding="utf-8")
    return tmp_path


def _write_bridge(ws: Path, *, age: float, active_polls: int) -> None:
    state = {
        "schema_version": 1, "pairing_tokens": {}, "actions": {},
        "bridge": {"bridge_id": "bridge_old", "token_hash": "x", "apps": ["fake"],
                   "platform": "win32", "last_seen": time.time() - age,
                   "active_polls": active_polls, "registered_at": time.time() - age},
    }
    (ws / "state/cua").mkdir(parents=True, exist_ok=True)
    (ws / "state/cua/state.json").write_text(json.dumps(state), encoding="utf-8")


def test_stale_active_polls_does_not_keep_dead_bridge_connected(tmp_path):
    ws = _ws(tmp_path)
    _write_bridge(ws, age=100, active_polls=2)
    svc = CuaService(ws)
    assert svc.status()["bridge"]["connected"] is False
    _write_bridge(ws, age=1, active_polls=0)
    assert svc.status()["bridge"]["connected"] is True
    # fresh heartbeat is alive even if a poll counter is in flight
    _write_bridge(ws, age=1, active_polls=7)
    assert svc.status()["bridge"]["connected"] is True


def test_new_bridge_registration_resets_stale_active_polls(tmp_path):
    ws = _ws(tmp_path)
    _write_bridge(ws, age=100, active_polls=2)
    svc = CuaService(ws)
    token = svc.create_pairing_token(created_by="test")["pairing_token"]
    svc.register_bridge(token, {"apps": ["fake"], "platform": "win32"})
    bridge = svc._state["bridge"]
    assert bridge["active_polls"] == 0
    assert svc.status()["bridge"]["connected"] is True
