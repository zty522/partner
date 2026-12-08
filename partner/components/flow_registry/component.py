"""flow_registry — Flow 注册表能力组件（kind=flow）。

包装 ``partner.event_flows.registry``：把 28 条 Event Flow 的名称、版本、
节点数与依赖关系做成可发现视图。自进化可以据此理解"编排长什么样"，
但本组件不执行 flow（执行仍归 worker/orchestrator）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

COMPONENT_NAME = "flow_registry"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "flow"
COMPONENT_SUMMARY = "Flow 注册表能力组件：列出全部 Event Flow 及其版本、节点数与依赖，供自进化读取编排结构。"


class FlowRegistryComponent:
    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    manifest: Optional[Any] = None

    def __init__(self, ctx: Optional[Any] = None) -> None:
        self.ctx = ctx
        self.started = False
        self._registry: Any = None

    # ── lifecycle ──────────────────────────────────────────────────────
    def start(self) -> Dict[str, Any]:
        self.started = True
        return {"status": "ready", "component": self.name}

    def stop(self) -> None:
        self.started = False
        self._registry = None

    def health(self) -> Dict[str, Any]:
        return {"status": "ok" if self.started else "stopped", "name": self.name,
                "version": self.version, "flows": len(self._flows().names())}

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name, "version": self.version, "kind": self.kind,
            "summary": COMPONENT_SUMMARY, "provides": ["flows:registry@1"],
            "api": ["list_flows", "describe_flow"], "started": self.started,
        }

    # ── capability surface ─────────────────────────────────────────────
    def _flows(self) -> Any:
        if self._registry is None:
            from partner.kernel.ports import flow_registry as build_flow_registry

            ws = str(self.ctx.workspace) if self.ctx is not None else ""
            self._registry = build_flow_registry(ws or None)
        return self._registry

    def list_flows(self) -> Dict[str, Any]:
        registry = self._flows()
        rows: List[Dict[str, Any]] = []
        for name in registry.names():
            definition = registry.get(name)
            rows.append({
                "name": getattr(definition, "name", name),
                "version": getattr(definition, "version", ""),
                "nodes": len(getattr(definition, "nodes", []) or []),
                "description": getattr(definition, "description", ""),
            })
        return {"flows": rows, "count": len(rows), "registry_version": registry.version}

    def describe_flow(self, name: str) -> Dict[str, Any]:
        definition = self._flows().get(str(name))
        return {
            "name": getattr(definition, "name", name),
            "version": getattr(definition, "version", ""),
            "description": getattr(definition, "description", ""),
            "nodes": [
                {
                    "node_id": node.node_id,
                    "handler": getattr(node, "handler", ""),
                    "depends_on": list(getattr(node, "depends_on", []) or []),
                }
                for node in (getattr(definition, "nodes", []) or [])
            ],
        }


def build(ctx: Optional[Any] = None) -> FlowRegistryComponent:
    return FlowRegistryComponent(ctx)
