# -*- coding: utf-8 -*-
"""Kernel-level task-graph contracts (L0).

A *Job* is the durable request container the user sees.  A *TaskGraph* is the
DAG that actually executes inside it: one node per unit of work (an agent turn,
an event flow, a subagent, a nested team, an evaluation, a report).

Why the kernel owns this
------------------------
The runtime (kernel layer) must schedule, checkpoint and recover work without
importing the product layer.  Putting the task contract next to
:mod:`partner.kernel.jobs` keeps the same property the Job contract already
has: one dependency-free data model shared by the worker, the scheduler, the
web API and the evolution loop.

Compatibility
-------------
:meth:`TaskGraph.from_job_record` wraps a legacy :class:`JobRecord` into a
single-node graph, and :meth:`TaskGraph.legacy_job_patch` produces the Job
fields a graph rolls up to.  This lets the scheduler land incrementally: the
first version runs a graph of one task, and later versions add real DAGs
without changing persistence.

This module is intentionally dependency-free: standard library only.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

TASK_API_VERSION = 1

TASK_KINDS: Tuple[str, ...] = (
    "agent_turn",
    "flow",
    "subagent",
    "team",
    "eval",
    "report",
)

TASK_STATUSES: Tuple[str, ...] = (
    "pending",
    "blocked",
    "ready",
    "running",
    "succeeded",
    "failed",
    "skipped",
    "cancelled",
)

TERMINAL_TASK_STATUSES = frozenset({"succeeded", "failed", "skipped", "cancelled"})
SUCCESS_TASK_STATUSES = frozenset({"succeeded"})
FAILURE_TASK_STATUSES = frozenset({"failed", "skipped", "cancelled"})
RUNNABLE_TASK_STATUSES = frozenset({"pending", "blocked", "ready"})

#: Allowed status transitions.  Terminal states have no outgoing edge.
_ALLOWED_TRANSITIONS: Dict[str, frozenset] = {
    "pending": frozenset({"blocked", "ready", "running", "cancelled", "skipped"}),
    "blocked": frozenset({"pending", "ready", "cancelled", "skipped"}),
    "ready": frozenset({"pending", "running", "cancelled", "skipped"}),
    # ``ready`` out of ``running`` is the lease-expiry requeue path.
    "running": frozenset({"ready", "succeeded", "failed", "cancelled"}),
    "succeeded": frozenset(),
    "failed": frozenset(),
    "skipped": frozenset(),
    "cancelled": frozenset(),
}

#: Legacy JobRecord.status -> Task status (read path).
JOB_TO_TASK_STATUS: Dict[str, str] = {
    "queued": "pending",
    "dispatched": "ready",
    "running": "running",
    "blocked": "blocked",
    "completed": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
}

#: Task status -> legacy JobRecord.status (write-back path).
TASK_TO_JOB_STATUS: Dict[str, str] = {
    "pending": "queued",
    "blocked": "queued",
    "ready": "dispatched",
    "running": "running",
    "succeeded": "completed",
    "failed": "failed",
    "skipped": "failed",
    "cancelled": "cancelled",
}

#: Upper bound for one graph; protects the scheduler from runaway self-built DAGs.
MAX_GRAPH_TASKS = 128


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class TaskGraphError(ValueError):
    """Base error for invalid task graphs."""


class DuplicateTaskError(TaskGraphError):
    """A task id was added twice."""


class UnknownTaskError(TaskGraphError):
    """A referenced task id does not exist."""


class InvalidTransitionError(TaskGraphError):
    """A status transition is not allowed by the contract."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _as_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value)


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _job_get(job: Any, key: str, default: Any = "") -> Any:
    if isinstance(job, Mapping):
        return job.get(key, default)
    return getattr(job, key, default)


# ---------------------------------------------------------------------------
# Value types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TaskBudget:
    """Per-task budget.  ``0`` means "inherit from the graph/root budget"."""

    max_tokens: int = 0
    max_seconds: float = 0.0
    max_steps: int = 0
    max_attempts: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "max_tokens": self.max_tokens,
            "max_seconds": self.max_seconds,
            "max_steps": self.max_steps,
            "max_attempts": self.max_attempts,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "TaskBudget":
        if not isinstance(data, Mapping):
            return cls()
        attempts = _as_int(data.get("max_attempts"), 1) or 1
        return cls(
            max_tokens=max(0, _as_int(data.get("max_tokens"), 0)),
            max_seconds=max(0.0, _as_float(data.get("max_seconds"), 0.0)),
            max_steps=max(0, _as_int(data.get("max_steps"), 0)),
            max_attempts=max(1, attempts),
        )

    def exhausted(self, *, model_calls: int = 0, elapsed_seconds: float = 0.0) -> bool:
        """Return ``True`` when a measured usage already exceeds the budget."""

        if self.max_steps and model_calls >= self.max_steps:
            return True
        if self.max_seconds and elapsed_seconds >= self.max_seconds:
            return True
        return False


@dataclass(frozen=True)
class TaskEvidence:
    """Durable evidence produced by a task (what self-evolution reads)."""

    session_ids: Tuple[str, ...] = ()
    artifacts: Tuple[str, ...] = ()
    model_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    elapsed_seconds: float = 0.0
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_ids": list(self.session_ids),
            "artifacts": list(self.artifacts),
            "model_calls": self.model_calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "elapsed_seconds": self.elapsed_seconds,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "TaskEvidence":
        if not isinstance(data, Mapping):
            return cls()
        sessions = data.get("session_ids") or ()
        artifacts = data.get("artifacts") or ()
        return cls(
            session_ids=tuple(str(item) for item in sessions if item),
            artifacts=tuple(str(item) for item in artifacts if item),
            model_calls=_as_int(data.get("model_calls"), 0),
            prompt_tokens=_as_int(data.get("prompt_tokens"), 0),
            completion_tokens=_as_int(data.get("completion_tokens"), 0),
            elapsed_seconds=_as_float(data.get("elapsed_seconds"), 0.0),
            notes=_as_str(data.get("notes"), ""),
        )


# ---------------------------------------------------------------------------
# Task record
# ---------------------------------------------------------------------------


@dataclass
class TaskRecord:
    """One node of a :class:`TaskGraph`."""

    schema_version: int = TASK_API_VERSION
    task_id: str = ""
    root_job_id: str = ""
    parent_task_id: str = ""
    kind: str = "agent_turn"
    spec_ref: str = ""
    title: str = ""
    input: Dict[str, Any] = field(default_factory=dict)
    output: Dict[str, Any] = field(default_factory=dict)
    depends_on: List[str] = field(default_factory=list)
    status: str = "pending"
    attempts: int = 0
    priority: int = 50
    lease_owner: str = ""
    lease_expiry: float = 0.0
    fencing_token: int = 0
    budget: TaskBudget = field(default_factory=TaskBudget)
    evidence: TaskEvidence = field(default_factory=TaskEvidence)
    acceptance: Dict[str, Any] = field(default_factory=dict)
    error: str = ""
    created_at: str = ""
    updated_at: str = ""
    started_at: str = ""
    finished_at: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    # -- derived ---------------------------------------------------------
    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_TASK_STATUSES

    @property
    def is_success(self) -> bool:
        return self.status in SUCCESS_TASK_STATUSES

    # -- transitions -----------------------------------------------------
    def transition(
        self,
        new_status: str,
        *,
        error: Optional[str] = None,
        now: Optional[str] = None,
    ) -> "TaskRecord":
        """Move to ``new_status`` if the contract allows it (mutates self)."""

        if new_status not in TASK_STATUSES:
            raise InvalidTransitionError(f"unknown task status: {new_status!r}")
        allowed = _ALLOWED_TRANSITIONS.get(self.status, frozenset())
        if new_status != self.status and new_status not in allowed:
            raise InvalidTransitionError(
                f"task {self.task_id}: cannot transition {self.status!r} -> {new_status!r}"
            )
        stamp = now or _now_iso()
        if new_status == self.status:
            return self
        if new_status == "running":
            if not self.started_at:
                self.started_at = stamp
            self.attempts += 1
        if new_status in TERMINAL_TASK_STATUSES:
            self.finished_at = stamp
            self.lease_owner = ""
            self.lease_expiry = 0.0
        if error is not None:
            self.error = str(error)
        self.status = new_status
        self.updated_at = stamp
        return self

    def can_transition(self, new_status: str) -> bool:
        return new_status in _ALLOWED_TRANSITIONS.get(self.status, frozenset())

    # -- serialisation ---------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "task_id": self.task_id,
            "root_job_id": self.root_job_id,
            "parent_task_id": self.parent_task_id,
            "kind": self.kind,
            "spec_ref": self.spec_ref,
            "title": self.title,
            "input": dict(self.input),
            "output": dict(self.output),
            "depends_on": list(self.depends_on),
            "status": self.status,
            "attempts": self.attempts,
            "priority": self.priority,
            "lease_owner": self.lease_owner,
            "lease_expiry": self.lease_expiry,
            "fencing_token": self.fencing_token,
            "budget": self.budget.to_dict(),
            "evidence": self.evidence.to_dict(),
            "acceptance": dict(self.acceptance),
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TaskRecord":
        if not isinstance(data, Mapping):
            raise TaskGraphError("task record must be an object")
        kind = _as_str(data.get("kind"), "agent_turn")
        if kind not in TASK_KINDS:
            raise TaskGraphError(f"unknown task kind: {kind!r}")
        status = _as_str(data.get("status"), "pending")
        if status not in TASK_STATUSES:
            raise TaskGraphError(f"unknown task status: {status!r}")
        depends_on = data.get("depends_on") or []
        return cls(
            schema_version=_as_int(data.get("schema_version"), TASK_API_VERSION),
            task_id=_as_str(data.get("task_id")),
            root_job_id=_as_str(data.get("root_job_id")),
            parent_task_id=_as_str(data.get("parent_task_id")),
            kind=kind,
            spec_ref=_as_str(data.get("spec_ref")),
            title=_as_str(data.get("title")),
            input=dict(data.get("input") or {}),
            output=dict(data.get("output") or {}),
            depends_on=[str(item) for item in depends_on if item],
            status=status,
            attempts=_as_int(data.get("attempts"), 0),
            priority=_as_int(data.get("priority"), 50),
            lease_owner=_as_str(data.get("lease_owner")),
            lease_expiry=_as_float(data.get("lease_expiry"), 0.0),
            fencing_token=_as_int(data.get("fencing_token"), 0),
            budget=TaskBudget.from_dict(data.get("budget")),
            evidence=TaskEvidence.from_dict(data.get("evidence")),
            acceptance=dict(data.get("acceptance") or {}),
            error=_as_str(data.get("error")),
            created_at=_as_str(data.get("created_at")),
            updated_at=_as_str(data.get("updated_at")),
            started_at=_as_str(data.get("started_at")),
            finished_at=_as_str(data.get("finished_at")),
            metadata=dict(data.get("metadata") or {}),
        )


# ---------------------------------------------------------------------------
# Task graph
# ---------------------------------------------------------------------------


@dataclass
class TaskGraph:
    """A durable DAG of :class:`TaskRecord` for one root job."""

    schema_version: int = TASK_API_VERSION
    graph_id: str = ""
    root_job_id: str = ""
    created_at: str = ""
    updated_at: str = ""
    tasks: Dict[str, TaskRecord] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)

    # -- construction ----------------------------------------------------
    @classmethod
    def new(cls, root_job_id: str, *, graph_id: str = "") -> "TaskGraph":
        stamp = _now_iso()
        return cls(
            graph_id=graph_id or f"g_{root_job_id or 'unknown'}",
            root_job_id=root_job_id,
            created_at=stamp,
            updated_at=stamp,
        )

    def add(self, task: TaskRecord) -> TaskRecord:
        if not task.task_id:
            raise TaskGraphError("task_id is required")
        if task.task_id in self.tasks:
            raise DuplicateTaskError(f"duplicate task_id: {task.task_id}")
        if len(self.tasks) >= MAX_GRAPH_TASKS:
            raise TaskGraphError(f"graph exceeds {MAX_GRAPH_TASKS} tasks")
        if task.kind not in TASK_KINDS:
            raise TaskGraphError(f"unknown task kind: {task.kind!r}")
        if task.status not in TASK_STATUSES:
            raise TaskGraphError(f"unknown task status: {task.status!r}")
        stamp = _now_iso()
        task.created_at = task.created_at or stamp
        task.updated_at = task.updated_at or stamp
        if not task.root_job_id:
            task.root_job_id = self.root_job_id
        self.tasks[task.task_id] = task
        self.updated_at = stamp
        return task

    def get(self, task_id: str) -> TaskRecord:
        try:
            return self.tasks[task_id]
        except KeyError as exc:
            raise UnknownTaskError(f"unknown task: {task_id}") from exc

    def require(self, task_id: str) -> TaskRecord:
        return self.get(task_id)

    def remove(self, task_id: str) -> None:
        if any(task_id in task.depends_on for task in self.tasks.values()):
            raise TaskGraphError(f"task {task_id} has dependents; cannot remove")
        self.tasks.pop(task_id, None)
        self.updated_at = _now_iso()

    # -- flow projection (P2, 2026-12-09) --------------------------------
    def add_projection(
        self,
        flow_nodes: Sequence[Mapping[str, Any]],
        *,
        plan_steps: Sequence[str] = (),
        action_node_id: str = "",
        task_prefix: str = "",
    ) -> List[str]:
        """Add read-only projection nodes for the bound flow DAG.

        The Job stays the executor: these nodes mirror the flow definition (and
        the bounded action's plan steps) so the durable graph is a real DAG.
        The worker only ever dispatches root tasks, so a projection node is
        never executed on its own.  Idempotent: existing nodes are untouched.
        """

        added: List[str] = []
        prefix = task_prefix or f"{self.root_job_id}:"
        node_ids: Dict[str, str] = {}
        for row in flow_nodes:
            node_id = str(row.get("node_id") or "")
            if node_id:
                node_ids[node_id] = prefix + node_id
        if not node_ids:
            return added
        stamp = _now_iso()
        for row in flow_nodes:
            node_id = str(row.get("node_id") or "")
            task_id = node_ids.get(node_id)
            if not task_id or task_id in self.tasks:
                continue
            depends = [node_ids[dep] for dep in (row.get("depends_on") or ())
                       if dep in node_ids]
            self.add(TaskRecord(
                task_id=task_id,
                root_job_id=self.root_job_id,
                kind="flow",
                spec_ref=str(row.get("event_type") or ""),
                title=str(row.get("event_type") or node_id),
                depends_on=depends,
                status="pending",
                priority=40,
                metadata={"projection": "flow_node", "node_id": node_id},
                created_at=stamp,
                updated_at=stamp,
            ))
            added.append(task_id)
        steps = [str(step).strip() for step in plan_steps if str(step).strip()]
        if steps and action_node_id:
            previous = ""
            for index, step in enumerate(steps, 1):
                task_id = f"{prefix}{action_node_id}:step{index}"
                if task_id not in self.tasks:
                    self.add(TaskRecord(
                        task_id=task_id,
                        root_job_id=self.root_job_id,
                        kind="agent_turn",
                        spec_ref="plan_step",
                        title=step[:200],
                        depends_on=[previous] if previous else [],
                        status="pending",
                        priority=45,
                        metadata={"projection": "plan_step",
                                  "action_node": action_node_id,
                                  "step_index": index,
                                  "plan_step": step},
                        created_at=stamp,
                        updated_at=stamp,
                    ))
                    added.append(task_id)
                previous = task_id
        return added

    def cascade_projection(self, *, status: str) -> List[str]:
        """Terminalise leftover projection nodes when the root Job finishes."""

        changed: List[str] = []
        for task in self.tasks.values():
            if (task.metadata or {}).get("projection") not in {"flow_node", "plan_step"}:
                continue
            if task.status in TERMINAL_TASK_STATUSES:
                continue
            try:
                if status == "skipped" and task.status == "running":
                    task.transition("ready")
                task.transition(status)
                changed.append(task.task_id)
            except (InvalidTransitionError, TaskGraphError):
                continue
        return changed

    # -- validation ------------------------------------------------------
    def validate(self) -> List[str]:
        """Return human-readable problems; an empty list means valid."""

        problems: List[str] = []
        if not self.graph_id:
            problems.append("graph_id is required")
        if len(self.tasks) > MAX_GRAPH_TASKS:
            problems.append(f"graph exceeds {MAX_GRAPH_TASKS} tasks")
        for key, task in self.tasks.items():
            if key != task.task_id:
                problems.append(f"task key {key!r} does not match task_id {task.task_id!r}")
            if task.kind not in TASK_KINDS:
                problems.append(f"task {task.task_id}: unknown kind {task.kind!r}")
            if task.status not in TASK_STATUSES:
                problems.append(f"task {task.task_id}: unknown status {task.status!r}")
            for dep in task.depends_on:
                if dep == task.task_id:
                    problems.append(f"task {task.task_id}: depends on itself")
                elif dep not in self.tasks:
                    problems.append(f"task {task.task_id}: unknown dependency {dep!r}")
        cycle = self._find_cycle()
        if cycle:
            problems.append("dependency cycle: " + " -> ".join(cycle))
        return problems

    def _find_cycle(self) -> List[str]:
        WHITE, GREY, BLACK = 0, 1, 2
        colours: Dict[str, int] = {task_id: WHITE for task_id in self.tasks}
        stack: List[str] = []

        def visit(task_id: str) -> Optional[List[str]]:
            colours[task_id] = GREY
            stack.append(task_id)
            for dep in self.tasks[task_id].depends_on:
                if dep not in self.tasks:
                    continue
                colour = colours.get(dep, BLACK)
                if colour == GREY:
                    start = stack.index(dep)
                    return stack[start:] + [dep]
                if colour == WHITE:
                    found = visit(dep)
                    if found:
                        return found
            stack.pop()
            colours[task_id] = BLACK
            return None

        for task_id in self.tasks:
            if colours[task_id] == WHITE:
                found = visit(task_id)
                if found:
                    return found
        return []

    def topological_order(self) -> List[str]:
        """Deterministic dependency order; raises on cycles."""

        problems = self.validate()
        cycle = [p for p in problems if p.startswith("dependency cycle:")]
        if cycle:
            raise TaskGraphError(cycle[0])
        ordered: List[str] = []
        emitted = set()
        remaining = list(self.tasks)
        while remaining:
            progressed = False
            for task_id in list(remaining):
                deps = self.tasks[task_id].depends_on
                if all(dep in emitted for dep in deps):
                    ordered.append(task_id)
                    emitted.add(task_id)
                    remaining.remove(task_id)
                    progressed = True
            if not progressed:
                raise TaskGraphError("dependency cycle prevents ordering")
        return ordered

    # -- scheduling helpers ----------------------------------------------
    def refresh_readiness(self, *, now: Optional[str] = None) -> List[str]:
        """Recompute runnable states from dependency statuses.

        * dependency failed/skipped/cancelled -> ``skipped`` (cascade);
        * all dependencies succeeded          -> ``ready``;
        * otherwise                           -> ``blocked``.

        Returns the task ids whose status changed.
        """

        changed: List[str] = []
        stamp = now or _now_iso()
        for task in self.tasks.values():
            if task.status not in RUNNABLE_TASK_STATUSES:
                continue
            dep_statuses = [self.tasks[dep].status for dep in task.depends_on if dep in self.tasks]
            if any(status in FAILURE_TASK_STATUSES for status in dep_statuses):
                desired = "skipped"
                reason = "dependency failed"
            elif task.depends_on and all(status == "succeeded" for status in dep_statuses):
                desired = "ready"
                reason = ""
            elif not task.depends_on:
                desired = "ready" if task.status in ("pending", "blocked") else task.status
                reason = ""
            else:
                desired = "blocked"
                reason = ""
            if desired != task.status:
                task.transition(desired, error=reason or None, now=stamp)
                changed.append(task.task_id)
        return changed

    def ready_tasks(self, *, limit: Optional[int] = None) -> List[TaskRecord]:
        ready = [task for task in self.tasks.values() if task.status == "ready"]
        ready.sort(key=lambda task: (-task.priority, task.created_at, task.task_id))
        if limit is not None:
            return ready[: max(0, int(limit))]
        return ready

    def next_task(self) -> Optional[TaskRecord]:
        ready = self.ready_tasks(limit=1)
        return ready[0] if ready else None

    def dependents(self, task_id: str) -> List[str]:
        return [task.task_id for task in self.tasks.values() if task_id in task.depends_on]

    def summary(self) -> Dict[str, Any]:
        counts = {status: 0 for status in TASK_STATUSES}
        for task in self.tasks.values():
            counts[task.status] = counts.get(task.status, 0) + 1
        return {
            "total": len(self.tasks),
            "by_status": counts,
            "done": sum(counts[status] for status in TERMINAL_TASK_STATUSES),
            "is_complete": self.is_complete(),
        }

    def is_complete(self) -> bool:
        return bool(self.tasks) and all(task.is_terminal for task in self.tasks.values())

    def rollup_status(self) -> str:
        """Collapse task statuses into one legacy Job status."""

        # Projection nodes are a read-only mirror of the flow DAG; the rollup
        # reflects the executable tasks so a finished Job is not reported as
        # failed just because its projected nodes were closed as skipped.
        statuses = [task.status for task in self.tasks.values()
                    if (task.metadata or {}).get("projection") not in {"flow_node", "plan_step"}]
        if not statuses:
            statuses = [task.status for task in self.tasks.values()]
        if not statuses:
            return "queued"
        if any(status == "failed" for status in statuses):
            return "failed"
        if any(status == "cancelled" for status in statuses) and all(
            status in TERMINAL_TASK_STATUSES for status in statuses
        ):
            return "cancelled"
        if any(status == "running" for status in statuses):
            return "running"
        if any(status == "ready" for status in statuses):
            return "dispatched"
        if any(status in ("pending", "blocked") for status in statuses):
            return "queued"
        if any(status == "skipped" for status in statuses):
            return "failed"
        if all(status == "succeeded" for status in statuses):
            return "completed"
        return "queued"

    def legacy_job_patch(self) -> Dict[str, Any]:
        """Job fields (status/timeline/attempts) the graph rolls up to."""

        started = [task.started_at for task in self.tasks.values() if task.started_at]
        finished = [task.finished_at for task in self.tasks.values() if task.finished_at]
        patch: Dict[str, Any] = {
            "status": self.rollup_status(),
            "revision": sum(task.attempts for task in self.tasks.values()),
        }
        if started:
            patch["started_at"] = min(started)
        if finished:
            patch["finished_at"] = max(finished)
        return patch

    # -- serialisation ---------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "graph_id": self.graph_id,
            "root_job_id": self.root_job_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "metadata": dict(self.metadata),
            "tasks": [
                self.tasks[task_id].to_dict() for task_id in self.topological_order()
            ]
            if self.tasks
            else [],
        }

    def to_json(self, *, indent: Optional[int] = None) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent, sort_keys=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TaskGraph":
        if not isinstance(data, Mapping):
            raise TaskGraphError("task graph must be an object")
        raw_tasks = data.get("tasks") or []
        if isinstance(raw_tasks, Mapping):
            items: Iterable[Any] = raw_tasks.values()
        else:
            items = raw_tasks
        graph = cls(
            schema_version=_as_int(data.get("schema_version"), TASK_API_VERSION),
            graph_id=_as_str(data.get("graph_id")),
            root_job_id=_as_str(data.get("root_job_id")),
            created_at=_as_str(data.get("created_at")),
            updated_at=_as_str(data.get("updated_at")),
            metadata=dict(data.get("metadata") or {}),
        )
        for item in items:
            graph.add(TaskRecord.from_dict(item))
        problems = graph.validate()
        if problems:
            raise TaskGraphError("; ".join(problems))
        return graph

    # -- legacy job compatibility ---------------------------------------
    @classmethod
    def from_job_record(
        cls,
        job: Any,
        *,
        task_id: str = "",
        graph_id: str = "",
    ) -> "TaskGraph":
        """Wrap a legacy ``JobRecord`` (or its dict) as a one-node graph."""

        job_id = _as_str(_job_get(job, "job_id"))
        status = JOB_TO_TASK_STATUS.get(_as_str(_job_get(job, "status"), "queued"), "pending")
        route = _as_str(_job_get(job, "route"))
        intent = _job_get(job, "intent_contract", {}) or {}
        if not isinstance(intent, Mapping):
            intent = {}
        constraints = intent.get("execution_constraints") or {}
        if not isinstance(constraints, Mapping):
            constraints = {}
        request_budget = intent.get("request_budget") or {}
        if not isinstance(request_budget, Mapping):
            request_budget = {}
        budget = TaskBudget(
            max_tokens=_as_int(request_budget.get("max_tokens"), 0),
            max_seconds=_as_float(request_budget.get("max_seconds"), 0.0),
            max_steps=_as_int(request_budget.get("max_steps"), 0),
            max_attempts=max(1, _as_int(request_budget.get("max_attempts"), 1)),
        )
        kind = "agent_turn" if route == "direct_answer" else "flow"
        stamp = _now_iso()
        task = TaskRecord(
            task_id=task_id or job_id or "task_0",
            root_job_id=job_id,
            kind=kind,
            spec_ref=_as_str(_job_get(job, "flow_type")),
            title=_as_str(_job_get(job, "title")),
            input={
                "request": _as_str(_job_get(job, "request")),
                "mode": _as_str(intent.get("mode")),
                "project_id": _as_str(_job_get(job, "project_id")),
                "report_policy": _as_str(_job_get(job, "report_policy")),
                "execution_constraints": dict(constraints),
            },
            status=status,
            attempts=_as_int(_job_get(job, "revision"), 0),
            priority=_as_int(_job_get(job, "priority"), 50),
            lease_owner=_as_str(_job_get(job, "lease_owner")),
            lease_expiry=_as_float(_job_get(job, "lease_expiry"), 0.0),
            fencing_token=_as_int(_job_get(job, "fencing_token"), 0),
            budget=budget,
            error=_as_str(_job_get(job, "error")),
            created_at=_as_str(_job_get(job, "created_at")) or stamp,
            updated_at=_as_str(_job_get(job, "updated_at")) or stamp,
            started_at=_as_str(_job_get(job, "started_at")),
            finished_at=_as_str(_job_get(job, "finished_at")),
            metadata={
                "source": "legacy_job",
                "flow_id": _as_str(_job_get(job, "flow_id")),
                "flow_version": _as_str(_job_get(job, "flow_version")),
                "message_id": _as_str(_job_get(job, "message_id")),
            },
        )
        graph = cls.new(job_id, graph_id=graph_id or (f"g_{job_id}" if job_id else ""))
        graph.created_at = task.created_at
        graph.updated_at = task.updated_at
        graph.add(task)
        return graph


__all__ = [
    "DuplicateTaskError",
    "FAILURE_TASK_STATUSES",
    "InvalidTransitionError",
    "JOB_TO_TASK_STATUS",
    "MAX_GRAPH_TASKS",
    "RUNNABLE_TASK_STATUSES",
    "SUCCESS_TASK_STATUSES",
    "TASK_API_VERSION",
    "TASK_KINDS",
    "TASK_STATUSES",
    "TASK_TO_JOB_STATUS",
    "TERMINAL_TASK_STATUSES",
    "TaskBudget",
    "TaskEvidence",
    "TaskGraph",
    "TaskGraphError",
    "TaskRecord",
    "UnknownTaskError",
]
