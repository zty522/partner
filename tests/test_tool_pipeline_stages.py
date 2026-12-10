"""Tool pipeline v2: fixed 8 stages, approval providers, result freeze."""
from __future__ import annotations

import asyncio
import json

from partner.tools import (ERR_TOOL_DENIED, ToolCall, ToolDescriptor,
                           ToolPipeline, ToolRegistry, ToolResult)
from partner.tools.approval import CallbackApproval, HeadlessDeny, ReadOnlyAutoApprove
from partner.tools.pipeline import PIPELINE_STAGES


class _Tool:
    def __init__(self, name="echo", *, requires_approval=False, side_effects="none",
                 content=None):
        self.descriptor = ToolDescriptor(
            name=name,
            description="echo tool for pipeline stage tests",
            inputs={"type": "object", "properties": {"value": {"type": "string"}},
                    "required": ["value"], "additionalProperties": False},
            requires_approval=requires_approval,
            side_effects=side_effects,
        )
        self.executions = 0
        self._content = content

    async def execute(self, call: ToolCall, ctx: dict) -> ToolResult:
        self.executions += 1
        content = self._content
        if content is None:
            content = [{"type": "text", "text": f"echo:{call.arguments.get('value')}"}]
        return ToolResult(call_id=call.call_id, name=call.name, ok=True,
                          content=content, meta={"custom": {"nested": 1}})


class _SessionLog:
    def __init__(self):
        self.events = []

    def append(self, event_type, data, *, actor="system", turn_id=None, **kwargs):
        self.events.append({"type": event_type, "data": data})
        return len(self.events)


def _run(coro):
    return asyncio.run(coro)


def _call(name="echo", value="hi"):
    return ToolCall(call_id="call-1", name=name, arguments={"value": value})


def test_stage_order_is_fixed_and_call_is_logged_first():
    stages: list[str] = []
    log = _SessionLog()
    registry = ToolRegistry()
    registry.register(_Tool())
    pipeline = ToolPipeline(registry, session_log=log, stage_observer=stages.append)
    result = _run(pipeline.call(_call()))
    assert result.ok is True
    assert tuple(stages) == PIPELINE_STAGES
    assert [event["type"] for event in log.events] == ["tool/call", "tool/result"]


def test_approval_is_fail_closed_and_providers_decide():
    registry = ToolRegistry()
    tool = _Tool(requires_approval=True, side_effects="write")
    registry.register(tool)
    call = _call()

    denied = _run(ToolPipeline(registry).call(call))
    assert denied.ok is False and denied.error.startswith(ERR_TOOL_DENIED)
    assert denied.meta["approval"] == "denied"
    assert tool.executions == 0

    denied = _run(ToolPipeline(registry, approval=HeadlessDeny()).call(call))
    assert denied.ok is False

    denied = _run(ToolPipeline(registry, approval=ReadOnlyAutoApprove()).call(call))
    assert denied.ok is False

    granted = _run(ToolPipeline(registry, approval=CallbackApproval(lambda c: True)).call(call))
    assert granted.ok is True
    assert granted.meta["approval"] == "granted"
    assert tool.executions == 1

    assert _run(ReadOnlyAutoApprove().request(call, tool.descriptor)) is False
    read_tool = _Tool(side_effects="read")
    assert _run(ReadOnlyAutoApprove().request(call, read_tool.descriptor)) is True


def test_result_is_frozen_json_snapshot():
    registry = ToolRegistry()
    registry.register(_Tool(content=[
        {"type": "text", "text": "binary follows"},
        {"type": "blob", "bytes": b"\x00\x01", "extra": object()},
    ]))
    result = _run(ToolPipeline(registry).call(_call()))
    assert result.meta["frozen"] is True
    assert result.meta["is_error"] is False
    json.dumps(result.content)  # must be serializable
    json.dumps(result.meta)
    assert result.content[1]["bytes"].startswith("<bytes:")
    assert result.meta["custom"] == {"nested": 1}


def test_failed_result_has_is_error_true():
    class _Boom(_Tool):
        async def execute(self, call, ctx):
            raise RuntimeError("boom")

    registry = ToolRegistry()
    registry.register(_Boom())
    result = _run(ToolPipeline(registry).call(_call()))
    assert result.ok is False
    assert result.meta["is_error"] is True
