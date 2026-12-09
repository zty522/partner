"""Mirror legacy Job execution into the task-graph scheduler (task graph step 3).

The Job/Flow runtime stays the executor.  This bridge wraps every claimed Job
in a one-node :class:`TaskGraph` (kind ``flow``) so that the durable task
store, leases and the future scheduler see the same work as the legacy queue.
Every method is best-effort: a bridge failure is logged and never changes the
Job's business state.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from partner.kernel.tasks import (
    TERMINAL_TASK_STATUSES,
    TASK_KINDS,
    TaskGraph,
)
from partner.orchestration.task_store import JsonTaskStore

logger = logging.getLogger(__name__)

#: Legacy Job status -> Task status (write path; read path lives in kernel.tasks).
_JOB_STATUS_TO_TASK: Dict[str, str] = {
    "queued": "pending",
    "dispatched": "ready",
    "running": "running",
    "blocked": "blocked",
    "completed": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
}


class JobTaskBridge:
    """Keep a one-node task graph in sync with a Job's lifecycle."""

    def __init__(self, workspace: Any, *, store: Optional[JsonTaskStore] = None) -> None:
        self.workspace = str(workspace)
        self.store = store or JsonTaskStore(workspace)

    # -- lifecycle -------------------------------------------------------
    def seed(self, job: Any) -> Optional[TaskGraph]:
        """Create the one-node graph for ``job`` (idempotent)."""

        job_id = str(_job_get(job, "job_id") or "")
        if not job_id:
            return None
        existing = self.store.load_task_graph(job_id)
        if existing is not None:
            return existing
        graph = TaskGraph.from_job_record(job)
        task = graph.get(job_id)
        if task is not None:
            flow_type = str(_job_get(job, "flow_type") or "")
            task.kind = "flow" if "flow" in TASK_KINDS else task.kind
            task.spec_ref = flow_type
            task.title = str(_job_get(job, "title") or _job_get(job, "request") or "")[:200]
            task.input = {
                "request": str(_job_get(job, "request") or ""),
                "flow_type": flow_type,
                "mode": str(
                    (_job_get(job, "intent_contract", {}) or {}).get("mode") or ""
                ),
            }
        graph.refresh_readiness()
        if task is not None and task.status not in TERMINAL_TASK_STATUSES:
            if task.status in {"pending", "blocked", "ready"}:
                task.transition("running")
        self.store.save_task_graph(graph)
        return graph

    def sync_terminal(self, job: Any) -> Optional[TaskGraph]:
        """Mirror a terminal Job status into its graph (idempotent)."""

        job_id = str(_job_get(job, "job_id") or "")
        if not job_id:
            return None
        graph = self.store.load_task_graph(job_id)
        if graph is None:
            graph = self.seed(job)
        if graph is None:
            return None
        task = graph.get(job_id)
        if task is None:
            return graph
        status = str(_job_get(job, "status") or "")
        target = _JOB_STATUS_TO_TASK.get(status)
        if target is None:
            return graph
        if task.status in TERMINAL_TASK_STATUSES:
            return graph
        try:
            if task.status in {"pending", "blocked", "ready"}:
                task.transition("running")
            if target in TERMINAL_TASK_STATUSES:
                task.transition(target, error=str(_job_get(job, "error") or "") or None)
            else:
                task.transition(target)
        except Exception:  # noqa: BLE001 - contract violation stays best-effort
            logger.debug("task graph transition skipped for %s: %s -> %s",
                         job_id, task.status, target, exc_info=True)
            return graph
        task.output = {
            "status": status,
            "flow_type": str(_job_get(job, "flow_type") or ""),
            "error": str(_job_get(job, "error") or ""),
            "finished_at": str(_job_get(job, "finished_at") or ""),
        }
        graph.refresh_readiness()
        self.store.save_task_graph(graph)
        return graph

    def recover(self) -> int:
        """Requeue task graphs whose worker lease expired (crash recovery)."""

        return self.store.recover_expired_leases()

    # -- read helpers ----------------------------------------------------
    def graph_for(self, root_job_id: str) -> Optional[TaskGraph]:
        return self.store.load_task_graph(root_job_id)

    def summary(self) -> Dict[str, Any]:
        graphs = list(self.store.list_graphs(limit=50))
        return {
            "graphs": len(graphs),
            "ready": len(self.store.list_ready_tasks(limit=100)),
        }


def _job_get(job: Any, name: str, default: Any = None) -> Any:
    if isinstance(job, dict):
        return job.get(name, default)
    return getattr(job, name, default)
