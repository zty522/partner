"""Parent-facing tool bridge for native subagents.

These are thin wrappers over :class:`partner.subagents.manager.SubagentManager`
that the **parent** agent can call through the normal Partner ``ToolPipeline``.
They are intentionally additive: the legacy synchronous
``partner.orchestration.subagent.SpawnSubagentTool`` is untouched.

Tool -> manager mapping:

======================== ==============================================
Tool name                Manager call
======================== ==============================================
``spawn_subagent``       ``manager.spawn`` (non-blocking; returns child name)
``send_message``         ``manager.send_message`` (steer a running child)
``interrupt_agent``      ``manager.interrupt`` (stop current turn; retryable)
``cancel_agent``         ``manager.cancel`` (terminal)
``wait_agent``           ``manager.wait_agent`` (explicit optional blocking)
``list_agents``          ``manager.list_agents``
``approve_subagent``     ``manager.decide`` (parent-role; high-risk -> human)
======================== ==============================================

Only ``wait_agent`` blocks, and only when the parent/model explicitly calls it.
``spawn_subagent`` returns immediately so the parent turn keeps running while
children work.  A parent-role ``approve_subagent`` call is refused for
high-risk results (``ERR_HUMAN_APPROVAL_REQUIRED``): those must be decided by a
human through ``POST /api/subagents/approvals/<id>`` with ``actor="human"``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from partner.tools.descriptor import ToolDescriptor
from partner.tools.pipeline import ToolResult

from .manager import SubagentManager
from .models import SubagentError, clip_text


@dataclass
class SubagentToolContext:
    """Identity of the parent agent/session that owns these tool instances."""

    parent_session_id: str = ""
    parent_agent: str = ""
    parent_name: str = "parent"
    actor: str = "parent"


def _call_arguments(call: Any) -> Dict[str, Any]:
    args = getattr(call, "arguments", None)
    if args is None and isinstance(call, dict):
        args = call.get("arguments")
    return dict(args or {}) if isinstance(args, dict) else {}


def _ok(call: Any, name: str, payload: Dict[str, Any], text: str = "") -> ToolResult:
    body = text or json.dumps(payload, ensure_ascii=False)
    return ToolResult(
        call_id=str(getattr(call, "call_id", "") or ""),
        name=name,
        ok=True,
        content=[{"type": "text", "text": clip_text(body, 4000)}],
        error=None,
        meta=payload,
    )


def _fail(call: Any, name: str, code: str, message: str) -> ToolResult:
    return ToolResult(
        call_id=str(getattr(call, "call_id", "") or ""),
        name=name,
        ok=False,
        content=[{"type": "text", "text": f"{code}: {message}"}],
        error=f"{code}: {message}",
        meta={"code": code},
    )


class _ParentTool:
    name = ""
    descriptor: ToolDescriptor

    def __init__(self, manager: SubagentManager, context: Optional[SubagentToolContext] = None) -> None:
        self.manager = manager
        self.context = context or SubagentToolContext()

    def _parent_name(self, arguments: Dict[str, Any]) -> str:
        return str(arguments.get("parent") or self.context.parent_name or "parent")

    async def execute(self, call: Any, ctx: Optional[Dict[str, Any]] = None) -> ToolResult:
        try:
            return self._run(call)
        except SubagentError as exc:
            return _fail(call, self.name, exc.code, str(exc))
        except Exception as exc:  # noqa: BLE001 - tool bugs are data
            return _fail(call, self.name, "ERR_SUBAGENT_TOOL", f"{type(exc).__name__}: {exc}")

    def run(self, call: Any) -> ToolResult:  # sync convenience (matches old tool shape)
        try:
            return self._run(call)
        except SubagentError as exc:
            return _fail(call, self.name, exc.code, str(exc))
        except Exception as exc:  # noqa: BLE001
            return _fail(call, self.name, "ERR_SUBAGENT_TOOL", f"{type(exc).__name__}: {exc}")

    def _run(self, call: Any) -> ToolResult:  # pragma: no cover - overridden
        raise NotImplementedError


class SpawnSubagentTool(_ParentTool):
    name = "spawn_subagent"
    descriptor = ToolDescriptor(
        name="spawn_subagent",
        description=(
            "Start a background read-only subagent for an independent task and return "
            "immediately. The child reports back through the parent approval gate; "
            "you are not blocked. Use wait_agent only when you explicitly need the result."
        ),
        inputs={
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Complete self-contained task for the child."},
                "title": {"type": "string", "description": "Short label shown in the HUD timeline."},
                "name": {"type": "string", "description": "Optional lowercase child segment (a-z0-9_-)."},
                "parent": {"type": "string", "description": "Parent agent name; defaults to the current parent."},
                "metadata": {"type": "object", "description": "Optional JSON metadata (e.g. high_risk)."},
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
        timeout_seconds=30.0,
        side_effects="read",
        requires_approval=False,
        tags=("orchestration", "subagent", "async"),
    )

    def _run(self, call: Any) -> ToolResult:
        arguments = _call_arguments(call)
        view = self.manager.spawn(
            str(arguments.get("prompt") or ""),
            title=str(arguments.get("title") or ""),
            parent=self._parent_name(arguments),
            parent_session_id=self.context.parent_session_id,
            parent_agent=self.context.parent_agent,
            name=str(arguments.get("name") or ""),
            metadata=arguments.get("metadata") if isinstance(arguments.get("metadata"), dict) else None,
            actor=self.context.actor,
        )
        payload = {
            "agent": view["name"],
            "id": view["id"],
            "status": view["status"],
            "parent": view["parent"],
            "child_session_id": view["child_session_id"],
            "blocking": False,
        }
        return _ok(
            call, self.name, payload,
            text=(
                f"已启动子 agent {view['name']}（{view['status']}，非阻塞）。"
                "它完成后会进入 waiting_parent_approval，需父 agent 显式审批；"
                "可用 list_agents 查看、send_message 追加指令、interrupt_agent 打断。"
            ),
        )


class SendMessageTool(_ParentTool):
    name = "send_message"
    descriptor = ToolDescriptor(
        name="send_message",
        description=(
            "Send a message to a subagent. Running children receive it as steering at "
            "their next step; children waiting for approval or settled children queue it "
            "for their next attempt. Set continue_child=true to send feedback to a "
            "rejected child and start another attempt."
        ),
        inputs={
            "type": "object",
            "properties": {
                "agent": {"type": "string", "description": "Child name (parent/child) or id."},
                "text": {"type": "string", "description": "Message or feedback text."},
                "continue_child": {"type": "boolean", "description": "Continue a rejected child with this feedback."},
            },
            "required": ["agent", "text"],
            "additionalProperties": False,
        },
        timeout_seconds=30.0,
        side_effects="read",
        requires_approval=False,
        tags=("orchestration", "subagent", "message"),
    )

    def _run(self, call: Any) -> ToolResult:
        arguments = _call_arguments(call)
        result = self.manager.send_message(
            str(arguments.get("agent") or ""),
            str(arguments.get("text") or ""),
            actor=self.context.actor,
            continue_child=bool(arguments.get("continue_child")),
        )
        view = result["subagent"]
        payload = {
            "agent": view["name"],
            "status": view["status"],
            "delivered": bool(result.get("delivered")),
            "continued": bool(result.get("continued")),
            "message_id": (result.get("message") or {}).get("id"),
        }
        return _ok(call, self.name, payload, text=(
            f"消息已{'送达' if payload['delivered'] else '排队'}给 {view['name']}（{view['status']}）。"
        ))


class InterruptAgentTool(_ParentTool):
    name = "interrupt_agent"
    descriptor = ToolDescriptor(
        name="interrupt_agent",
        description=(
            "Interrupt a subagent's current turn (retryable). The child stops at its "
            "next checkpoint and moves to interrupted; pending approvals are withdrawn."
        ),
        inputs={
            "type": "object",
            "properties": {
                "agent": {"type": "string", "description": "Child name (parent/child) or id."},
                "reason": {"type": "string", "description": "Optional audit reason."},
            },
            "required": ["agent"],
            "additionalProperties": False,
        },
        timeout_seconds=30.0,
        side_effects="read",
        requires_approval=False,
        tags=("orchestration", "subagent", "control"),
    )

    def _run(self, call: Any) -> ToolResult:
        arguments = _call_arguments(call)
        view = self.manager.interrupt(
            str(arguments.get("agent") or ""),
            actor=self.context.actor,
            reason=str(arguments.get("reason") or ""),
        )
        return _ok(call, self.name, {
            "agent": view["name"], "status": view["status"], "idempotent_ok": True,
        }, text=f"{view['name']} 当前状态：{view['status']}。")


class CancelAgentTool(_ParentTool):
    name = "cancel_agent"
    descriptor = ToolDescriptor(
        name="cancel_agent",
        description=(
            "Cancel a subagent (terminal). Withdraws a pending parent approval and "
            "stops any running turn; calling it again is idempotent."
        ),
        inputs={
            "type": "object",
            "properties": {
                "agent": {"type": "string", "description": "Child name (parent/child) or id."},
                "reason": {"type": "string", "description": "Optional audit reason."},
            },
            "required": ["agent"],
            "additionalProperties": False,
        },
        timeout_seconds=30.0,
        side_effects="read",
        requires_approval=False,
        tags=("orchestration", "subagent", "control"),
    )

    def _run(self, call: Any) -> ToolResult:
        arguments = _call_arguments(call)
        view = self.manager.cancel(
            str(arguments.get("agent") or ""),
            actor=self.context.actor,
            reason=str(arguments.get("reason") or ""),
        )
        return _ok(call, self.name, {
            "agent": view["name"], "status": view["status"],
        }, text=f"{view['name']} 当前状态：{view['status']}。")


class WaitAgentTool(_ParentTool):
    name = "wait_agent"
    descriptor = ToolDescriptor(
        name="wait_agent",
        description=(
            "Explicitly wait for a subagent to reach waiting_parent_approval or settle. "
            "Optional: never call by default; spawn/list keep the parent unblocked. "
            "Returns current state on timeout."
        ),
        inputs={
            "type": "object",
            "properties": {
                "agent": {"type": "string", "description": "Child name (parent/child) or id."},
                "timeout_seconds": {"type": "number", "description": "Max seconds to wait (default 30, max 115)."},
            },
            "required": ["agent"],
            "additionalProperties": False,
        },
        timeout_seconds=120.0,
        side_effects="read",
        requires_approval=False,
        tags=("orchestration", "subagent", "wait"),
    )

    def _run(self, call: Any) -> ToolResult:
        arguments = _call_arguments(call)
        raw_timeout = arguments.get("timeout_seconds")
        try:
            timeout = float(raw_timeout) if raw_timeout is not None else self.manager.config.wait_default_timeout
        except (TypeError, ValueError):
            timeout = self.manager.config.wait_default_timeout
        timeout = max(0.0, min(115.0, timeout))
        view = self.manager.wait_agent(str(arguments.get("agent") or ""), timeout=timeout)
        payload = {
            "agent": view["name"],
            "status": view["status"],
            "timed_out": bool(view.get("timed_out")),
            "approval_id": view.get("approval_id") or "",
            "requires_human": bool(view.get("requires_human")),
            "result_preview": view.get("result_preview") or "",
        }
        return _ok(call, self.name, payload, text=(
            f"{view['name']} 状态：{view['status']}"
            + ("（等待超时）" if payload["timed_out"] else "")
        ))


class ListAgentsTool(_ParentTool):
    name = "list_agents"
    descriptor = ToolDescriptor(
        name="list_agents",
        description=(
            "List subagents with status, wait time, approval id and session id. "
            "Optionally filter by parent session, parent name or status."
        ),
        inputs={
            "type": "object",
            "properties": {
                "parent_session_id": {"type": "string"},
                "status": {"type": "string"},
            },
            "additionalProperties": False,
        },
        timeout_seconds=30.0,
        side_effects="read",
        requires_approval=False,
        tags=("orchestration", "subagent", "list"),
    )

    def _run(self, call: Any) -> ToolResult:
        arguments = _call_arguments(call)
        rows = self.manager.list_agents(
            parent_session_id=str(arguments.get("parent_session_id") or self.context.parent_session_id or ""),
            status=str(arguments.get("status") or ""),
        )
        if not rows:
            return _ok(call, self.name, {"agents": [], "count": 0}, text="当前没有子 agent。")
        lines = [
            f"- {row['name']} [{row['status']}] approval={row['approval_id'] or '-'}"
            f" session={row['child_session_id'] or '-'}"
            + (" 需人工审批" if row["requires_human"] else "")
            for row in rows
        ]
        return _ok(call, self.name, {
            "count": len(rows),
            "agents": [
                {key: row.get(key) for key in (
                    "id", "name", "parent", "status", "title", "approval_id",
                    "requires_human", "child_session_id", "wait_seconds")}
                for row in rows
            ],
        }, text="子 agent：\n" + "\n".join(lines))


class ApproveSubagentTool(_ParentTool):
    name = "approve_subagent"
    descriptor = ToolDescriptor(
        name="approve_subagent",
        description=(
            "Approve or reject a completed subagent's pending approval as the parent. "
            "High-risk results cannot be approved by the parent: they require a human "
            "(ERR_HUMAN_APPROVAL_REQUIRED). Rejecting with feedback can continue the child."
        ),
        inputs={
            "type": "object",
            "properties": {
                "approval_id": {"type": "string", "description": "Approval id (or child name/id)."},
                "approve": {"type": "boolean", "description": "true = accept; false = reject."},
                "reason": {"type": "string", "description": "Decision reason (audited)."},
                "feedback": {"type": "string", "description": "Feedback for the child."},
                "continue_child": {"type": "boolean", "description": "On reject, send feedback back and continue."},
            },
            "required": ["approval_id", "approve"],
            "additionalProperties": False,
        },
        timeout_seconds=30.0,
        side_effects="read",
        requires_approval=False,
        tags=("orchestration", "subagent", "approval"),
    )

    def _run(self, call: Any) -> ToolResult:
        arguments = _call_arguments(call)
        approve = arguments.get("approve")
        if not isinstance(approve, bool):
            return _fail(call, self.name, "ERR_SUBAGENT_VALIDATION", "approve must be a boolean")
        decided = self.manager.decide(
            str(arguments.get("approval_id") or ""),
            approve,
            reason=str(arguments.get("reason") or ""),
            feedback=str(arguments.get("feedback") or ""),
            actor=self.context.actor,
            continue_child=bool(arguments.get("continue_child")),
        )
        child = decided.get("subagent") or {}
        approval = decided.get("approval") or {}
        payload = {
            "approval_id": approval.get("approval_id"),
            "decision": approval.get("status"),
            "agent": child.get("name"),
            "status": child.get("status"),
            "continued": bool(decided.get("continued")),
            "idempotent": bool(decided.get("idempotent")),
        }
        return _ok(call, self.name, payload, text=(
            f"审批 {payload['approval_id']} -> {payload['decision']}；"
            f"{payload['agent']} 状态：{payload['status']}。"
        ))


PARENT_TOOL_CLASSES = (
    SpawnSubagentTool,
    SendMessageTool,
    InterruptAgentTool,
    CancelAgentTool,
    WaitAgentTool,
    ListAgentsTool,
    ApproveSubagentTool,
)


def make_parent_tools(
    manager: SubagentManager,
    *,
    parent_session_id: str = "",
    parent_agent: str = "",
    parent_name: str = "parent",
    actor: str = "parent",
) -> List[Any]:
    """Instantiate the parent-role tool set bound to one parent session."""
    context = SubagentToolContext(
        parent_session_id=parent_session_id,
        parent_agent=parent_agent,
        parent_name=parent_name,
        actor=actor,
    )
    return [cls(manager, context) for cls in PARENT_TOOL_CLASSES]


def register_parent_tools(
    registry: Any,
    manager: SubagentManager,
    *,
    parent_session_id: str = "",
    parent_agent: str = "",
    parent_name: str = "parent",
    actor: str = "parent",
) -> List[Any]:
    tools = make_parent_tools(
        manager,
        parent_session_id=parent_session_id,
        parent_agent=parent_agent,
        parent_name=parent_name,
        actor=actor,
    )
    registry.register_many(tools)
    return tools


__all__ = [
    "ApproveSubagentTool",
    "CancelAgentTool",
    "InterruptAgentTool",
    "ListAgentsTool",
    "PARENT_TOOL_CLASSES",
    "SendMessageTool",
    "SpawnSubagentTool",
    "SubagentToolContext",
    "WaitAgentTool",
    "make_parent_tools",
    "register_parent_tools",
]
