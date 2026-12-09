"""Task-board tools (task graph step 4).

These tools let an agent turn grow its own task graph: it can add tasks, claim
one, mark it complete and inspect progress.  They sit on top of
:class:`~partner.orchestration.task_store.JsonTaskStore` (durable JSON +
filesystem locks), so the board survives a web/worker restart.

The tools are deliberately small wrappers: validation and state transitions
stay in :mod:`partner.kernel.tasks` / the store.  A tool never raises for a
user-level mistake; it returns ``ok=False`` with a stable error code instead,
exactly like the built-in fs/shell tools.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence
from uuid import uuid4

from partner.kernel.tasks import (
    TASK_KINDS,
    TASK_STATUSES,
    TaskBudget,
    TaskGraph,
    TaskGraphError,
    TaskRecord,
)
from partner.orchestration.task_store import JsonTaskStore, TaskStoreError
from partner.tools.descriptor import ToolDescriptor
from partner.tools.pipeline import ToolResult

DEFAULT_LEASE_SECONDS = 120.0
DEFAULT_PRIORITY = 50
DEFAULT_MAX_ATTEMPTS = 2
MAX_BOARD_TASKS = 128


class TaskBoardError(RuntimeError):
    """Raised when the board cannot be opened or mutated."""


def _tool_result(
    call: Any,
    name: str,
    ok: bool,
    text: str,
    *,
    error: str = "",
    meta: Optional[Dict[str, Any]] = None,
) -> ToolResult:
    return ToolResult(
        call_id=str(getattr(call, "call_id", "") or ""),
        name=name,
        ok=ok,
        content=[{"type": "text", "text": str(text)}],
        error=None if ok else (error or "ERR_TOOL_INTERNAL: task board failure"),
        meta=dict(meta or {}),
    )


def _task_payload(task: TaskRecord) -> Dict[str, Any]:
    return {
        "task_id": task.task_id,
        "root_job_id": task.root_job_id,
        "parent_task_id": task.parent_task_id,
        "kind": task.kind,
        "spec_ref": task.spec_ref,
        "title": task.title,
        "depends_on": list(task.depends_on or []),
        "status": task.status,
        "attempts": task.attempts,
        "priority": task.priority,
        "lease_owner": task.lease_owner,
        "error": task.error,
        "input": dict(task.input or {}),
        "output": dict(task.output or {}),
    }


class TaskBoard:
    """A thin façade over one root job's durable task graph."""

    def __init__(
        self,
        workspace: Any,
        root_job_id: str,
        *,
        store: Optional[JsonTaskStore] = None,
        worker_id: str = "task-board",
    ) -> None:
        root = str(root_job_id or "").strip()
        if not root:
            raise TaskBoardError("root_job_id is required")
        self.workspace = workspace
        self.root_job_id = root
        self.store = store if store is not None else JsonTaskStore(workspace)
        self.worker_id = str(worker_id or "task-board")

    # -- helpers ---------------------------------------------------------
    def _load(self) -> Optional[TaskGraph]:
        return self.store.load_task_graph(self.root_job_id)

    def _load_or_new(self) -> TaskGraph:
        graph = self._load()
        if graph is None:
            graph = TaskGraph.new(self.root_job_id)
        return graph

    def _persist(self, graph: TaskGraph) -> None:
        problems = graph.validate()
        if problems:
            raise TaskBoardError("invalid task graph: " + "; ".join(problems))
        self.store.save_task_graph(graph)

    # -- operations ------------------------------------------------------
    def create(
        self,
        *,
        title: str,
        kind: str = "flow",
        depends_on: Sequence[str] = (),
        task_input: Optional[Dict[str, Any]] = None,
        priority: int = DEFAULT_PRIORITY,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        task_id: str = "",
    ) -> Dict[str, Any]:
        """Add one task to the graph and return its payload."""
        text = str(title or "").strip()
        if not text:
            raise TaskBoardError("title is required")
        if kind not in TASK_KINDS:
            raise TaskBoardError(f"unknown task kind: {kind!r}")
        graph = self._load_or_new()
        if len(graph.tasks) >= MAX_BOARD_TASKS:
            raise TaskBoardError(f"task graph is full ({MAX_BOARD_TASKS} tasks)")
        key = str(task_id or "").strip() or f"task_{uuid4().hex[:12]}"
        deps = [str(dep) for dep in (depends_on or [])]
        missing = [dep for dep in deps if dep not in graph.tasks]
        if missing:
            raise TaskBoardError(f"unknown dependencies: {', '.join(missing)}")
        task = TaskRecord(
            task_id=key,
            kind=str(kind),
            title=text,
            depends_on=deps,
            input=dict(task_input or {}),
            priority=int(priority),
            budget=TaskBudget(max_attempts=max(1, int(max_attempts))),
        )
        graph.add(task)
        graph.refresh_readiness()
        self._persist(graph)
        return _task_payload(graph.get(key))

    def claim(self, task_id: str, *, lease_seconds: float = DEFAULT_LEASE_SECONDS) -> Dict[str, Any]:
        key = str(task_id or "").strip()
        if not key:
            raise TaskBoardError("task_id is required")
        task = self.store.claim_task(
            self.root_job_id,
            key,
            worker_id=self.worker_id,
            lease_seconds=float(lease_seconds),
        )
        if task is None:
            raise TaskBoardError(f"task {key} is not claimable (missing or not ready)")
        return _task_payload(task)

    def complete(
        self,
        task_id: str,
        *,
        status: str = "succeeded",
        output: Optional[Dict[str, Any]] = None,
        error: str = "",
    ) -> Dict[str, Any]:
        if status not in TASK_STATUSES:
            raise TaskBoardError(f"unknown task status: {status!r}")
        graph = self.store.finish_task(
            self.root_job_id,
            str(task_id),
            status=status,
            output=dict(output or {}),
            error=str(error or ""),
            worker_id=self.worker_id,
        )
        if graph is None:
            raise TaskBoardError(f"unknown task or graph: {task_id}")
        return _task_payload(graph.get(str(task_id)))

    def tasks(self) -> List[Dict[str, Any]]:
        graph = self._load()
        if graph is None:
            return []
        graph.refresh_readiness()
        return [_task_payload(task) for task in sorted(graph.tasks.values(), key=lambda t: t.task_id)]

    def summary(self) -> Dict[str, Any]:
        graph = self._load()
        if graph is None:
            return {"root_job_id": self.root_job_id, "tasks": 0, "by_status": {}, "rollup": "empty"}
        graph.refresh_readiness()
        by_status: Dict[str, int] = {}
        for task in graph.tasks.values():
            by_status[task.status] = by_status.get(task.status, 0) + 1
        return {
            "root_job_id": self.root_job_id,
            "tasks": len(graph.tasks),
            "by_status": by_status,
            "rollup": graph.rollup_status(),
        }


class TaskCreateTool:
    descriptor = ToolDescriptor(
        name="task_create",
        description=(
            "Add one task to this run's durable task graph (a DAG). "
            "Use depends_on to express ordering; tasks become runnable when "
            "their dependencies have succeeded."
        ),
        inputs={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Short task title."},
                "kind": {
                    "type": "string",
                    "enum": list(TASK_KINDS),
                    "description": "Task kind (default flow).",
                },
                "depends_on": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Task ids that must succeed first.",
                },
                "task_input": {
                    "type": "object",
                    "description": "Free-form input payload for the executor.",
                },
                "priority": {"type": "integer", "minimum": 0, "maximum": 100},
            },
            "required": ["title"],
            "additionalProperties": False,
        },
        timeout_seconds=30,
        side_effects="write",
        tags=("orchestration", "tasks"),
    )

    def __init__(self, board: TaskBoard) -> None:
        self.board = board

    def run(self, call: Any) -> ToolResult:
        arguments = dict(getattr(call, "arguments", None) or {})
        try:
            payload = self.board.create(
                title=str(arguments.get("title") or ""),
                kind=str(arguments.get("kind") or "flow"),
                depends_on=arguments.get("depends_on") or (),
                task_input=arguments.get("task_input") or {},
                priority=int(arguments.get("priority") or DEFAULT_PRIORITY),
            )
        except (TaskBoardError, TaskGraphError, TaskStoreError, ValueError) as exc:
            return _tool_result(
                call, self.descriptor.name, False, str(exc), error=f"ERR_TOOL_SCHEMA: {exc}"
            )
        text = f"created task {payload['task_id']} ({payload['kind']}, status={payload['status']})"
        return _tool_result(call, self.descriptor.name, True, text, meta=payload)

    async def execute(self, call: Any, ctx: Optional[Dict[str, Any]] = None) -> ToolResult:
        return self.run(call)


class TaskClaimTool:
    descriptor = ToolDescriptor(
        name="task_claim",
        description=(
            "Claim a ready task from this run's task graph with a lease, so two "
            "workers never execute the same task."
        ),
        inputs={
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task id to claim."},
                "lease_seconds": {"type": "number", "minimum": 5, "maximum": 3600},
            },
            "required": ["task_id"],
            "additionalProperties": False,
        },
        timeout_seconds=30,
        side_effects="write",
        tags=("orchestration", "tasks"),
    )

    def __init__(self, board: TaskBoard) -> None:
        self.board = board

    def run(self, call: Any) -> ToolResult:
        arguments = dict(getattr(call, "arguments", None) or {})
        try:
            payload = self.board.claim(
                str(arguments.get("task_id") or ""),
                lease_seconds=float(arguments.get("lease_seconds") or DEFAULT_LEASE_SECONDS),
            )
        except (TaskBoardError, TaskStoreError, ValueError) as exc:
            return _tool_result(
                call, self.descriptor.name, False, str(exc), error=f"ERR_TOOL_SCHEMA: {exc}"
            )
        return _tool_result(
            call,
            self.descriptor.name,
            True,
            f"claimed task {payload['task_id']} (status={payload['status']})",
            meta=payload,
        )

    async def execute(self, call: Any, ctx: Optional[Dict[str, Any]] = None) -> ToolResult:
        return self.run(call)


class TaskCompleteTool:
    descriptor = ToolDescriptor(
        name="task_complete",
        description=(
            "Finish a claimed task with a terminal status (succeeded, failed, "
            "skipped or cancelled), release its lease and wake its dependents."
        ),
        inputs={
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Task id to finish."},
                "status": {
                    "type": "string",
                    "enum": ["succeeded", "failed", "skipped", "cancelled"],
                },
                "output": {"type": "object", "description": "Result payload."},
                "error": {"type": "string", "description": "Failure reason, if any."},
            },
            "required": ["task_id", "status"],
            "additionalProperties": False,
        },
        timeout_seconds=30,
        side_effects="write",
        tags=("orchestration", "tasks"),
    )

    def __init__(self, board: TaskBoard) -> None:
        self.board = board

    def run(self, call: Any) -> ToolResult:
        arguments = dict(getattr(call, "arguments", None) or {})
        try:
            payload = self.board.complete(
                str(arguments.get("task_id") or ""),
                status=str(arguments.get("status") or "succeeded"),
                output=arguments.get("output") or {},
                error=str(arguments.get("error") or ""),
            )
        except (TaskBoardError, TaskStoreError, ValueError) as exc:
            return _tool_result(
                call, self.descriptor.name, False, str(exc), error=f"ERR_TOOL_SCHEMA: {exc}"
            )
        return _tool_result(
            call,
            self.descriptor.name,
            True,
            f"task {payload['task_id']} -> {payload['status']}",
            meta=payload,
        )

    async def execute(self, call: Any, ctx: Optional[Dict[str, Any]] = None) -> ToolResult:
        return self.run(call)


class TaskListTool:
    descriptor = ToolDescriptor(
        name="task_list",
        description=(
            "List this run's task graph with statuses, ready tasks and rollup, "
            "so the agent can plan its next move from durable state."
        ),
        inputs={"type": "object", "properties": {}, "additionalProperties": False},
        timeout_seconds=30,
        side_effects="read",
        tags=("orchestration", "tasks"),
    )

    def __init__(self, board: TaskBoard) -> None:
        self.board = board

    def run(self, call: Any) -> ToolResult:
        try:
            tasks = self.board.tasks()
            summary = self.board.summary()
        except (TaskBoardError, TaskStoreError, ValueError) as exc:
            return _tool_result(
                call, self.descriptor.name, False, str(exc), error=f"ERR_TOOL_SCHEMA: {exc}"
            )
        lines = [
            f"{item['task_id']} [{item['status']}] {item['kind']}: {item['title']}"
            + (f" (depends on {', '.join(item['depends_on'])})" if item["depends_on"] else "")
            for item in tasks
        ]
        text = "\n".join(lines) if lines else "(empty task graph)"
        return _tool_result(
            call,
            self.descriptor.name,
            True,
            text,
            meta={"tasks": tasks, "summary": summary},
        )

    async def execute(self, call: Any, ctx: Optional[Dict[str, Any]] = None) -> ToolResult:
        return self.run(call)


def task_board_tools(board: TaskBoard) -> List[Any]:
    """Instantiate the four task-board tools for one board."""
    return [
        TaskCreateTool(board),
        TaskClaimTool(board),
        TaskCompleteTool(board),
        TaskListTool(board),
    ]


__all__ = [
    "DEFAULT_LEASE_SECONDS",
    "MAX_BOARD_TASKS",
    "TaskBoard",
    "TaskBoardError",
    "TaskClaimTool",
    "TaskCompleteTool",
    "TaskCreateTool",
    "TaskListTool",
    "task_board_tools",
]
