"""Task-board projection: durable task graph -> UI/RSI rows."""
from __future__ import annotations

from typing import Any, Dict, List


def task_rows(graph: Any) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for task in (getattr(graph, "tasks", {}) or {}).values():
        metadata = task.metadata if isinstance(task.metadata, dict) else {}
        rows.append({
            "task_id": task.task_id,
            "kind": task.kind,
            "status": task.status,
            "projection": metadata.get("projection", ""),
            "depends_on": list(task.depends_on),
            "error": task.error,
        })
    return rows


__all__ = ["task_rows"]
