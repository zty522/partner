"""Structured, redacted diagnostics for support and bug reports.

Never includes API keys, tokens, cookies, raw user messages, or full file
contents.  Works offline (no network calls) and is safe to attach to a report.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import re as _re

_VERSION = "unknown"
_SECRET_PATTERNS = (
    _re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*"),
    _re.compile(r"(?i)\b(api[-_]?key|access[-_]?key|secret|token|password|passwd|credential|cookie|authorization)\s*([:=])\s*([^\s,;\"']+)"),
    _re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
)


def redact_text(value: Any, *, limit: int = 4000) -> str:
    """Local kernel-safe redaction (kernel layer must not import product cua)."""
    text = str(value if value is not None else "")[:limit]
    text = _SECRET_PATTERNS[0].sub("Bearer ***", text)
    text = _SECRET_PATTERNS[1].sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
    text = _SECRET_PATTERNS[2].sub("***@***", text)
    return text


def _version() -> str:
    try:
        from partner import __version__  # type: ignore
        return str(__version__)
    except Exception:  # noqa: BLE001
        return _VERSION


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _dir_size(path: Path, limit: int = 5000) -> dict[str, Any]:
    if not path.exists():
        return {"exists": False, "bytes": 0, "files": 0}
    total = 0
    count = 0
    try:
        for root, dirs, files in os.walk(path):
            # Skip caches and transient locks.
            dirs[:] = [d for d in dirs if d not in {"__pycache__", ".git", "node_modules"}]
            for name in files:
                if count >= limit:
                    break
                try:
                    total += (Path(root) / name).stat().st_size
                    count += 1
                except OSError:
                    pass
            if count >= limit:
                break
    except OSError:
        pass
    return {"exists": True, "bytes": int(total), "files": count, "truncated": count >= limit}


def _disk(path: Path) -> dict[str, Any]:
    try:
        usage = shutil.disk_usage(path if path.exists() else path.parent)
        return {"total_bytes": usage.total, "free_bytes": usage.free,
                "free_percent": round(usage.free / usage.total * 100, 1) if usage.total else 0.0}
    except OSError:
        return {"error": "unavailable"}


def _config_summary(workspace: Path) -> dict[str, Any]:
    cfg = workspace / "config"
    cua = _read_json(cfg / "cua.json")
    api = _read_json(cfg / "api.json")
    privacy = _read_json(cfg / "privacy.json")
    safety = _read_json(cfg / "safety.json")
    providers = []
    if isinstance(api.get("providers"), dict):
        providers = sorted(str(k) for k in api["providers"].keys())
    elif isinstance(api.get("models"), dict):
        providers = sorted(str(k) for k in api["models"].keys())
    return {
        "config_dir": str(cfg),
        "cua": {
            "enabled": bool(cua.get("enabled")),
            "allowed_apps": list(cua.get("allowed_apps") or []),
            "allowed_actions": list(cua.get("allowed_actions") or []),
            "approval_mode_default": "manual",
        },
        "api": {
            "default_provider": redact_text(api.get("default_provider") or ""),
            "providers": providers,
            "has_api_key": bool(api.get("api_key") or any(
                isinstance(v, dict) and v.get("api_key") for v in (api.get("providers") or {}).values())),
        },
        "privacy": {"telemetry": bool(privacy.get("telemetry", False))},
        "safety": {"enabled": safety.get("enabled", True), "policy_file": bool(safety)},
    }


def _services(workspace: Path) -> dict[str, Any]:
    state = workspace / "state"
    return {
        "state_dir": str(state),
        "application_jobs": _dir_size(state / "application" / "jobs"),
        "run_logs": _dir_size(state / "run_logs"),
        "cua_state": _dir_size(state / "cua"),
        "sessions": _dir_size(workspace / "sessions"),
    }


def _recent_errors(workspace: Path, limit: int = 5) -> list[dict[str, Any]]:
    """Bounded scan of recent job records for error status (redacted)."""
    out: list[dict[str, Any]] = []
    jobs_dir = workspace / "state" / "application" / "jobs"
    if not jobs_dir.is_dir():
        return out
    try:
        rows = sorted(jobs_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:40]
    except OSError:
        return out
    for path in rows:
        data = _read_json(path)
        if str(data.get("status") or "") in {"error", "failed", "cancelled"}:
            out.append({
                "job_id": redact_text(data.get("job_id") or path.stem, limit=80),
                "status": str(data.get("status") or ""),
                "error": redact_text(str(data.get("error") or ""), limit=160),
                "updated_at": str(data.get("updated_at") or ""),
            })
        if len(out) >= limit:
            break
    return out


def collect_diagnostics(workspace: str | Path, *, include_recent_errors: bool = True) -> dict[str, Any]:
    """Return a redacted diagnostics payload for ``workspace``."""
    ws = Path(workspace).expanduser()
    payload: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "app": {
            "name": "partner",
            "version": _version(),
            "python": sys.version.split()[0],
            "platform": platform.system(),
            "platform_release": platform.release(),
            "machine": platform.machine(),
        },
        "workspace": {
            "path": str(ws),
            "exists": ws.exists(),
            "writable": os.access(ws, os.W_OK) if ws.exists() else False,
            "disk": _disk(ws),
        },
        "paths": {
            "state": _dir_size(ws / "state"),
            "sessions": _dir_size(ws / "sessions"),
            "logs": _dir_size(ws / "logs"),
            "backups": _dir_size(ws / "backups"),
        },
        "config": _config_summary(ws),
        "services": _services(ws),
        "recent_errors": _recent_errors(ws) if include_recent_errors else [],
    }
    # Belt-and-braces: scrub any secret-looking text that slipped into a string.
    return _scrub(payload)


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value, limit=1000)
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _scrub(v) for k, v in value.items()}
    return value


def write_diagnostics(workspace: str | Path, out: str | Path | None = None) -> Path:
    ws = Path(workspace).expanduser()
    payload = collect_diagnostics(ws)
    target = Path(out) if out else ws / "state" / "diagnostics" / "diagnostics.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)
    return target


__all__ = ["collect_diagnostics", "write_diagnostics"]
