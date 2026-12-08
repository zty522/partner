"""Task-graph delegation ("agent team") — Phase 5 slice.

DSH runs a turn through one agent loop and hands independent sub-tasks to
subagents that report back.  Partner's minimal version is a *team*: a validated
DAG of tasks where every task runs its own :class:`~partner.agent.loop.AgentLoop`
turn in a worker thread (read-only tool set, no approval prompts), and tasks
receive their dependencies' results in the prompt.

The run record is durable at
``<workspace>/state/web/teams/<team_id>.json`` and is updated after every task,
so a caller can poll it while the team runs.  When the web process dies mid-run,
``resume_interrupted_teams`` re-runs the unfinished (read-only, idempotent)
tasks on the next start and keeps the results that already finished.

Scope limits (deliberate, for the first slice): at most 12 tasks, read-only
tools, no nested teams, no cancellation yet.
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List

_log = logging.getLogger("partner.orchestration.team")

MAX_TASKS = 12
DEFAULT_MAX_PARALLEL = 2
DEP_RESULT_CLIP = 1500
TERMINAL_STATUSES = {"done", "failed", "skipped"}
_WRITE_LOCK = threading.Lock()
_RESUME_LOCK = threading.Lock()


class TeamError(ValueError):
    """Invalid task graph or team request."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def teams_dir(workspace: Path | str) -> Path:
    return Path(workspace).expanduser().resolve() / "state" / "web" / "teams"


def _team_path(workspace: Path | str, team_id: str) -> Path:
    safe = "".join(ch for ch in str(team_id) if ch.isalnum() or ch in ("_", "-"))
    if not safe:
        raise TeamError("invalid team_id")
    return teams_dir(workspace) / f"{safe}.json"


def _write_record(record: Dict[str, Any]) -> None:
    path = _team_path(record["_workspace"], record["team_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {key: value for key, value in record.items() if not key.startswith("_")}
    with _WRITE_LOCK:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(path)


@dataclass
class TeamTask:
    task_id: str
    prompt: str
    depends_on: tuple[str, ...] = ()
    role: str = "worker"
    status: str = "pending"
    session_id: str = ""
    result: str = ""
    error: str = ""
    started_at: str = ""
    finished_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def validate_tasks(raw_tasks: Iterable[Any]) -> List[TeamTask]:
    """Validate one task list: ids unique, dependencies known, graph acyclic."""
    if not isinstance(raw_tasks, (list, tuple)):
        raise TeamError("tasks must be a list")
    if not raw_tasks:
        raise TeamError("at least one task is required")
    if len(raw_tasks) > MAX_TASKS:
        raise TeamError(f"at most {MAX_TASKS} tasks per team")
    tasks: List[TeamTask] = []
    seen: set[str] = set()
    for raw in raw_tasks:
        if not isinstance(raw, dict):
            raise TeamError("every task must be an object")
        task_id = str(raw.get("task_id") or "").strip()
        prompt = str(raw.get("prompt") or "").strip()
        if not task_id:
            raise TeamError("task_id is required")
        if task_id in seen:
            raise TeamError(f"duplicate task_id: {task_id}")
        if not prompt:
            raise TeamError(f"task {task_id} has an empty prompt")
        seen.add(task_id)
        deps = raw.get("depends_on") or ()
        if isinstance(deps, str):
            deps = (deps,)
        tasks.append(
            TeamTask(
                task_id=task_id,
                prompt=prompt,
                depends_on=tuple(str(dep) for dep in deps),
                role=str(raw.get("role") or "worker"),
            )
        )
    by_id = {task.task_id: task for task in tasks}
    for task in tasks:
        for dep in task.depends_on:
            if dep not in by_id:
                raise TeamError(f"task {task.task_id} depends on unknown task {dep}")
            if dep == task.task_id:
                raise TeamError(f"task {task.task_id} cannot depend on itself")
    _assert_acyclic(by_id)
    return tasks


def _assert_acyclic(by_id: Dict[str, TeamTask]) -> None:
    state: Dict[str, int] = {}

    def visit(task_id: str) -> None:
        mark = state.get(task_id, 0)
        if mark == 2:
            return
        if mark == 1:
            raise TeamError(f"dependency cycle at task {task_id}")
        state[task_id] = 1
        for dep in by_id[task_id].depends_on:
            visit(dep)
        state[task_id] = 2

    for task_id in by_id:
        visit(task_id)


def _task_from_row(row: Dict[str, Any]) -> TeamTask:
    names = {field.name for field in fields(TeamTask)}
    payload = {key: value for key, value in row.items() if key in names}
    deps = payload.get("depends_on") or ()
    if isinstance(deps, list):
        payload["depends_on"] = tuple(deps)
    return TeamTask(**payload)


def load_team(workspace: Path | str, team_id: str) -> Dict[str, Any] | None:
    path = _team_path(workspace, team_id)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        _log.exception("unreadable team record %s", path)
        return None


def list_teams(workspace: Path | str, *, limit: int = 20) -> List[Dict[str, Any]]:
    directory = teams_dir(workspace)
    if not directory.is_dir():
        return []
    rows = []
    for path in directory.glob("*.json"):
        try:
            rows.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
    rows.sort(key=lambda row: str(row.get("created_at") or ""), reverse=True)
    return rows[: max(1, min(int(limit or 20), 100))]


def _dependency_context(record: Dict[str, Any], task: TeamTask) -> str:
    chunks = []
    by_id = {row["task_id"]: row for row in record.get("tasks") or []}
    for dep in task.depends_on:
        row = by_id.get(dep) or {}
        text = str(row.get("result") or row.get("error") or "").strip()
        if text:
            chunks.append(f"## 依赖任务 {dep} 的结果\n{text[:DEP_RESULT_CLIP]}")
    return "\n\n".join(chunks)


class TeamRunner:
    """Execute a validated task DAG with bounded parallelism."""

    def __init__(
        self,
        workspace: Path | str,
        *,
        llm: Any = None,
        model: str = "",
        max_parallel: int = DEFAULT_MAX_PARALLEL,
        system_prompt: str = "",
        agent_factory: Any = None,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.llm = llm
        self.model = str(model or "")
        self.max_parallel = max(1, min(int(max_parallel or DEFAULT_MAX_PARALLEL), MAX_TASKS))
        self.system_prompt = system_prompt
        self.agent_factory = agent_factory

    def _run_task(self, record: Dict[str, Any], task: TeamTask) -> None:
        from partner.agent.loop import DEFAULT_SYSTEM_PROMPT, AgentLoop, run_turn_sync
        from partner.llm.seam import build_provider
        from partner.session import SessionLog
        from partner.tools import ToolPipeline, ToolRegistry, register_builtin_tools
        from partner.tools.hooks import PathGuard, ReadOnlyGuard

        prompt = task.prompt
        context = _dependency_context(record, task)
        if context:
            prompt = f"{prompt}\n\n{context}"
        session = SessionLog.create(self.workspace, title=f"team {record['team_id']} / {task.task_id}", model=self.model)
        task.session_id = session.session_id
        registry = ToolRegistry()
        register_builtin_tools(registry, str(self.workspace))
        pipeline = ToolPipeline(
            registry,
            session_log=session,
            hooks=[PathGuard(self.workspace), ReadOnlyGuard()],
            approval=None,
        )
        provider = self.llm if self.llm is not None else build_provider(str(self.workspace), "", model=self.model)
        loop = AgentLoop(
            provider,
            pipeline,
            session,
            workspace=str(self.workspace),
            system_prompt=self.system_prompt or DEFAULT_SYSTEM_PROMPT,
        )
        result = run_turn_sync(loop, prompt, model=self.model)
        status = str(getattr(result, "status", "") or "")
        text = str(getattr(result, "text", "") or "")
        if status == "done" and text:
            task.result = text
            return
        raise RuntimeError(str(getattr(result, "error", "") or "") or f"turn status: {status}")

    def _store_task(self, record: Dict[str, Any], task: TeamTask) -> None:
        record["tasks"] = [row for row in record["tasks"] if row["task_id"] != task.task_id]
        record["tasks"].append(task.to_dict())
        record["tasks"].sort(key=lambda row: str(row["task_id"]))

    def _execute(self, record: Dict[str, Any], tasks: List[TeamTask]) -> Dict[str, Any]:
        by_id = {task.task_id: task for task in tasks}
        status: Dict[str, str] = {task.task_id: (task.status if task.status in TERMINAL_STATUSES else "pending") for task in tasks}
        pending: Dict[str, TeamTask] = {task.task_id: task for task in tasks if status[task.task_id] == "pending"}
        inflight: Dict[Any, TeamTask] = {}
        team_id = record["team_id"]
        pool = ThreadPoolExecutor(max_workers=self.max_parallel, thread_name_prefix=f"team-{team_id}")
        try:
            while pending or inflight:
                for task in list(pending.values()):
                    broken = [dep for dep in task.depends_on if status.get(dep) in ("failed", "skipped")]
                    if broken:
                        pending.pop(task.task_id, None)
                        task.status = "skipped"
                        task.error = f"dependency failed: {', '.join(broken)}"
                        task.finished_at = _now()
                        status[task.task_id] = "skipped"
                        self._store_task(record, task)
                        _write_record(record)
                for task in list(pending.values()):
                    if len(inflight) >= self.max_parallel:
                        break
                    if not all(status.get(dep) == "done" for dep in task.depends_on):
                        continue
                    pending.pop(task.task_id, None)
                    status[task.task_id] = "running"
                    task.status = "running"
                    task.started_at = _now()
                    self._store_task(record, task)
                    inflight[pool.submit(self._run_task, record, task)] = task
                if not inflight:
                    if not pending:
                        break
                    for task in list(pending.values()):
                        pending.pop(task.task_id, None)
                        task.status = "skipped"
                        task.error = "unresolved dependency"
                        task.finished_at = _now()
                        status[task.task_id] = "skipped"
                        self._store_task(record, task)
                    _write_record(record)
                    continue
                finished, _ = wait(list(inflight), return_when=FIRST_COMPLETED)
                for future in finished:
                    task = inflight.pop(future)
                    try:
                        future.result()
                        task.status = "done"
                    except Exception as exc:  # noqa: BLE001 - one failed task must not kill the team
                        task.status = "failed"
                        task.error = f"{type(exc).__name__}: {exc}"
                        _log.exception("team %s: task %s failed", team_id, task.task_id)
                    task.finished_at = _now()
                    status[task.task_id] = task.status
                    self._store_task(record, task)
                    _write_record(record)
        finally:
            pool.shutdown(wait=True)
        statuses = [row["status"] for row in record["tasks"]]
        record["status"] = "done" if all(s == "done" for s in statuses) else (
            "failed" if any(s == "failed" for s in statuses) else "partial")
        record["finished_at"] = _now()
        _write_record(record)
        return {key: value for key, value in record.items() if not key.startswith("_")}

    def run(self, raw_tasks: Iterable[Any], *, team_id: str = "") -> Dict[str, Any]:
        tasks = validate_tasks(raw_tasks)
        team_id = team_id or f"team_{uuid.uuid4().hex[:12]}"
        record: Dict[str, Any] = {
            "team_id": team_id,
            "status": "running",
            "created_at": _now(),
            "finished_at": "",
            "model": self.model,
            "max_parallel": self.max_parallel,
            "tasks": [task.to_dict() for task in tasks],
            "_workspace": str(self.workspace),
        }
        _write_record(record)
        return self._execute(record, tasks)

    def resume(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Resume a durable record: finished tasks keep results, unfinished re-run."""
        record = dict(record)
        record["_workspace"] = str(self.workspace)
        tasks = [_task_from_row(row) for row in record.get("tasks") or []]
        if not tasks:
            raise TeamError("team record has no tasks")
        validate_tasks([task.to_dict() for task in tasks])
        record["status"] = "running"
        record["finished_at"] = ""
        _write_record(record)
        return self._execute(record, tasks)


def run_team(workspace: Path | str, raw_tasks: Iterable[Any], *, team_id: str = "", **kwargs: Any) -> Dict[str, Any]:
    """Convenience: validate, run and return the durable record."""
    return TeamRunner(workspace, **kwargs).run(raw_tasks, team_id=team_id)


def resume_interrupted_teams(
    workspace: Path | str,
    *,
    limit: int = 5,
    model: str = "",
    llm: Any = None,
) -> List[str]:
    """Re-run teams left ``running`` by a previous process (read-only tasks are idempotent)."""
    if not _RESUME_LOCK.acquire(blocking=False):
        return []
    resumed: List[str] = []
    try:
        runner = TeamRunner(workspace, model=model, llm=llm)
        for record in list_teams(workspace, limit=100):
            if len(resumed) >= limit:
                break
            if record.get("status") != "running":
                continue
            try:
                runner.resume(record)
                resumed.append(str(record.get("team_id")))
            except Exception:  # noqa: BLE001 - one broken record must not block the rest
                _log.exception("cannot resume team %s", record.get("team_id"))
    finally:
        _RESUME_LOCK.release()
    return resumed


def recover_teams_async(workspace: Path | str, *, model: str = "") -> threading.Thread:
    """Start the resume sweep in a daemon thread (called from web startup)."""

    def _run() -> None:
        try:
            resumed = resume_interrupted_teams(workspace, model=model)
            if resumed:
                _log.info("resumed interrupted teams: %s", ", ".join(resumed))
        except Exception:  # noqa: BLE001
            _log.exception("team resume sweep failed")

    thread = threading.Thread(target=_run, name="team-resume", daemon=True)
    thread.start()
    return thread
