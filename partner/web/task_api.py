"""Task-graph HTTP API (`/api/tasks*`) — task graph step 7.

Read-only views (plus a claim/complete pair used by operators and by an agent
that wants to drive the graph by hand):

* ``GET /api/tasks?limit=20``      list known graphs (summary rows)
* ``GET /api/tasks/<root_job_id>`` one graph with tasks and per-task details
* ``POST /api/tasks/<root_job_id>/claim``   claim one ready task (operator/agent)
* ``POST /api/tasks/<root_job_id>/complete`` finish a claimed task

The graph files are the same ``<workspace>/state/tasks/<root_job_id>.json``
records the scheduler writes, so the panel shows real execution state.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Dict, List

_log = logging.getLogger("partner.web.task_api")

_SCHEMA_VERSION = 1


def _workspace() -> Path:
    from flask import current_app

    raw = (
        current_app.config.get("PARTNER_WORKSPACE")
        or os.environ.get("PARTNER_WORKSPACE")
        or "~/partner_workspace"
    )
    return Path(raw).expanduser().resolve()


def _store(workspace: Path | None = None):
    from partner.orchestration.task_store import JsonTaskStore

    return JsonTaskStore(workspace or _workspace())


def _graph_summary(graph: Any) -> Dict[str, Any]:
    summary = graph.summary() if hasattr(graph, "summary") else {}
    return {
        "root_job_id": getattr(graph, "root_job_id", ""),
        "graph_id": getattr(graph, "graph_id", ""),
        "rollup": getattr(graph, "rollup_status", lambda: "")()
        if callable(getattr(graph, "rollup_status", None))
        else "",
        "task_count": summary.get("total", 0),
        "by_status": summary.get("by_status", {}),
        "priority": summary.get("priority", 0),
        "updated_at": getattr(graph, "updated_at", "") or summary.get("updated_at", ""),
    }


def _task_row(task: Any) -> Dict[str, Any]:
    return {
        "task_id": getattr(task, "task_id", ""),
        "kind": getattr(task, "kind", ""),
        "title": getattr(task, "title", "") or "",
        "status": getattr(task, "status", ""),
        "depends_on": list(getattr(task, "depends_on", ()) or ()),
        "attempts": int(getattr(task, "attempts", 0) or 0),
        "error": getattr(task, "error", "") or "",
        "lease_owner": getattr(task, "lease_owner", "") or "",
        "updated_at": getattr(task, "updated_at", "") or "",
        "output": dict(getattr(task, "output", {}) or {}),
        "evidence": dict(getattr(task, "evidence", {}).__dict__)
        if hasattr(getattr(task, "evidence", None), "__dict__")
        else (getattr(task, "evidence", {}) or {}),
    }


def _graph_payload(graph: Any) -> Dict[str, Any]:
    tasks: List[Dict[str, Any]] = []
    for task in getattr(graph, "tasks", {}).values():
        tasks.append(_task_row(task))
    return {
        "schema_version": _SCHEMA_VERSION,
        "graph": _graph_summary(graph),
        "tasks": tasks,
    }


def register_task_routes(app: Any) -> None:
    from flask import jsonify, request

    @app.get("/api/tasks")
    def api_tasks_list() -> Any:
        try:
            limit = max(1, min(200, int(request.args.get("limit", "20"))))
        except (TypeError, ValueError):
            limit = 20
        try:
            store = _store()
            graphs = store.list_graphs(limit=limit)
        except Exception:  # noqa: BLE001 - a broken store must not 500 the panel
            _log.exception("failed to list task graphs")
            return jsonify({"graphs": [], "error": "failed to list task graphs"}), 200
        return jsonify({"graphs": [_graph_summary(graph) for graph in graphs]})

    @app.get("/api/tasks/<root_job_id>")
    def api_task_graph(root_job_id: str) -> Any:
        try:
            graph = _store().load_task_graph(root_job_id)
        except Exception:  # noqa: BLE001
            _log.exception("failed to load task graph %s", root_job_id)
            return jsonify({"error": "failed to load task graph"}), 500
        if graph is None:
            return jsonify({"error": "task graph not found"}), 404
        return jsonify(_graph_payload(graph))

    @app.post("/api/tasks/<root_job_id>/claim")
    def api_task_claim(root_job_id: str) -> Any:
        payload = request.get_json(silent=True) or {}
        task_id = str(payload.get("task_id") or "").strip()
        if not task_id:
            return jsonify({"error": "task_id is required"}), 400
        try:
            from partner.orchestration.task_store import TaskStoreError

            claimed = _store().claim_task(
                root_job_id,
                task_id,
                worker_id=str(payload.get("worker_id") or "operator"),
                lease_seconds=int(payload.get("lease_seconds") or 120),
            )
        except TaskStoreError as exc:
            return jsonify({"error": str(exc)}), 409
        except Exception:  # noqa: BLE001
            _log.exception("failed to claim task %s/%s", root_job_id, task_id)
            return jsonify({"error": "failed to claim task"}), 500
        if claimed is None:
            return jsonify({"error": "task is not claimable"}), 409
        return jsonify({"claimed": True, "task": _task_row(claimed)})

    @app.post("/api/tasks/<root_job_id>/complete")
    def api_task_complete(root_job_id: str) -> Any:
        payload = request.get_json(silent=True) or {}
        task_id = str(payload.get("task_id") or "").strip()
        if not task_id:
            return jsonify({"error": "task_id is required"}), 400
        status = str(payload.get("status") or "succeeded")
        try:
            from partner.orchestration.task_store import TaskStoreError

            graph = _store().finish_task(
                root_job_id,
                task_id,
                status,
                output=payload.get("output") or {},
                evidence=payload.get("evidence") or {},
                error=str(payload.get("error") or ""),
                worker_id=str(payload.get("worker_id") or "operator"),
            )
        except TaskStoreError as exc:
            return jsonify({"error": str(exc)}), 409
        except Exception:  # noqa: BLE001
            _log.exception("failed to complete task %s/%s", root_job_id, task_id)
            return jsonify({"error": "failed to complete task"}), 500
        return jsonify(_graph_payload(graph))
