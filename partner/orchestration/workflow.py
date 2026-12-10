"""Data-driven workflows (task graph step 6).

A workflow is a JSON document (not a Python script): a small DAG of steps whose
kinds are the same task kinds the scheduler understands.  This is the
DSH-inspired "write orchestration as data, let the agent author it" surface:

* authors (human or self-evolution) write/read ``workflows/*.json`` and validate
  them against ``partner/spec/schemas/workflow.schema.json``;
* the runner compiles the document into a :class:`~partner.kernel.tasks.TaskGraph`
  and executes ready steps with a pluggable step runner;
* failures propagate like task graphs: dependents become ``skipped``;
* the run is persisted under ``<workspace>/state/workflows/runs/<run_id>.json``
  so a later reader can audit exactly which steps ran with what result.

Supported step kinds in this step: ``agent_turn``, ``subagent`` (both answered by
an isolated read-only subagent) and ``eval`` (the promotion gate).  ``flow`` and
``team`` are rejected with a clear error: they belong to the Job/scheduler path,
which the workflow layer must not duplicate.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union
from uuid import uuid4

from partner.kernel.tasks import (
    TERMINAL_TASK_STATUSES,
    TASK_KINDS,
    TaskBudget,
    TaskEvidence,
    TaskGraph,
    TaskGraphError,
    TaskRecord,
)
from partner.kernel.ports import eval_task_runner
from partner.orchestration.subagent import SubagentRunner
from partner.orchestration.task_store import TaskStoreError

WORKFLOW_API_VERSION = 1
DEFAULT_WORKFLOW_DIR = "workflows"
DEFAULT_RUNS_DIR = "state/workflows/runs"
MAX_WORKFLOW_STEPS = 64
SUPPORTED_STEP_KINDS = ("agent_turn", "subagent", "eval")
RUN_STATUS_LABELS = {"succeeded": "completed", "failed": "failed", "skipped": "skipped"}

# A step runner receives one TaskRecord and returns
# (status, output, evidence, error) where status is a task status.
StepRunner = Callable[[TaskRecord], Tuple[str, Dict[str, Any], Dict[str, Any], str]]


class WorkflowError(RuntimeError):
    """Raised when a workflow document is invalid or cannot be executed."""


@dataclass
class WorkflowStep:
    step_id: str
    kind: str = "subagent"
    title: str = ""
    prompt: str = ""
    depends_on: List[str] = field(default_factory=list)
    task_input: Dict[str, Any] = field(default_factory=dict)
    priority: int = 50


@dataclass
class Workflow:
    name: str
    steps: List[WorkflowStep] = field(default_factory=list)
    description: str = ""
    version: int = 1

    def validate(self) -> List[str]:
        problems: List[str] = []
        name = str(self.name or "").strip()
        if not name:
            problems.append("name is required")
        if self.version != WORKFLOW_API_VERSION:
            problems.append(f"unsupported api_version: {self.version}")
        if not self.steps:
            problems.append("workflow has no steps")
        if len(self.steps) > MAX_WORKFLOW_STEPS:
            problems.append(f"workflow exceeds {MAX_WORKFLOW_STEPS} steps")
        ids: List[str] = []
        for step in self.steps:
            step_id = str(step.step_id or "").strip()
            if not step_id:
                problems.append("step id is required")
                continue
            if step_id in ids:
                problems.append(f"duplicate step id: {step_id}")
            ids.append(step_id)
            if step.kind not in TASK_KINDS:
                problems.append(f"step {step_id}: unknown kind {step.kind!r}")
            elif step.kind not in SUPPORTED_STEP_KINDS:
                problems.append(
                    f"step {step_id}: kind {step.kind!r} is not supported by the workflow runner "
                    f"(supported: {', '.join(SUPPORTED_STEP_KINDS)})"
                )
            if step.kind in ("agent_turn", "subagent") and not str(step.prompt or "").strip():
                problems.append(f"step {step_id}: prompt is required for kind {step.kind!r}")
            if step.kind == "eval" and not str(
                (step.task_input or {}).get("candidate_id") or ""
            ).strip():
                problems.append(f"step {step_id}: eval step requires task_input.candidate_id")
        known = set(ids)
        for step in self.steps:
            for dep in step.depends_on or []:
                if dep not in known:
                    problems.append(f"step {step.step_id}: unknown dependency {dep!r}")
                elif dep == step.step_id:
                    problems.append(f"step {step.step_id}: step depends on itself")
        # Cycle detection over the step DAG.
        graph: Dict[str, List[str]] = {step.step_id: list(step.depends_on or []) for step in self.steps}
        state: Dict[str, int] = {}

        def visit(node: str) -> bool:
            if state.get(node) == 1:
                return False
            if state.get(node) == 2:
                return True
            state[node] = 1
            for dep in graph.get(node, []):
                if not visit(dep):
                    return False
            state[node] = 2
            return True

        for step_id in graph:
            if not visit(step_id):
                problems.append(f"cycle detected involving {step_id!r}")
                break
        return problems

    # -- compilation -----------------------------------------------------
    def to_graph(self, *, root_job_id: str = "") -> TaskGraph:
        problems = self.validate()
        if problems:
            raise WorkflowError("invalid workflow: " + "; ".join(problems))
        graph = TaskGraph.new(root_job_id or f"wf_{uuid4().hex[:12]}")
        for step in self.steps:
            task = TaskRecord(
                task_id=step.step_id,
                kind=step.kind,
                title=str(step.title or step.step_id),
                depends_on=list(step.depends_on or []),
                input=dict(step.task_input or {}),
                priority=int(step.priority),
                budget=TaskBudget(max_attempts=1),
            )
            if step.kind in ("agent_turn", "subagent"):
                task.input.setdefault("prompt", str(step.prompt or ""))
            graph.add(task)
        graph.refresh_readiness()
        return graph

    # -- (de)serialisation ----------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        return {
            "api_version": self.version,
            "name": self.name,
            "description": self.description,
            "steps": [
                {
                    "id": step.step_id,
                    "kind": step.kind,
                    "title": step.title,
                    "prompt": step.prompt,
                    "depends_on": list(step.depends_on or []),
                    "input": dict(step.task_input or {}),
                    "priority": int(step.priority),
                }
                for step in self.steps
            ],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Workflow":
        if not isinstance(data, dict):
            raise WorkflowError("workflow document must be a JSON object")
        raw_steps = data.get("steps")
        if not isinstance(raw_steps, list):
            raise WorkflowError("workflow.steps must be a list")
        steps: List[WorkflowStep] = []
        for raw in raw_steps:
            if not isinstance(raw, dict):
                raise WorkflowError("workflow steps must be objects")
            steps.append(
                WorkflowStep(
                    step_id=str(raw.get("id") or raw.get("step_id") or ""),
                    kind=str(raw.get("kind") or "subagent"),
                    title=str(raw.get("title") or ""),
                    prompt=str(raw.get("prompt") or ""),
                    depends_on=[str(item) for item in (raw.get("depends_on") or [])],
                    task_input=dict(raw.get("input") or raw.get("task_input") or {}),
                    priority=int(raw.get("priority") or 50),
                )
            )
        return cls(
            name=str(data.get("name") or ""),
            steps=steps,
            description=str(data.get("description") or ""),
            version=int(data.get("api_version") or WORKFLOW_API_VERSION),
        )


def load_workflow(path: Union[str, Path]) -> Workflow:
    """Read and validate one workflow JSON document."""
    file_path = Path(path)
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise WorkflowError(f"workflow not found: {file_path}") from exc
    except json.JSONDecodeError as exc:
        raise WorkflowError(f"invalid workflow JSON {file_path}: {exc}") from exc
    workflow = Workflow.from_dict(data)
    problems = workflow.validate()
    if problems:
        raise WorkflowError("invalid workflow: " + "; ".join(problems))
    return workflow


def list_workflows(directory: Union[str, Path]) -> List[Workflow]:
    root = Path(directory)
    if not root.is_dir():
        return []
    workflows: List[Workflow] = []
    for path in sorted(root.glob("*.json")):
        try:
            workflows.append(load_workflow(path))
        except WorkflowError:
            continue
    return workflows


# ---------------------------------------------------------------------------
# execution
# ---------------------------------------------------------------------------


def run_scheduled_step(workspace: Union[str, Path], task: TaskRecord,
                       *, model: str = "") -> Tuple[str, Dict[str, Any], Dict[str, Any], str]:
    """Execute one task-graph step (P2b/P3b shared by inline and dispatched runs)."""

    kind = str(task.kind)
    budget = dict(task.input or {})
    if kind == "eval":
        return eval_task_runner()(Path(workspace), budget)
    if kind in ("agent_turn", "subagent"):
        prompt = str(budget.get("prompt") or "").strip()
        if not prompt:
            return ("failed", {}, {}, "prompt is required")
        # Workflow steps often read several files; the chat subagent default was
        # too small (6) and made legitimate steps fail with max_steps.
        max_steps = budget.get("max_steps") or os.environ.get("PARTNER_WORKFLOW_STEP_MAX_STEPS", 14)
        try:
            max_steps = max(1, int(max_steps))
        except (TypeError, ValueError):
            max_steps = 14
        try:
            result = SubagentRunner(Path(workspace), model=model, max_steps=max_steps).run(
                prompt, title=str(task.title or "")
            )
        except Exception as exc:  # noqa: BLE001 - per-step failure is data
            return ("failed", {}, {}, f"{type(exc).__name__}: {exc}")
        status = "succeeded" if result["status"] == "done" else "failed"
        output = {"status": result["status"], "text": result["text"]}
        evidence = {"session_id": result["session_id"], "steps": result["steps"]}
        error = "" if status == "succeeded" else str(result["error"] or result["status"])
        return (status, output, evidence, error)
    return ("failed", {}, {}, f"unsupported step kind: {kind}")


def _default_step_runner(workspace: Path, *, model: str = "") -> StepRunner:
    """Execute supported step kinds with read-only subagents and the eval gate."""

    def run_step(task: TaskRecord) -> Tuple[str, Dict[str, Any], Dict[str, Any], str]:
        return run_scheduled_step(workspace, task, model=model)

    return run_step


def run_workflow_document(workspace: Union[str, Path], document: Any,
                          *, dispatch: str = "inline", model: str = "") -> Dict[str, Any]:
    """Run one workflow document mapping (used by the model-facing tool port)."""

    workflow = Workflow.from_dict(document)
    return WorkflowRunner(workspace, model=model).run(workflow, dispatch=dispatch)


def record_scheduled_run(workspace: Union[str, Path], run_id: str) -> Optional[Dict[str, Any]]:
    """Persist the final run record after a scheduler-dispatched workflow finishes."""

    try:
        from partner.orchestration.task_store import JsonTaskStore

        store = JsonTaskStore(workspace)
        graph = store.load_task_graph(run_id)
        if graph is None:
            return None
        name = str((graph.metadata or {}).get("workflow") or "")
        doc_path = Path(workspace) / DEFAULT_WORKFLOW_DIR / f"{name}.json"
        try:
            workflow = load_workflow(doc_path) if name else None
        except WorkflowError:
            workflow = None
        record = {
            "run_id": run_id,
            "workflow": workflow.to_dict() if workflow else {"name": name},
            "graph": graph.to_dict(),
            "status": graph.rollup_status(),
            "steps": {
                task_id: {"kind": task.kind, "status": task.status,
                          "error": task.error, "output": dict(task.output or {})}
                for task_id, task in graph.tasks.items()
            },
            "created_at": graph.created_at,
            "dispatched": True,
        }
        path = Path(workspace) / DEFAULT_RUNS_DIR / f"{run_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
        return record
    except (OSError, ValueError, TaskStoreError) as exc:  # noqa: BLE001 - best effort
        return {"error": str(exc)[:200]}


class WorkflowRunner:
    """Compile a workflow to a task graph and execute it step by step."""

    def __init__(
        self,
        workspace: Union[str, Path],
        *,
        step_runner: Optional[StepRunner] = None,
        model: str = "",
        runs_dir: Union[str, Path, None] = None,
        max_steps: int = MAX_WORKFLOW_STEPS,
    ) -> None:
        self.workspace = Path(workspace)
        self.step_runner = step_runner if step_runner is not None else _default_step_runner(self.workspace, model=model)
        self.model = str(model or "")
        self.runs_dir = (
            Path(runs_dir) if runs_dir is not None else self.workspace / DEFAULT_RUNS_DIR
        )
        self.max_steps = max(1, int(max_steps))

    def run(self, workflow: Workflow, *, dispatch: str = "inline") -> Dict[str, Any]:
        """Compile + run a workflow.

        ``dispatch="inline"`` runs the steps synchronously here (default).
        ``dispatch="scheduler"`` persists the graph as ``execution=scheduled`` and
        returns immediately; the Job worker claims and executes the steps through
        the same scheduler/executor path as any other task node (P2b).
        """
        run_id = f"wf_{uuid4().hex[:12]}"
        graph = workflow.to_graph(root_job_id=run_id)
        # (P3, 2026-12-09) Workflow runs are real task graphs too: persist them
        # under state/tasks so the console's task-graph view and self-evolution
        # can read every eval/subagent step.
        mode = "scheduled" if str(dispatch) == "scheduler" else "inline"
        graph.metadata.update({"kind": "workflow", "workflow": workflow.name,
                               "execution": mode,
                               "model": self.model})
        self._save_graph(graph)
        if mode == "scheduled":
            record = self._record_from_graph(run_id, workflow, graph)
            record["status"] = "queued"
            self._persist(record)
            return record
        executed = 0
        while not graph.is_complete():
            if executed >= self.max_steps:
                for task in graph.tasks.values():
                    if task.status not in TERMINAL_TASK_STATUSES:
                        task.transition("skipped", error="workflow step budget exhausted")
                break
            ready = graph.ready_tasks(limit=1)
            if not ready:
                # Nothing runnable and nothing running: the rest can never run.
                for task in graph.tasks.values():
                    if task.status not in TERMINAL_TASK_STATUSES:
                        task.transition("skipped", error="no runnable step")
                break
            task = ready[0]
            task.transition("running")
            try:
                status, output, evidence, error = self.step_runner(task)
            except Exception as exc:  # noqa: BLE001 - step failures are data
                status, output, evidence, error = (
                    "failed",
                    {},
                    {},
                    f"{type(exc).__name__}: {exc}",
                )
            if status not in ("succeeded", "failed", "skipped", "cancelled"):
                status, error = "failed", f"step runner returned invalid status {status!r}"
            finished = graph.get(task.task_id)
            if output:
                finished.output.update(dict(output))
            if evidence:
                finished.evidence = TaskEvidence(
                    session_ids=tuple(evidence.get("session_ids") or ()),
                    artifacts=tuple(evidence.get("artifacts") or ()),
                    model_calls=int(evidence.get("model_calls") or 0),
                    prompt_tokens=int(evidence.get("prompt_tokens") or 0),
                    completion_tokens=int(evidence.get("completion_tokens") or 0),
                    elapsed_seconds=float(evidence.get("elapsed_seconds") or 0.0),
                    notes=json.dumps(dict(evidence), ensure_ascii=False)[:2000],
                )
            finished.transition(status, error=error or None)
            graph.refresh_readiness()
            self._save_graph(graph)
            executed += 1

        record = self._record_from_graph(run_id, workflow, graph)
        self._persist(record)
        self._save_graph(graph)
        return record

    @staticmethod
    def _record_from_graph(run_id: str, workflow: Workflow, graph: TaskGraph) -> Dict[str, Any]:
        return {
            "run_id": run_id,
            "workflow": workflow.to_dict(),
            "graph": graph.to_dict(),
            "status": graph.rollup_status(),
            "steps": {
                task_id: {
                    "kind": task.kind,
                    "status": task.status,
                    "error": task.error,
                    "output": dict(task.output or {}),
                }
                for task_id, task in graph.tasks.items()
            },
            "created_at": graph.created_at,
        }

    def _save_graph(self, graph: TaskGraph) -> None:
        """Best-effort durable projection of the workflow run into the task store."""

        try:
            from partner.orchestration.task_store import JsonTaskStore

            JsonTaskStore(self.workspace).save_task_graph(graph)
        except Exception:  # noqa: BLE001 - the run record remains authoritative
            return

    def _persist(self, record: Dict[str, Any]) -> None:
        try:
            self.runs_dir.mkdir(parents=True, exist_ok=True)
            path = self.runs_dir / f"{record['run_id']}.json"
            path.write_text(
                json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        except OSError:
            return


__all__ = [
    "DEFAULT_RUNS_DIR",
    "DEFAULT_WORKFLOW_DIR",
    "MAX_WORKFLOW_STEPS",
    "SUPPORTED_STEP_KINDS",
    "Workflow",
    "WorkflowError",
    "WorkflowRunner",
    "WorkflowStep",
    "list_workflows",
    "load_workflow",
    "record_scheduled_run",
    "run_scheduled_step",
    "run_workflow_document",
]
