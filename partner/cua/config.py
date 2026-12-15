"""CUA configuration: default-off, explicit enable + app allowlist.

The only source of truth is ``<workspace>/config/cua.json`` (or
``PARTNER_CUA_CONFIG``).  Missing file, malformed JSON, ``enabled != true`` or
an empty ``allowed_apps`` all resolve to "disabled".
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .errors import CuaError

LOCAL_ALLOWED_ACTIONS = ("local_list", "local_read", "local_write", "local_run")
DEFAULT_ALLOWED_ACTIONS = ("click", "type", "key", "scroll", "drag", "screenshot", "wait") + LOCAL_ALLOWED_ACTIONS
DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "allowed_apps": [],
    "allowed_actions": list(DEFAULT_ALLOWED_ACTIONS),
    "pairing_ttl_seconds": 300.0,
    "approval_timeout_seconds": 120.0,
    "action_timeout_seconds": 60.0,
    "bridge_heartbeat_timeout_seconds": 10.0,
    "bridge_heartbeat_interval_seconds": 5.0,
    "poll_timeout_seconds": 25.0,
    "max_screenshot_bytes": 5 * 1024 * 1024,
    "artifact_relative": "state/cua/artifacts",
    "model_fingerprint": "unknown",
}


def config_path(workspace: str | Path) -> Path:
    override = os.environ.get("PARTNER_CUA_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(workspace).expanduser().resolve() / "config" / "cua.json"


def load_config(workspace: str | Path) -> dict[str, Any]:
    path = config_path(workspace)
    value = dict(DEFAULTS)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if isinstance(raw, dict):
        for key, default in DEFAULTS.items():
            if key in raw:
                value[key] = raw[key]
    value["enabled"] = bool(value.get("enabled") is True or
                            str(value.get("enabled")).strip().lower() in {"1", "true", "yes", "on"})
    apps = value.get("allowed_apps")
    if isinstance(apps, str):
        apps = [part.strip() for part in apps.split(",") if part.strip()]
    value["allowed_apps"] = [str(app).strip() for app in (apps or [])
                             if str(app).strip()] if isinstance(apps, (list, tuple)) else []
    actions = value.get("allowed_actions")
    if isinstance(actions, str):
        actions = [part.strip() for part in actions.split(",") if part.strip()]
    value["allowed_actions"] = [str(action).strip() for action in (actions or [])
                                if str(action).strip()] if isinstance(actions, (list, tuple)) else []
    for key in ("pairing_ttl_seconds", "approval_timeout_seconds", "action_timeout_seconds",
                "bridge_heartbeat_timeout_seconds", "bridge_heartbeat_interval_seconds",
                "poll_timeout_seconds", "max_screenshot_bytes"):
        try:
            value[key] = float(value[key])
        except (TypeError, ValueError):
            value[key] = float(DEFAULTS[key])
        if value[key] <= 0:
            value[key] = float(DEFAULTS[key])
    value["model_fingerprint"] = str(value.get("model_fingerprint") or "unknown")[:120]
    return value


def cua_enabled(workspace: str | Path) -> bool:
    config = load_config(workspace)
    return bool(config.get("enabled") and config.get("allowed_apps"))


def validate_action(config: dict[str, Any], app: str, action: str,
                    params: Any = None) -> None:
    if not config.get("enabled"):
        raise CuaError("cua_disabled", "computer use is disabled", 404)
    apps = list(config.get("allowed_apps") or [])
    if not apps:
        raise CuaError("cua_disabled", "computer use has no allowed apps", 403)
    if str(app or "") not in apps:
        raise CuaError("app_not_allowed", f"app not in allowlist: {app!r}", 403)
    actions = list(config.get("allowed_actions") or [])
    if str(action or "") not in actions:
        raise CuaError("action_not_allowed", f"action not allowed: {action!r}", 403)
    if params is not None and not isinstance(params, dict):
        raise CuaError("invalid_params", "params must be an object", 400)


__all__ = ["DEFAULTS", "DEFAULT_ALLOWED_ACTIONS", "LOCAL_ALLOWED_ACTIONS", "config_path", "load_config",
           "cua_enabled", "validate_action"]
