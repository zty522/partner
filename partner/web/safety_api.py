"""HTTP API for the safety/risk platform (``/api/safety/*``).

Additive routes; register from ``partner/web/app.py`` with::

    from partner.web.safety_api import register_safety_routes
    register_safety_routes(app)

All routes require a Web session (``session["subject"]``); POSTs additionally
go through the shared CSRF/Origin middleware in ``partner.web.auth``.  The
Host API token is not accepted here and the browser approval flow is not
modified.  Responses are redacted (secrets / private paths) before leaving the
process.

Endpoints
---------
* ``GET  /api/safety/status``             -- policy/budget/audit/kill-switch/remote/integrity summary
* ``GET  /api/safety/audit``              -- hash-chained audit events + verification
* ``GET  /api/safety/decisions``          -- recent authorization decisions (derived from audit)
* ``GET  /api/safety/kill-switch``        -- kill switch + cancel token state
* ``POST /api/safety/kill-switch``        -- engage/release kill switch (reason required to engage)
* ``GET  /api/safety/budget``             -- usage ledger + limits snapshot
* ``GET|POST /api/safety/policy/explain`` -- explain a principal/action/resource decision
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from partner.safety.service import SafetyService, get_safety_service

MAX_AUDIT_LIMIT = 500
DEFAULT_AUDIT_LIMIT = 100


class SafetyApiError(RuntimeError):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _workspace() -> Path:
    from flask import current_app

    raw = (current_app.config.get("PARTNER_WORKSPACE")
           or os.environ.get("PARTNER_WORKSPACE") or "~/partner_workspace")
    return Path(str(raw)).expanduser().resolve()


def _service() -> SafetyService:
    return get_safety_service(_workspace())


def _subject() -> dict[str, Any]:
    from flask import session

    claims = session.get("subject")
    if not isinstance(claims, dict) or not claims.get("subject_id"):
        raise SafetyApiError("unauthorized", "web session required", 401)
    return claims


def _int_arg(value: Any, name: str, *, default: int, minimum: int = 0,
             maximum: int | None = None) -> int:
    if value is None or value == "":
        return default
    try:
        result = int(str(value))
    except (TypeError, ValueError):
        raise SafetyApiError("invalid_parameter", f"{name} must be an integer", 400) from None
    if result < minimum:
        raise SafetyApiError("invalid_parameter", f"{name} must be >= {minimum}", 400)
    if maximum is not None and result > maximum:
        raise SafetyApiError("invalid_parameter", f"{name} must be <= {maximum}", 400)
    return result


def _redact(service: SafetyService, payload: Any) -> Any:
    return service.redact_mapping(payload)


def register_safety_routes(app: Any) -> None:
    try:
        from flask import jsonify, request
    except Exception:  # pragma: no cover - Flask is a web dependency
        return

    @app.errorhandler(SafetyApiError)
    def _safety_api_error(exc: SafetyApiError):  # noqa: ANN202
        return jsonify({"ok": False, "error": exc.code, "message": exc.message}), exc.status

    # -- status -------------------------------------------------------------

    @app.get("/api/safety/status")
    def safety_status():  # noqa: ANN202
        claims = _subject()
        service = _service()
        payload = {"ok": True, "subject_id": str(claims.get("subject_id") or ""),
                   "safety": service.status()}
        return jsonify(_redact(service, payload))

    # -- audit / decisions --------------------------------------------------

    @app.get("/api/safety/audit")
    def safety_audit():  # noqa: ANN202
        _subject()
        service = _service()
        since_seq = _int_arg(request.args.get("since_seq"), "since_seq", default=0)
        limit = _int_arg(request.args.get("limit"), "limit", default=DEFAULT_AUDIT_LIMIT,
                         minimum=1, maximum=MAX_AUDIT_LIMIT)
        prefix = str(request.args.get("event_type") or request.args.get("prefix") or "").strip()
        events = service.audit_read(since_seq=since_seq, limit=limit, event_type_prefix=prefix)
        verify = service.audit.verify(require_anchor=True)
        for event in events:
            if not isinstance(event, dict):
                continue
            if "payload" in event:
                event["payload"] = service.redact_mapping(event["payload"])
        payload = {
            "ok": True,
            "events": events,
            "count": len(events),
            "next_since_seq": (events[-1].get("seq") if events else since_seq),
            "verify": verify,
        }
        return jsonify(_redact(service, payload))

    @app.get("/api/safety/decisions")
    def safety_decisions():  # noqa: ANN202
        _subject()
        service = _service()
        limit = _int_arg(request.args.get("limit"), "limit", default=DEFAULT_AUDIT_LIMIT,
                         minimum=1, maximum=MAX_AUDIT_LIMIT)
        since_seq = _int_arg(request.args.get("since_seq"), "since_seq", default=0)
        effect = str(request.args.get("effect") or "").strip().lower()
        if effect and effect not in {"allow", "ask", "deny"}:
            raise SafetyApiError("invalid_parameter", "effect must be allow/ask/deny", 400)
        events = service.audit_read(since_seq=since_seq, limit=limit,
                                    event_type_prefix="safety.decision")
        if effect:
            per_effect_limit = MAX_AUDIT_LIMIT
            events = service.audit_read(since_seq=since_seq, limit=per_effect_limit,
                                        event_type_prefix="safety.decision")
            events = [event for event in events
                      if str((event.get("payload") or {}).get("effect") or "") == effect][-limit:]
        decisions: list[dict[str, Any]] = []
        for event in events:
            body = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            decisions.append({
                "seq": event.get("seq"),
                "ts": event.get("ts"),
                "principal_id": event.get("principal_id") or event.get("actor"),
                "action": body.get("action", ""),
                "capability": body.get("capability", ""),
                "resource": body.get("resource", ""),
                "effect": body.get("effect", ""),
                "rule": body.get("rule", ""),
                "reason": body.get("reason", ""),
                "role": body.get("role", ""),
                "tool": body.get("tool", ""),
                "job_id": body.get("job_id", ""),
            })
        return jsonify(_redact(service, {"ok": True, "decisions": decisions,
                                         "count": len(decisions),
                                         "verify": service.audit.verify(require_anchor=True)}))

    # -- kill switch --------------------------------------------------------

    @app.get("/api/safety/kill-switch")
    def safety_kill_switch_get():  # noqa: ANN202
        _subject()
        service = _service()
        return jsonify(_redact(service, {"ok": True, "kill_switch": service.kill_switch.status()}))

    @app.post("/api/safety/kill-switch")
    def safety_kill_switch_post():  # noqa: ANN202
        claims = _subject()
        service = _service()
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise SafetyApiError("invalid_body", "JSON object body is required", 400)
        by = str(claims.get("subject_id") or "web")
        action = str(body.get("action") or "").strip().lower()
        engage_raw = body.get("engage")
        if action in {"engage", "release"}:
            engage = action == "engage"
        elif isinstance(engage_raw, bool):
            engage = engage_raw
        else:
            raise SafetyApiError("invalid_body", "provide engage (bool) or action (engage|release)", 400)
        reason = str(body.get("reason") or "").strip()
        if engage:
            if not reason:
                raise SafetyApiError("reason_required", "engaging the kill switch requires a reason", 400)
            state = service.engage_kill_switch(reason=reason, by=by)
            return jsonify(_redact(service, {"ok": True, "action": "engaged",
                                             "kill_switch": state}))
        state = service.release_kill_switch(by=by, reason=reason)
        return jsonify(_redact(service, {"ok": True, "action": "released",
                                         "kill_switch": state}))

    # -- budget -------------------------------------------------------------

    @app.get("/api/safety/budget")
    def safety_budget():  # noqa: ANN202
        _subject()
        service = _service()
        job_id = str(request.args.get("job_id") or "").strip()[:120]
        tree_id = str(request.args.get("tree_id") or "").strip()[:120]
        principal_id = str(request.args.get("principal_id") or "").strip()[:120]
        snapshot = service.budget_status(job_id=job_id, tree_id=tree_id,
                                         principal_id=principal_id)
        return jsonify(_redact(service, {"ok": True, "budget": snapshot}))

    # -- policy explain -----------------------------------------------------

    def _explain_payload(principal: Any, action: Any, resource: Any,
                         context: Any) -> dict[str, Any]:
        service = _service()
        action_text = str(action or "").strip()
        if not action_text:
            raise SafetyApiError("invalid_parameter", "action is required", 400)
        if len(action_text) > 120:
            raise SafetyApiError("invalid_parameter", "action is too long", 400)
        principal_text = str(principal or "main").strip() or "main"
        if len(principal_text) > 120:
            raise SafetyApiError("invalid_parameter", "principal is too long", 400)
        resource_text: Any = resource
        if isinstance(resource, str):
            resource_text = resource[:2000]
        elif resource is not None:
            raise SafetyApiError("invalid_parameter", "resource must be a string", 400)
        ctx: dict[str, Any] = {}
        if context is not None:
            if not isinstance(context, dict):
                raise SafetyApiError("invalid_parameter", "context must be an object", 400)
            allowed = {"job_id", "tree_id", "approval_mode", "app", "cua_action", "action",
                       "params", "extra_apps", "command", "url", "cwd", "paths",
                       "resolved_ips", "depth", "child_count"}
            ctx = {key: value for key, value in context.items() if key in allowed}
            if "approval_mode" in ctx:
                ctx["approval_mode"] = "auto" if str(ctx["approval_mode"]).strip().lower() == "auto" else "manual"
        explained = service.explain(principal_text, action_text, resource_text, ctx)
        return {"ok": True, "explain": explained}

    @app.get("/api/safety/policy/explain")
    def safety_policy_explain_get():  # noqa: ANN202
        _subject()
        service = _service()
        context: dict[str, Any] = {}
        for key in ("job_id", "tree_id", "approval_mode", "app", "cua_action", "command",
                    "url", "cwd"):
            value = request.args.get(key)
            if value is not None:
                context[key] = value
        if "cua_action" in context and "action" not in context:
            context["action"] = context["cua_action"]
        payload = _explain_payload(
            request.args.get("principal") or "main",
            request.args.get("action") or request.args.get("capability"),
            request.args.get("resource"),
            context or None,
        )
        return jsonify(_redact(service, payload))

    @app.post("/api/safety/policy/explain")
    def safety_policy_explain_post():  # noqa: ANN202
        _subject()
        service = _service()
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise SafetyApiError("invalid_body", "JSON object body is required", 400)
        payload = _explain_payload(
            body.get("principal") or body.get("principal_id") or "main",
            body.get("action") or body.get("capability"),
            body.get("resource"),
            body.get("context"),
        )
        return jsonify(_redact(service, payload))


__all__ = ["SafetyApiError", "register_safety_routes"]
