"""First-run checks and non-destructive workspace initialization.

The desktop core must be usable without a terminal: the first launch prepares
the local workspace/log/state/config directories, writes example config files
(``*.example`` only — never a real ``api.json``), and reports *explicit* status
for what a new user still needs to configure:

* model config (``<workspace>/config/api.json``): provider registry or the
  unified ``ollama`` block; API keys are only ever reported as
  configured / placeholder / missing, never echoed;
* workspace + state + log + config directories (exists, writable);
* permissions: Computer Use (CUA) is default-off and every action still needs
  an explicit approval; first run only reports the status of
  ``<workspace>/config/cua.json``;
* local host token (optional for the desktop UI; used by local automation).

Everything here is idempotent and non-destructive: existing files are never
overwritten, and the ``first_run`` marker is only created when absent.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

from .paths import DesktopPaths

FIRST_RUN_SCHEMA = "partner.desktop.first_run/v1"
MARKER_SCHEMA = "partner.desktop.first_run_marker/v1"
API_EXAMPLE_NAME = "api.json.example"
CUA_EXAMPLE_NAME = "cua.json.example"

PLACEHOLDER_RE = re.compile(
    r"(<[^>]+>|put[-_ ]?your|your[-_ ]|replace[-_ ]?me|changeme|change[-_ ]?me|"
    r"sk-xxx|placeholder|todo|example[-_ ]?key)"
)

API_EXAMPLE: dict[str, Any] = {
    "default_provider": "your-provider",
    "apis": {
        "your-provider": {
            "model": "your-model-name",
            "base_url": "https://your-endpoint/v1",
            "api_key": "PUT_YOUR_KEY_HERE",
        }
    },
    "_comment": (
        "Copy this file to config/api.json and replace the placeholder values. "
        "Never commit api.json or share the API key."
    ),
}

CUA_EXAMPLE: dict[str, Any] = {
    "_comment": (
        "Optional: copy to config/cua.json to enable Computer Use. Disabled by "
        "default; every CUA action still requires explicit user approval."
    ),
    "enabled": False,
    "allowed_apps": [],
    "allowed_actions": [
        "click", "type", "key", "scroll", "drag", "screenshot", "wait", "open",
        "local_list", "local_read", "local_write", "local_run",
    ],
    "approval_timeout_seconds": 120.0,
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_placeholder(value: str) -> bool:
    text = str(value or "").strip().lower()
    if not text:
        return False
    return bool(PLACEHOLDER_RE.search(text))


def _write_new_file(path: Path, content: str) -> bool:
    """Create ``path`` with ``content`` only when it does not exist yet."""

    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(str(path), flags, 0o644)
    except FileExistsError:
        return False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass
        raise
    return True


def _write_json_new(path: Path, payload: Mapping[str, Any]) -> bool:
    return _write_new_file(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _dir_writable(path: Path) -> bool:
    if not path.is_dir():
        return False
    if not os.access(str(path), os.W_OK):
        return False
    # A real probe catches read-only mounts / ACLs that os.access misses.
    try:
        fd, probe = tempfile.mkstemp(prefix=".partner-write-probe-", dir=str(path))
        os.close(fd)
        os.unlink(probe)
        return True
    except OSError:
        return False


def check_model_config(workspace: Path) -> dict[str, Any]:
    """Inspect ``<workspace>/config/api.json`` without echoing secrets."""

    path = Path(workspace) / "config" / "api.json"
    report: dict[str, Any] = {
        "path": str(path),
        "status": "missing",
        "mode": "",
        "provider": "",
        "model": "",
        "api_key_configured": False,
        "api_key_placeholder": False,
        "missing_fields": [],
        "issues": [],
    }
    if not path.is_file():
        report["issues"].append(
            "config/api.json is missing; copy config/api.json.example and fill in a provider"
        )
        return report
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        report["status"] = "invalid"
        report["issues"].append(f"config/api.json is not valid JSON: {type(exc).__name__}")
        return report
    if not isinstance(raw, dict):
        report["status"] = "invalid"
        report["issues"].append("config/api.json must contain a JSON object")
        return report

    apis = raw.get("apis") if isinstance(raw.get("apis"), dict) else {}
    default_provider = str(raw.get("default_provider") or "").strip().lower()
    provider_section: Optional[dict[str, Any]] = None
    provider_name = default_provider
    if default_provider:
        candidate = apis.get(default_provider)
        if not isinstance(candidate, dict):
            for key, value in apis.items():
                if str(key).strip().lower() == default_provider and isinstance(value, dict):
                    candidate, provider_name = value, str(key)
                    break
        if isinstance(candidate, dict):
            provider_section = candidate

    # Unified ollama block: still a valid local-model configuration.
    ollama = raw.get("ollama") if isinstance(raw.get("ollama"), dict) else {}
    ollama_models = [
        str(ollama.get(key) or "").strip()
        for key in ("model", "text_model", "execute_model")
        if str(ollama.get(key) or "").strip()
    ]
    if provider_section is not None or (apis and default_provider):
        mode = "provider"
        section = provider_section or {}
        model = str(section.get("model") or "").strip()
        base_url = str(section.get("base_url") or "").strip()
        api_key = str(section.get("api_key") or "").strip()
        missing: list[str] = []
        if not default_provider:
            missing.append("default_provider")
        if not model:
            missing.append("model")
        if not base_url:
            missing.append("base_url")
        if not api_key:
            missing.append("api_key")
        api_key_placeholder = _is_placeholder(api_key)
        if api_key_placeholder:
            missing.append("api_key (placeholder)")
        report.update({
            "mode": mode,
            "provider": provider_name,
            "model": model,
            "api_key_configured": bool(api_key and not api_key_placeholder),
            "api_key_placeholder": api_key_placeholder,
            "missing_fields": missing,
        })
        if missing:
            report["status"] = "incomplete"
            report["issues"].append(
                "default provider entry is incomplete: " + ", ".join(missing)
            )
        elif _is_placeholder(base_url):
            report["status"] = "incomplete"
            report["issues"].append("base_url still contains a placeholder")
        else:
            report["status"] = "configured"
        return report

    if ollama_models:
        model = ollama_models[0]
        base_url = str(ollama.get("base_url") or "").strip()
        missing = []
        if not base_url or not base_url.startswith(("http://", "https://")):
            missing.append("base_url")
        report.update({
            "mode": "ollama",
            "provider": "ollama",
            "model": model,
            "api_key_configured": True,
            "missing_fields": missing,
        })
        if missing:
            report["status"] = "incomplete"
            report["issues"].append("ollama block: " + ", ".join(missing))
        else:
            report["status"] = "configured"
        return report

    report["status"] = "incomplete"
    report["missing_fields"] = ["default_provider", "apis.<provider>", "model", "base_url", "api_key"]
    report["issues"].append(
        "config/api.json has neither a usable default_provider entry nor an ollama block"
    )
    return report


def check_cua_permissions(workspace: Path) -> dict[str, Any]:
    """Report CUA configuration status; never enables or changes it."""

    path = Path(workspace) / "config" / "cua.json"
    report: dict[str, Any] = {
        "path": str(path),
        "configured_file": path.is_file(),
        "enabled": False,
        "allowed_apps": [],
        "allowed_actions_count": 0,
        "approval_mode": "manual",
        "note": (
            "CUA is optional and disabled by default; enabling it requires an "
            "explicit config edit and every action still needs user approval."
        ),
    }
    try:
        from partner.cua.config import load_config

        config = load_config(workspace)
    except Exception as exc:  # noqa: BLE001 - permissions report must never crash
        report["issues"] = [f"could not read cua config: {type(exc).__name__}"]
        return report
    apps = [str(app) for app in (config.get("allowed_apps") or [])]
    actions = [str(action) for action in (config.get("allowed_actions") or [])]
    report["enabled"] = bool(config.get("enabled") and apps)
    report["allowed_apps"] = apps
    report["allowed_actions_count"] = len(actions)
    return report


def check_host_token(workspace: Path) -> dict[str, Any]:
    """Report whether a local host token exists; never returns the value."""

    try:
        from partner.host.tokens import TOKEN_ENV, read_host_token, token_path

        env_token = bool(str(os.environ.get(TOKEN_ENV) or "").strip())
        token = read_host_token(workspace)
    except Exception:  # noqa: BLE001
        return {"configured": False, "source": "none", "file": "", "note": "host API unavailable"}
    source = "env" if env_token else ("file" if token else "none")
    file_path = ""
    try:
        file_path = str(token_path(workspace))
    except Exception:  # noqa: BLE001
        pass
    return {
        "configured": bool(token),
        "source": source,
        "file": file_path,
        "note": "optional for the local desktop UI; needed only for local automation clients",
    }


def _check_dir(path: Path, requirement: str) -> dict[str, Any]:
    return {
        "path": str(path),
        "exists": path.is_dir(),
        "writable": _dir_writable(path),
        "requirement": requirement,
    }


def check_first_run(workspace: str | Path, *, home: str | Path | None = None) -> dict[str, Any]:
    """Read-only first-run report (no files are created or modified)."""

    paths = DesktopPaths.from_env(home=home, workspace=str(workspace))
    checks: dict[str, Any] = {
        "workspace": _check_dir(paths.workspace, "local data root"),
        "config_dir": _check_dir(paths.config_dir, "model and CUA configuration"),
        "state_dir": _check_dir(paths.state_dir, "runtime state"),
        "log_dir": _check_dir(paths.log_dir, "core logs"),
        "model_config": check_model_config(paths.workspace),
        "permissions": check_cua_permissions(paths.workspace),
        "host_token": check_host_token(paths.workspace),
    }
    marker_path = paths.first_run_marker
    marker_valid = False
    marker: dict[str, Any] = {"path": str(marker_path), "exists": marker_path.is_file(), "schema": ""}
    if marker_path.is_file():
        try:
            raw = json.loads(marker_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                marker["schema"] = str(raw.get("schema") or "")
                marker["initialized_at"] = str(raw.get("initialized_at") or "")
                marker["workspace"] = str(raw.get("workspace") or "")
                marker_valid = (
                    marker["schema"] == MARKER_SCHEMA
                    and str(raw.get("workspace") or "") == str(paths.workspace)
                )
        except (OSError, ValueError):
            marker["error"] = "invalid marker JSON"
    checks["first_run_marker"] = {**marker, "valid": marker_valid}

    blockers: list[str] = []
    warnings: list[str] = []
    for key in ("workspace", "config_dir", "state_dir", "log_dir"):
        item = checks[key]
        if not item["exists"]:
            blockers.append(f"{key}_missing")
        elif not item["writable"]:
            blockers.append(f"{key}_not_writable")
    if checks["model_config"]["status"] != "configured":
        blockers.append("model_config")
    if not checks["permissions"]["enabled"]:
        warnings.append("cua_disabled_default")
    if not checks["host_token"]["configured"]:
        warnings.append("host_token_not_configured")
    if not marker_valid:
        warnings.append("first_run_not_initialized")

    next_actions: list[dict[str, Any]] = []
    if any(b.startswith(("workspace", "config_dir", "state_dir", "log_dir")) for b in blockers):
        next_actions.append({
            "id": "init_workspace",
            "title": "Initialize local workspace",
            "detail": "Create the workspace/state/logs/config directories (non-destructive).",
            "endpoint": "POST /api/desktop/first-run/init",
        })
    if checks["model_config"]["status"] != "configured":
        example = paths.config_dir / API_EXAMPLE_NAME
        next_actions.append({
            "id": "configure_model",
            "title": "Configure a model provider",
            "detail": (
                "Copy config/api.json.example to config/api.json and fill in "
                "default_provider / model / base_url / api_key."
            ),
            "example": str(example),
            "target": str(paths.config_dir / "api.json"),
            "issues": list(checks["model_config"].get("issues") or []),
        })
    if not checks["permissions"]["enabled"]:
        next_actions.append({
            "id": "review_permissions",
            "title": "Review Computer Use permissions (optional)",
            "detail": (
                "CUA is disabled by default. To enable, copy config/cua.json.example "
                "to config/cua.json and list allowed apps; approvals stay manual."
            ),
            "example": str(paths.config_dir / CUA_EXAMPLE_NAME),
            "target": str(paths.config_dir / "cua.json"),
        })

    complete = not blockers
    return {
        "schema": FIRST_RUN_SCHEMA,
        "checked_at": _now_iso(),
        "desktop_home": str(paths.home),
        "workspace": str(paths.workspace),
        "complete": complete,
        "blockers": blockers,
        "warnings": warnings,
        "checks": checks,
        "next_actions": next_actions,
    }


def init_first_run(workspace: str | Path, *, home: str | Path | None = None) -> dict[str, Any]:
    """Create directories/examples/marker when absent; never overwrites."""

    paths = DesktopPaths.from_env(home=home, workspace=str(workspace))
    created = paths.ensure_dirs()
    written: list[str] = []
    if _write_json_new(paths.config_dir / API_EXAMPLE_NAME, API_EXAMPLE):
        written.append(str(paths.config_dir / API_EXAMPLE_NAME))
    if _write_json_new(paths.config_dir / CUA_EXAMPLE_NAME, CUA_EXAMPLE):
        written.append(str(paths.config_dir / CUA_EXAMPLE_NAME))

    marker_written = False
    if not paths.first_run_marker.is_file():
        report = check_first_run(paths.workspace, home=paths.home)
        marker_payload = {
            "schema": MARKER_SCHEMA,
            "initialized_at": _now_iso(),
            "workspace": str(paths.workspace),
            "desktop_home": str(paths.home),
            "first_run_complete": report["complete"],
            "blockers": report["blockers"],
            "note": (
                "Non-destructive marker; config files and existing data are never "
                "overwritten by initialization."
            ),
        }
        marker_written = _write_json_new(paths.first_run_marker, marker_payload)

    return {
        "created": created,
        "written": written,
        "marker_written": marker_written,
        "first_run": check_first_run(paths.workspace, home=paths.home),
    }


def summary(report: Mapping[str, Any]) -> dict[str, Any]:
    """Compact, secret-free first-run summary for ready/status payloads."""

    checks = report.get("checks") or {}
    model = checks.get("model_config") or {}
    permissions = checks.get("permissions") or {}
    return {
        "schema": FIRST_RUN_SCHEMA,
        "complete": bool(report.get("complete")),
        "blockers": list(report.get("blockers") or []),
        "warnings": list(report.get("warnings") or []),
        "model": {
            "status": str(model.get("status") or ""),
            "mode": str(model.get("mode") or ""),
            "provider": str(model.get("provider") or ""),
            "model": str(model.get("model") or ""),
            "api_key_configured": bool(model.get("api_key_configured")),
        },
        "permissions": {
            "enabled": bool(permissions.get("enabled")),
            "allowed_apps_count": len(permissions.get("allowed_apps") or []),
            "approval_mode": str(permissions.get("approval_mode") or "manual"),
        },
    }


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Partner desktop first-run check/init")
    parser.add_argument("--workspace", default="")
    parser.add_argument("--home", default="")
    parser.add_argument("--init", action="store_true", help="create dirs/examples/marker (non-destructive)")
    args = parser.parse_args(argv)
    try:
        paths = DesktopPaths.from_env(home=args.home or None, workspace=args.workspace or None)
        if args.init:
            result = init_first_run(paths.workspace, home=paths.home)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["first_run"]["complete"] else 1
        report = check_first_run(paths.workspace, home=paths.home)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["complete"] else 1
    except Exception as exc:  # noqa: BLE001 - CLI reports explicit error
        print(json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
