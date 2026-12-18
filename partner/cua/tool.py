"""``computer_use`` tool: executes only after a CUA approval and bridge result."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from partner.tools.descriptor import ToolDescriptor
from partner.tools.pipeline import ToolCall, ToolResult

from .config import DEFAULT_ALLOWED_ACTIONS, load_config
from .errors import CuaError
from .service import get_cua_service


class ComputerUseTool:
    descriptor = ToolDescriptor(
        name="computer_use",
        description=(
            "Operate approved apps via the paired CUA bridge (manual dock or 自动审批). "
            "Apps: desktop, notepad, excel, wechat, local. "
            "click/scroll/drag = SCREEN pixels; screenshot shown ~1024px wide: x=relative*W, "
            "y=relative*H; re-screenshot after each click. "
            "Local: local_list/read/write/run/open/view_image; "
            "WeChat files under D:\\wechat\\xwechat_files\\<wxid>\\msg\\."
        ),
        inputs={
            "type": "object",
            "properties": {
                "app": {"type": "string",
                        "description": "Application id from the CUA allowlist: desktop, notepad, excel, word, powerpoint, edge, wechat, calc, explorer, or \"local\" (local files/commands). Apps the user explicitly names in the request are auto-allowed for the turn."},
                "action": {"type": "string", "enum": list(DEFAULT_ALLOWED_ACTIONS),
                           "description": "UI action: click/type/key/scroll/drag/screenshot/wait/open (open needs params.path, e.g. an .xlsx file; use it with app=\"excel\" then screenshot); or local action: local_list/local_read/local_write/local_run/local_open/local_view_image (local_open opens a file with its default app; local_view_image shows an image file)."},
                "params": {"type": "object",
                           "description": "UI params: text/x/y/key/seconds/path (open)/...; local params: path/limit/offset/content/append/command/cwd/timeout/max_width (local_view_image)."},
                "session_id": {"type": "string", "description": "Optional session label for per-session approval."},
                "timeout_seconds": {"type": "number", "minimum": 0.05, "maximum": 300,
                                    "description": "Action execution timeout."},
                "redact_regions": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Screenshot rectangles to black out before storing.",
                },
            },
            "required": ["app", "action"],
            "additionalProperties": False,
        },
        timeout_seconds=300,
        side_effects="write",
        requires_approval=True,
        tags=("cua", "computer"),
    )

    def __init__(self, workspace: str | Any) -> None:
        self.workspace = workspace

    async def execute(self, call: ToolCall, ctx: dict[str, Any] | None = None) -> ToolResult:
        service = get_cua_service(self.workspace)
        try:
            config = load_config(self.workspace)
        except Exception as exc:  # noqa: BLE001
            return self._failure(call, "ERR_CUA_CONFIG", str(exc))
        action = service.action_for_call(call.call_id)
        if action is None:
            return self._failure(call, "ERR_TOOL_DENIED",
                                 "computer_use requires per-action approval")
        if action.get("status") not in {"approved", "queued", "running", "done", "failed",
                                        "cancelled", "timed_out", "disconnected", "expired", "denied"}:
            return self._failure(call, "ERR_TOOL_DENIED",
                                 f"computer_use action is {action.get('status')}")
        try:
            result = await asyncio.to_thread(service.wait_for_result, action["action_id"])
        except CuaError as exc:
            return self._failure(call, "ERR_CUA_" + exc.code.upper(), exc.message)
        status = str(result.get("status") or "")
        model_images = []
        if status == "done":
            from .image_input import screenshot_content
            model_images = screenshot_content(result.get("screenshot"))
        meta = {
            "cua": {
                "action_id": result.get("action_id"),
                "app": result.get("app"),
                "action": result.get("action"),
                "session_id": result.get("session_id"),
                "status": status,
                "params_digest": result.get("params_digest"),
                "result": result.get("result"),
                "screenshot_sha256": result.get("screenshot_sha256"),
                "screenshot": result.get("screenshot"),
                "model_fingerprint": result.get("model_fingerprint"),
                "elapsed_ms": result.get("elapsed_ms"),
                "error": result.get("error"),
            },
            "max_output_bytes": 64 * 1024,
        }
        if model_images:
            meta["model_images"] = model_images
        if status == "done":
            has_screenshot = bool(result.get("screenshot_sha256") or result.get("screenshot"))
            payload = {
                "ok": True,
                "action_id": result.get("action_id"),
                "app": result.get("app"),
                "action": result.get("action"),
                "result": result.get("result") or "",
                "screenshot_sha256": result.get("screenshot_sha256") or "",
                "screenshot_attached": has_screenshot,
            }
            if has_screenshot:
                # 2026-12-17: the screenshot is shown in the bubble (image grid)
                # and exposed as a downloadable attachment by bubble_view; the
                # model must not echo server-side artifact paths to the user.
                payload["note"] = (
                    "截图会自动显示在本条消息中（图片）并作为可下载附件提供；"
                    "回复时直接描述看到的内容即可，不要输出任何文件路径。"
                )
            return ToolResult(call_id=call.call_id, name=call.name, ok=True,
                              content=[{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                              meta=meta)
        error = result.get("error") or status or "cua_failed"
        code = "ERR_TOOL_DENIED" if status in {"denied", "expired", "cancelled"} else (
            "ERR_TOOL_TIMEOUT" if status == "timed_out" else "ERR_CUA_FAILED")
        if status == "failed" and error == "bridge_disconnected":
            code = "ERR_CUA_BRIDGE_DISCONNECTED"
        return self._failure(call, code, f"{status}: {error}", meta=meta)

    @staticmethod
    def _failure(call: ToolCall, code: str, message: str,
                 meta: dict[str, Any] | None = None) -> ToolResult:
        return ToolResult(call_id=call.call_id, name=call.name, ok=False, content=[],
                          error=f"{code}: {message}" if message else code,
                          meta=dict(meta or {}))


__all__ = ["ComputerUseTool"]
