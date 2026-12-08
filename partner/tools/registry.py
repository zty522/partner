"""Tool registry: the single place a tool becomes callable.

Registration is name-unique.  The registry deliberately stays small; a
future adapter will turn ``partner.components`` ``kind="tool"`` manifests into
registered tools, but that integration is an interface stub in v1
(``register_component`` raises ``NotImplementedError``).
"""

from __future__ import annotations

import logging
from typing import Any, Iterable

from .descriptor import Tool, ToolDescriptor, as_llm_tool, coerce_descriptor, validate_descriptor
from .errors import ERR_TOOL_INTERNAL, ERR_TOOL_NOT_FOUND, ERR_TOOL_SCHEMA, ToolError

logger = logging.getLogger(__name__)


class ToolRegistry:
    """Name-unique registry of :class:`partner.tools.descriptor.Tool` objects."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    # -- registration -------------------------------------------------------

    def register(self, tool: Any, *, validate: bool = True) -> Any:
        """Register ``tool`` under ``tool.descriptor.name``.

        Duplicate names raise ``ToolError(ERR_TOOL_INTERNAL)``; invalid
        descriptors raise ``ToolError(ERR_TOOL_SCHEMA)`` unless
        ``validate=False`` (tests/integration work that intentionally probes
        out-of-spec tools, e.g. a 0.2s timeout).
        """
        descriptor = self._descriptor_of(tool)
        if validate:
            problems = validate_descriptor(descriptor)
            if problems:
                raise ToolError(ERR_TOOL_SCHEMA, "invalid descriptor: " + "; ".join(problems))
        if descriptor.name in self._tools:
            raise ToolError(ERR_TOOL_INTERNAL, f"duplicate tool name: {descriptor.name}")
        self._tools[descriptor.name] = tool
        return tool

    def unregister(self, name: str) -> None:
        if name not in self._tools:
            raise ToolError(ERR_TOOL_NOT_FOUND, f"tool not found: {name}")
        del self._tools[name]

    def register_many(self, tools: Iterable[Any], *, validate: bool = True) -> list[Any]:
        registered = []
        for tool in tools:
            registered.append(self.register(tool, validate=validate))
        return registered

    def register_component(self, component: Any) -> Any:
        """Planned extension: register a ``partner.components`` kind=tool component.

        TODO(components): once ``partner.components`` lands, translate its
        ``kind="tool"`` manifest (handler + inputs) into a ``Tool`` and register
        it here.  Deliberately not implemented in v1.
        """
        raise NotImplementedError(
            "component-sourced tools are planned; register a Tool directly in v1"
        )

    # -- lookup -------------------------------------------------------------

    def get(self, name: str) -> Tool:
        """Return the tool registered under ``name`` or raise NOT_FOUND."""
        try:
            return self._tools[name]
        except KeyError:
            raise ToolError(ERR_TOOL_NOT_FOUND, f"tool not found: {name}") from None

    def has(self, name: str) -> bool:
        return name in self._tools

    def list_tools(self) -> list[Tool]:
        """Registered tools, sorted by name (stable LLM tool arrays)."""
        return [self._tools[name] for name in sorted(self._tools)]

    def describe_all(self) -> list[dict[str, Any]]:
        """Model-facing ``tools`` array: ``{name, description, input_schema}``."""
        return [as_llm_tool(self._descriptor_of(tool)) for tool in self.list_tools()]

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    @staticmethod
    def _descriptor_of(tool: Any) -> ToolDescriptor:
        try:
            return coerce_descriptor(tool)
        except TypeError as exc:
            raise ToolError(ERR_TOOL_INTERNAL, str(exc)) from None


__all__ = ["ToolRegistry"]
