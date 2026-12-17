"""HTTP API for Partner-native subagents (``/api/subagents/*``).

Additive surface over :class:`partner.subagents.manager.SubagentManager`.  The
app factory (``partner/web/app.py``) registers these routes after
``install_auth``; POSTs therefore inherit the existing session/Origin/CSRF
checks (``X-CSRF`` header) exactly like ``/api/agent/*`` and ``/api/cua/*``.

Routes
------

=====================================================  ==========================================
Method + path                                           Purpose
=====================================================  ==========================================
``GET  /api/subagents``                                 list children + parents + pending approvals
``POST /api/subagents``                                 spawn a child (non-blocking) -> 201
``GET  /api/subagents/approvals``                       parent/human approval queue
``GET  /api/subagents/approvals/<approval_id>``         one approval
``POST /api/subagents/approvals/<approval_id>``         decide approve/reject (+ reason/feedback)
``GET  /api/subagents/audit``                           audit trail (spawn/message/approval/...)
``GET  /api/subagents/<agent_ref>``                     child detail + messages + audit
``GET  /api/subagents/<agent_ref>/result``              accepted result or pending status
``GET  /api/subagents/<agent_ref>/messages``            parent/child message log
``POST /api/subagents/<agent_ref>/messages``            send/steer (+``continue_child``)
``POST /api/subagents/<agent_ref>/send``                alias of messages
``POST /api/subagents/<agent_ref>/interrupt``           stop current turn (retryable, idempotent)
``POST /api/subagents/<agent_ref>/cancel``              cancel child + withdraw approval (idempotent)
``POST /api/subagents/<agent_ref>/retry``               start another attempt
``POST /api/subagents/<agent_ref>/pause``               pause running child
``POST /api/subagents/<agent_ref>/resume``              resume paused child
``POST /api/subagents/<agent_ref>/continue``            send feedback back to rejected child
``POST /api/subagents/<agent_ref>/close``               close accepted/rejected child (``done``)
``POST /api/subagents/<agent_ref>/wait``                explicit optional wait (capped 30s)
=====================================================  ==========================================

``<agent_ref>`` is a child id (``sub_...``) or its tree name (``parent/child``).
``actor`` on approval decisions is ``"parent"`` by default; high-risk results
(``requires_human``) reject parent-role decisions with 409
``ERR_HUMAN_APPROVAL_REQUIRED`` and require ``{"actor": "human"}``.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from partner.subagents.models import (
    ERR_VALIDATION,
    ERROR_HTTP_STATUS,
    SubagentError,
)

_log = logging.getLogger("partner.web.subagent_api")

#: Process-wide manager registry, keyed by resolved workspace path.
_MANAGERS: Dict[str, Any] = {}
_MANAGERS_LOCK = threading.RLock()


def _workspace() -> Path:
    from flask import current_app

    raw = (
        current_app.config.get("PARTNER_WORKSPACE")
        or os.environ.get("PARTNER_WORKSPACE")
        or "~/partner_workspace"
    )
    return Path(raw).expanduser().resolve()


def _workspace_key(workspace: Any = None) -> str:
    if workspace is None:
        return str(_workspace())
    return str(Path(workspace).expanduser().resolve())


def get_subagent_manager(workspace: Any = None, *, runner: Any = None, **kwargs: Any):
    """Return the process-wide manager for ``workspace`` (created lazily)."""
    from partner.subagents import SubagentManager

    key = _workspace_key(workspace)
    with _MANAGERS_LOCK:
        manager = _MANAGERS.get(key)
        if manager is None:
            manager = SubagentManager(key, runner=runner, **kwargs)
            _MANAGERS[key] = manager
        return manager


def install_subagent_manager(workspace: Any, manager: Any) -> None:
    """Inject a manager for a workspace (tests / custom runner wiring)."""
    key = _workspace_key(workspace)
    with _MANAGERS_LOCK:
        _MANAGERS[key] = manager


def reset_subagent_api_state(workspace: Any = None, *, shutdown: bool = True) -> None:
    """Drop cached managers (tests / hot reload); optionally stop their workers."""
    with _MANAGERS_LOCK:
        if workspace is None:
            items = list(_MANAGERS.items())
            _MANAGERS.clear()
        else:
            key = _workspace_key(workspace)
            manager = _MANAGERS.pop(key, None)
            items = [(key, manager)] if manager is not None else []
    if shutdown:
        for _key, manager in items:
            try:
                manager.shutdown(stop_workers=True)
            except Exception:  # noqa: BLE001 - teardown must not raise
                pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _payload() -> Dict[str, Any]:
    from flask import request

    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def _error_response(exc: SubagentError):
    code = str(getattr(exc, "code", "") or ERR_VALIDATION)
    status = ERROR_HTTP_STATUS.get(code, 400)
    return {"error": str(exc), "code": code}, status


def _unexpected(exc: Exception, where: str):
    _log.exception("subagent api failure in %s", where)
    return {
        "error": f"{where}: {type(exc).__name__}: {exc}",
        "code": "ERR_SUBAGENT_API",
    }, 500


def _bool_arg(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _int_arg(value: Any, default: int, *, minimum: int = 1, maximum: int = 500) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def register_subagent_routes(app: Any) -> None:
    """Register the additive ``/api/subagents/*`` routes on ``app``."""
    from flask import request

    # -- collection ---------------------------------------------------------

    @app.get("/api/subagents")
    def subagents_list():
        manager = get_subagent_manager()
        args = request.args
        approval_status = str(args.get("approval_status") or "pending")
        if approval_status.lower() == "all":
            approval_status = ""
        try:
            snapshot = manager.snapshot(
                parent_session_id=str(args.get("parent_session_id") or ""),
                parent=str(args.get("parent") or ""),
                status=str(args.get("status") or ""),
                approval_status=approval_status,
                include_approvals=_bool_arg(args.get("include_approvals"), True),
            )
            if _bool_arg(args.get("include_audit"), False):
                snapshot["audit"] = manager.audit(
                    limit=_int_arg(args.get("audit_limit"), 100, maximum=2000))
            return snapshot
        except SubagentError as exc:
            return _error_response(exc)
        except Exception as exc:  # noqa: BLE001
            return _unexpected(exc, "list")

    @app.post("/api/subagents")
    def subagents_spawn():
        manager = get_subagent_manager()
        payload = _payload()
        try:
            view = manager.spawn(
                str(payload.get("prompt") or ""),
                title=str(payload.get("title") or ""),
                parent=str(payload.get("parent") or ""),
                parent_session_id=str(payload.get("parent_session_id") or ""),
                parent_agent=str(payload.get("parent_agent") or ""),
                name=str(payload.get("name") or ""),
                metadata=payload.get("metadata") if isinstance(payload.get("metadata"), dict) else None,
                actor=str(payload.get("actor") or "parent"),
            )
        except SubagentError as exc:
            return _error_response(exc)
        except Exception as exc:  # noqa: BLE001
            return _unexpected(exc, "spawn")
        return {"subagent": view, "server_time": time.time()}, 201

    # -- approvals (registered before the <path:agent_ref> detail route) ----

    @app.get("/api/subagents/approvals")
    def subagents_approvals():
        manager = get_subagent_manager()
        args = request.args
        status = str(args.get("status") or "pending")
        if status.lower() == "all":
            status = ""
        requires_raw = args.get("requires_human")
        requires_human: Optional[bool] = None
        if requires_raw is not None and str(requires_raw).strip() != "":
            requires_human = _bool_arg(requires_raw, False)
        try:
            approvals = manager.list_approvals(
                status=status,
                requires_human=requires_human,
                parent_session_id=str(args.get("parent_session_id") or ""),
                agent=str(args.get("agent") or ""),
            )
        except SubagentError as exc:
            return _error_response(exc)
        except Exception as exc:  # noqa: BLE001
            return _unexpected(exc, "approvals")
        return {"approvals": approvals, "server_time": time.time()}

    @app.get("/api/subagents/approvals/<approval_id>")
    def subagents_approval_get(approval_id: str):
        manager = get_subagent_manager()
        try:
            approval = manager.get_approval(approval_id)
        except SubagentError as exc:
            return _error_response(exc)
        except Exception as exc:  # noqa: BLE001
            return _unexpected(exc, "approval_get")
        return {"approval": approval, "server_time": time.time()}

    @app.post("/api/subagents/approvals/<approval_id>")
    def subagents_approval_decide(approval_id: str):
        manager = get_subagent_manager()
        payload = _payload()
        approve = payload.get("approve")
        if not isinstance(approve, bool):
            return {
                "error": "approve must be a boolean",
                "code": ERR_VALIDATION,
            }, 400
        actor_raw = str(payload.get("actor") or payload.get("role") or "").strip().lower()
        if not actor_raw:
            actor_raw = "human" if _bool_arg(payload.get("as_human"), False) else "parent"
        if actor_raw not in {"parent", "human", "user", "operator", "web"}:
            return {
                "error": "actor must be 'parent' or 'human'",
                "code": ERR_VALIDATION,
            }, 400
        try:
            result = manager.decide(
                approval_id,
                approve,
                reason=str(payload.get("reason") or ""),
                feedback=str(payload.get("feedback") or ""),
                actor=actor_raw,
                decided_by=str(payload.get("decided_by") or ""),
                continue_child=_bool_arg(payload.get("continue_child"), False),
            )
        except SubagentError as exc:
            return _error_response(exc)
        except Exception as exc:  # noqa: BLE001
            return _unexpected(exc, "approval_decide")
        result["server_time"] = time.time()
        return result

    # -- audit --------------------------------------------------------------

    @app.get("/api/subagents/audit")
    def subagents_audit():
        manager = get_subagent_manager()
        args = request.args
        try:
            events = manager.audit(
                agent=str(args.get("agent") or ""),
                action=str(args.get("action") or ""),
                limit=_int_arg(args.get("limit"), 100, minimum=1, maximum=2000),
            )
        except SubagentError as exc:
            return _error_response(exc)
        except Exception as exc:  # noqa: BLE001
            return _unexpected(exc, "audit")
        return {"audit": events, "server_time": time.time()}

    # -- one child ----------------------------------------------------------

    @app.get("/api/subagents/<path:agent_ref>")
    def subagents_get(agent_ref: str):
        manager = get_subagent_manager()
        try:
            payload = manager.get(
                agent_ref,
                include_messages=_bool_arg(request.args.get("include_messages"), True),
                include_audit=_bool_arg(request.args.get("include_audit"), True),
                audit_limit=_int_arg(request.args.get("audit_limit"), 50, maximum=500),
            )
        except SubagentError as exc:
            return _error_response(exc)
        except Exception as exc:  # noqa: BLE001
            return _unexpected(exc, "get")
        payload["server_time"] = time.time()
        return payload

    @app.get("/api/subagents/<path:agent_ref>/result")
    def subagents_result(agent_ref: str):
        manager = get_subagent_manager()
        try:
            result = manager.result(agent_ref)
        except SubagentError as exc:
            return _error_response(exc)
        except Exception as exc:  # noqa: BLE001
            return _unexpected(exc, "result")
        result["server_time"] = time.time()
        return result

    @app.get("/api/subagents/<path:agent_ref>/messages")
    def subagents_messages(agent_ref: str):
        manager = get_subagent_manager()
        try:
            payload = manager.get(agent_ref, include_audit=False)
        except SubagentError as exc:
            return _error_response(exc)
        except Exception as exc:  # noqa: BLE001
            return _unexpected(exc, "messages")
        return {
            "agent": payload["subagent"]["name"],
            "status": payload["subagent"]["status"],
            "messages": payload["messages"],
            "server_time": time.time(),
        }

    def _send(agent_ref: str):
        manager = get_subagent_manager()
        payload = _payload()
        try:
            result = manager.send_message(
                agent_ref,
                str(payload.get("text") or payload.get("message") or ""),
                actor=str(payload.get("actor") or "parent"),
                continue_child=_bool_arg(payload.get("continue_child"), False),
            )
        except SubagentError as exc:
            return _error_response(exc)
        except Exception as exc:  # noqa: BLE001
            return _unexpected(exc, "send")
        result["server_time"] = time.time()
        return result

    @app.post("/api/subagents/<path:agent_ref>/messages")
    def subagents_send_message(agent_ref: str):
        return _send(agent_ref)

    @app.post("/api/subagents/<path:agent_ref>/send")
    def subagents_send_alias(agent_ref: str):
        return _send(agent_ref)

    def _simple_action(agent_ref: str, action: str):
        manager = get_subagent_manager()
        payload = _payload()
        actor = str(payload.get("actor") or "parent")
        reason = str(payload.get("reason") or "")
        feedback = str(payload.get("feedback") or "")
        try:
            if action == "interrupt":
                view = manager.interrupt(agent_ref, actor=actor, reason=reason)
                return {"subagent": view, "server_time": time.time()}
            if action == "cancel":
                view = manager.cancel(agent_ref, actor=actor, reason=reason)
                return {"subagent": view, "server_time": time.time()}
            if action == "retry":
                view = manager.retry(agent_ref, feedback=feedback, actor=actor)
                return {"subagent": view, "server_time": time.time()}
            if action == "pause":
                view = manager.pause(agent_ref, actor=actor)
                return {"subagent": view, "server_time": time.time()}
            if action == "resume":
                view = manager.resume(agent_ref, actor=actor)
                return {"subagent": view, "server_time": time.time()}
            if action == "continue":
                view = manager.continue_child(agent_ref, feedback=feedback, actor=actor)
                return {"subagent": view, "server_time": time.time()}
            if action == "close":
                view = manager.close(agent_ref, actor=actor, reason=reason)
                return {"subagent": view, "server_time": time.time()}
            raise SubagentError(f"unknown action: {action}", code=ERR_VALIDATION)
        except SubagentError as exc:
            return _error_response(exc)
        except Exception as exc:  # noqa: BLE001
            return _unexpected(exc, action)

    for _action in ("interrupt", "cancel", "retry", "pause", "resume", "continue", "close"):
        app.add_url_rule(
            f"/api/subagents/<path:agent_ref>/{_action}",
            endpoint=f"subagents_{_action}",
            view_func=(lambda action: lambda agent_ref: _simple_action(agent_ref, action))(_action),
            methods=["POST"],
        )

    @app.post("/api/subagents/<path:agent_ref>/wait")
    def subagents_wait(agent_ref: str):
        manager = get_subagent_manager()
        payload = _payload()
        raw_timeout = payload.get("timeout_seconds", payload.get("timeout"))
        try:
            timeout = float(raw_timeout) if raw_timeout is not None else manager.config.wait_default_timeout
        except (TypeError, ValueError):
            timeout = manager.config.wait_default_timeout
        timeout = max(0.0, min(30.0, timeout))
        try:
            view = manager.wait_agent(agent_ref, timeout=timeout)
        except SubagentError as exc:
            return _error_response(exc)
        except Exception as exc:  # noqa: BLE001
            return _unexpected(exc, "wait")
        view["server_time"] = time.time()
        return view


__all__ = [
    "get_subagent_manager",
    "install_subagent_manager",
    "register_subagent_routes",
    "reset_subagent_api_state",
]
