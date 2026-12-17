"""Per-request auto-allowlist: apps the user explicitly names are allowed.

2026-12-17: the user should not have to hand-edit config/cua.json to operate an
app they named in their message.  Detection is deterministic (partner.cua.allowlist);
named apps are allowed for the turn and persisted into the workspace allowlist.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from partner.cua import approval as cua_approval
from partner.cua.allowlist import APP_ALIASES, AUTO_ALLOWABLE_APPS, merge_apps, requested_apps
from partner.cua.config import DEFAULT_ALLOWED_ACTIONS, add_allowed_apps, load_config, validate_action
from partner.cua.errors import CuaError
from partner.cua.service import get_cua_service
from partner.events import entry


def _cua_workspace(tmp_path: Path, *, apps: list[str] | None = None) -> Path:
    ws = tmp_path / "ws"
    (ws / "config").mkdir(parents=True)
    (ws / "config/cua.json").write_text(json.dumps({
        "enabled": True,
        "allowed_apps": apps if apps is not None else ["notepad", "desktop", "excel", "local"],
        "allowed_actions": list(DEFAULT_ALLOWED_ACTIONS),
        "approval_timeout_seconds": 30,
        "action_timeout_seconds": 10,
    }), encoding="utf-8")
    return ws


def _ctx(workspace: Path, *, job_id: str = "job_auto_1", event_id: str = "evt_auto_1"):
    return SimpleNamespace(workspace=str(workspace), job_id=job_id, event_id=event_id)


def _contract(request: str) -> dict:
    return {
        "original_request": request,
        "web_message_id": "msg_auto_1",
        "web_conversation_id": "conv_auto_1",
        "web_session_id": "sess_auto_1",
        "entry_provider": "fake",
        "entry_model": "fake-model",
        "cua_approval_mode": "manual",
    }


# ---------------------------------------------------------------------------
# pure detection
# ---------------------------------------------------------------------------

def test_requested_apps_detects_named_apps_in_chinese_and_english():
    assert requested_apps("把word打开截张图给我") == ["word"]
    assert requested_apps("帮我把 Excel 打开截张图") == ["excel"]
    assert requested_apps("打开pptx文件看看") == ["powerpoint"]
    assert requested_apps("请用浏览器打开这个网页并截图") == ["edge"]
    assert requested_apps("打开记事本打字") == ["notepad"]
    assert requested_apps("打开计算器") == ["calc"]
    assert requested_apps("帮我打开 word 文档并截图") == ["word"]
    assert requested_apps("open excel and take a screenshot please") == ["excel"]
    assert requested_apps("open the docx file") == ["word"]


def test_requested_apps_is_order_stable_and_deduplicated():
    assert requested_apps("打开excel，再打开word，再看excel") == ["excel", "word"]
    assert requested_apps("帮我截图") == []
    assert requested_apps("") == []
    assert requested_apps("   ") == []


def test_requested_apps_ignores_names_the_user_explicitly_excluded():
    assert requested_apps("打开记事本，不要打开excel") == ["notepad"]
    assert requested_apps("不要打开 word，打开记事本") == ["notepad"]
    assert requested_apps("don't open excel, open notepad") == ["notepad"]


def test_requested_apps_does_not_match_inside_latin_words():
    # "word" inside "password"/"keyword"/"document" is not an app name.
    assert requested_apps("the password is on the keyboard") == []
    assert requested_apps("read the documentation about widgets") == []
    assert requested_apps("this is a long document about words") == []


def test_allowlist_module_is_the_single_source_of_known_apps():
    assert "word" in AUTO_ALLOWABLE_APPS and "excel" in AUTO_ALLOWABLE_APPS
    assert set(APP_ALIASES) == set(AUTO_ALLOWABLE_APPS)
    assert merge_apps(["desktop", "excel"], ["word", "excel"]) == ["desktop", "excel", "word"]


# ---------------------------------------------------------------------------
# config / validation / persistence
# ---------------------------------------------------------------------------

def test_validate_action_accepts_extra_apps_only_when_supplied(tmp_path):
    ws = _cua_workspace(tmp_path)
    config = load_config(ws)
    with pytest.raises(CuaError) as exc:
        validate_action(config, "word", "open", {"path": "C:/Users/demo/a.docx"})
    assert exc.value.code == "app_not_allowed"
    # Per-turn extra apps allow the named app without touching the config.
    validate_action(config, "word", "open", {"path": "C:/Users/demo/a.docx"}, extra_apps=["word"])
    validate_action(config, "word", "screenshot", None, extra_apps=["word"])
    # Extra apps never override allowed_actions.
    with pytest.raises(CuaError) as exc:
        validate_action(config, "word", "frobnicate", None, extra_apps=["word"])
    assert exc.value.code == "action_not_allowed"


def test_add_allowed_apps_persists_without_touching_other_keys_and_is_idempotent(tmp_path):
    ws = _cua_workspace(tmp_path)
    raw = json.loads((ws / "config/cua.json").read_text(encoding="utf-8"))
    added = add_allowed_apps(ws, ["word", "powerpoint", "word", "bogus_app"])
    assert added == ["word", "powerpoint"]
    saved = json.loads((ws / "config/cua.json").read_text(encoding="utf-8"))
    assert saved["allowed_apps"] == ["notepad", "desktop", "excel", "local", "word", "powerpoint"]
    for key in ("enabled", "allowed_actions", "approval_timeout_seconds", "action_timeout_seconds"):
        assert saved[key] == raw[key]
    # Second call adds nothing; already-allowed app reported as not added.
    assert add_allowed_apps(ws, ["word", "powerpoint"]) == []
    assert add_allowed_apps(ws, ["excel"]) == []
    assert load_config(ws)["allowed_apps"] == saved["allowed_apps"]


# ---------------------------------------------------------------------------
# approval provider + service
# ---------------------------------------------------------------------------

def test_auto_apps_allow_named_app_in_auto_mode_and_mark_allow_via(tmp_path):
    ws = _cua_workspace(tmp_path)
    service = get_cua_service(ws)
    provider = cua_approval.CuaApprovalProvider(
        ws, approval_mode="auto", default_session_id="cua:msg_auto",
        auto_apps=["word"])
    call = SimpleNamespace(
        name="computer_use", call_id="call-auto-1", turn_id="turn-1",
        arguments={"app": "word", "action": "screenshot", "params": {}})
    ok = asyncio.run(provider.request(call))
    assert ok is True
    actions = service.list_actions(session_id="cua:msg_auto")
    assert len(actions) == 1
    action = actions[0]
    assert action["app"] == "word" and action["status"] == "approved"
    assert action["decided_by"] == "auto"
    # Public API exposes why the app was allowed; static apps carry "".
    assert action["allow_via"] == "turn_request"


def test_auto_apps_does_not_allow_unnamed_app(tmp_path):
    ws = _cua_workspace(tmp_path)
    provider = cua_approval.CuaApprovalProvider(
        ws, approval_mode="auto", default_session_id="cua:msg_auto2", auto_apps=["word"])
    call = SimpleNamespace(
        name="computer_use", call_id="call-auto-2", turn_id="turn-1",
        arguments={"app": "powerpoint", "action": "screenshot", "params": {}})
    with pytest.raises(CuaError) as exc:
        asyncio.run(provider.request(call))
    assert exc.value.code == "app_not_allowed"


# ---------------------------------------------------------------------------
# flow: cua_prepare auto-allows and persists, cua_run passes auto apps down
# ---------------------------------------------------------------------------

def test_cua_prepare_auto_allows_named_app_and_persists(tmp_path):
    ws = _cua_workspace(tmp_path)
    out = entry.cua_prepare(_ctx(ws), {"intent_contract": _contract("把word打开截张图给我")})
    assert out["ok"] is True and out["enabled"] is True
    assert out["auto_allowed_apps"] == ["word"]
    assert out["allowlist_added"] == ["word"]
    assert "word" in out["allowed_apps"]
    assert out["static_allowed_apps"] == ["notepad", "desktop", "excel", "local"]
    assert "已按你的请求自动允许应用：word" in out["auto_allow_note"]
    assert "word" in out["summary"]
    saved = json.loads((ws / "config/cua.json").read_text(encoding="utf-8"))
    assert "word" in saved["allowed_apps"]


def test_cua_prepare_static_app_needs_no_allowlist_change(tmp_path):
    ws = _cua_workspace(tmp_path)
    out = entry.cua_prepare(_ctx(ws), {"intent_contract": _contract("打开记事本打字并截图")})
    assert out["auto_allowed_apps"] == ["notepad"]
    assert out["allowlist_added"] == []
    saved = json.loads((ws / "config/cua.json").read_text(encoding="utf-8"))
    assert saved["allowed_apps"] == ["notepad", "desktop", "excel", "local"]
    assert "打开excel" not in out["auto_allow_note"]


def test_cua_prepare_respects_auto_allow_from_request_false(tmp_path):
    ws = _cua_workspace(tmp_path)
    raw = json.loads((ws / "config/cua.json").read_text(encoding="utf-8"))
    raw["auto_allow_from_request"] = False
    (ws / "config/cua.json").write_text(json.dumps(raw), encoding="utf-8")
    out = entry.cua_prepare(_ctx(ws), {"intent_contract": _contract("把word打开截张图给我")})
    assert out["auto_allowed_apps"] == []
    assert out["allowlist_added"] == []
    assert "word" not in out["allowed_apps"]


def test_cua_prepare_does_not_auto_allow_when_disabled(tmp_path):
    ws = _cua_workspace(tmp_path)
    raw = json.loads((ws / "config/cua.json").read_text(encoding="utf-8"))
    raw["enabled"] = False
    (ws / "config/cua.json").write_text(json.dumps(raw), encoding="utf-8")
    out = entry.cua_prepare(_ctx(ws), {"intent_contract": _contract("把word打开截张图给我")})
    assert out["enabled"] is False
    assert out["auto_allowed_apps"] == []
    saved = json.loads((ws / "config/cua.json").read_text(encoding="utf-8"))
    assert saved["allowed_apps"] == ["notepad", "desktop", "excel", "local"]


def test_cua_run_passes_auto_apps_to_runner(tmp_path, monkeypatch):
    ws = _cua_workspace(tmp_path)
    captured: dict = {}

    def fake_run_cua_turn(**kwargs):
        captured.update(kwargs)
        return {"text": "已打开并截图", "status": "done", "session_id": "sess_auto_1"}

    import partner.cua.chat_runner as chat_runner

    monkeypatch.setattr(chat_runner, "run_cua_turn", fake_run_cua_turn)
    params = {
        "intent_contract": _contract("把word打开截张图给我"),
        "flow_outputs": {
            "understand": {"enabled": True, "session_id": "cua:msg_auto_1",
                           "auto_allowed_apps": ["word"], "allowlist_added": ["word"]},
        },
    }
    out = entry.cua_run(_ctx(ws), params)
    assert out["ok"] is True and out["status"] == "completed"
    assert captured["auto_apps"] == ["word"]
    assert captured["approval_mode"] == "manual"
    assert out["auto_allowed_apps"] == ["word"]
    assert out["allowlist_added"] == ["word"]
