from __future__ import annotations

import json

from partner.cua.config import cua_planner_model, load_config


def test_planner_model_defaults_to_follow_chat(tmp_path, monkeypatch):
    monkeypatch.delenv("PARTNER_CUA_PLANNER_MODEL", raising=False)
    assert cua_planner_model(tmp_path) == ""
    assert load_config(tmp_path)["planner_model"] == ""


def test_planner_model_precedence_and_bound(tmp_path, monkeypatch):
    path = tmp_path / "config" / "cua.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"planner_model": "config-model"}), encoding="utf-8")
    monkeypatch.setenv("PARTNER_CUA_PLANNER_MODEL", "env-model")
    assert cua_planner_model(tmp_path) == "env-model"
    assert cua_planner_model(tmp_path, raw="explicit-model") == "explicit-model"
    assert len(cua_planner_model(tmp_path, raw="x" * 500)) == 200


def test_blank_explicit_planner_model_follows_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PARTNER_CUA_PLANNER_MODEL", "env-model")
    assert cua_planner_model(tmp_path, raw="   ") == "env-model"
