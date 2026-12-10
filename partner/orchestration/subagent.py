"""Subagent runner and the ``spawn_subagent`` tool (task graph step 4).

A subagent is one isolated agent turn:

* it gets its own append-only :class:`~partner.session.log.SessionLog`;
* it runs through a read-only :class:`~partner.tools.pipeline.ToolPipeline`
  (workspace guards, no approval source, so write/execute tools are denied);
* it does not inherit the parent conversation, and only a small result payload
  (final answer + session id + step/token/elapsed counters) is returned, so a
  parent turn can delegate work without growing its own context.

The runner is synchronous on purpose: the tool pipeline executes tool bodies in
its own worker, and concurrency belongs to the scheduler/team layer above.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from partner.agent.loop import AgentLoop, run_turn_sync
from partner.llm.seam import build_provider
from partner.session.log import SessionLog
from partner.tools.builtin import builtin_tools
from partner.tools.descriptor import ToolDescriptor
from partner.tools.hooks import PathGuard, ReadOnlyGuard
from partner.tools.pipeline import ToolPipeline, ToolResult
from partner.tools.registry import ToolRegistry

SUBAGENT_SYSTEM_PROMPT = (
    "You are a focused subagent inside the Partner workspace. "
    "Answer the single task you are given, use the read-only tools when needed, "
    "and finish with a concise result. You cannot write files or run commands."
)

DEFAULT_MAX_STEPS = 12
DEFAULT_TOOL_TIMEOUT_SECONDS = 300.0
MAX_PROMPT_SECONDS = 180.0


class SubagentError(RuntimeError):
    """Raised when a subagent task cannot be started at all."""


class SubagentRunner:
    """Run one isolated agent turn and return an audit-friendly payload."""

    def __init__(
        self,
        workspace: Any,
        *,
        llm: Any = None,
        model: str = "",
        system_prompt: str = "",
        max_steps: int = DEFAULT_MAX_STEPS,
        max_tokens: int = 2048,
        temperature: float = 0.0,
        timeout: float = MAX_PROMPT_SECONDS,
    ) -> None:
        self.workspace = workspace
        self.llm = llm
        self.model = str(model or "")
        self.system_prompt = str(system_prompt or SUBAGENT_SYSTEM_PROMPT)
        self.max_steps = int(max_steps)
        self.max_tokens = int(max_tokens)
        self.temperature = float(temperature)
        self.timeout = float(timeout)

    def run(self, prompt: str, *, title: str = "") -> Dict[str, Any]:
        """Run ``prompt`` as a fresh subagent and return its result payload."""
        text = str(prompt or "").strip()
        if not text:
            raise SubagentError("prompt is required")

        session = SessionLog.create(
            self.workspace,
            title=str(title or text[:60]),
            model=self.model,
        )
        provider = self.llm
        if provider is None:
            provider = build_provider(self.workspace, "", model=self.model)

        registry = ToolRegistry()
        registry.register_many(builtin_tools(self.workspace))
        pipeline = ToolPipeline(
            registry,
            session_log=session,
            hooks=[PathGuard(self.workspace), ReadOnlyGuard()],
            approval=None,
        )
        loop = AgentLoop(
            provider,
            pipeline,
            session,
            workspace=str(self.workspace),
            system_prompt=self.system_prompt,
            max_steps=self.max_steps,
            max_tokens=self.max_tokens,
            temperature=self.temperature,
            timeout=self.timeout,
        )
        result = run_turn_sync(loop, text, model=self.model)
        return {
            "status": str(result.status or "error"),
            "text": str(result.text or ""),
            "error": str(result.error or ""),
            "session_id": str(session.session_id or ""),
            "steps": len(result.steps or []),
            "tool_calls": len(result.tool_calls or []),
            "usage": dict(result.usage or {}),
            "elapsed_seconds": round(float(result.elapsed_seconds or 0.0), 3),
        }


def make_subagent_result(result: Dict[str, Any]) -> ToolResult:
    """Render a runner payload as a tool result (call ids filled by caller)."""
    text = str(result.get("text") or "")
    status = str(result.get("status") or "error")
    body = f"[subagent {status}] {text}".rstrip()
    return ToolResult(
        call_id="",
        name="spawn_subagent",
        ok=status == "done",
        content=[{"type": "text", "text": body}],
        error=None if status == "done" else (str(result.get("error") or status)),
        meta={
            "status": status,
            "session_id": str(result.get("session_id") or ""),
            "steps": int(result.get("steps") or 0),
            "tool_calls": int(result.get("tool_calls") or 0),
            "elapsed_seconds": float(result.get("elapsed_seconds") or 0.0),
        },
    )


class SpawnSubagentTool:
    """Tool body for ``spawn_subagent``: delegate one read-only agent turn."""

    descriptor = ToolDescriptor(
        name="spawn_subagent",
        description=(
            "Delegate one focused question to a fresh read-only subagent. "
            "Returns only its final answer plus a session id, so the caller's "
            "context stays small. Use for independent research/verification."
        ),
        inputs={
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "The complete, self-contained task for the subagent.",
                },
                "title": {
                    "type": "string",
                    "description": "Short session title (defaults to the prompt prefix).",
                },
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
        timeout_seconds=DEFAULT_TOOL_TIMEOUT_SECONDS,
        side_effects="read",
        requires_approval=False,
        tags=("orchestration", "agent"),
    )

    def __init__(self, workspace: Any, *, runner: Optional[SubagentRunner] = None) -> None:
        self.workspace = workspace
        self.runner = runner if runner is not None else SubagentRunner(workspace)

    def run(self, call: Any) -> ToolResult:
        arguments = dict(getattr(call, "arguments", None) or {})
        prompt = str(arguments.get("prompt") or "").strip()
        if not prompt:
            return ToolResult(
                call_id=str(getattr(call, "call_id", "") or ""),
                name=self.descriptor.name,
                ok=False,
                content=[{"type": "text", "text": "prompt is required"}],
                error="ERR_TOOL_SCHEMA: prompt is required",
            )
        try:
            result = self.runner.run(prompt, title=str(arguments.get("title") or ""))
        except SubagentError as exc:
            return ToolResult(
                call_id=str(getattr(call, "call_id", "") or ""),
                name=self.descriptor.name,
                ok=False,
                content=[{"type": "text", "text": str(exc)}],
                error=f"ERR_TOOL_SCHEMA: {exc}",
            )
        rendered = make_subagent_result(result)
        return ToolResult(
            call_id=str(getattr(call, "call_id", "") or ""),
            name=self.descriptor.name,
            ok=rendered.ok,
            content=rendered.content,
            error=rendered.error,
            meta=rendered.meta,
        )

    async def execute(self, call: Any, ctx: Optional[Dict[str, Any]] = None) -> ToolResult:
        return self.run(call)


__all__ = [
    "DEFAULT_MAX_STEPS",
    "DEFAULT_TOOL_TIMEOUT_SECONDS",
    "SUBAGENT_SYSTEM_PROMPT",
    "SpawnSubagentTool",
    "SubagentError",
    "SubagentRunner",
    "make_subagent_result",
]
