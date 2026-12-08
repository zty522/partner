"""Tool error codes and the single exception type used by the tool layer.

``ToolError`` is the only error type tools/policies raise.  ``ToolPipeline``
turns it into ``ToolResult.error = "<CODE>: <message>"`` and never lets it
escape.

Spec: ``docs/spec/tool_pipeline.md`` §6.
"""

from __future__ import annotations

#: Arguments did not satisfy the descriptor ``inputs`` schema.
ERR_TOOL_SCHEMA = "ERR_TOOL_SCHEMA"
#: A policy hook, the sandbox, or the approval stage refused the call.
ERR_TOOL_DENIED = "ERR_TOOL_DENIED"
#: The tool exceeded ``ToolDescriptor.timeout_seconds``.
ERR_TOOL_TIMEOUT = "ERR_TOOL_TIMEOUT"
#: The tool raised, returned garbage, or the pipeline failed internally.
ERR_TOOL_INTERNAL = "ERR_TOOL_INTERNAL"
#: No tool is registered under the requested name.
ERR_TOOL_NOT_FOUND = "ERR_TOOL_NOT_FOUND"

ERROR_CODES = (
    ERR_TOOL_SCHEMA,
    ERR_TOOL_DENIED,
    ERR_TOOL_TIMEOUT,
    ERR_TOOL_INTERNAL,
    ERR_TOOL_NOT_FOUND,
)


class ToolError(Exception):
    """Tool-layer failure carrying a stable machine code.

    ``str(ToolError(...))`` renders exactly as it appears in
    ``ToolResult.error`` (``"ERR_TOOL_...: <message>"``).
    """

    def __init__(self, code: str, message: str = "") -> None:
        if not code:
            raise ValueError("ToolError requires a non-empty code")
        self.code = str(code)
        self.message = "" if message is None else str(message)
        super().__init__(f"{self.code}: {self.message}" if self.message else self.code)

    @property
    def as_text(self) -> str:
        """``"<CODE>: <message>"`` -- the canonical ToolResult.error text."""
        return f"{self.code}: {self.message}" if self.message else self.code

    def __str__(self) -> str:  # keep the raised text identical to result.error
        return self.as_text

    def __repr__(self) -> str:
        return f"ToolError(code={self.code!r}, message={self.message!r})"


def is_tool_error(value: object) -> bool:
    """Small helper for callers that may receive either exception shape."""
    return isinstance(value, ToolError)


__all__ = [
    "ERROR_CODES",
    "ERR_TOOL_DENIED",
    "ERR_TOOL_INTERNAL",
    "ERR_TOOL_NOT_FOUND",
    "ERR_TOOL_SCHEMA",
    "ERR_TOOL_TIMEOUT",
    "ToolError",
    "is_tool_error",
]
