"""Pipeline approval adapter for CUA.

``ToolPipeline`` requests approval before every tool with
``requires_approval=True``.  For ``computer_use`` this adapter creates the CUA
action (pending) and blocks until a web session approves/denies it; the bridge
never receives an action before that.  Non-CUA tools delegate to the existing
approval provider so fs_write/shell behavior is unchanged.
"""
from __future__ import annotations

import asyncio
import inspect
from typing import Any

from .config import load_config, validate_action
from .errors import CuaError
from .fingerprint import model_fingerprint as resolve_model_fingerprint
from .service import get_cua_service


class CuaApprovalProvider:
    def __init__(self, workspace: str | Any, *, fallback: Any = None,
                 model_fingerprint: str = "", default_session_id: str = "",
                 approval_mode: str = "manual",
                 auto_apps: list[str] | tuple[str, ...] | None = None) -> None:
        self.workspace = workspace
        self.fallback = fallback
        self.model_fingerprint = str(model_fingerprint or "")
        # Per-bubble label ("cua:<message_id>") set by the chat path so the web
        # page can attach actions/approvals to the bubble that requested them.
        self.default_session_id = str(default_session_id or "")
        # "manual" (default): wait for the user in the web approval dock.
        # "auto": approve immediately with decided_by="auto" (audit still kept).
        self.approval_mode = "auto" if str(approval_mode or "").strip().lower() == "auto" else "manual"
        # Apps the user explicitly named for this turn (see partner.cua.allowlist):
        # allowed on top of the static cua.json allowlist for this turn only.
        self.auto_apps = [str(app or "").strip() for app in (auto_apps or []) if str(app or "").strip()]

    async def request(self, call: Any, descriptor: Any = None) -> bool:
        name = str(getattr(call, "name", "") or (call.get("name") if isinstance(call, dict) else ""))
        if name != "computer_use":
            if self.fallback is None:
                return False
            request = getattr(self.fallback, "request", None) or callable(self.fallback)
            if request is None:
                return False
            try:
                outcome = request(call, descriptor) if getattr(self.fallback, "request", None) else self.fallback(call)
            except TypeError:
                outcome = request(call)
            if inspect.isawaitable(outcome):
                outcome = await outcome
            return bool(outcome)
        args = getattr(call, "arguments", None)
        if not isinstance(args, dict):
            args = dict(call.get("arguments") or {}) if isinstance(call, dict) else {}
        app = str(args.get("app") or "")
        action = str(args.get("action") or "")
        params = args.get("params") if isinstance(args.get("params"), dict) else {}
        config = load_config(self.workspace)
        validate_action(config, app, action, params, extra_apps=self.auto_apps)
        service = get_cua_service(self.workspace)
        call_id = str(getattr(call, "call_id", "") or (call.get("call_id") if isinstance(call, dict) else ""))
        turn_id = str(getattr(call, "turn_id", "") or "")
        # The chat page must attach actions to the bubble that requested them,
        # so the per-bubble label wins over an optional model-supplied label.
        session_id = str(self.default_session_id or args.get("session_id") or turn_id or "default")
        timeout = args.get("timeout_seconds")
        try:
            timeout = float(timeout) if timeout is not None else None
        except (TypeError, ValueError):
            timeout = None
        requested = service.request_action(
            call_id=call_id, app=app, action=action,
            params={**params, **({"redact_regions": args.get("redact_regions")}
                                 if isinstance(args.get("redact_regions"), list) else {})},
            session_id=session_id,
            model_fingerprint=resolve_model_fingerprint(
                self.workspace, requested_model=self.model_fingerprint,
                actual_model="", config=config),
            timeout_seconds=timeout,
            extra_apps=self.auto_apps,
        )
        if self.approval_mode == "auto":
            try:
                # Same thread/step immediately after request_action: keeps the
                # pending window to microseconds so the web dock never flashes
                # a manual approval panel in auto mode.
                service.approve(requested["action_id"], True,
                                decided_by="auto", reason="自动审批模式")
            except CuaError:
                # Already decided/expired (e.g. race with another approver):
                # fall through to wait_for_approval, which reports the truth.
                pass
        approved = await asyncio.to_thread(service.wait_for_approval, requested["action_id"])
        return bool(approved)


def wrap_approval_provider(workspace: str | Any, fallback: Any = None,
                           model_fingerprint: str = "",
                           default_session_id: str = "",
                           approval_mode: str = "manual",
                           auto_apps: list[str] | tuple[str, ...] | None = None) -> Any:
    from .config import cua_enabled

    if not cua_enabled(workspace):
        return fallback
    return CuaApprovalProvider(workspace, fallback=fallback,
                               model_fingerprint=model_fingerprint,
                               default_session_id=default_session_id,
                               approval_mode=approval_mode, auto_apps=auto_apps)


__all__ = ["CuaApprovalProvider", "wrap_approval_provider"]
