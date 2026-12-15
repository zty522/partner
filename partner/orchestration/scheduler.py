# -*- coding: utf-8 -*-
"""Task scheduler (scheduler step 2).

The scheduler is the single place that decides *what runs next* over every
durable :class:`~partner.kernel.TaskGraph`.  It does not execute anything
itself: callers hand it an executor callback, so the same scheduler can drive
the worker loop, tests, and (later) subagent/team tasks.

Semantics (frozen by ``tests/test_task_scheduler.py``):

* ``claim_next`` finds the highest-priority ready task across graphs and takes a
  lease; concurrent workers cannot claim the same node because claims are
  serialised by the store lock and require ``status == "ready"``;
* ``complete`` records output/evidence, then cascades readiness so dependents
  become runnable (or skipped when the task failed);
* ``recover`` requeues *or* fails tasks whose worker died, honouring
  ``budget.max_attempts``;
* ``cancel_graph`` cancels every non-terminal node of one root job.

This module lives in the orchestration layer (above the kernel) and only
imports ``partner.kernel`` plus its own store.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from partner.kernel import (
    TaskBudget,
    TaskGraph,
    TaskRecord,
)

from .task_store import JsonTaskStore, TaskStoreError


TaskOutcome = Tuple[str, Dict[str, Any], Any, str]  # (status, output, evidence, error)
Executor = Callable[[TaskRecord, TaskGraph], TaskOutcome]


class SchedulerError(RuntimeError):
    """Raised when the scheduler cannot honour a request."""


@dataclass
class TaskLease:
    """A claimed task plus the lease the caller must finish it with."""

    root_job_id: str
    graph_id: str
    task_id: str
    worker_id: str
    lease_seconds: float
    task: TaskRecord = field(repr=False, default=None)  # type: ignore[assignment]


class TaskScheduler:
    def __init__(
        self,
        store: JsonTaskStore,
        *,
        worker_id: str = "",
        lease_seconds: float = 120.0,
    ) -> None:
        self.store = store
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self.lease_seconds = max(1.0, float(lease_seconds))

    # -- seeding ---------------------------------------------------------
    def seed_from_job(self, job: Any, *, task_id: str = "", graph_id: str = "") -> TaskGraph:
        """Ensure the legacy Job has a graph; returns the persisted graph."""

        root_job_id = ""
        if isinstance(job, dict):
            root_job_id = str(job.get("job_id") or "")
        else:
            root_job_id = str(getattr(job, "job_id", "") or "")
        if not root_job_id:
            raise SchedulerError("job has no job_id")
        existing = self.store.load_task_graph(root_job_id)
        if existing is not None:
            return existing
        graph = TaskGraph.from_job_record(job, task_id=task_id, graph_id=graph_id)
        # Jobs in the legacy JSON queue are not yet leased in the task graph;
        # normalise their mirrored node to ``ready`` so the scheduler can claim it.
        for task in list(graph.tasks.values()):
            if task.status in ("pending", "running") and not task.lease_owner:
                task.attempts = 0
                task.transition("ready")
        graph.refresh_readiness()
        self.store.save_task_graph(graph)
        return graph

    # -- claiming --------------------------------------------------------
    def claim_next(self, *, limit: int = 50, root_only: bool = False,
                   dispatch: str = "any",
                   task_filter: Callable[[TaskRecord], bool] | None = None) -> Optional[TaskLease]:
        """Claim the highest-priority ready task.

        ``dispatch="any"`` (default) keeps the generic scheduler semantics used by
        workflow runners and tests: any ready task may be claimed.

        ``dispatch="job"`` is the Job worker's dispatch mode: a Job's mirror task
        is the root task (``task_id == root_job_id``); projection nodes are
        read-only mirrors and non-root work is only claimable for graphs that
        opted into scheduler execution (``metadata.execution == "scheduled"``).
        """
        ready = self.store.list_ready_tasks(limit=limit)
        for task in ready:
            if root_only and task.task_id != task.root_job_id:
                continue
            if (dispatch == "job" and task.task_id != task.root_job_id
                    and not self._node_dispatch_allowed(task)):
                continue
            if task_filter is not None:
                try:
                    if not task_filter(task):
                        continue
                except Exception:  # noqa: BLE001 - a filter error must not claim blindly
                    continue
            claimed = self.store.claim_task(
                task.root_job_id,
                task.task_id,
                worker_id=self.worker_id,
                lease_seconds=self.lease_seconds,
            )
            if claimed is None:
                continue  # another worker won the race
            return TaskLease(
                root_job_id=claimed.root_job_id,
                graph_id="",
                task_id=claimed.task_id,
                worker_id=self.worker_id,
                lease_seconds=self.lease_seconds,
                task=claimed,
            )
        return None

    def _node_dispatch_allowed(self, task: Any) -> bool:
        """Non-root nodes are dispatched only for graphs that opted in.

        Workflow/eval DAGs compiled with ``dispatch="scheduler"`` set
        ``execution=scheduled``; inline runs and Job projection nodes stay
        read-only (their Job/Flow owns execution).
        """
        try:
            graph = self.store.load_task_graph(task.root_job_id)
        except Exception:  # noqa: BLE001 - unreadable graph means not dispatchable
            return False
        if graph is None:
            return False
        return str((graph.metadata or {}).get("execution") or "") == "scheduled"

    # -- releasing -------------------------------------------------------
    def release(self, lease: TaskLease) -> bool:
        """Return a claimed task to ``ready`` without finishing it.

        Used when a caller wins the task lease but then loses the authoritative
        per-Job ownership check; the node must not stay ``running``.
        """

        return self.store.release_lease(
            lease.root_job_id,
            lease.task_id,
            worker_id=lease.worker_id,
        )

    # -- finishing -------------------------------------------------------
    def renew(self, lease: TaskLease, *, lease_seconds: float = 0.0) -> bool:
        """Extend the task lease held by this worker (heartbeat path)."""

        return self.store.renew_lease(
            lease.root_job_id,
            lease.task_id,
            worker_id=lease.worker_id,
            lease_seconds=lease_seconds or self.lease_seconds,
        )

    def complete(
        self,
        lease: TaskLease,
        *,
        status: str,
        output: Optional[Dict[str, Any]] = None,
        evidence: Any = None,
        error: str = "",
    ) -> TaskGraph:
        graph = self.store.finish_task(
            lease.root_job_id,
            lease.task_id,
            status,
            output=output,
            evidence=evidence,
            error=error,
            worker_id=lease.worker_id,
        )
        if graph is None:
            raise SchedulerError(f"cannot finish {lease.task_id}: graph missing")
        return graph

    # -- recovery --------------------------------------------------------
    def recover(self) -> int:
        return self.store.recover_expired_leases()

    # -- cancellation ----------------------------------------------------
    def cancel_graph(self, root_job_id: str, *, reason: str = "") -> Optional[TaskGraph]:
        graph = self.store.load_task_graph(root_job_id)
        if graph is None:
            return None
        for task in graph.tasks.values():
            if task.status not in ("succeeded", "failed", "skipped", "cancelled"):
                task.transition("cancelled", error=reason or "cancelled by operator")
        graph.refresh_readiness()
        self.store.save_task_graph(graph)
        return graph

    # -- convenience -----------------------------------------------------
    def graph(self, root_job_id: str) -> Optional[TaskGraph]:
        return self.store.load_task_graph(root_job_id)

    def job_patch(self, root_job_id: str) -> Dict[str, Any]:
        graph = self.store.load_task_graph(root_job_id)
        return graph.legacy_job_patch() if graph is not None else {}

    def run_ready(self, executor: Executor, *, max_tasks: int = 1) -> int:
        """Claim and execute up to ``max_tasks`` ready tasks synchronously.

        The executor returns ``(status, output, evidence, error)``.  Exceptions
        are turned into a ``failed`` task with the exception text so one bad
        node cannot stall the whole graph.
        """

        executed = 0
        for _ in range(max(1, int(max_tasks))):
            lease = self.claim_next()
            if lease is None:
                break
            graph = self.store.load_task_graph(lease.root_job_id)
            if graph is None:
                break
            task = graph.get(lease.task_id)
            try:
                status, output, evidence, error = executor(task, graph)
            except Exception as exc:  # noqa: BLE001 - executor boundary
                status, output, evidence, error = "failed", {}, None, f"{type(exc).__name__}: {exc}"
            if status not in ("succeeded", "failed", "skipped", "cancelled"):
                status = "failed"
                error = error or f"executor returned invalid status {status!r}"
            self.complete(lease, status=status, output=output, evidence=evidence, error=error)
            executed += 1
        return executed


__all__ = ["Executor", "SchedulerError", "TaskLease", "TaskOutcome", "TaskScheduler"]
