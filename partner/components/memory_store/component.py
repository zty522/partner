"""memory_store — 记忆能力组件（kind=capability）。

包装 ``partner.memory.event_memory.EventMemory``：召回与追加都只通过公开方法，
存储位置由 ``ctx.workspace`` 决定，组件自身不持有全局状态。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

COMPONENT_NAME = "memory_store"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "capability"
COMPONENT_SUMMARY = "记忆能力组件：包装 EventMemory，提供按项目/查询召回记忆、追加语义笔记与记忆使用效果回写。"


class MemoryStoreComponent:
    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    manifest: Optional[Any] = None

    def __init__(self, ctx: Optional[Any] = None) -> None:
        self.ctx = ctx
        self.started = False
        self._memory: Any = None

    # ── lifecycle ──────────────────────────────────────────────────────
    def start(self) -> Dict[str, Any]:
        self.started = True
        return {"status": "ready", "component": self.name}

    def stop(self) -> None:
        self.started = False
        self._memory = None
        return None

    def health(self) -> Dict[str, Any]:
        return {
            "status": "ok" if self.started else "stopped",
            "name": self.name,
            "version": self.version,
            "workspace": str(self._root()),
        }

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": self.kind,
            "summary": COMPONENT_SUMMARY,
            "provides": ["memory:event-memory@1"],
            "api": ["recall", "append_semantic", "record_usage"],
            "started": self.started,
        }

    # ── capability surface ─────────────────────────────────────────────
    def _root(self) -> Path:
        if self.ctx is not None:
            return Path(self.ctx.workspace)
        return Path.cwd()

    def _store(self) -> Any:
        if self._memory is None:
            from partner.memory.event_memory import EventMemory

            self._memory = EventMemory(self._root())
        return self._memory

    def recall(self, *, project_id: str = "", query: str = "", limit: int = 8) -> Dict[str, Any]:
        notes = list(self._store().recall(project_id=project_id, query=query, limit=int(limit)) or [])
        return {"notes": notes, "count": len(notes)}

    def append_semantic(self, kind: str, record: Dict[str, Any]) -> Dict[str, Any]:
        memory_id = self._store().append_semantic(str(kind), dict(record))
        return {"memory_id": memory_id}

    def record_usage(
        self,
        *,
        event_id: str,
        flow_id: str,
        memory_ids: Any,
        effect: str,
        status: str = "referenced",
    ) -> None:
        self._store().record_usage(
            event_id=event_id,
            flow_id=flow_id,
            memory_ids=list(memory_ids or []),
            effect=effect,
            status=status,
        )


def build(ctx: Optional[Any] = None) -> MemoryStoreComponent:
    return MemoryStoreComponent(ctx)
