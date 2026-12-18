"""Settings overview API (``/api/settings/*``) for the in-app 设置 view.

The 设置 view tells the user where this Partner installation lives (install
directory, workspace, conversation storage) and can open those folders from the
desktop shell.  API provider credentials are edited through ``/api/config/api``
and the remote extension through ``/api/desktop/remote/*``; this module only
adds the read-only overview plus the "open folder" action so the settings page
does not have to guess paths.

Auth matches the rest of the web app: a browser session is required, and the
POST goes through the normal X-CSRF check enforced globally by ``auth.py``.
"""
from __future__ import annotations

import os
import platform as _platform
import subprocess
import sys
from pathlib import Path

from flask import jsonify, request, session

SETTINGS_API_SCHEMA = "partner.web.settings_api/v1"

_OPEN_TARGETS = ("workspace", "conversations", "install", "desktop_home")


def _workspace() -> Path:
    from partner.web.api import _workspace_root

    return Path(_workspace_root()).expanduser()


def _desktop_home(workspace: Path) -> str:
    """The desktop data root (``%LOCALAPPDATA%\\Partner`` on Windows).

    Server deployments keep their workspace at ``~/partner_workspace`` with no
    desktop home; the field is then empty and the UI hides that row.
    """
    raw = str(os.environ.get("PARTNER_DESKTOP_HOME") or "").strip()
    if raw:
        return str(Path(raw).expanduser())
    if workspace.name == "workspace":
        return str(workspace.parent)
    return ""


def _install_dir() -> str:
    """Best-effort install directory (repo checkout or the venv's parent)."""
    root = Path(__file__).resolve().parents[2]
    for marker in ("scripts/install.ps1", "scripts/install.sh", "pyproject.toml"):
        if (root / marker).exists():
            return str(root)
    prefix = Path(sys.prefix)
    if prefix != Path(sys.base_prefix):
        return str(prefix.parent)
    return str(root)


def _conversation_stats(workspace: Path) -> dict:
    root = workspace / "conversations"
    count = 0
    total = 0
    if root.is_dir():
        try:
            for entry in root.iterdir():
                if entry.name.startswith("conv_") and entry.suffix == ".json":
                    count += 1
                    try:
                        total += entry.stat().st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return {"path": str(root), "count": count, "bytes": total}


def _overview() -> dict:
    from partner import __version__

    workspace = _workspace()
    api_path = workspace / "config" / "api.json"
    return {
        "ok": True,
        "schema": SETTINGS_API_SCHEMA,
        "version": str(__version__),
        "platform": {
            "os": _platform.system(),
            "release": _platform.release(),
            "python": _platform.python_version(),
        },
        "install_dir": _install_dir(),
        "workspace": str(workspace),
        "desktop_home": _desktop_home(workspace),
        "conversations": _conversation_stats(workspace),
        "api_config": {"path": str(api_path), "present": api_path.is_file()},
    }


def _open_folder(path: Path) -> tuple[bool, str]:
    target = str(path)
    if not path.is_dir():
        return False, f"目录不存在：{target}"
    try:
        if os.name == "nt":
            os.startfile(target)  # type: ignore[attr-defined]
            return True, ""
        if sys.platform == "darwin":
            subprocess.Popen(["open", target])
            return True, ""
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return False, "服务运行在无图形界面的环境里，无法打开文件夹；请在本机手动打开该路径。"
        subprocess.Popen(
            ["xdg-open", target],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True, ""
    except Exception as exc:  # noqa: BLE001 - report, never crash the settings page
        return False, f"打开失败：{type(exc).__name__}: {exc}"


def _session_ok() -> bool:
    subject = session.get("subject")
    return isinstance(subject, dict) and bool(subject.get("subject_id"))


def _target_paths() -> dict:
    overview = _overview()
    return {
        "workspace": overview["workspace"],
        "conversations": overview["conversations"]["path"],
        "install": overview["install_dir"],
        "desktop_home": overview["desktop_home"],
    }


def register_settings_api_routes(app) -> None:
    @app.get("/api/settings/overview")
    def settings_overview():
        if not _session_ok():
            return jsonify({"ok": False, "error": "web session required", "auth": "session"}), 401
        return jsonify(_overview())

    @app.post("/api/settings/open-folder")
    def settings_open_folder():
        if not _session_ok():
            return jsonify({"ok": False, "error": "web session required", "auth": "session"}), 401
        body = request.get_json(silent=True) or {}
        target = str(body.get("target") or "").strip()
        if target not in _OPEN_TARGETS:
            return jsonify({
                "ok": False,
                "error": "target must be one of: " + ", ".join(_OPEN_TARGETS),
            }), 400
        path = Path(_target_paths()[target])
        opened, error = _open_folder(path)
        payload = {"ok": opened, "opened": opened, "path": str(path), "target": target}
        if error:
            payload["error"] = error
        return jsonify(payload)


__all__ = ["SETTINGS_API_SCHEMA", "register_settings_api_routes"]
