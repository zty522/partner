"""Tool execution pipeline v1 (``partner.tools``).

Public surface::

    from partner.tools import (
        ToolDescriptor, validate_descriptor, as_llm_tool,
        ToolError, ERR_TOOL_SCHEMA, ERR_TOOL_DENIED, ERR_TOOL_TIMEOUT,
        ERR_TOOL_INTERNAL, ERR_TOOL_NOT_FOUND,
        ToolCall, ToolResult, HookOutcome, ToolPipeline,
        PreHook, PostHook, ReadOnlyGuard, PathGuard,
        ToolRegistry, builtin_tools, register_builtin_tools,
    )

Wiring into the agent loop::

    pipeline = ToolPipeline(registry, session_log=session_log,
                            hooks=[PathGuard(workspace), ReadOnlyGuard()],
                            approval=approver)
    tools_for_model = pipeline.describe()
    result = await pipeline.call(ToolCall(call_id=..., name=..., arguments=...))
"""

from .builtin import (
    FS_READ_MAX_BYTES,
    FsListTool,
    FsReadTool,
    FsWriteTool,
    HttpGetTool,
    ShellExecTool,
    builtin_tools,
    register_builtin_tools,
    resolve_in_workspace,
)
from .descriptor import (
    DEFAULT_TIMEOUT_SECONDS,
    SIDE_EFFECTS,
    Tool,
    ToolDescriptor,
    as_llm_tool,
    validate_descriptor,
)
from .errors import (
    ERROR_CODES,
    ERR_TOOL_DENIED,
    ERR_TOOL_INTERNAL,
    ERR_TOOL_NOT_FOUND,
    ERR_TOOL_SCHEMA,
    ERR_TOOL_TIMEOUT,
    ToolError,
)
from .hooks import PathGuard, PostHook, PreHook, ReadOnlyGuard, is_inside_workspace
from .pipeline import (
    DEFAULT_MAX_OUTPUT_BYTES,
    Approval,
    HookOutcome,
    ToolCall,
    ToolPipeline,
    ToolResult,
    validate_arguments,
)
from .registry import ToolRegistry

__all__ = [
    "DEFAULT_MAX_OUTPUT_BYTES",
    "DEFAULT_TIMEOUT_SECONDS",
    "ERROR_CODES",
    "ERR_TOOL_DENIED",
    "ERR_TOOL_INTERNAL",
    "ERR_TOOL_NOT_FOUND",
    "ERR_TOOL_SCHEMA",
    "ERR_TOOL_TIMEOUT",
    "FS_READ_MAX_BYTES",
    "SIDE_EFFECTS",
    "Approval",
    "FsListTool",
    "FsReadTool",
    "FsWriteTool",
    "HookOutcome",
    "HttpGetTool",
    "PathGuard",
    "PostHook",
    "PreHook",
    "ReadOnlyGuard",
    "ShellExecTool",
    "Tool",
    "ToolCall",
    "ToolDescriptor",
    "ToolError",
    "ToolPipeline",
    "ToolRegistry",
    "ToolResult",
    "as_llm_tool",
    "builtin_tools",
    "is_inside_workspace",
    "register_builtin_tools",
    "resolve_in_workspace",
    "validate_arguments",
    "validate_descriptor",
]
