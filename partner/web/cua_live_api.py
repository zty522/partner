"""Authenticated live CUA console state, SSE and cancellation routes.

This module is deliberately additive: it projects the existing ``CuaService``
action/audit state and never creates a second execution or approval path.
"""
from __future__ import annotations

import base64
import json
import threading
import time
from pathlib import Path
from typing import Any, Mapping

from partner.cua.config import cua_engine, cua_engine_mode, load_config
from partner.cua.errors import CuaError
from partner.cua.service import get_cua_service

_LOCK = threading.RLock()
_FRAMES: dict[str, dict[str, Any]] = {}
_MAX_ACTIONS = 100
# number of open /api/cua/live/stream subscribers (live console viewers)
_VIEWERS = {"n": 0}


def _workspace() -> Path:
    from flask import current_app
    return Path(str(current_app.config.get("PARTNER_WORKSPACE") or "~/partner_workspace")).expanduser().resolve()


def _subject() -> dict[str, Any]:
    from flask import session
    claims = session.get("subject")
    if not isinstance(claims, dict) or not claims.get("subject_id"):
        raise CuaError("unauthorized", "web session required", 401)
    return claims


def _service():
    return get_cua_service(_workspace())


def _frame_key(workspace: Path) -> str:
    return str(workspace.resolve())


def _job_for_cua_session(workspace: Path, session_id: str) -> str:
    """Resolve the owning job for a CUA session id (``cua:job:<id>`` or ``cua:msg_<mid>``)."""
    sid = str(session_id or "").strip()
    if not sid:
        return ""
    if sid.startswith("cua:job:"):
        return sid[len("cua:job:"):]
    if not sid.startswith("cua:"):
        return ""
    message_id = sid[4:]
    try:
        conv_dir = workspace / "conversations"
        for path in sorted(conv_dir.glob("conv_*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 - skip unreadable conversations
                continue
            for message in data.get("messages") or []:
                if str(message.get("message_id") or "") == message_id:
                    extra = message.get("extra") or {}
                    job_id = str(extra.get("job_id") or "")
                    if job_id:
                        return job_id
    except OSError:
        return ""
    return ""


def _screenshot_url(action: Mapping[str, Any]) -> str:
    action_id = str(action.get("action_id") or "")
    shot = action.get("screenshot")
    if action_id and isinstance(shot, Mapping) and shot.get("path"):
        return f"/api/cua/actions/{action_id}/screenshot"
    return ""


def _summarize(value: Any, limit: int = 300) -> str:
    if isinstance(value, Mapping):
        value = value.get("summary") or value.get("message") or value.get("error") or value
    text = str(value or "").replace("\n", " ").strip()
    return text[:limit]


def _project_action(action: Mapping[str, Any]) -> dict[str, Any]:
    created = float(action.get("created_at") or 0)
    finished = float(action.get("finished_at") or 0)
    elapsed = action.get("elapsed_ms")
    if elapsed is None and created and finished:
        elapsed = int(max(0.0, finished - created) * 1000)
    return {
        "action_id": str(action.get("action_id") or ""),
        "app": str(action.get("app") or ""),
        "action": str(action.get("action") or ""),
        "verb": str(action.get("action") or ""),
        "status": str(action.get("status") or ""),
        "decided_by": str(action.get("decided_by") or ""),
        "elapsed_ms": int(elapsed or 0),
        "result": _summarize(action.get("result") or action.get("error")),
        "timestamp": finished or created or time.time(),
        "screenshot_url": _screenshot_url(action),
        "session_id": str(action.get("session_id") or ""),
    }


def _snapshot() -> dict[str, Any]:
    ws = _workspace()
    service = _service()
    config = load_config(ws)
    actions = service.list_actions(limit=_MAX_ACTIONS)
    projected = [_project_action(row) for row in actions]
    latest = projected[-1] if projected else {}
    active = [row for row in projected if row["status"] in {"pending_approval", "approved", "queued", "running"}]
    frame = _FRAMES.get(_frame_key(ws), {})
    model = str(latest.get("model_fingerprint") or "")
    return {
        "session_id": str(latest.get("session_id") or ""),
        "job_id": "",
        "conversation_id": "",
        "model": model or str(config.get("planner_model") or ""),
        "engine": cua_engine(ws),
        "mode": cua_engine_mode(ws),
        "status": "running" if active else ("completed" if projected else "idle"),
        "actions": projected[-50:],
        "recent_actions": projected[-20:],
        "planner_rounds": [],
        "frame": dict(frame) if frame else None,
        "last_frame": dict(frame) if frame else None,
        "bridge": service.status().get("bridge"),
        "viewers": int(_VIEWERS["n"]),
        "updated_at": time.time(),
    }


def _sse(data: Mapping[str, Any], event: str = "state") -> str:
    import json
    return f"event: {event}\ndata: {json.dumps(dict(data), ensure_ascii=False)}\n\n"


def register_cua_live_routes(app: Any) -> None:
    from flask import Response, jsonify, request, send_file, stream_with_context

    @app.get("/cua-live")
    def cua_live_page():
        _subject()
        return send_file(str(Path(__file__).with_name("cua_live_static.html")), mimetype="text/html")

    @app.get("/api/cua/live/state")
    def cua_live_state():
        bridge_token = str(request.headers.get("X-CUA-Bridge-Token") or "").strip()
        if bridge_token:
            _service()._bridge_for(bridge_token)
        else:
            _subject()
        return jsonify(_snapshot())

    @app.get("/api/cua/live/stream")
    def cua_live_stream():
        _subject()
        def stream():
            previous = ""
            with _LOCK:
                _VIEWERS["n"] += 1
            try:
                while True:
                    state = _snapshot()
                    digest = json.dumps(state, ensure_ascii=False, sort_keys=True, default=str)
                    if digest != previous:
                        previous = digest
                        yield _sse(state, "state")
                    else:
                        yield ": heartbeat\n\n"
                    time.sleep(0.75)
            except GeneratorExit:
                return
            finally:
                with _LOCK:
                    _VIEWERS["n"] = max(0, _VIEWERS["n"] - 1)
        return Response(stream_with_context(stream()), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/cua/live/cancel")
    def cua_live_cancel():
        _subject()
        payload = request.get_json(silent=True) or {}
        reason = str(payload.get("reason") or "cancelled from live console")
        rows = _service().list_actions(limit=_MAX_ACTIONS)
        active_rows = [row for row in rows if row.get("status") in {"pending_approval", "approved", "queued", "running"}]
        target_session = str(payload.get("session_id") or "")
        if not target_session and active_rows:
            target_session = str(active_rows[-1].get("session_id") or "")
        cancelled = []
        for row in active_rows:
            if target_session and str(row.get("session_id") or "") != target_session:
                continue
            try:
                cancelled.append(_service().cancel(str(row.get("action_id") or ""), actor="web-live", reason=reason))
            except Exception:
                continue
        return jsonify({"ok": True, "cancelled": [_project_action(row) for row in cancelled], "state": _snapshot()})

    @app.post("/api/cua/live/frame")
    @app.post("/api/cua/bridge/live/frame")
    def cua_live_frame():
        bridge_token = str(request.headers.get("X-CUA-Bridge-Token") or "").strip()
        if request.path == "/api/cua/bridge/live/frame" and not bridge_token:
            raise CuaError("bridge_auth_required", "bridge token required", 401)
        if bridge_token:
            _service()._bridge_for(bridge_token)  # token validation; no approval side effect
            _service().heartbeat(bridge_token, {})
        else:
            _subject()
        payload = request.get_json(silent=True) or {}
        data = str(payload.get("data_url") or payload.get("jpeg_base64") or "")
        if data.startswith("data:"):
            data = data.split(",", 1)[-1]
        try:
            raw = base64.b64decode(data, validate=True)
        except Exception as exc:
            raise CuaError("invalid_frame", "frame must be base64 JPEG/PNG", 400) from exc
        if len(raw) > 2 * 1024 * 1024:
            raise CuaError("frame_too_large", "frame exceeds 2 MiB", 413)
        if not (raw.startswith(b"\xff\xd8") or raw.startswith(b"\x89PNG")):
            raise CuaError("invalid_frame", "frame must be JPEG or PNG", 400)
        now = time.time()
        frame = {"data_url": str(payload.get("data_url") or ("data:image/jpeg;base64," + data)),
                 "at": now, "source": str(payload.get("source") or "bridge")[:40]}
        with _LOCK:
            _FRAMES[_frame_key(_workspace())] = frame
        return jsonify({"ok": True, "at": now})

    @app.post("/api/cua/bridge/stop")
    def cua_bridge_stop():
        """Bridge-authenticated user stop (Esc×2) / yield (real user input).

        Cancels the in-flight/queued action(s) so the planner stops on a
        cancelled action, and requests the job cancel so a turn between rounds
        (or waiting on the model) also stops.  The bridge holds no web session
        and authenticates with its bridge token only.
        """
        bridge_token = str(request.headers.get("X-CUA-Bridge-Token") or "").strip()
        if not bridge_token:
            raise CuaError("bridge_auth_required", "bridge token required", 401)
        service = _service()
        service._bridge_for(bridge_token)
        try:
            service.heartbeat(bridge_token, {})
        except Exception:  # noqa: BLE001 - liveness refresh is best effort
            pass
        payload = request.get_json(silent=True) or {}
        kind = str(payload.get("kind") or "stop").strip().lower()
        if kind not in {"stop", "yield"}:
            raise CuaError("invalid_stop_kind", "kind must be 'stop' or 'yield'", 400)
        reason = str(payload.get("reason") or ("user_stop: Esc x2" if kind == "stop" else "user_yield: real user input"))[:160]
        action_id = str(payload.get("action_id") or "").strip()
        session_id = str(payload.get("session_id") or "").strip()
        rows = service.list_actions(limit=_MAX_ACTIONS)
        active = [row for row in rows if row.get("status") in {"pending_approval", "approved", "queued", "running"}]
        cancelled = []
        for row in active:
            row_id = str(row.get("action_id") or "")
            row_session = str(row.get("session_id") or "")
            if action_id and row_id != action_id:
                continue
            if not action_id and session_id and row_session != session_id:
                continue
            try:
                cancelled.append(_project_action(service.cancel(row_id, actor="bridge:" + kind, reason=reason)))
            except Exception:  # noqa: BLE001 - keep cancelling the rest
                continue
        effective_session = session_id or str((active[-1] if active else {}).get("session_id") or "")
        job_id = str(payload.get("job_id") or "").strip() or _job_for_cua_session(_workspace(), effective_session)
        job_cancelled = False
        if job_id:
            try:
                from partner.index.job_repository import init as _init_repo
                job_cancelled = bool(_init_repo(_workspace()).request_cancel(job_id, actor="bridge:" + kind))
            except Exception:  # noqa: BLE001 - optional turn-level stop
                job_cancelled = False
        return jsonify({"ok": True, "kind": kind, "cancelled": cancelled, "job_id": job_id,
                        "job_cancel_requested": job_cancelled, "state": _snapshot()})


__all__ = ["register_cua_live_routes"]
