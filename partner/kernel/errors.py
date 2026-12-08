# -*- coding: utf-8 -*-
"""Kernel error taxonomy.

Capability implementations (llm, tools, fs, shell, ...) subclass these error
types so kernel callers can catch a kernel-owned type without importing the
capability package.  This is what allows ``partner.agent.loop`` to stay free of
``partner.llm`` / ``partner.tools`` imports.
"""
from __future__ import annotations


class KernelError(RuntimeError):
    """Base class for kernel-level failures."""

    code = "ERR_KERNEL"

    def __init__(self, message: str, *, code: str = "") -> None:
        super().__init__(message)
        if code:
            self.code = code

    def __str__(self) -> str:  # pragma: no cover - trivial
        return super().__str__()


class MissingServiceError(KernelError):
    """A required service was not registered on the KernelContext."""

    code = "ERR_KERNEL_SERVICE_MISSING"


class DuplicateServiceError(KernelError):
    """A service name was registered twice without ``replace=True``."""

    code = "ERR_KERNEL_SERVICE_DUPLICATE"


class LLMError(KernelError):
    """Model call failure (raised by any LLM provider seam)."""

    code = "ERR_LLM"

    def __init__(self, message: str, *, code: str = "ERR_LLM", status: int = 0, retriable: bool = False) -> None:
        super().__init__(message, code=code)
        self.status = status
        self.retriable = retriable


class ToolError(KernelError):
    """Tool execution failure (raised by any tool seam)."""

    code = "ERR_TOOL"

    def __init__(self, message: str, *, code: str = "ERR_TOOL", detail: str = "") -> None:
        super().__init__(message, code=code)
        self.detail = detail


class ApprovalDenied(ToolError):
    """A tool requiring approval was denied or no approval provider exists."""

    code = "ERR_TOOL_DENIED"
