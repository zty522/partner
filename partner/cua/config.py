"""CUA configuration: default-off, explicit enable + app allowlist.

The only source of truth is ``<workspace>/config/cua.json`` (or
``PARTNER_CUA_CONFIG``).  Missing file, malformed JSON, ``enabled != true`` or
an empty ``allowed_apps`` all resolve to "disabled".  The optional ``instant`` flag
is also default-off; when enabled it only permits the conservative one-command
fast path after the normal CUA safety and approval seams are assembled.  The CUA AgentLoop step
budget additionally honors ``PARTNER_CUA_MAX_STEPS``; see ``cua_max_steps``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .errors import CuaError

LOCAL_ALLOWED_ACTIONS = ("local_list", "local_read", "local_write", "local_run",
                         "local_open", "local_view_image")
DEFAULT_ALLOWED_ACTIONS = ("click", "move", "type", "key", "scroll", "drag", "screenshot", "wait", "open") + LOCAL_ALLOWED_ACTIONS
MAX_STEPS_ENV = "PARTNER_CUA_MAX_STEPS"
MAX_STEPS_MIN = 8
MAX_STEPS_MAX = 400
# Engine selection: the Freefall-style streaming planner is the new default;
# "tool" keeps the original tool-calling AgentLoop path.
ENGINE_ENV = "PARTNER_CUA_ENGINE"
ENGINE_MODE_ENV = "PARTNER_CUA_ENGINE_MODE"
STREAM_ENV = "PARTNER_CUA_STREAM"
MAX_SECONDS_ENV = "PARTNER_CUA_MAX_SECONDS"
PLANNER_MODEL_ENV = "PARTNER_CUA_PLANNER_MODEL"
ENGINES = ("freefall", "tool")
DEFAULT_ENGINE = "freefall"
ENGINE_MODES = ("drive", "dry_run", "guide", "background")
DEFAULT_ENGINE_MODE = "drive"
# Background mode is a contract-only mode until the Windows accessibility bridge lands.
BACKGROUND_MODE_UNAVAILABLE_CODE = "cua_background_unavailable"
DEFAULT_MAX_SECONDS = 1800.0
MAX_SECONDS_MIN = 1.0
MAX_SECONDS_MAX = 86_400.0
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})
DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "instant": False,
    "allowed_apps": [],
    "allowed_actions": list(DEFAULT_ALLOWED_ACTIONS),
    "auto_allow_from_request": True,
    "max_steps": 64,
    "engine": DEFAULT_ENGINE,
    "engine_mode": DEFAULT_ENGINE_MODE,
    "stream": True,
    "max_seconds": DEFAULT_MAX_SECONDS,
    "pairing_ttl_seconds": 300.0,
    "approval_timeout_seconds": 120.0,
    "action_timeout_seconds": 60.0,
    "bridge_heartbeat_timeout_seconds": 10.0,
    "bridge_heartbeat_interval_seconds": 5.0,
    "poll_timeout_seconds": 25.0,
    "max_screenshot_bytes": 5 * 1024 * 1024,
    "artifact_relative": "state/cua/artifacts",
    "model_fingerprint": "unknown",
    "planner_model": "",
}


def _coerce_max_steps(value: Any) -> int | None:
    """Clamp a valid integer-like step budget to [8, 400]; None means invalid."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        steps = value
    elif isinstance(value, float):
        if not value.is_integer():
            return None
        steps = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            steps = int(text, 10)
        except ValueError:
            return None
    else:
        return None
    return max(MAX_STEPS_MIN, min(MAX_STEPS_MAX, steps))


def cua_max_steps(workspace: str | Path, raw: Any = None) -> int:
    """Resolve the CUA AgentLoop step budget without ever raising.

    Precedence: explicit ``raw`` > ``PARTNER_CUA_MAX_STEPS`` > config file
    ``max_steps`` > ``DEFAULTS["max_steps"]`` (64).  Valid values are clamped
    to ``[8, 400]``; invalid values fall through to the next source.
    """
    for candidate in (raw, os.environ.get(MAX_STEPS_ENV)):
        steps = _coerce_max_steps(candidate)
        if steps is not None:
            return steps
    try:
        config = load_config(workspace)
    except Exception:  # noqa: BLE001 - config errors must resolve to the safe default
        config = {}
    steps = _coerce_max_steps(config.get("max_steps"))
    if steps is not None:
        return steps
    return _coerce_max_steps(DEFAULTS["max_steps"]) or 16


def _normalize_engine(value: Any) -> str | None:
    """Return "freefall"/"tool", or None when the value is not an engine."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    return text if text in ENGINES else None


def _normalize_engine_mode(value: Any) -> str | None:
    """Return "drive"/"dry_run"/"guide", or None when the value is invalid."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower().replace("-", "_").replace(" ", "_")
    return text if text in ENGINE_MODES else None


def _coerce_bool(value: Any) -> bool | None:
    """Return a real bool for bool/"true"/"false" values, else None."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE_VALUES:
            return True
        if text in _FALSE_VALUES:
            return False
    return None


def _coerce_max_seconds(value: Any) -> float | None:
    """Clamp a positive seconds budget to [1, 86400]; None means invalid."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds != seconds or seconds <= 0:  # NaN or non-positive
        return None
    return max(MAX_SECONDS_MIN, min(MAX_SECONDS_MAX, seconds))


def cua_engine(workspace: str | Path, raw: Any = None) -> str:
    """Resolve the CUA engine without ever raising.

    Precedence: explicit ``raw`` > ``PARTNER_CUA_ENGINE`` > config file
    ``engine`` > default ``freefall``.  Invalid values fall through.
    """
    candidates: list[Any] = [raw, os.environ.get(ENGINE_ENV)]
    for candidate in candidates:
        engine = _normalize_engine(candidate)
        if engine is not None:
            return engine
    try:
        config = load_config(workspace)
    except Exception:  # noqa: BLE001 - config errors must resolve to the safe default
        config = {}
    engine = _normalize_engine(config.get("engine"))
    return engine or DEFAULT_ENGINE


def cua_engine_mode(workspace: str | Path, raw: Any = None) -> str:
    """Resolve the planner mode: drive (execute), dry_run (plan only) or guide."""
    for candidate in (raw, os.environ.get(ENGINE_MODE_ENV)):
        mode = _normalize_engine_mode(candidate)
        if mode is not None:
            return mode
    try:
        config = load_config(workspace)
    except Exception:  # noqa: BLE001
        config = {}
    mode = _normalize_engine_mode(config.get("engine_mode"))
    return mode or DEFAULT_ENGINE_MODE


def cua_stream(workspace: str | Path, raw: Any = None) -> bool:
    """Resolve whether the planner may use SSE streaming (default true)."""
    for candidate in (raw, os.environ.get(STREAM_ENV)):
        value = _coerce_bool(candidate)
        if value is not None:
            return value
    try:
        config = load_config(workspace)
    except Exception:  # noqa: BLE001
        config = {}
    value = _coerce_bool(config.get("stream"))
    return True if value is None else value


def cua_max_seconds(workspace: str | Path, raw: Any = None) -> float:
    """Resolve the planner wall-clock budget (default 1800 s)."""
    for candidate in (raw, os.environ.get(MAX_SECONDS_ENV)):
        seconds = _coerce_max_seconds(candidate)
        if seconds is not None:
            return seconds
    try:
        config = load_config(workspace)
    except Exception:  # noqa: BLE001
        config = {}
    seconds = _coerce_max_seconds(config.get("max_seconds"))
    return seconds if seconds is not None else DEFAULT_MAX_SECONDS


def cua_planner_model(workspace: str | Path, raw: Any = None) -> str:
    """Resolve an optional model dedicated to the Freefall planner.

    Empty means follow the caller's ordinary chat model.  Explicit arguments
    take precedence over ``PARTNER_CUA_PLANNER_MODEL`` and ``cua.json``.
    """
    for candidate in (raw, os.environ.get(PLANNER_MODEL_ENV)):
        if candidate is not None:
            text = str(candidate).strip()
            if text:
                return text[:200]
    try:
        config = load_config(workspace)
    except Exception:  # noqa: BLE001 - config errors fail closed to follow-chat
        config = {}
    return str(config.get("planner_model") or "").strip()[:200]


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
    value["instant"] = bool(value.get("instant") is True or
                             str(value.get("instant")).strip().lower() in {"1", "true", "yes", "on"})
    value["auto_allow_from_request"] = bool(
        value.get("auto_allow_from_request") is True
        or str(value.get("auto_allow_from_request")).strip().lower() in {"1", "true", "yes", "on"})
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
    value["engine"] = _normalize_engine(value.get("engine")) or DEFAULT_ENGINE
    value["engine_mode"] = _normalize_engine_mode(value.get("engine_mode")) or DEFAULT_ENGINE_MODE
    stream = _coerce_bool(value.get("stream"))
    value["stream"] = True if stream is None else stream
    seconds = _coerce_max_seconds(value.get("max_seconds"))
    value["max_seconds"] = seconds if seconds is not None else DEFAULT_MAX_SECONDS
    steps = _coerce_max_steps(value.get("max_steps"))
    value["max_steps"] = steps if steps is not None else int(DEFAULTS["max_steps"])
    value["model_fingerprint"] = str(value.get("model_fingerprint") or "unknown")[:120]
    return value


def cua_enabled(workspace: str | Path) -> bool:
    config = load_config(workspace)
    return bool(config.get("enabled") and config.get("allowed_apps"))


def validate_action(config: dict[str, Any], app: str, action: str,
                    params: Any = None, extra_apps: list[str] | tuple[str, ...] = ()) -> None:
    if not config.get("enabled"):
        raise CuaError("cua_disabled", "computer use is disabled", 404)
    apps = list(config.get("allowed_apps") or [])
    if not apps:
        raise CuaError("cua_disabled", "computer use has no allowed apps", 403)
    # ``extra_apps`` carries per-request apps the user explicitly named (see
    # partner.cua.allowlist) so the static config file needs no manual edit.
    allowed = {str(item) for item in apps} | {str(item) for item in (extra_apps or []) if str(item)}
    if str(app or "") not in allowed:
        raise CuaError("app_not_allowed", f"app not in allowlist: {app!r}", 403)
    actions = list(config.get("allowed_actions") or [])
    if str(action or "") not in actions:
        raise CuaError("action_not_allowed", f"action not allowed: {action!r}", 403)
    if params is not None and not isinstance(params, dict):
        raise CuaError("invalid_params", "params must be an object", 400)
    if str(action or "") == "open" and isinstance(params, dict):
        path = params.get("path")
        if path is not None and not isinstance(path, str):
            raise CuaError("invalid_params", "open params.path must be a string", 400)


def add_allowed_apps(workspace: str | Path, apps: list[str] | tuple[str, ...]) -> list[str]:
    """Persist auto-allowed apps into the workspace ``cua.json`` allowlist.

    Only the ``allowed_apps`` list is touched; every other key is preserved.
    Returns the apps that were actually newly added (may be empty).  Writes are
    atomic; a missing/foreign file is left alone and reported as added.
    """

    try:
        from .allowlist import AUTO_ALLOWABLE_APPS
    except Exception:  # noqa: BLE001 - keep the allowlist helper optional
        AUTO_ALLOWABLE_APPS = tuple()
    wanted = [str(app or "").strip() for app in (apps or []) if str(app or "").strip()]
    if AUTO_ALLOWABLE_APPS:
        wanted = [app for app in wanted if app in AUTO_ALLOWABLE_APPS]
    wanted = list(dict.fromkeys(wanted))
    if not wanted:
        return []
    path = config_path(workspace)
    raw: dict[str, Any] = {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw = loaded
    except (OSError, ValueError):
        raw = {}
    existing = raw.get("allowed_apps")
    if isinstance(existing, str):
        existing = [part.strip() for part in existing.split(",") if part.strip()]
    current = [str(item).strip() for item in (existing or []) if str(item).strip()] if isinstance(existing, (list, tuple)) else []
    added = [app for app in wanted if app not in current]
    if not added:
        return []
    raw["allowed_apps"] = current + added
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        return []
    return added


__all__ = ["DEFAULTS", "DEFAULT_ALLOWED_ACTIONS", "LOCAL_ALLOWED_ACTIONS", "MAX_STEPS_ENV",
           "MAX_STEPS_MIN", "MAX_STEPS_MAX", "ENGINE_ENV", "ENGINE_MODE_ENV", "STREAM_ENV",
           "MAX_SECONDS_ENV", "PLANNER_MODEL_ENV", "ENGINES", "ENGINE_MODES", "DEFAULT_ENGINE", "DEFAULT_ENGINE_MODE",
           "BACKGROUND_MODE_UNAVAILABLE_CODE", "DEFAULT_MAX_SECONDS", "add_allowed_apps", "config_path", "load_config",
           "cua_enabled", "cua_max_steps", "cua_engine", "cua_engine_mode", "cua_stream",
           "cua_max_seconds", "cua_planner_model", "validate_action"]
