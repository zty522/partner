"""event_catalog — 事件目录能力组件（kind=capability）。

把 ``partner.event_fabric.catalog`` 的 Event 定义（版本/名称/schema/输出）
暴露给注册表。Event/Flow 是 partner 自进化的数据化契约，自进化读它就能
知道"有哪些事件可用、每个事件的输入输出是什么"。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

COMPONENT_NAME = "event_catalog"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "capability"
COMPONENT_SUMMARY = "事件目录能力组件：暴露 Event catalog 的版本、事件名与单个事件定义，供自进化读取事件契约。"


class EventCatalogComponent:
    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    manifest: Optional[Any] = None

    def __init__(self, ctx: Optional[Any] = None) -> None:
        self.ctx = ctx
        self.started = False
        self._catalog: Any = None

    def start(self) -> Dict[str, Any]:
        self.started = True
        return {"status": "ready", "component": self.name}

    def stop(self) -> None:
        self.started = False
        self._catalog = None

    def health(self) -> Dict[str, Any]:
        return {"status": "ok" if self.started else "stopped", "name": self.name,
                "version": self.version, "events": len(self._events().names())}

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name, "version": self.version, "kind": self.kind,
            "summary": COMPONENT_SUMMARY, "provides": ["events:catalog@1"],
            "api": ["catalog_version", "list_events", "describe_event"], "started": self.started,
        }

    def _events(self) -> Any:
        if self._catalog is None:
            from partner.event_fabric.catalog import build_catalog

            ws = str(self.ctx.workspace) if self.ctx is not None else ""
            self._catalog = build_catalog(workspace=ws or None)
        return self._catalog

    def catalog_version(self) -> Dict[str, Any]:
        catalog = self._events()
        return {"version": catalog.version, "builtin_version": catalog.builtin_version,
                "count": len(catalog.names())}

    def list_events(self) -> Dict[str, Any]:
        catalog = self._events()
        return {"events": list(catalog.names()), "count": len(catalog.names())}

    def describe_event(self, name: str) -> Dict[str, Any]:
        definition = self._events().get(str(name))
        if definition is None:
            raise KeyError(f"unknown event: {name}")
        if hasattr(definition, "public_record"):
            return dict(definition.public_record())
        return {
            "name": getattr(definition, "name", name),
            "input_schema": getattr(definition, "input_schema", {}),
            "output_schema": getattr(definition, "output_schema", {}),
        }


def build(ctx: Optional[Any] = None) -> EventCatalogComponent:
    return EventCatalogComponent(ctx)
