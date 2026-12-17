"""API provider settings (``/api/config/api``) — edit ``<workspace>/config/api.json``.

The web UI exposes a small "API 设置" modal so users can enter or rotate LLM
provider credentials without touching the workspace filesystem.  Secrets are
write-only: they are **never** returned by any response, **never** logged and
**never** written into error messages.  The response only reports whether a
provider has a usable key configured.

Endpoints
---------
``GET  /api/config/api``   provider registry view (no keys; ``api_key_configured`` bool)
``POST /api/config/api``   validate + atomically save ``config/api.json`` (``0o600``)

Auth matches the rest of the web app: a browser session is required and POST
goes through the normal ``X-CSRF`` check (no exemption is added here).  The
workspace comes from ``PARTNER_WORKSPACE`` / the session, never from the body.

The file stays the single source of truth read by ``/api/models`` and
``/api/turn`` on every request, so a save takes effect on the next turn without
restarting the server.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from flask import current_app, jsonify, request, session

CONFIG_API_SCHEMA = "partner.web.config_api/v1"

_TOP_FIELDS = frozenset({"default_provider", "apis"})
_PROVIDER_FIELDS = frozenset({"base_url", "model", "api_key"})
# Provider names we are willing to create; existing names in api.json are kept
# as-is (an unlisted/existing provider is never renamed by validation).
_NEW_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_MAX_URL = 1024
_MAX_MODEL = 200
_MAX_KEY = 4096
_MAX_NAME = 64


class ApiConfigError(ValueError):
    """A user-facing validation error; the message is safe to return as-is."""


def _workspace() -> Path:
    from partner.web.api import _workspace_root

    return Path(_workspace_root()).expanduser()


def _api_json_path() -> Path:
    return _workspace() / "config" / "api.json"


def _error(message: str, status: int):
    return jsonify({"ok": False, "error": message}), status


def _is_placeholder(value: Any) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    from partner.desktop.first_run import _is_placeholder as _first_run_placeholder

    return _first_run_placeholder(text)


def _key_configured(value: Any) -> bool:
    """True only for a non-empty, non-placeholder key (placeholder is not usable)."""
    text = str(value or "").strip()
    return bool(text) and not _is_placeholder(text)


def _has_control(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


# ---------------------------------------------------------------------------
# read / view
# ---------------------------------------------------------------------------
def _load_existing(path: Path) -> tuple[dict, str | None]:
    """Return ``(data, error)``; a missing file is an empty registry, not an error."""
    if not path.exists():
        return {}, None
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return {}, "无法读取 config/api.json，请检查文件权限"
    try:
        data = json.loads(raw)
    except ValueError:
        return {}, "config/api.json 不是合法 JSON，请先修复该文件后再保存"
    if not isinstance(data, dict):
        return {}, "config/api.json 顶层必须是 JSON 对象，请先修复该文件后再保存"
    return data, None


def _public_view(data: dict) -> dict:
    apis = data.get("apis")
    if not isinstance(apis, dict):
        apis = {}
    providers: list[dict] = []
    for name, cfg in apis.items():
        if not isinstance(name, str) or not isinstance(cfg, dict):
            continue
        providers.append({
            "name": name,
            "base_url": str(cfg.get("base_url") or "").strip(),
            "model": str(cfg.get("model") or "").strip(),
            "api_key_configured": _key_configured(cfg.get("api_key")),
        })
    raw_default = str(data.get("default_provider") or "").strip()
    default = next(
        (row["name"] for row in providers if row["name"].lower() == raw_default.lower()),
        "",
    )
    return {"default_provider": default, "providers": providers}


# ---------------------------------------------------------------------------
# validation + merge
# ---------------------------------------------------------------------------
def _require_str(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise ApiConfigError(f"{label} 必须是字符串")
    return value.strip()


def _clean_url(value: Any, name: str) -> str:
    text = _require_str(value, f"provider「{name}」的 base_url")
    if not text:
        raise ApiConfigError(f"provider「{name}」的 base_url 不能为空")
    if len(text) > _MAX_URL:
        raise ApiConfigError(f"provider「{name}」的 base_url 过长（最多 {_MAX_URL} 字符）")
    if _has_control(text) or any(ch.isspace() for ch in text):
        raise ApiConfigError(f"provider「{name}」的 base_url 不能包含空白或换行符")
    if not (text.startswith("http://") or text.startswith("https://")):
        raise ApiConfigError(f"provider「{name}」的 base_url 必须以 http:// 或 https:// 开头")
    return text


def _clean_model(value: Any, name: str) -> str:
    text = _require_str(value, f"provider「{name}」的 model")
    if len(text) > _MAX_MODEL:
        raise ApiConfigError(f"provider「{name}」的 model 过长（最多 {_MAX_MODEL} 字符）")
    if _has_control(text) or any(ch.isspace() for ch in text):
        raise ApiConfigError(f"provider「{name}」的 model 不能包含空白或换行符")
    return text


def _clean_key(value: Any, name: str) -> str:
    text = _require_str(value, f"provider「{name}」的 api_key")
    if len(text) > _MAX_KEY:
        raise ApiConfigError(f"provider「{name}」的 api_key 过长（最多 {_MAX_KEY} 字符）")
    if _has_control(text) or any(ch.isspace() for ch in text):
        raise ApiConfigError(f"provider「{name}」的 api_key 不能包含空白或换行符")
    if _is_placeholder(text):
        raise ApiConfigError(f"provider「{name}」的 api_key 仍是占位符，请填写真实密钥")
    return text


def _new_name_ok(name: str) -> bool:
    return bool(_NEW_NAME_RE.match(name))


def _validate_name(name: str) -> None:
    if not name:
        raise ApiConfigError("provider 名称不能为空")
    if len(name) > _MAX_NAME:
        raise ApiConfigError(f"provider 名称过长（最多 {_MAX_NAME} 字符）")
    if _has_control(name):
        raise ApiConfigError("provider 名称不能包含换行或控制字符")


def _merge_provider(entry: Any, existing: dict | None, name: str) -> dict:
    """Validate one payload provider entry and merge it over the existing block.

    Unknown keys in the existing file (``备注``, ``cognitive_model``,
    ``enable_thinking`` ...) are preserved; unknown keys in the payload are
    rejected so typos fail loudly.  ``api_key`` omitted / ``null`` / blank
    keeps the stored value.
    """
    if not isinstance(entry, dict):
        raise ApiConfigError(f"provider「{name}」的配置必须是 JSON 对象")
    extra = sorted(set(entry) - _PROVIDER_FIELDS)
    if extra:
        raise ApiConfigError(f"provider「{name}」包含不支持的字段：{'、'.join(extra)}")
    merged = dict(existing or {})

    if "base_url" in entry:
        merged["base_url"] = _clean_url(entry["base_url"], name)
    elif not str(merged.get("base_url") or "").strip():
        raise ApiConfigError(f"provider「{name}」缺少 base_url")
    else:
        merged["base_url"] = _clean_url(merged["base_url"], name)

    if "model" in entry:
        merged["model"] = _clean_model(entry["model"], name)
    elif str(merged.get("model") or "").strip():
        merged["model"] = _clean_model(merged["model"], name)
    else:
        # An existing provider may be a placeholder row with an empty model;
        # keep it editable without forcing every unused provider to be filled.
        merged["model"] = ""

    raw_key = entry.get("api_key")
    if raw_key is not None:
        if not isinstance(raw_key, str):
            raise ApiConfigError(f"provider「{name}」的 api_key 必须是字符串")
        new_key = raw_key.strip()
        if new_key:
            merged["api_key"] = _clean_key(new_key, name)
        # blank key => keep whatever is already stored (or stay unset)
    return merged


def _validate_default(data: dict, default_name: str) -> None:
    """The default provider must be usable after the save."""
    apis = data["apis"]
    cfg = apis.get(default_name)
    if not isinstance(cfg, dict):
        raise ApiConfigError(f"默认 provider「{default_name}」配置不完整")
    if not str(cfg.get("base_url") or "").strip():
        raise ApiConfigError(f"默认 provider「{default_name}」缺少 base_url，无法设为默认")
    if not str(cfg.get("model") or "").strip():
        raise ApiConfigError(
            f"默认 provider「{default_name}」未填写 model，请补全后再设为默认"
        )
    if not _key_configured(cfg.get("api_key")):
        hint = "api_key 仍是占位符" if _is_placeholder(cfg.get("api_key")) else "未填写 api_key"
        raise ApiConfigError(
            f"默认 provider「{default_name}」{hint}，请先填写可用密钥或改选其它 provider"
        )


def _build_new_config(body: Any, existing: dict) -> dict:
    if not isinstance(body, dict):
        raise ApiConfigError("请求体必须是 JSON 对象")
    extra = sorted(set(body) - _TOP_FIELDS)
    if extra:
        raise ApiConfigError(f"不支持的字段：{'、'.join(extra)}")

    if "default_provider" not in body:
        raise ApiConfigError("缺少 default_provider 字段")
    raw_default = body["default_provider"]
    if not isinstance(raw_default, str):
        raise ApiConfigError("default_provider 必须是字符串")
    wanted_default = raw_default.strip()
    if not wanted_default:
        raise ApiConfigError("default_provider 不能为空")
    if len(wanted_default) > _MAX_NAME or _has_control(wanted_default):
        raise ApiConfigError("default_provider 不合法")

    raw_apis = body.get("apis")
    if raw_apis is None:
        raise ApiConfigError("缺少 apis 字段")
    if not isinstance(raw_apis, dict):
        raise ApiConfigError("apis 必须是 JSON 对象（provider 名称 → 配置）")
    if not raw_apis:
        raise ApiConfigError("apis 不能为空，至少保留一个 provider")

    existing_apis = existing.get("apis")
    if not isinstance(existing_apis, dict):
        existing_apis = {}
    existing_by_lower: dict[str, str] = {}
    for key in existing_apis:
        if isinstance(key, str):
            existing_by_lower.setdefault(key.lower(), key)

    merged_apis: dict = dict(existing_apis)
    seen_lower: dict[str, str] = {}
    for raw_name, entry in raw_apis.items():
        if not isinstance(raw_name, str):
            raise ApiConfigError("provider 名称必须是字符串")
        name = raw_name.strip()
        _validate_name(name)
        lower = name.lower()
        if lower in seen_lower:
            raise ApiConfigError(
                f"provider 名称重复（不区分大小写）：「{seen_lower[lower]}」与「{name}」"
            )
        seen_lower[lower] = name
        canonical = existing_by_lower.get(lower)
        if canonical is None:
            if not _new_name_ok(name):
                raise ApiConfigError(
                    f"新增 provider 名称「{name}」不合法，只能包含字母、数字、下划线、中划线和点，且以字母或数字开头"
                )
            canonical = name
            base: dict | None = None
        else:
            base = existing_apis.get(canonical)
            if not isinstance(base, dict):
                base = None
        merged_apis[canonical] = _merge_provider(entry, base, canonical)

    if not merged_apis:
        raise ApiConfigError("apis 不能为空，至少保留一个 provider")

    default_lower = wanted_default.lower()
    canonical_default = next(
        (key for key in merged_apis if isinstance(key, str) and key.lower() == default_lower),
        None,
    )
    if canonical_default is None:
        raise ApiConfigError(f"default_provider「{wanted_default}」不在 apis 中")

    new_data = dict(existing)
    new_data["default_provider"] = canonical_default
    new_data["apis"] = merged_apis
    _validate_default(new_data, canonical_default)
    return new_data


# ---------------------------------------------------------------------------
# atomic write
# ---------------------------------------------------------------------------
def _write_config(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    except OSError as exc:
        raise ApiConfigError("无法创建 config 目录，请检查工作区权限") from exc
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=".api.json.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------
def register_config_api_routes(app: Any) -> None:
    """Register ``GET/POST /api/config/api`` (idempotent, additive)."""
    for rule in app.url_map.iter_rules():
        if str(rule) == "/api/config/api":
            return

    @app.get("/api/config/api")
    def get_api_config():
        subject = session.get("subject")
        if not isinstance(subject, dict) or not subject.get("subject_id"):
            return jsonify({"ok": False, "error": "web session required", "auth": "session"}), 401
        data, problem = _load_existing(_api_json_path())
        if problem is not None:
            return _error(problem, 500)
        return jsonify(_public_view(data))

    @app.post("/api/config/api")
    def save_api_config():
        subject = session.get("subject")
        if not isinstance(subject, dict) or not subject.get("subject_id"):
            return jsonify({"ok": False, "error": "web session required", "auth": "session"}), 401
        body = request.get_json(silent=True)
        if body is None:
            return _error("请求体必须是 JSON 对象（Content-Type: application/json）", 400)
        path = _api_json_path()
        existing, problem = _load_existing(path)
        if problem is not None:
            return _error(problem, 500)
        try:
            new_data = _build_new_config(body, existing)
        except ApiConfigError as exc:
            return _error(str(exc), 400)
        try:
            _write_config(path, new_data)
        except ApiConfigError as exc:
            return _error(str(exc), 500)
        except OSError:
            # Never echo the payload or the key; only a generic Chinese reason.
            return _error("保存 config/api.json 失败，请检查工作区权限", 500)
        return jsonify(_public_view(new_data))
