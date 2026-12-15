"""HTTP API for Computer Use (CUA): pairing, bridge protocol, approvals, audit.

Web routes require a browser session (and CSRF for writes via ``install_auth``).
Bridge routes authenticate with ``X-CUA-Bridge-Token``; ``/api/cua/bridge/*`` is
CSRF-exempt in ``partner.web.auth`` because a bridge is not a browser session.
The bridge can never approve its own action.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from partner.cua.config import cua_enabled, load_config
from partner.cua.errors import CuaError
from partner.cua.fingerprint import model_fingerprint as resolve_model_fingerprint
from partner.cua.service import get_cua_service


def _workspace() -> Path:
    from flask import current_app

    raw = (current_app.config.get("PARTNER_WORKSPACE")
           or os.environ.get("PARTNER_WORKSPACE") or "~/partner_workspace")
    return Path(raw).expanduser().resolve()


def register_cua_routes(app: Any) -> None:
    from flask import jsonify, request, send_file, session

    @app.errorhandler(CuaError)
    def _cua_error(exc: CuaError):  # noqa: ANN202
        return jsonify({"error": exc.code, "message": exc.message}), exc.status

    def _subject() -> dict[str, Any]:
        claims = session.get("subject")
        if not isinstance(claims, dict) or not claims.get("subject_id"):
            raise CuaError("unauthorized", "web session required", 401)
        return claims

    def _service():
        return get_cua_service(_workspace())

    def _require_enabled() -> dict[str, Any]:
        config = load_config(_workspace())
        if not (config.get("enabled") and config.get("allowed_apps")):
            raise CuaError("cua_disabled", "computer use is disabled", 404)
        return config

    def _bridge_token() -> str:
        token = request.headers.get("X-CUA-Bridge-Token", "").strip()
        if token:
            return token
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[len("Bearer "):].strip()
        return ""

    # -- web session APIs ---------------------------------------------------
    @app.get("/api/cua/status")
    def cua_status():
        _subject()
        service = _service()
        config = load_config(_workspace())
        if not (config.get("enabled") and config.get("allowed_apps")):
            return {"enabled": False, "allowed_apps": [], "allowed_actions": [],
                    "pending_approvals": 0, "bridge": None}
        value = service.status()
        value["enabled"] = True
        return value

    @app.post("/api/cua/pairing-token")
    def cua_pairing_token():
        claims = _subject()
        _require_enabled()
        service = _service()
        return service.create_pairing_token(created_by=str(claims.get("subject_id") or "web"))

    @app.get("/api/cua/approvals")
    def cua_approvals():
        _subject()
        _require_enabled()
        service = _service()
        app_id = str(request.args.get("app") or "")
        session_id = str(request.args.get("session_id") or "")
        return {"approvals": service.list_approvals(app=app_id, session_id=session_id),
                "server_time": time.time()}

    @app.post("/api/cua/approvals/<action_id>")
    def cua_approval_decide(action_id: str):
        claims = _subject()
        _require_enabled()
        payload = request.get_json(silent=True) or {}
        allow = payload.get("allow")
        if not isinstance(allow, bool):
            return {"error": "allow must be a boolean"}, 400
        service = _service()
        record = service.approve(
            action_id, allow,
            decided_by=str(claims.get("display_name") or claims.get("subject_id") or "web"),
            reason=str(payload.get("reason") or ""),
        )
        return record

    @app.post("/api/cua/actions")
    def cua_request_action():
        """Create a pending CUA action from the authenticated web session.

        It only queues an approval request; execution still requires an explicit
        human approval and a paired bridge.  Used by operator UI and for live
        bridge verification without a model tool call.
        """
        claims = _subject()
        _require_enabled()
        payload = request.get_json(silent=True) or {}
        app_id = str(payload.get("app") or "")
        action = str(payload.get("action") or "")
        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        session_id = str(payload.get("session_id") or claims.get("subject_id") or "default")
        record = _service().request_action(
            call_id=str(payload.get("call_id") or f"web-{int(time.time() * 1000)}"),
            app=app_id, action=action, params=params, session_id=session_id,
            model_fingerprint=resolve_model_fingerprint(
                _workspace(), requested_model=str(payload.get("model") or "")),
        )
        return record, 201

    @app.get("/api/cua/actions")
    def cua_actions():
        _subject()
        _require_enabled()
        limit = min(max(int(request.args.get("limit") or 100), 1), 500)
        return {"actions": _service().list_actions(
            status=str(request.args.get("status") or ""),
            app=str(request.args.get("app") or ""),
            session_id=str(request.args.get("session_id") or ""),
            limit=limit)}

    @app.get("/api/cua/actions/<action_id>")
    def cua_action(action_id: str):
        _subject()
        _require_enabled()
        action = _service().get_action(action_id)
        if action is None:
            raise CuaError("action_not_found", "action not found", 404)
        return {"action": action, "events": _service().events(action_id=action_id, limit=100)}

    @app.post("/api/cua/actions/<action_id>/cancel")
    def cua_action_cancel(action_id: str):
        claims = _subject()
        _require_enabled()
        payload = request.get_json(silent=True) or {}
        return _service().cancel(
            action_id,
            actor=str(claims.get("display_name") or claims.get("subject_id") or "web"),
            reason=str(payload.get("reason") or ""),
        )

    @app.get("/api/cua/actions/<action_id>/screenshot")
    def cua_action_screenshot(action_id: str):
        _subject()
        _require_enabled()
        service = _service()
        action = service.get_action(action_id)
        if not action or not action.get("screenshot"):
            raise CuaError("screenshot_not_found", "screenshot not found", 404)
        path = Path(str(action["screenshot"].get("path") or "")).resolve()
        artifact_root = (service.workspace / str(load_config(_workspace())["artifact_relative"])).resolve()
        if artifact_root not in path.parents or not path.is_file():
            raise CuaError("screenshot_not_found", "screenshot artifact missing", 404)
        return send_file(str(path), mimetype="image/png", as_attachment=False,
                         download_name=f"{action_id}.png")

    @app.get("/api/cua/events")
    def cua_events():
        _subject()
        _require_enabled()
        limit = min(max(int(request.args.get("limit") or 100), 1), 500)
        return {"events": _service().events(
            action_id=str(request.args.get("action_id") or ""), limit=limit)}

    # -- bridge protocol (token auth, no web session) -----------------------
    @app.post("/api/cua/bridge/register")
    def cua_bridge_register():
        _require_enabled()
        payload = request.get_json(silent=True) or {}
        pairing_token = str(payload.get("pairing_token") or req_pairing())
        if not pairing_token:
            raise CuaError("invalid_pairing_token", "pairing_token is required", 401)
        receipt = _service().register_bridge(pairing_token, payload)
        return receipt, 201

    @app.post("/api/cua/bridge/heartbeat")
    def cua_bridge_heartbeat():
        _require_enabled()
        payload = request.get_json(silent=True) or {}
        return _service().heartbeat(_bridge_token(), payload)

    @app.get("/api/cua/bridge/poll")
    def cua_bridge_poll():
        _require_enabled()
        try:
            wait = float(request.args.get("wait") or 0.0)
        except (TypeError, ValueError):
            wait = 0.0
        action = _service().poll_action(_bridge_token(), wait=wait)
        return {"action": action}

    @app.post("/api/cua/bridge/actions/<action_id>/result")
    def cua_bridge_result(action_id: str):
        _require_enabled()
        payload = request.get_json(silent=True) or {}
        return _service().submit_result(_bridge_token(), action_id, payload)


def req_pairing() -> str:
    from flask import request

    return str(request.headers.get("X-CUA-Pairing-Token", "") or "").strip()


__all__ = ["register_cua_routes"]
