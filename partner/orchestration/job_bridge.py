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

    # -- flow/plan projection (P2, 2026-12-09) ---------------------------
    def ensure_flow_nodes(self, job: Any, flow_nodes: Any, *,
                          plan_steps: Any = (), action_node_id: str = "") -> int:
        """Compile the bound flow DAG (plus the bounded action's plan) into the graph.

        The Job stays the executor; these nodes are a read-only projection that
        makes one Job a real multi-node DAG.  Idempotent and best-effort.
        """

        job_id = str(_job_get(job, "job_id") or "")
        if not job_id or not flow_nodes:
            return 0
        graph = self.store.load_task_graph(job_id)
        if graph is None:
            graph = self.seed(job)
        if graph is None:
            return 0
        added = graph.add_projection(
            flow_nodes, plan_steps=plan_steps, action_node_id=action_node_id)
        if added:
            graph.refresh_readiness()
            self.store.save_task_graph(graph)
        return len(added)

    def sync_progress(self, job: Any, state: Any) -> int:
        """Project a persisted EventFlowState onto the graph's projection nodes."""

        job_id = str(_job_get(job, "job_id") or "")
        if not job_id:
            return 0
        graph = self.store.load_task_graph(job_id)
        if graph is None:
            return 0
        completed = set(getattr(state, "completed_node_ids", ()) or ())
        failed = set(getattr(state, "failed_node_ids", ()) or ())
        skipped = set(getattr(state, "skipped_node_ids", ()) or ())
        ready = set(getattr(state, "ready_node_ids", ()) or ())
        changed = 0
        for task in list(graph.tasks.values()):
            meta = task.metadata or {}
            node_id = meta.get("node_id")
            if not node_id:
                continue
            if node_id in completed:
                target = "succeeded"
            elif node_id in failed:
                target = "failed"
            elif node_id in skipped:
                target = "skipped"
            elif node_id in ready:
                target = "ready"
            else:
                continue
            if _project_status(task, target):
                changed += 1
        # Plan steps are covered by the bounded action node: once it is terminal
        # every step carries the same outcome (they are one atomic action).
        action_node = ""
        action_status = ""
        for task in graph.tasks.values():
            meta = task.metadata or {}
            if meta.get("projection") == "plan_step":
                action_node = action_node or str(meta.get("action_node") or "")
        if action_node:
            action_task = graph.tasks.get(f"{job_id}:{action_node}")
            action_status = action_task.status if action_task is not None else ""
        if action_status in {"succeeded", "failed", "skipped"}:
            for task in graph.tasks.values():
                if (task.metadata or {}).get("projection") != "plan_step":
                    continue
                if _project_status(task, action_status):
                    changed += 1
        if changed:
            self.store.save_task_graph(graph)
        return changed

    def finish_projection(self, job: Any, *, status: str = "skipped") -> int:
        """Close leftover projection nodes when the root Job reaches a terminal state."""

        job_id = str(_job_get(job, "job_id") or "")
        if not job_id:
            return 0
        graph = self.store.load_task_graph(job_id)
        if graph is None:
            return 0
        changed = graph.cascade_projection(status=status)
        if changed:
            self.store.save_task_graph(graph)
        return len(changed)

    def repair_terminal_job(self, job: Any) -> bool:
        """Close a graph whose Job is already terminal (startup reconciliation).

        Older workers wrote terminal Job states through the patched JSON
        projection and never mirrored them into the graph, leaving the task view
        full of tasks stuck in ``running``.  This is idempotent and best-effort.
        """

        status = str(_job_get(job, "status") or "")
        if status not in {"completed", "failed", "cancelled"}:
            return False
        job_id = str(_job_get(job, "job_id") or "")
        if not job_id:
            return False
        graph = self.store.load_task_graph(job_id)
        if graph is None:
            return False
        root = graph.tasks.get(job_id)
        if root is not None and root.status in TERMINAL_TASK_STATUSES:
            return False
        self.sync_terminal(job)
        self.finish_projection(
            job, status="failed" if status == "failed" else (
                "skipped" if status == "completed" else "cancelled"))
        return True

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


def _project_status(task: Any, target: str) -> bool:
    """Move a projection task toward ``target`` using the legal transitions.

    Projection nodes are mirrors, not scheduled work, so they use the state
    machine deliberately: runnable -> running -> terminal, and running -> ready
    before a skip (``running -> skipped`` is not a legal transition).
    """

    from partner.kernel.tasks import InvalidTransitionError, TaskGraphError

    if task.status == target:
        return False
    try:
        if target in {"succeeded", "failed", "cancelled"}:
            if task.status == "blocked":
                task.transition("ready")
            if task.status in {"pending", "ready"}:
                task.transition("running")
            task.transition(target)
            return True
        if target == "skipped":
            if task.status == "blocked":
                task.transition("ready")
            if task.status == "running":
                task.transition("ready")
            task.transition("skipped")
            return True
        if target == "ready" and task.status in {"pending", "blocked"}:
            task.transition("ready")
            return True
        if target == "running" and task.status in {"pending", "blocked", "ready"}:
            if task.status == "blocked":
                task.transition("ready")
            task.transition("running")
            return True
    except (InvalidTransitionError, TaskGraphError):
        return False
    return False


def _job_get(job: Any, name: str, default: Any = None) -> Any:
    if isinstance(job, dict):
        return job.get(name, default)
    return getattr(job, name, default)
