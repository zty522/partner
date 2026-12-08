# -*- coding: utf-8 -*-
"""partner.kernel — the dependency-free kernel layer (L0).

Public surface:

* ``KernelContext``: service registry / dependency injection used to keep the
  kernel free of concrete capability imports;
* capability protocols: ``LLMProvider``, ``ToolInvoker``, ``ToolRegistryLike``,
  ``SessionLogLike``, ``EventCatalogLike``, ``FlowRegistryLike``,
  ``JobRepositoryLike``;
* value types: ``ToolCall``, ``LLMResponse``;
* error taxonomy: ``KernelError``, ``LLMError``, ``ToolError``, ...

Nothing in this package may import another ``partner.*`` package.
"""
from __future__ import annotations

from .context import KernelContext
from .errors import (
    ApprovalDenied,
    DuplicateServiceError,
    KernelError,
    LLMError,
    MissingServiceError,
    ToolError,
)
from .interfaces import (
    EventCatalogLike,
    FlowRegistryLike,
    JobRepositoryLike,
    LLMProvider,
    LLMResponse,
    SessionLogLike,
    ToolCall,
    ToolInvoker,
    ToolRegistryLike,
)

__all__ = [
    "ApprovalDenied",
    "DuplicateServiceError",
    "EventCatalogLike",
    "FlowRegistryLike",
    "JobRepositoryLike",
    "KernelContext",
    "KernelError",
    "LLMError",
    "LLMProvider",
    "LLMResponse",
    "MissingServiceError",
    "SessionLogLike",
    "ToolCall",
    "ToolError",
    "ToolInvoker",
    "ToolRegistryLike",
    "create_context",
]


def create_context(**settings) -> KernelContext:
    """Factory used by the component manifest / app bootstrap."""
    return KernelContext(settings=settings)
