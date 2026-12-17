"""Agent base HTTP API (`/api/agent/*`).

This is the first *working* slice of the new agent base architecture
(2026-12-08):

* ``partner.session``     – append-only session log + pure projections
* ``partner.tools``       – tool pipeline (schema validation, hooks, timeout)
* ``partner.llm.seam``    – replaceable LLM provider (messages + tool calls)
* ``partner.agent.loop``  – minimal tool-using agent loop
* ``partner.agent.registry`` – component protocol v1 registry

The pre-existing chat/work API (``/api/turn``) is untouched; this surface is
additive and is meant to prove the base works end to end before the legacy
chat path is migrated onto it.

Safety: write / execute tools (`fs_write`, `shell_exec`) are gated by the web
approval cards in ``partner.web.approvals``.  ``POST /api/agent/turn`` builds an
``ApprovalStore``-backed provider; when the pipeline reaches such a tool the turn
request blocks until a human clicks 允许/拒绝 on ``GET|POST /api/agent/approvals``.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict

_log = logging.getLogger("partner.web.agent_api")


def _workspace() -> Path:
    from flask import current_app

    raw = current_app.config.get("PARTNER_WORKSPACE") or os.environ.get("PARTNER_WORKSPACE") or "~/partner_workspace"
    return Path(raw).expanduser().resolve()


def _component_root() -> Path:
    return Path(__file__).resolve().parent.parent / "components"


def _session(workspace: Path, session_id: str = ""):
    from partner.session import SessionLog

    if session_id:
        return SessionLog.open(workspace, session_id)
    return SessionLog.create(workspace, title="", model="")


def _pipeline(workspace: Path, session_log, approval=None, *, model_fingerprint: str = ""):
    from partner.tools import ToolPipeline, ToolRegistry, register_builtin_tools
    from partner.tools.hooks import PathGuard, ReadOnlyGuard
    from partner.cua.approval import wrap_approval_provider

    registry = ToolRegistry()
    register_builtin_tools(registry, str(workspace))
    from partner.cua.registration import register_cua_tool
    register_cua_tool(registry, workspace)
    approval = wrap_approval_provider(workspace, approval, model_fingerprint=model_fingerprint)
    hooks: list[Any] = [PathGuard(workspace), ReadOnlyGuard()]
    try:
        from partner.safety.service import get_safety_service

        safety = get_safety_service(workspace)
        main_principal = safety.main_principal("main")
        safety_hooks = safety.hooks(
            main_principal, job_id=str(getattr(session_log, "session_id", "") or ""),
            tree_id="main", include_budget=False,
        )
        hooks.extend(list(safety_hooks.get("post") or []))
    except Exception:  # noqa: BLE001
        raise
    return ToolPipeline(
        registry,
        session_log=session_log,
        hooks=hooks,
        approval=approval,
    )


def _approval_store(workspace: Path):
    """Process-wide approval queue for ``workspace`` (see partner.web.approvals)."""
    from partner.web.approvals import ApprovalStore

    return ApprovalStore(workspace)


def register_agent_routes(app: Any) -> None:
    """Register the additive ``/api/agent/*`` routes on ``app``."""

    from flask import request

    @app.get("/api/agent/spec")
    def agent_spec():
        from partner.spec.loader import list_schemas, load_schema

        schemas: Dict[str, Any] = {}
        for name in list_schemas():
            try:
                schemas[name] = load_schema(name)
            except Exception:  # noqa: BLE001
                schemas[name] = None
        return {"api_version": 1, "schemas": schemas}

    @app.get("/api/agent/tools")
    def agent_tools():
        ws = _workspace()
        pipeline = _pipeline(ws, None)
        return {"tools": pipeline.describe()}

    @app.get("/api/agent/components")
    def agent_components():
        ws = _workspace()
        try:
            from partner.agent.registry import ComponentRegistry

            reg = ComponentRegistry(ws, root=_component_root())
            reg.discover()
            return {"components": [info.to_dict() for info in reg.list()], "report": reg.report()}
        except Exception as exc:  # noqa: BLE001
            _log.exception("component registry failed")
            return {"components": [], "error": f"{type(exc).__name__}: {exc}"}

    @app.get("/api/agent/sessions")
    def agent_sessions():
        from partner.session import SessionLog

        try:
            return {"sessions": SessionLog.list_sessions(_workspace())}
        except Exception as exc:  # noqa: BLE001
            return {"sessions": [], "error": f"{type(exc).__name__}: {exc}"}

    @app.post("/api/agent/turn")
    def agent_turn():
        from partner.agent.loop import AgentLoop
        from partner.llm.seam import LLMError, build_provider
        from partner.web.approvals import ApprovalStore, make_approval_provider

        payload = request.get_json(silent=True) or {}
        message = str(payload.get("message") or "").strip()
        if not message:
            return {"error": "message is required"}, 400
        ws = _workspace()
        try:
            session = _session(ws, str(payload.get("session_id") or ""))
        except Exception as exc:  # noqa: BLE001
            return {"error": f"session: {type(exc).__name__}: {exc}"}, 400
        model = str(payload.get("model") or "")
        max_steps = int(payload.get("max_steps") or 6)
        try:
            provider = build_provider(str(ws), "", model=model)
        except LLMError as exc:
            return {"error": f"{exc.code}: {exc}"}, 500
        # Approval provider: write/execute tools surface as cards in the web UI.
        # NOT thread-safe by design here, but acceptable: this handler blocks
        # inside ``asyncio.run`` while a human decides, and Flask serves the
        # poll/decide requests on other threads meanwhile.  The store is shared
        # process-wide for this workspace, so a decision made by a *different*
        # request thread wakes this one through a threading.Event.
        from partner.cua.fingerprint import model_fingerprint as resolve_model_fingerprint
        fingerprint = resolve_model_fingerprint(
            ws, requested_model=model, actual_model=str(getattr(provider, "model", "") or ""))
        pipeline = _pipeline(ws, session,
                             approval=make_approval_provider(ApprovalStore(ws)),
                             model_fingerprint=fingerprint)
        loop = AgentLoop(provider, pipeline, session, workspace=str(ws), max_steps=max_steps)
        import asyncio

        try:
            result = asyncio.run(loop.run_turn(message, model=model))
        except Exception as exc:  # noqa: BLE001 - HTTP surface must answer
            _log.exception("agent turn failed")
            return {"error": f"turn: {type(exc).__name__}: {exc}", "session_id": getattr(session, "session_id", "")}, 500
        return {
            "session_id": session.session_id,
            "turn_id": result.turn_id,
            "status": result.status,
            "text": result.text,
            "steps": result.steps,
            "usage": result.usage,
            "elapsed_seconds": result.elapsed_seconds,
            "error": result.error,
        }

    # -- approval cards (see partner.web.approvals) --------------------------
    #
    # CSRF: ``install_auth``'s before_request rejects every non-GET request
    # without a matching ``X-CSRF`` header, so the POST below inherits CSRF
    # protection; the browser client sends it explicitly (see lib/api.ts).

    @app.get("/api/agent/approvals")
    def agent_approvals():
        import time

        store = _approval_store(_workspace())
        # ``server_time`` lets the UI count down against the server clock even
        # when the browser's clock is off.
        return {"approvals": store.list_pending(), "server_time": time.time()}

    @app.get("/api/agent/approvals/<approval_id>")
    def agent_approval(approval_id: str):
        record = _approval_store(_workspace()).get(approval_id)
        if record is None:
            return {"error": "approval not found"}, 404
        return record

    @app.post("/api/agent/approvals/<approval_id>")
    def agent_approval_decide(approval_id: str):
        payload = request.get_json(silent=True) or {}
        allow = payload.get("allow")
        if not isinstance(allow, bool):
            return {"error": "allow must be a boolean"}, 400
        try:
            record = _approval_store(_workspace()).decide(approval_id, allow)
        except KeyError:
            return {"error": "approval not found"}, 404
        return record

    @app.get("/api/agent/session/<session_id>")
    def agent_session(session_id: str):
        from partner.session import chat_bubbles, model_messages, session_summary

        try:
            session = _session(_workspace(), session_id)
        except Exception as exc:  # noqa: BLE001
            return {"error": f"session: {type(exc).__name__}: {exc}"}, 404
        events = session.events()
        return {
            "session_id": session.session_id,
            "summary": session_summary(events),
            "bubbles": chat_bubbles(events),
            "model_messages": model_messages(events),
            "event_count": len(events),
        }

    @app.get("/api/agent/session/<session_id>/events")
    def agent_session_events(session_id: str):
        try:
            session = _session(_workspace(), session_id)
        except Exception as exc:  # noqa: BLE001
            return {"error": f"session: {type(exc).__name__}: {exc}"}, 404
        return {"session_id": session.session_id, "events": session.events()}
