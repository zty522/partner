from __future__ import annotations

import json

import pytest

from partner.cua.config import ENGINE_MODES, cua_engine_mode, load_config
from partner.cua.errors import CuaError
from partner.cua.planner import FreefallPlanner, normalize_mode


def test_background_mode_is_a_resolved_contract_value(tmp_path):
    path = tmp_path / "config" / "cua.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"engine_mode": "background"}), encoding="utf-8")
    assert "background" in ENGINE_MODES
    assert cua_engine_mode(tmp_path) == "background"
    assert load_config(tmp_path)["engine_mode"] == "background"
    assert normalize_mode("accessibility") == "background"


def test_background_planner_fails_closed_without_bridge():
    with pytest.raises(CuaError) as exc:
        FreefallPlanner(object(), object(), object(), mode="background")
    assert exc.value.code == "cua_background_unavailable"
    assert exc.value.status == 501
