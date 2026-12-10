"""Tool execution pipeline v1 -- spec §7 coverage.

All tests are sync functions driving ``asyncio.run`` because the repository's
pytest config has no ``asyncio_mode``; every test builds its own workspace
under ``tmp_path`` and its own in-memory session log.

Spec: ``docs/spec/tool_pipeline.md`` §7.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from partner.tools import (
    ERR_TOOL_DENIED,
    ERR_TOOL_INTERNAL,
    ERR_TOOL_NOT_FOUND,
    ERR_TOOL_SCHEMA,
    ERR_TOOL_TIMEOUT,
    FsListTool,
    FsReadTool,
    FsWriteTool,
    HttpGetTool,
    PathGuard,
    ReadOnlyGuard,
    ShellExecTool,
    ToolCall,
    ToolDescriptor,
    ToolError,
    ToolPipeline,
    ToolRegistry,
    ToolResult,
    as_llm_tool,
    builtin_tools,
    register_builtin_tools,
    validate_descriptor,
)


# ---------------------------------------------------------------------------
# Fakes / helpers
# ---------------------------------------------------------------------------


class FakeSessionLog:
    """Duck-type compatible with ``partner.session.SessionLog.append``."""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def append(
        self,
        event_type: str,
        data: dict,
        *,
        actor: str = "system",
        turn_id: str | None = None,
        parent_seq: int | None = None,
        sync: bool = True,
    ) -> int:
        self.events.append(
            {
                "type": event_type,
                "data": data,
                "actor": actor,
                "turn_id": turn_id,
                "seq": len(self.events) + 1,
            }
        )
        return len(self.events)

    def types(self) -> list[str]:
        return [event["type"] for event in self.events]

    def of_type(self, event_type: str) -> list[dict]:
        return [event for event in self.events if event["type"] == event_type]


class FakeApproval:
    """One-shot approval source with a call counter."""

    def __init__(self, grant: bool = True) -> None:
        self.grant = grant
        self.requests: list[ToolCall] = []

    async def request(self, call: ToolCall) -> bool:
        self.requests.append(call)
        return self.grant


def _descriptor(name: str, **overrides) -> ToolDescriptor:
    defaults = dict(
        description=f"Test tool {name} used by the pipeline test-suite.",
        inputs={
            "type": "object",
            "properties": {
                "value": {"type": "string"},
                "path": {"type": "string"},
            },
            "required": ["value"],
            "additionalProperties": False,
        },
    )
    defaults.update(overrides)
    return ToolDescriptor(name=name, **defaults)


class RecordingTool:
    """Tool that records executions and returns a fixed result."""

    def __init__(self, name: str = "echo_tool", *a, **kw) -> None:
        self.descriptor = _descriptor(name, **kw)
        self.calls: list[ToolCall] = []

    async def execute(self, call: ToolCall, ctx: dict) -> ToolResult:
        self.calls.append(call)
        return ToolResult(
            call_id=call.call_id,
            name=call.name,
            ok=True,
            content=[{"type": "text", "text": f"echo:{call.arguments.get('value')}"}],
        )


class FailingTool:
    def __init__(self, name: str = "fail_tool", *, fail_times: int = 10, **kw) -> None:
        self.descriptor = _descriptor(name, **kw)
        self.fail_times = fail_times
        self.attempts = 0

    async def execute(self, call: ToolCall, ctx: dict) -> ToolResult:
        self.attempts += 1
        raise RuntimeError("boom from tool body")


class RetryOnceTool:
    def __init__(self, name: str = "retry_tool") -> None:
        self.descriptor = _descriptor(name)
        self.attempts = 0

    async def execute(self, call: ToolCall, ctx: dict) -> ToolResult:
        self.attempts += 1
        if self.attempts == 1:
            raise RuntimeError("transient failure")
        return ToolResult(
            call_id=call.call_id,
            name=call.name,
            ok=True,
            content=[{"type": "text", "text": "second attempt"}],
        )


class SlowTool:
    def __init__(self, name: str = "slow_tool", delay: float = 1.0) -> None:
        # 0.2s timeout is below validate_descriptor's 1s floor, so the
        # registry must allow validate=False for this probe.
        self.descriptor = _descriptor(name, timeout_seconds=0.2, side_effects="read")
        self.delay = delay
        self.attempts = 0

    async def execute(self, call: ToolCall, ctx: dict) -> ToolResult:
        self.attempts += 1
        await asyncio.sleep(self.delay)
        return ToolResult(call_id=call.call_id, name=call.name, ok=True, content=[])


class LargeOutputTool:
    def __init__(self, name: str = "big_output_tool", size: int = 10_000) -> None:
        self.descriptor = _descriptor(name)
        self.size = size

    async def execute(self, call: ToolCall, ctx: dict) -> ToolResult:
        text = "A" * (self.size // 2) + "B" * (self.size // 2)
        return ToolResult(
            call_id=call.call_id,
            name=call.name,
            ok=True,
            content=[{"type": "text", "text": text}],
        )


class RecordingHooks:
    """Pre/post hook pair that records waterfall order into ``trace``."""

    def __init__(self) -> None:
        self.trace: list[str] = []

    class _Pre:
        stage = "pre"

        def __init__(self, owner: "RecordingHooks") -> None:
            self.owner = owner

        def __call__(self, call, ctx, next):
            self.owner.trace.append("pre")
            return None  # == await next()

    class _Post:
        stage = "post"

        def __init__(self, owner: "RecordingHooks") -> None:
            self.owner = owner

        def __call__(self, call, result, ctx, next):
            self.owner.trace.append("post")
            return None

    def pair(self) -> list:
        return [self._Pre(self), self._Post(self)]


class DenyHook:
    stage = "pre"

    def __init__(self, reason: str = "denied by test hook") -> None:
        self.reason = reason

    async def __call__(self, call, ctx, next):
        from partner.tools import HookOutcome

        return HookOutcome("deny", self.reason)


class AllowAfterDenyHook:
    """Outer hook that *tries* to loosen an inner deny (monotonic guard)."""

    stage = "pre"

    async def __call__(self, call, ctx, next):
        from partner.tools import HookOutcome

        inner = await next()
        if inner.action == "deny":
            return HookOutcome("allow", "tried to override deny")
        return HookOutcome("allow")


class InnerDenyHook:
    stage = "pre"

    async def __call__(self, call, ctx, next):
        from partner.tools import HookOutcome

        return HookOutcome("deny", "inner deny")


class CountingPreHook:
    stage = "pre"

    def __init__(self) -> None:
        self.count = 0

    def __call__(self, call, ctx, next):
        self.count += 1
        return None


def _registry(*tools) -> ToolRegistry:
    registry = ToolRegistry()
    for tool in tools:
        registry.register(tool)
    return registry


def _call(name: str = "echo_tool", value: str = "hi", call_id: str = "call-1") -> ToolCall:
    arguments = {"value": value}
    return ToolCall(call_id=call_id, name=name, arguments=arguments)


def _run(coro):
    """Drive a coroutine without pytest-asyncio."""
    return asyncio.run(coro)


def _text(result: ToolResult) -> str:
    return "".join(part.get("text", "") for part in result.content if part.get("type") == "text")


# ---------------------------------------------------------------------------
# 1. Happy path: call -> hooks -> execute -> result, two session events
# ---------------------------------------------------------------------------


def test_normal_call_runs_hooks_executes_and_logs_two_events(tmp_path: Path) -> None:
    tool = RecordingTool()
    hooks = RecordingHooks()
    log = FakeSessionLog()
    pipeline = ToolPipeline(_registry(tool), session_log=log, hooks=hooks.pair())

    result = _run(pipeline.call(_call()))

    assert result.ok is True
    assert result.call_id == "call-1"
    assert result.name == "echo_tool"
    assert _text(result) == "echo:hi"
    assert result.error is None
    assert tool.calls == [_call()]
    assert hooks.trace == ["pre", "post"]

    assert log.types() == ["tool/call", "tool/result"]
    call_event = log.of_type("tool/call")[0]["data"]
    assert call_event["call_id"] == "call-1"
    assert call_event["tool"] == "echo_tool"
    assert call_event["arguments"] == {"value": "hi"}
    result_event = log.of_type("tool/result")[0]["data"]
    assert result_event["call_id"] == "call-1"
    assert result_event["tool"] == "echo_tool"
    assert result_event["ok"] is True
    assert result_event["content"] == result.content
    assert isinstance(result_event["duration_ms"], int)
    assert "error" not in result_event
    # meta keeps bookkeeping the pipeline promises.
    assert result.meta["attempts"] == 1
    assert result.meta["truncated"] is False


# ---------------------------------------------------------------------------
# 2. Invalid schema: body never runs, ERR_TOOL_SCHEMA
# ---------------------------------------------------------------------------


def test_invalid_arguments_rejected_before_tool_body() -> None:
    tool = RecordingTool()
    log = FakeSessionLog()
    pipeline = ToolPipeline(_registry(tool), session_log=log)

    bad = ToolCall(call_id="call-bad", name="echo_tool", arguments={})
    result = _run(pipeline.call(bad))

    assert result.ok is False
    assert result.error.startswith(ERR_TOOL_SCHEMA)
    assert tool.calls == []  # body never executed
    assert result.content == []
    # The call is still audited, including the failure result.
    assert log.types() == ["tool/call", "tool/result"]
    assert log.of_type("tool/result")[0]["data"]["error"].startswith(ERR_TOOL_SCHEMA)

    # A wrong-typed argument is also rejected.
    mistyped = ToolCall(call_id="call-bad2", name="echo_tool", arguments={"value": 42})
    assert _run(pipeline.call(mistyped)).error.startswith(ERR_TOOL_SCHEMA)


def test_unknown_tool_returns_not_found_without_raising() -> None:
    pipeline = ToolPipeline(ToolRegistry())
    result = _run(pipeline.call(ToolCall(call_id="c", name="nope_tool", arguments={})))
    assert result.ok is False
    assert result.error.startswith(ERR_TOOL_NOT_FOUND)


# ---------------------------------------------------------------------------
# 3. Pre hook deny: body never runs
# ---------------------------------------------------------------------------


def test_pre_hook_deny_stops_tool_body() -> None:
    tool = RecordingTool()
    log = FakeSessionLog()
    pipeline = ToolPipeline(
        _registry(tool), session_log=log, hooks=[DenyHook("blocked by policy")]
    )

    result = _run(pipeline.call(_call()))

    assert result.ok is False
    assert result.error.startswith(ERR_TOOL_DENIED)
    assert "blocked by policy" in result.error
    assert tool.calls == []
    assert log.of_type("tool/result")[0]["data"]["ok"] is False


def test_hooks_can_only_tighten_a_deny() -> None:
    """Monotonic guard: an outer allow cannot loosen an inner deny."""
    tool = RecordingTool()
    pipeline = ToolPipeline(
        _registry(tool), hooks=[AllowAfterDenyHook(), InnerDenyHook()]
    )
    result = _run(pipeline.call(_call()))
    assert result.ok is False
    assert result.error.startswith(ERR_TOOL_DENIED)
    assert tool.calls == []


# ---------------------------------------------------------------------------
# 4. requires_approval without an approver -> denied
# ---------------------------------------------------------------------------


def test_requires_approval_without_approver_is_denied() -> None:
    tool = RecordingTool(name="danger_tool", requires_approval=True)
    pipeline = ToolPipeline(_registry(tool))  # approval=None

    result = _run(pipeline.call(_call(name="danger_tool")))

    assert result.ok is False
    assert result.error.startswith(ERR_TOOL_DENIED)
    assert "approval" in result.error
    assert tool.calls == []
    assert result.meta["approval"] == "denied"


def test_requires_approval_with_denying_approver_is_denied() -> None:
    tool = RecordingTool(name="danger_tool", requires_approval=True)
    approver = FakeApproval(grant=False)
    pipeline = ToolPipeline(_registry(tool), approval=approver)

    result = _run(pipeline.call(_call(name="danger_tool")))

    assert result.ok is False
    assert result.error.startswith(ERR_TOOL_DENIED)
    assert tool.calls == []
    assert len(approver.requests) == 1


def test_requires_approval_with_granting_approver_executes() -> None:
    tool = RecordingTool(name="danger_tool", requires_approval=True)
    approver = FakeApproval(grant=True)
    pipeline = ToolPipeline(_registry(tool), approval=approver)

    result = _run(pipeline.call(_call(name="danger_tool")))

    assert result.ok is True
    assert len(tool.calls) == 1
    assert len(approver.requests) == 1
    assert result.meta["approval"] == "granted"


# ---------------------------------------------------------------------------
# 5. Timeout tool -> ERR_TOOL_TIMEOUT (0.2s tool)
# ---------------------------------------------------------------------------


def test_timeout_tool_returns_err_tool_timeout() -> None:
    tool = SlowTool(delay=1.0)
    registry = ToolRegistry()
    registry.register(tool, validate=False)  # 0.2s is below the schema floor

    pipeline = ToolPipeline(registry)
    started = time.monotonic()
    result = _run(pipeline.call(_call(name="slow_tool")))
    elapsed = time.monotonic() - started

    assert result.ok is False
    assert result.error == f"{ERR_TOOL_TIMEOUT}: 0.2s"
    assert elapsed < 1.0  # wait_for fired long before the tool finished
    assert result.meta["attempts"] == 1


# ---------------------------------------------------------------------------
# 6. Output truncation -> meta.truncated=True (head + tail preserved)
# ---------------------------------------------------------------------------


def test_oversized_output_is_truncated_head_and_tail() -> None:
    tool = LargeOutputTool(size=10_000)
    log = FakeSessionLog()
    pipeline = ToolPipeline(_registry(tool), session_log=log, max_output_bytes=200)

    result = _run(pipeline.call(_call(name="big_output_tool")))

    assert result.ok is True
    assert result.meta["truncated"] is True
    text = _text(result)
    assert len(text.encode("utf-8")) <= 200
    assert text.startswith("A" * 20)
    assert text.endswith("B" * 20)
    assert "truncated" in text
    # Logged content is the truncated content.
    assert log.of_type("tool/result")[0]["data"]["content"] == result.content


def test_small_output_is_not_truncated() -> None:
    tool = RecordingTool()
    pipeline = ToolPipeline(_registry(tool), max_output_bytes=64)
    result = _run(pipeline.call(_call()))
    assert result.meta["truncated"] is False
    assert _text(result) == "echo:hi"


# ---------------------------------------------------------------------------
# 7. fs_read path escape -> denied (PathGuard, then the tool's own check)
# ---------------------------------------------------------------------------


def test_fs_read_path_escape_denied_by_path_guard(tmp_path: Path) -> None:
    (tmp_path / "inside.txt").write_text("inside", encoding="utf-8")
    registry = ToolRegistry()
    register_builtin_tools(registry, tmp_path)
    log = FakeSessionLog()
    pipeline = ToolPipeline(
        registry, session_log=log, hooks=[PathGuard(tmp_path)]
    )

    escape = ToolCall(
        call_id="escape-1", name="fs_read", arguments={"path": "../../etc/passwd"}
    )
    result = _run(pipeline.call(escape))

    assert result.ok is False
    assert result.error.startswith(ERR_TOOL_DENIED)
    assert "outside workspace" in result.error
    assert log.of_type("tool/result")[0]["data"]["ok"] is False

    # Absolute escapes are denied too.
    absolute = ToolCall(call_id="escape-2", name="fs_read", arguments={"path": "/etc/passwd"})
    assert _run(pipeline.call(absolute)).error.startswith(ERR_TOOL_DENIED)


def test_fs_read_escape_denied_even_without_path_guard(tmp_path: Path) -> None:
    """Belt-and-braces: the tool body repeats the containment check."""
    registry = ToolRegistry()
    register_builtin_tools(registry, tmp_path)
    pipeline = ToolPipeline(registry)  # no hooks at all

    result = _run(
        pipeline.call(
            ToolCall(call_id="escape-3", name="fs_read", arguments={"path": "../../etc/passwd"})
        )
    )
    assert result.ok is False
    assert result.error.startswith(ERR_TOOL_DENIED)


# ---------------------------------------------------------------------------
# 8. Tool raising an exception -> ok=False, process survives
# ---------------------------------------------------------------------------


def test_tool_exception_is_contained() -> None:
    tool = FailingTool(fail_times=10)
    log = FakeSessionLog()
    pipeline = ToolPipeline(_registry(tool), session_log=log)

    first = _run(pipeline.call(_call(name="fail_tool", call_id="crash-1")))

    assert first.ok is False
    assert first.error.startswith(ERR_TOOL_INTERNAL)
    assert "boom from tool body" in first.error
    # Pure tool (side_effects="none") gets exactly one retry.
    assert tool.attempts == 2
    assert first.meta["attempts"] == 2
    assert log.of_type("tool/result")[0]["data"]["ok"] is False

    # The pipeline is still usable afterwards (the process did not crash).
    second = _run(pipeline.call(_call(name="fail_tool", call_id="crash-2")))
    assert second.ok is False
    assert second.error.startswith(ERR_TOOL_INTERNAL)


def test_retry_once_only_for_pure_tools() -> None:
    retrying = RetryOnceTool()
    pipeline = ToolPipeline(_registry(retrying))
    result = _run(pipeline.call(_call(name="retry_tool")))
    assert result.ok is True
    assert retrying.attempts == 2
    assert result.meta["attempts"] == 2

    side_effecting = FailingTool(name="write_tool", side_effects="write")
    pipeline2 = ToolPipeline(_registry(side_effecting))
    failed = _run(pipeline2.call(_call(name="write_tool")))
    assert failed.ok is False
    assert side_effecting.attempts == 1  # never replay a world-changing tool


# ---------------------------------------------------------------------------
# Supporting API coverage
# ---------------------------------------------------------------------------


def test_descriptor_validation_and_llm_rendering() -> None:
    good = _descriptor("good_tool")
    assert validate_descriptor(good) == []
    rendered = as_llm_tool(good)
    assert set(rendered) == {"name", "description", "input_schema"}
    assert rendered["name"] == "good_tool"
    assert rendered["input_schema"] is good.inputs

    bad_name = ToolDescriptor(name="Bad Name", description=good.description, inputs=good.inputs)
    assert any(err.startswith("name:") for err in validate_descriptor(bad_name))

    short_desc = ToolDescriptor(name="ok_tool", description="short", inputs=good.inputs)
    assert any(err.startswith("description:") for err in validate_descriptor(short_desc))

    no_object = ToolDescriptor(name="ok_tool", description=good.description, inputs={"type": "array"})
    assert any(err.startswith("inputs:") for err in validate_descriptor(no_object))

    bad_timeout = ToolDescriptor(
        name="ok_tool", description=good.description, inputs=good.inputs, timeout_seconds=0.2
    )
    assert any(err.startswith("timeout_seconds:") for err in validate_descriptor(bad_timeout))

    bad_side_effects = ToolDescriptor(
        name="ok_tool", description=good.description, inputs=good.inputs, side_effects="teleport"
    )
    assert any(err.startswith("side_effects:") for err in validate_descriptor(bad_side_effects))


def test_registry_rejects_duplicates_and_describes_all() -> None:
    registry = ToolRegistry()
    registry.register(RecordingTool("alpha_tool"))
    with pytest.raises(ToolError) as excinfo:
        registry.register(RecordingTool("alpha_tool"))
    assert excinfo.value.code == ERR_TOOL_INTERNAL
    assert "duplicate" in excinfo.value.message

    registry.register(RecordingTool("beta_tool"))
    described = registry.describe_all()
    assert [item["name"] for item in described] == ["alpha_tool", "beta_tool"]
    assert ToolPipeline(registry).describe() == described
    assert [tool.descriptor.name for tool in registry.list_tools()] == ["alpha_tool", "beta_tool"]

    with pytest.raises(ToolError) as missing:
        registry.get("gamma_tool")
    assert missing.value.code == ERR_TOOL_NOT_FOUND

    with pytest.raises(NotImplementedError):
        registry.register_component(object())


def test_call_never_raises_when_registry_lookup_explodes() -> None:
    class BrokenRegistry:
        def get(self, name):
            raise RuntimeError("registry exploded")

        def describe_all(self):
            return []

    pipeline = ToolPipeline(BrokenRegistry())
    result = _run(pipeline.call(_call()))
    assert result.ok is False
    assert result.error.startswith(ERR_TOOL_INTERNAL)
    assert pipeline.describe() == []


def test_read_only_guard_denies_execute_side_effects() -> None:
    workspace = Path.cwd()
    registry = ToolRegistry()
    registry.register(RecordingTool("safe_read_tool", side_effects="read"))
    registry.register(RecordingTool("run_tool", side_effects="execute"))
    pipeline = ToolPipeline(registry, hooks=[ReadOnlyGuard()])

    allowed = _run(pipeline.call(_call(name="safe_read_tool")))
    assert allowed.ok is True

    denied = _run(pipeline.call(_call(name="run_tool")))
    assert denied.ok is False
    assert denied.error.startswith(ERR_TOOL_DENIED)
    assert "read-only" in denied.error

    # An explicit allowlist tightens further.
    pipeline2 = ToolPipeline(
        registry, hooks=[ReadOnlyGuard(allowed_tools={"safe_read_tool"})]
    )
    assert _run(pipeline2.call(_call(name="run_tool"))).error.startswith(ERR_TOOL_DENIED)


def test_call_sync_wrapper_and_idempotent_result_logging() -> None:
    tool = RecordingTool()
    log = FakeSessionLog()
    pipeline = ToolPipeline(_registry(tool), session_log=log)

    result = pipeline.call_sync(_call(call_id="sync-1"))
    assert result.ok is True
    assert result.call_id == "sync-1"

    # Same call_id twice: tool/result must be logged exactly once.
    pipeline.call_sync(_call(call_id="sync-2"))
    pipeline.call_sync(_call(call_id="sync-2"))
    result_events = log.of_type("tool/result")
    assert len(result_events) == 2
    assert len({event["data"]["call_id"] for event in result_events}) == 2


def test_arguments_are_redacted_before_logging() -> None:
    class SecretTool(RecordingTool):
        def __init__(self) -> None:
            super().__init__("secret_tool")
            self.descriptor = _descriptor(
                "secret_tool",
                inputs={
                    "type": "object",
                    "properties": {"api_key": {"type": "string"}},
                    "required": ["api_key"],
                    "additionalProperties": False,
                },
            )

    log = FakeSessionLog()
    pipeline = ToolPipeline(_registry(SecretTool()), session_log=log)
    result = _run(
        pipeline.call(
            ToolCall(call_id="secret-1", name="secret_tool", arguments={"api_key": "sk-123"})
        )
    )
    assert result.ok is True
    logged = log.of_type("tool/call")[0]["data"]["arguments"]
    assert logged["api_key"] == "***"


# ---------------------------------------------------------------------------
# Built-in tools (fs_write / fs_list / shell_exec / http_get)
# ---------------------------------------------------------------------------


def test_fs_write_requires_approval_and_writes_inside_workspace(tmp_path: Path) -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry, tmp_path)

    no_approval = ToolPipeline(registry)
    denied = _run(
        no_approval.call(
            ToolCall(
                call_id="w1",
                name="fs_write",
                arguments={"path": "sub/dir/out.txt", "content": "hello"},
            )
        )
    )
    assert denied.ok is False
    assert denied.error.startswith(ERR_TOOL_DENIED)
    assert not (tmp_path / "sub" / "dir" / "out.txt").exists()

    with_approval = ToolPipeline(
        registry, approval=FakeApproval(True), hooks=[PathGuard(tmp_path)]
    )
    ok = _run(
        with_approval.call(
            ToolCall(
                call_id="w2",
                name="fs_write",
                arguments={"path": "sub/dir/out.txt", "content": "hello"},
            )
        )
    )
    assert ok.ok is True
    assert (tmp_path / "sub" / "dir" / "out.txt").read_text(encoding="utf-8") == "hello"


def test_fs_read_and_fs_list_serve_workspace_files(tmp_path: Path) -> None:
    (tmp_path / "data.txt").write_text("line1\nline2\nline3\n", encoding="utf-8")
    (tmp_path / "empty.txt").write_text("", encoding="utf-8")
    (tmp_path / "nested").mkdir()
    registry = ToolRegistry()
    register_builtin_tools(registry, tmp_path)
    pipeline = ToolPipeline(registry, hooks=[PathGuard(tmp_path)])

    read = _run(
        pipeline.call(
            ToolCall(call_id="r1", name="fs_read", arguments={"path": "data.txt", "limit": 2})
        )
    )
    assert read.ok is True
    assert _text(read).splitlines()[:2] == ["line1", "line2"]

    listing = _run(pipeline.call(ToolCall(call_id="l1", name="fs_list", arguments={"path": "."})))
    assert listing.ok is True
    entries = json.loads(_text(listing))
    assert [entry["name"] for entry in entries] == ["data.txt", "empty.txt", "nested"]
    assert {entry["type"] for entry in entries} == {"file", "dir"}
    assert all("size" in entry and "mtime" in entry for entry in entries)

    missing = _run(
        pipeline.call(ToolCall(call_id="r2", name="fs_read", arguments={"path": "nope.txt"}))
    )
    assert missing.ok is False
    assert missing.error.startswith(ERR_TOOL_INTERNAL)


def test_fs_list_and_write_escape_attempts_are_denied(tmp_path: Path) -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry, tmp_path)
    pipeline = ToolPipeline(registry, approval=FakeApproval(True))

    listing = _run(
        pipeline.call(ToolCall(call_id="e1", name="fs_list", arguments={"path": "../"}))
    )
    assert listing.ok is False
    assert listing.error.startswith(ERR_TOOL_DENIED)

    writing = _run(
        pipeline.call(
            ToolCall(
                call_id="e2",
                name="fs_write",
                arguments={"path": "../escape.txt", "content": "nope"},
            )
        )
    )
    assert writing.ok is False
    assert writing.error.startswith(ERR_TOOL_DENIED)
    assert not (tmp_path.parent / "escape.txt").exists()


def test_shell_exec_runs_command_inside_workspace(tmp_path: Path) -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry, tmp_path)
    pipeline = ToolPipeline(registry, approval=FakeApproval(True))

    result = _run(
        pipeline.call(
            ToolCall(call_id="sh1", name="shell_exec", arguments={"command": "echo hello"})
        )
    )
    assert result.ok is True
    payload = json.loads(_text(result))
    assert payload["returncode"] == 0
    assert "hello" in payload["stdout"]

    failing = _run(
        pipeline.call(
            ToolCall(call_id="sh2", name="shell_exec", arguments={"command": "exit 3"})
        )
    )
    assert failing.ok is False
    assert json.loads(_text(failing))["returncode"] == 3

    escape_cwd = _run(
        pipeline.call(
            ToolCall(call_id="sh3", name="shell_exec", arguments={"command": "pwd", "cwd": ".."})
        )
    )
    assert escape_cwd.ok is False
    assert escape_cwd.error.startswith(ERR_TOOL_DENIED)


def test_http_get_rejects_non_http_schemes() -> None:
    registry = ToolRegistry()
    registry.register(HttpGetTool())
    pipeline = ToolPipeline(registry)

    for scheme_url in ("file:///etc/passwd", "ftp://example.com/x", "not a url"):
        result = _run(
            pipeline.call(
                ToolCall(call_id="h1", name="http_get", arguments={"url": scheme_url})
            )
        )
        assert result.ok is False
        assert result.error.startswith(ERR_TOOL_DENIED)


def test_builtin_tools_are_registrable_and_described(tmp_path: Path) -> None:
    tools = builtin_tools(tmp_path)
    assert [tool.descriptor.name for tool in tools] == [
        "fs_read",
        "fs_write",
        "fs_list",
        "shell_exec",
        "http_get",
        "workflow_list",
    ]
    assert isinstance(tools[0], FsReadTool)
    assert isinstance(tools[1], FsWriteTool)
    assert isinstance(tools[2], FsListTool)
    assert isinstance(tools[3], ShellExecTool)
    assert isinstance(tools[4], HttpGetTool)

    registry = ToolRegistry()
    register_builtin_tools(registry, tmp_path)
    described = registry.describe_all()
    assert [item["name"] for item in described] == sorted(
        ["fs_read", "fs_write", "fs_list", "shell_exec", "http_get",
         "workflow_list"]
    )
    fs_write_descriptor = registry.get("fs_write").descriptor
    assert fs_write_descriptor.requires_approval is True
    assert fs_write_descriptor.side_effects == "write"
    shell_descriptor = registry.get("shell_exec").descriptor
    assert shell_descriptor.side_effects == "execute"
    assert shell_descriptor.requires_approval is True
    assert registry.get("http_get").descriptor.side_effects == "network"
    assert registry.get("workflow_list").descriptor.side_effects == "read"
