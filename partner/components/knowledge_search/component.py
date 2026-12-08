"""knowledge_search — 知识检索能力组件（kind=capability）。

包装 ``partner.knowledge.searcher``：主题检索、结果格式化、检索式生成。
组件只做能力登记与转发，不缓存检索结果、不改变检索策略。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

COMPONENT_NAME = "knowledge_search"
COMPONENT_VERSION = "1.0.0"
COMPONENT_KIND = "capability"
COMPONENT_SUMMARY = "知识检索能力组件：包装 knowledge searcher，提供主题检索、结果格式化与检索式生成三个接口。"


class KnowledgeSearchComponent:
    name = COMPONENT_NAME
    version = COMPONENT_VERSION
    kind = COMPONENT_KIND
    manifest: Optional[Any] = None

    def __init__(self, ctx: Optional[Any] = None) -> None:
        self.ctx = ctx
        self.started = False
        self.search_count = 0

    # ── lifecycle ──────────────────────────────────────────────────────
    def start(self) -> Dict[str, Any]:
        self.started = True
        return {"status": "ready", "component": self.name}

    def stop(self) -> None:
        self.started = False
        return None

    def health(self) -> Dict[str, Any]:
        return {
            "status": "ok" if self.started else "stopped",
            "name": self.name,
            "version": self.version,
            "workspace": str(self._root()),
            "searches": self.search_count,
        }

    def describe(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": self.kind,
            "summary": COMPONENT_SUMMARY,
            "provides": ["knowledge:search@1"],
            "api": ["search", "format_results", "suggest_queries"],
            "started": self.started,
        }

    # ── capability surface ─────────────────────────────────────────────
    def _root(self) -> Path:
        if self.ctx is not None:
            return Path(self.ctx.workspace)
        return Path.cwd()

    def search(self, topic: str, max_results: int = 5, *, allow_dialog_context: bool = True) -> Dict[str, Any]:
        from partner.knowledge.searcher import search as _search

        self.search_count += 1
        results = list(
            _search(
                str(topic),
                max_results=int(max_results),
                workspace=str(self._root()),
                allow_dialog_context=bool(allow_dialog_context),
            )
            or []
        )
        return {"results": results, "count": len(results)}

    def format_results(self, results: Any, max_items: int = 10) -> str:
        from partner.knowledge.searcher import format_results as _format

        return _format(list(results or []), max_items=int(max_items))

    def suggest_queries(self, topic: str) -> Dict[str, Any]:
        from partner.knowledge.searcher import generate_search_queries as _gen

        queries = list(_gen(str(topic), workspace=str(self._root())) or [])
        return {"queries": queries, "count": len(queries)}


def build(ctx: Optional[Any] = None) -> KnowledgeSearchComponent:
    return KnowledgeSearchComponent(ctx)
