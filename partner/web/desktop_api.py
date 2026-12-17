"""Desktop HTTP API (``/api/desktop/*``) — additive read/act endpoints.

Wired into the Flask app by the root integration via
``register_desktop_routes(app)``; these routes are additive and do not change
any existing route.  Authentication matches the rest of the web app:

* every route requires a browser session (the desktop core binds loopback and
  ``run_partner_web.py`` enables ``PARTNER_WEB_LOCAL_AUTOLOGIN`` for loopback);
* ``POST`` routes require the normal ``X-CSRF`` token — this module deliberately
  does **not** add any CSRF exemption;
* workspace and desktop-home paths are server-controlled; request bodies can
  never override them.

Endpoints
---------
``GET  /api/desktop/status``              local core + first-run + launcher + remote snapshot
``GET  /api/desktop/first-run``           read-only first-run checks
``POST /api/desktop/first-run/init``      non-destructive dirs/examples/marker init
``GET  /api/desktop/remote/status``       explicit remote state (never auto-connects)
``POST /api/desktop/remote/connect``      explicit remote connect intent (loopback-only)
``POST /api/desktop/remote/disconnect``   clear the in-memory remote connection
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

DESKTOP_API_VERSION = 1
STATUS_SCHEMA = "partner.desktop.status/v1"

_CONNECT_FIELDS = frozenset({"base_url", "profile", "token", "remember_token", "label", "timeout"})
_DISCONNECT_FIELDS = frozenset({"forget_token"})
_FORBIDDEN_FIELDS = frozenset({
    "workspace", "home", "desktop_home", "cache_dir", "cache_root", "config_path",
    "token_file", "install_dir", "root",
})


def _workspace() -> Path:
    from flask import current_app

    raw = (current_app.config.get("PARTNER_WORKSPACE")
           or os.environ.get("PARTNER_WORKSPACE") or "~/partner_workspace")
    return Path(str(raw)).expanduser().resolve()


def _desktop_home() -> Path:
    from partner.desktop.paths import default_desktop_home, resolve_desktop_home

    raw = str(os.environ.get("PARTNER_DESKTOP_HOME") or "").strip()
    if raw:
        return resolve_desktop_home(raw)
    return default_desktop_home()


def _paths():
    from partner.desktop.paths import DesktopPaths

    return DesktopPaths.from_env(home=_desktop_home(), workspace=_workspace())


def _claims() -> Optional[dict[str, Any]]:
    from flask import session

    claims = session.get("subject")
    if isinstance(claims, dict) and claims.get("subject_id"):
        return claims
    return None


def _unauthorized():
    from flask import jsonify

    return jsonify({"ok": False, "error": "web session required", "auth": "session"}), 401


def _error(message: str, status: int, **extra: Any):
    from flask import jsonify

    return jsonify({"ok": False, "error": message, **extra}), status


def _remote_manager(home: Path, workspace: Path):
    """Indirection so tests can inject a manager with a fake host client."""

    from partner.desktop.remote import get_remote_manager

    return get_remote_manager(home, workspace=workspace)


def _is_loopback_host(host: str) -> bool:
    raw = str(host or "").strip().lower()
    if raw.startswith("["):
        raw = raw[1:].split("]", 1)[0]
    elif raw.count(":") == 1:
        raw = raw.split(":", 1)[0]
    return raw in {"127.0.0.1", "localhost", "::1"}


def _safe_first_run(paths: Any) -> dict[str, Any]:
    from partner.desktop.first_run import check_first_run

    try:
        return check_first_run(paths.workspace, home=paths.home)
    except Exception as exc:  # noqa: BLE001 - status must stay available
        return {
            "schema": "partner.desktop.first_run/v1",
            "complete": False,
            "blockers": ["first_run_check_failed"],
            "warnings": [],
            "error": f"{type(exc).__name__}: {exc}",
        }


def register_desktop_routes(app: Any) -> None:
    """Register ``/api/desktop/*`` on ``app`` (idempotent; additive)."""

    from flask import jsonify, request

    for rule in app.url_map.iter_rules():
        if str(rule) == "/api/desktop/status":
            return

    @app.get("/api/desktop/status")
    def desktop_status():  # noqa: ANN202
        claims = _claims()
        if claims is None:
            return _unauthorized()
        from partner.desktop.launcher import desktop_launch_contract, ready_summary

        paths = _paths()
        ready = ready_summary(paths.ready_file)
        if ready.get("present"):
            ready["workspace_matches"] = (
                str(ready.get("workspace") or "") == str(paths.workspace)
            )
        try:
            manager = _remote_manager(paths.home, paths.workspace)
            remote = manager.status()
        except Exception as exc:  # noqa: BLE001 - explicit status, never a crash
            remote = {
                "schema": "partner.desktop.remote_status/v1",
                "state": "failed",
                "configured": False,
                "last_error": f"{type(exc).__name__}: {exc}",
                "message": "remote status could not be read; local core unaffected",
            }
        request_host = str(getattr(request, "host", "") or "")
        return jsonify({
            "ok": True,
            "schema": STATUS_SCHEMA,
            "api_version": DESKTOP_API_VERSION,
            "mode": "local",
            "local_first": True,
            "core": {
                "healthy": True,
                "url": str(getattr(request, "host_url", "") or ""),
                "loopback_request": _is_loopback_host(request_host),
                "workspace": str(paths.workspace),
                "desktop_home": str(paths.home),
                "runtime": "existing web + executor processes (no second runtime)",
            },
            "workspace": str(paths.workspace),
            "desktop_home": str(paths.home),
            "paths": paths.to_summary(),
            "first_run": _safe_first_run(paths),
            "launcher": ready,
            "remote": remote,
            "protocol": desktop_launch_contract(),
            "session": {
                "subject_id": str(claims.get("subject_id") or ""),
                "display_name": str(claims.get("display_name") or ""),
            },
        })

    @app.get("/api/desktop/first-run")
    def desktop_first_run_check():  # noqa: ANN202
        claims = _claims()
        if claims is None:
            return _unauthorized()
        from partner.desktop.first_run import check_first_run

        paths = _paths()
        try:
            report = check_first_run(paths.workspace, home=paths.home)
        except Exception as exc:  # noqa: BLE001
            return _error(f"first-run check failed: {type(exc).__name__}: {exc}", 500)
        return jsonify({"ok": True, "schema": "partner.desktop.first_run_response/v1",
                        "first_run": report})

    @app.post("/api/desktop/first-run/init")
    def desktop_first_run_init():  # noqa: ANN202
        claims = _claims()
        if claims is None:
            return _unauthorized()
        body = request.get_json(silent=True)
        if body is not None and not isinstance(body, dict):
            return _error("request body must be a JSON object", 400)
        body = body or {}
        forbidden = sorted(set(body) & _FORBIDDEN_FIELDS)
        if forbidden:
            return _error(
                "workspace/home paths are server-controlled; request overrides are not accepted: "
                + ", ".join(forbidden),
                400,
            )
        from partner.desktop.first_run import init_first_run

        paths = _paths()
        try:
            result = init_first_run(paths.workspace, home=paths.home)
        except OSError as exc:
            return _error(f"first-run init failed: {type(exc).__name__}: {exc}", 500)
        return jsonify({
            "ok": True,
            "schema": "partner.desktop.first_run_init_response/v1",
            "created": result["created"],
            "written": result["written"],
            "marker_written": result["marker_written"],
            "first_run": result["first_run"],
        })

    @app.get("/api/desktop/remote/status")
    def desktop_remote_status():  # noqa: ANN202
        claims = _claims()
        if claims is None:
            return _unauthorized()
        paths = _paths()
        try:
            manager = _remote_manager(paths.home, paths.workspace)
            remote = manager.status()
        except Exception as exc:  # noqa: BLE001
            return _error(f"remote status failed: {type(exc).__name__}: {exc}", 500)
        return jsonify({"ok": True, "schema": "partner.desktop.remote_status_response/v1",
                        "remote": remote})

    @app.post("/api/desktop/remote/connect")
    def desktop_remote_connect():  # noqa: ANN202
        claims = _claims()
        if claims is None:
            return _unauthorized()
        body = request.get_json(silent=True)
        if body is None:
            body = {}
        if not isinstance(body, dict):
            return _error("request body must be a JSON object", 400)
        unknown = sorted(set(body) - _CONNECT_FIELDS)
        if unknown:
            return _error("unsupported field(s): " + ", ".join(unknown), 400)
        base_url = body.get("base_url", "")
        profile = body.get("profile", "")
        token = body.get("token", "")
        label = body.get("label", "")
        remember_token = body.get("remember_token", False)
        timeout = body.get("timeout")
        if not isinstance(base_url, str) or not isinstance(profile, str) or not isinstance(token, str):
            return _error("base_url/profile/token must be strings", 400)
        if not isinstance(label, str):
            return _error("label must be a string", 400)
        if not isinstance(remember_token, bool):
            return _error("remember_token must be a boolean", 400)
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                return _error("timeout must be a number", 400)
            if not (0.1 <= float(timeout) <= 120.0):
                return _error("timeout must be between 0.1 and 120 seconds", 400)
        if len(token) > 512:
            return _error("token is too long", 400)
        if len(base_url) > 512:
            return _error("base_url is too long", 400)
        if len(label) > 80:
            return _error("label is too long", 400)

        from partner.desktop.paths import DesktopPathError
        from partner.desktop.remote import RemoteError

        paths = _paths()
        try:
            manager = _remote_manager(paths.home, paths.workspace)
        except Exception as exc:  # noqa: BLE001
            return _error(f"remote manager unavailable: {type(exc).__name__}: {exc}", 500)
        try:
            manager.connect(
                base_url=base_url,
                profile=profile,
                token=token,
                remember_token=remember_token,
                label=label,
                timeout=float(timeout) if timeout is not None else None,
            )
        except DesktopPathError as exc:
            return _error(str(exc), 400, remote=manager.status())
        except RemoteError as exc:
            status = int(getattr(exc, "http_status", 502) or 502)
            return jsonify({"ok": False, "error": str(exc), "remote": manager.status()}), status
        except Exception as exc:  # noqa: BLE001 - explicit failure; never local fallback
            return jsonify({
                "ok": False,
                "error": f"remote connect failed: {type(exc).__name__}: {exc}",
                "remote": manager.status(),
            }), 502
        return jsonify({"ok": True, "remote": manager.status()})

    @app.post("/api/desktop/remote/disconnect")
    def desktop_remote_disconnect():  # noqa: ANN202
        claims = _claims()
        if claims is None:
            return _unauthorized()
        body = request.get_json(silent=True)
        if body is None:
            body = {}
        if not isinstance(body, dict):
            return _error("request body must be a JSON object", 400)
        unknown = sorted(set(body) - _DISCONNECT_FIELDS)
        if unknown:
            return _error("unsupported field(s): " + ", ".join(unknown), 400)
        forget_token = body.get("forget_token", False)
        if not isinstance(forget_token, bool):
            return _error("forget_token must be a boolean", 400)
        paths = _paths()
        try:
            manager = _remote_manager(paths.home, paths.workspace)
            remote = manager.disconnect(forget_token=forget_token)
        except Exception as exc:  # noqa: BLE001
            return _error(f"remote disconnect failed: {type(exc).__name__}: {exc}", 500)
        return jsonify({"ok": True, "remote": remote})


__all__ = ["DESKTOP_API_VERSION", "STATUS_SCHEMA", "register_desktop_routes"]
