"""CUA config/registration/redaction and default-off guarantees."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from partner.cua.config import cua_enabled, load_config, validate_action
from partner.cua.errors import CuaError
from partner.cua.redact import params_digest, redact_text, sanitize_screenshot, summarise_params
from partner.cua.registration import register_cua_tool
from partner.tools import ToolRegistry, ToolPipeline, ToolCall, builtin_tools, register_builtin_tools
from scripts.cua_bridge import _solid_png


def _enable(ws: Path, **overrides):
    (ws / "config").mkdir(parents=True, exist_ok=True)
    config = {"enabled": True, "allowed_apps": ["fake"]}
    config.update(overrides)
    (ws / "config/cua.json").write_text(json.dumps(config), encoding="utf-8")


def test_default_off_no_tool_no_app(tmp_path):
    assert cua_enabled(tmp_path) is False
    registry = ToolRegistry()
    register_builtin_tools(registry, str(tmp_path))
    assert "computer_use" not in registry
    assert register_cua_tool(registry, tmp_path) is False
    assert "computer_use" not in registry
    with pytest.raises(CuaError) as exc:
        validate_action(load_config(tmp_path), "fake", "click", {})
    assert exc.value.code == "cua_disabled"


def test_enabled_with_empty_apps_still_disabled(tmp_path):
    _enable(tmp_path, allowed_apps=[])
    assert cua_enabled(tmp_path) is False
    registry = ToolRegistry()
    assert register_cua_tool(registry, tmp_path) is False


def test_enabled_registers_tool_with_approval_and_allowlist(tmp_path):
    _enable(tmp_path, allowed_apps=["fake"])
    registry = ToolRegistry()
    assert register_cua_tool(registry, tmp_path) is True
    tool = registry.get("computer_use")
    assert tool.descriptor.name == "computer_use"
    assert tool.descriptor.requires_approval is True
    assert tool.descriptor.side_effects == "write"
    with pytest.raises(CuaError) as exc:
        validate_action(load_config(tmp_path), "notepad", "click", {})
    assert exc.value.code == "app_not_allowed"
    with pytest.raises(CuaError) as exc2:
        validate_action(load_config(tmp_path), "fake", "format_disk", {})
    assert exc2.value.code == "action_not_allowed"


def test_no_approver_denies_computer_use(tmp_path):
    _enable(tmp_path, allowed_apps=["fake"])
    registry = ToolRegistry()
    register_builtin_tools(registry, str(tmp_path))
    register_cua_tool(registry, tmp_path)
    pipeline = ToolPipeline(registry, approval=None)
    call = ToolCall(call_id="call_no_approval", name="computer_use",
                    arguments={"app": "fake", "action": "click", "params": {"x": 1}})
    result = pipeline.call_sync(call)
    assert result.ok is False
    assert "approval" in str(result.error)
    assert not (tmp_path / "state/cua/state.json").exists()


def test_redaction_and_screenshot_artifact(tmp_path):
    text = "token=abc123 password: xyz mail a@b.com Bearer zzz"
    redacted = redact_text(text)
    assert "abc123" not in redacted and "xyz" not in redacted
    assert "a@b.com" not in redacted and "Bearer zzz" not in redacted
    summary = summarise_params({"api_key": "secret", "text": text, "n": 1})
    assert summary["api_key"] == "***"
    assert "abc123" not in summary["text"]
    assert params_digest({"a": 1}) == params_digest({"a": 1})
    png = _solid_png(8, 8, color=(240, 240, 240))
    target = tmp_path / "shot.png"
    meta = sanitize_screenshot(png, target=target,
                               redact_regions=[{"x": 0, "y": 0, "w": 4, "h": 4}])
    assert target.is_file()
    assert meta["sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    from PIL import Image
    image = Image.open(target).convert("RGB")
    assert image.getpixel((0, 0)) == (0, 0, 0)
    assert image.getpixel((7, 7)) == (240, 240, 240)
    assert meta["redacted_regions"] == [{"x": 0, "y": 0, "w": 4, "h": 4}]
