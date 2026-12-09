# -*- coding: utf-8 -*-
"""partner.kernel — the dependency-free kernel layer (L0).

Public surface:

* ``KernelContext``: service registry / dependency injection used to keep the
  kernel free of concrete capability imports;
* capability protocols: ``LLMProvider``, ``ToolInvoker``, ``ToolRegistryLike``,
  ``SessionLogLike``, ``EventCatalogLike``, ``FlowRegistryLike``,
  ``JobRepositoryLike``, ``TaskGraphStoreLike``;
* value types: ``ToolCall``, ``LLMResponse``;
* job and task-graph contracts: ``JobRecord``, ``TaskRecord``, ``TaskGraph``;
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
    TaskGraphStoreLike,
    ToolCall,
    ToolInvoker,
    ToolRegistryLike,
)
from .jobs import JobRecord
from .tasks import (
    DuplicateTaskError,
    InvalidTransitionError,
    JOB_TO_TASK_STATUS,
    TASK_API_VERSION,
    TASK_KINDS,
    TASK_STATUSES,
    TASK_TO_JOB_STATUS,
    TERMINAL_TASK_STATUSES,
    TaskBudget,
    TaskEvidence,
    TaskGraph,
    TaskGraphError,
    TaskRecord,
    UnknownTaskError,
)

__all__ = [
    "ApprovalDenied",
    "DuplicateServiceError",
    "DuplicateTaskError",
    "EventCatalogLike",
    "FlowRegistryLike",
    "InvalidTransitionError",
    "JOB_TO_TASK_STATUS",
    "JobRecord",
    "JobRepositoryLike",
    "KernelContext",
    "KernelError",
    "LLMError",
    "LLMProvider",
    "LLMResponse",
    "MissingServiceError",
    "SessionLogLike",
    "TASK_API_VERSION",
    "TASK_KINDS",
    "TASK_STATUSES",
    "TASK_TO_JOB_STATUS",
    "TERMINAL_TASK_STATUSES",
    "TaskBudget",
    "TaskEvidence",
    "TaskGraph",
    "TaskGraphError",
    "TaskGraphStoreLike",
    "TaskRecord",
    "ToolCall",
    "ToolError",
    "ToolInvoker",
    "ToolRegistryLike",
    "UnknownTaskError",
    "create_context",
]


def create_context(**settings) -> KernelContext:
    """Factory used by the component manifest / app bootstrap."""
    return KernelContext(settings=settings)
