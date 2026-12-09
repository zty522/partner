# -*- coding: utf-8 -*-
"""Kernel-level capability interfaces (L0).

The kernel layer (``event_fabric``, ``runtime``, ``session``, ``agent``, ``spec``,
``state``, ...) must not import concrete capabilities (``llm``, ``tools``,
``index``, ...) or product packages.  Instead it depends on the small set of
protocols defined here and receives implementations through
``KernelContext``.

This module is intentionally dependency-free: standard library only.  Every
capability package is allowed to import it (downward), never the other way
around.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Protocol, Sequence, runtime_checkable


# ---------------------------------------------------------------------------
# Value types shared across the kernel
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolCall:
    """A model-requested tool invocation (kernel-owned value type)."""

    call_id: str
    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    turn_id: str = ""


@dataclass(frozen=True)
class LLMResponse:
    """Normalised response from any LLM provider seam (kernel-owned value type)."""

    content: str = ""
    tool_calls: Sequence[ToolCall] = ()
    model: str = ""
    provider: str = ""
    usage: Dict[str, Any] = field(default_factory=dict)
    elapsed_ms: float = 0.0
    finish_reason: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Capability protocols (structural typing; implementations live above the kernel)
# ---------------------------------------------------------------------------


@runtime_checkable
class LLMProvider(Protocol):
    """Model provider seam (``partner.llm.seam`` implements this)."""

    async def chat(
        self,
        messages: List[Dict[str, Any]],
        *,
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: int = 2048,
        temperature: float = 0.0,
        timeout: float = 120.0,
        purpose: str = "chat",
        model: str = "",
    ) -> Any:  # pragma: no cover - protocol
        ...


@runtime_checkable
class ToolInvoker(Protocol):
    """Tool execution seam (``partner.tools.pipeline.ToolPipeline`` implements this)."""

    async def call(self, call: Any) -> Any: ...

    def describe(self) -> List[Dict[str, Any]]: ...


@runtime_checkable
class ToolRegistryLike(Protocol):
    """Tool registry seam: names/description of the available tools."""

    def get(self, name: str) -> Any: ...

    def has(self, name: str) -> bool: ...

    def list_tools(self) -> List[Any]: ...

    def describe_all(self) -> List[Dict[str, Any]]: ...


@runtime_checkable
class SessionLogLike(Protocol):
    """Append-only session log seam (``partner.session.log.SessionLog``)."""

    def append(self, event_type: str, data: Dict[str, Any], **kwargs: Any) -> int: ...

    def events(self, from_seq: int = 1, limit: Optional[int] = None) -> Iterable[Dict[str, Any]]: ...


@runtime_checkable
class EventCatalogLike(Protocol):
    """Event catalog seam (``partner.event_fabric.catalog.EventCatalog``)."""

    version: str

    def names(self) -> Iterable[str]: ...


@runtime_checkable
class FlowRegistryLike(Protocol):
    """Flow registry seam (``partner.event_flows.registry.FlowRegistry``)."""

    version: str

    def names(self) -> Iterable[str]: ...

    def get(self, name: str) -> Any: ...


@runtime_checkable
class JobRepositoryLike(Protocol):
    """Job persistence seam (``partner.index.job_repository.JobRepository``).

    Only the operations the kernel genuinely needs are declared; concrete
    repositories may expose more.
    """

    def claim_next(self, *args: Any, **kwargs: Any) -> Any: ...

    def finalize(self, *args: Any, **kwargs: Any) -> None: ...


@runtime_checkable
class TaskGraphStoreLike(Protocol):
    """Durable task-graph persistence seam (scheduler, step 2).

    The store is keyed by the root job id; ``list_ready_tasks`` lets the
    scheduler find runnable nodes across graphs without scanning every record.
    Implementations live above the kernel (``partner.index`` / ``partner.boot``).
    """

    def save_task_graph(self, graph: Any) -> None: ...

    def load_task_graph(self, root_job_id: str) -> Any: ...

    def list_ready_tasks(self, *, limit: int = 20) -> Iterable[Any]: ...
