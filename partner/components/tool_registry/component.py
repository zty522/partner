"""tool_registry — 工具注册表能力组件（kind=tool）。

把 ``partner.tools`` 的工具描述（名称/描述/参数 schema/副作用/审批要求）
暴露给注册表，供自进化读取"工具契约"并生成新工具/新调用。
组件不执行工具：执行仍归 ``ToolPipeline`` + 审批。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

COMPONENT_NAME = "tool_registry"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "tool"
COMPONENT_SUMMARY = "工具注册表能力组件：暴露内置工具的 schema、副作用与审批要求，供自进化读取工具契约。"


class ToolRegistryComponent:
    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    manifest: Optional[Any] = None

    def __init__(self, ctx: Optional[Any] = None) -> None:
        self.ctx = ctx
        self.started = False
        self._registry: Any = None

    def start(self) -> Dict[str, Any]:
        self.started = True
        return {"status": "ready", "component": self.name}

    def stop(self) -> None:
        self.started = False
        self._registry = None

    def health(self) -> Dict[str, Any]:
        return {"status": "ok" if self.started else "stopped", "name": self.name,
                "version": self.version, "tools": len(self._tools().list_tools())}

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name, "version": self.version, "kind": self.kind,
            "summary": COMPONENT_SUMMARY, "provides": ["tools:registry@1"],
            "api": ["list_tools", "describe_tool"], "started": self.started,
        }

    def _tools(self) -> Any:
        if self._registry is None:
            from partner.tools.builtin import register_builtin_tools
            from partner.tools.registry import ToolRegistry

            registry = ToolRegistry()
            ws = Path(self.ctx.workspace) if self.ctx is not None else Path.cwd()
            register_builtin_tools(registry, ws)
            self._registry = registry
        return self._registry

    def list_tools(self) -> Dict[str, Any]:
        rows: List[Dict[str, Any]] = []
        for item in self._tools().describe_all():
            if isinstance(item, dict):
                rows.append(item)
        return {"tools": rows, "count": len(rows)}

    def describe_tool(self, name: str) -> Dict[str, Any]:
        tool = self._tools().get(str(name))
        descriptor = getattr(tool, "descriptor", None)
        if descriptor is None:
            raise KeyError(f"unknown tool: {name}")
        return {
            "name": getattr(descriptor, "name", name),
            "description": getattr(descriptor, "description", ""),
            "side_effects": getattr(descriptor, "side_effects", ""),
            "requires_approval": bool(getattr(descriptor, "requires_approval", False)),
            "timeout_seconds": getattr(descriptor, "timeout_seconds", None),
            "inputs": getattr(descriptor, "inputs", {}),
        }


def build(ctx: Optional[Any] = None) -> ToolRegistryComponent:
    return ToolRegistryComponent(ctx)
