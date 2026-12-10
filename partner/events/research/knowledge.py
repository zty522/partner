"""RSI knowledge Events: governed publish + retrieval for docs/rsi/knowledge.

Writes go through :class:`partner.knowledge.rsi_knowledge.RSIKnowledgeStore`
(schema, source/evaluation, secret scan, monotonic versions).  Context selection
reads the same index through ``partner.governance.context_selector``.
"""
from __future__ import annotations

from typing import Any, Dict

from partner.event_fabric.catalog import EventDefinition
from partner.knowledge.rsi_knowledge import KnowledgeError, RSIKnowledgeStore


def _candidate(params: Dict[str, Any]) -> Dict[str, Any]:
    value = params.get("knowledge_candidate")
    if isinstance(value, dict):
        return value
    flow_outputs = params.get("flow_outputs") if isinstance(params.get("flow_outputs"), dict) else {}
    for node in ("knowledge_candidate", "knowledge_publish", "synthesize"):
        row = flow_outputs.get(node)
        if isinstance(row, dict):
            semantic = row.get("semantic_output") if isinstance(row.get("semantic_output"), dict) else row
            candidate = semantic.get("knowledge_candidate") if isinstance(semantic, dict) else None
            if isinstance(candidate, dict):
                return candidate
            if isinstance(semantic, dict) and semantic.get("id") and semantic.get("content"):
                return semantic
    return {}


def knowledge_publish(ctx: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    candidate = _candidate(params)
    if not candidate:
        return {"ok": False, "status": "failed",
                "error": "knowledge candidate required (id/title/content/tags/source/evaluation)",
                "summary": "知识发布被拒绝：缺少候选条目"}
    try:
        store = RSIKnowledgeStore(params.get("repo_root") or None)
        published = store.publish(candidate, workspace=str(getattr(ctx, "workspace", "") or "")
                                  or params.get("workspace") or None)
    except KnowledgeError as exc:
        return {"ok": False, "status": "failed", "error": str(exc),
                "semantic_output": {"published": False, "error": str(exc)},
                "summary": f"知识发布被门禁拒绝：{exc}"}
    return {"ok": True, "status": "completed",
            "semantic_output": {"published": True, **published},
            "summary": f"知识已发布：{published['entry']['id']} v{published['entry']['version']}",
            "evidence_refs": [published.get("path", "")]}


def knowledge_archive(ctx: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    knowledge_id = str(params.get("knowledge_id") or params.get("id") or "").strip()
    reason = str(params.get("reason") or "").strip()
    if not knowledge_id:
        return {"ok": False, "status": "failed", "error": "knowledge_id is required",
                "summary": "知识归档被拒绝：缺少 id"}
    try:
        store = RSIKnowledgeStore(params.get("repo_root") or None)
        archived = store.archive(knowledge_id, reason=reason,
                                 workspace=str(getattr(ctx, "workspace", "") or "")
                                 or params.get("workspace") or None)
    except KnowledgeError as exc:
        return {"ok": False, "status": "failed", "error": str(exc),
                "semantic_output": {"archived": False, "error": str(exc)},
                "summary": f"知识归档被门禁拒绝：{exc}"}
    return {"ok": True, "status": "completed",
            "semantic_output": {"archived": True, **archived},
            "summary": f"知识已归档：{knowledge_id} v{archived['tombstone']['version']}",
            "evidence_refs": []}


def knowledge_search(ctx: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    query = str(params.get("query") or params.get("request") or "")
    limit = int(params.get("limit") or 5)
    store = RSIKnowledgeStore(params.get("repo_root") or None)
    rows = store.search(query, limit=limit)
    return {"ok": True, "status": "completed",
            "semantic_output": {"query": query, "entries": rows, "count": len(rows)},
            "summary": f"检索到 {len(rows)} 条 RSI 知识"}


DEFINITIONS = [
    EventDefinition("research.knowledge_publish", "research",
                    "把经门禁的候选知识发布到公开 RSI 知识库（唯一写入口）",
                    knowledge_publish),
    EventDefinition("research.knowledge_search", "research",
                    "检索 docs/rsi/knowledge 索引（来源/验证方式/版本）",
                    knowledge_search),
    EventDefinition("research.knowledge_archive", "research",
                    "退役知识条目：删除正文、移出索引、保留元数据墓碑",
                    knowledge_archive),
]

__all__ = ["DEFINITIONS", "knowledge_archive", "knowledge_publish", "knowledge_search"]
