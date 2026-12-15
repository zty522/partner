# -*- coding: utf-8 -*-
"""Durable JSON task-graph store (scheduler step 2).

Layout::

    <workspace>/state/tasks/<root_job_id>.json     # one TaskGraph per root job
    <workspace>/state/tasks/.locks/<root_job_id>.lock

Writes are atomic (temp file + ``os.replace``) and guarded by an advisory file
lock, so the web process and the worker processes can share one workspace
without corrupting a graph.  The store scans a bounded number of files for
``list_ready_tasks`` because the number of live graphs is small (< 200 in
practice); the SQLite-backed variant can replace this class behind the same
``TaskGraphStoreLike`` protocol later.

This module imports ``partner.kernel`` only (downward), so it can be used by
the scheduler, the web API and tests without dragging in product packages.
"""

from __future__ import annotations

import errno
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional

from partner.kernel import TaskGraph, TaskGraphError, TaskRecord

try:  # pragma: no cover - platform specific
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]


DEFAULT_TASKS_DIR = Path("state") / "tasks"
MAX_SCAN_GRAPHS = 500


class TaskStoreError(RuntimeError):
    """Raised when a graph cannot be persisted or loaded safely."""


def _now() -> float:
    return time.time()


class JsonTaskStore:
    """Filesystem-backed ``TaskGraphStoreLike`` implementation."""

    def __init__(self, workspace: Any, *, root: Any = DEFAULT_TASKS_DIR) -> None:
        self.workspace = Path(workspace)
        self.root = Path(root)
        if not self.root.is_absolute():
            self.root = self.workspace / self.root
        self.lock_dir = self.root / ".locks"
        # Parsed-graph cache keyed by path with a stat signature
        # (inode, size, mtime_ns).  Scheduler polls every second; without this
        # every poll re-read and re-parsed every task-graph JSON ever written.
        self._graph_cache: dict[str, tuple[tuple[int, int, int], TaskGraph]] = {}
        self._cache_lock = threading.RLock()

    # -- cache -----------------------------------------------------------
    @staticmethod
    def _signature(path: Path) -> tuple[int, int, int] | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        return (int(stat.st_ino), int(stat.st_size), int(stat.st_mtime_ns))

    def _cache_get(self, path: Path, signature: tuple[int, int, int] | None) -> TaskGraph | None:
        if signature is None:
            return None
        with self._cache_lock:
            cached = self._graph_cache.get(str(path))
        if cached is not None and cached[0] == signature:
            return cached[1]
        return None

    def _cache_put(self, path: Path, graph: TaskGraph, signature: tuple[int, int, int] | None = None) -> None:
        signature = signature or self._signature(path)
        if signature is None:
            return
        with self._cache_lock:
            self._graph_cache[str(path)] = (signature, graph)

    # -- paths -----------------------------------------------------------
    def _path(self, root_job_id: str) -> Path:
        safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in str(root_job_id))
        if not safe:
            raise TaskStoreError("root_job_id is required")
        return self.root / f"{safe}.json"

    @contextmanager
    def _locked(self, root_job_id: str) -> Iterator[None]:
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        lock_path = self.lock_dir / f"{self._path(root_job_id).stem}.lock"
        handle = open(lock_path, "a+", encoding="utf-8")
        try:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()

    # -- persistence -----------------------------------------------------
    def _save_unlocked(self, graph: TaskGraph) -> None:
        """Write the graph; the caller must already hold the graph lock."""

        self.root.mkdir(parents=True, exist_ok=True)
        payload = graph.to_dict()
        target = self._path(graph.root_job_id)
        handle, tmp_name = tempfile.mkstemp(prefix=".taskgraph-", dir=str(self.root))
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_name, target)
        except Exception as exc:  # pragma: no cover - defensive
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise TaskStoreError(f"cannot persist task graph {graph.root_job_id}: {exc}") from exc
        self._cache_put(target, graph)

    def save_task_graph(self, graph: TaskGraph) -> None:
        with self._locked(graph.root_job_id):
            self._save_unlocked(graph)

    def _load_path(self, path: Path, *, signature: tuple[int, int, int] | None = None) -> TaskGraph:
        signature = signature or self._signature(path)
        cached = self._cache_get(path, signature)
        if cached is not None:
            return cached
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise TaskStoreError(f"cannot read task graph {path}: {exc}") from exc
        try:
            graph = TaskGraph.from_dict(payload)
        except TaskGraphError as exc:
            raise TaskStoreError(f"invalid task graph {path}: {exc}") from exc
        self._cache_put(path, graph, signature)
        return graph

    def load_task_graph(self, root_job_id: str) -> Optional[TaskGraph]:
        path = self._path(root_job_id)
        signature = self._signature(path)
        if signature is None:
            with self._cache_lock:
                self._graph_cache.pop(str(path), None)
            return None
        try:
            return self._load_path(path, signature=signature)
        except TaskStoreError:
            raise

    def list_graphs(self, *, limit: int = MAX_SCAN_GRAPHS) -> List[TaskGraph]:
        if not self.root.is_dir():
            return []
        graphs: List[TaskGraph] = []
        try:
            paths = sorted(self.root.glob("*.json"))[: max(1, int(limit))]
        except OSError:
            return []
        for path in paths:
            signature = self._signature(path)
            try:
                graphs.append(self._load_path(path, signature=signature))
            except TaskStoreError:
                continue
        return graphs

    def delete_task_graph(self, root_job_id: str) -> bool:
        path = self._path(root_job_id)
        if not path.is_file():
            return False
        path.unlink()
        with self._cache_lock:
            self._graph_cache.pop(str(path), None)
        return True

    # -- scheduler-facing queries ----------------------------------------
    def list_ready_tasks(self, *, limit: int = 20) -> List[TaskRecord]:
        """Return runnable tasks across every graph (readiness refreshed)."""

        ready: List[TaskRecord] = []
        for graph in self.list_graphs():
            # (P3) Inline runs (workflow / eval DAGs) own their own execution and
            # must not be claimed by the Job worker's scheduler.
            if str((graph.metadata or {}).get("execution") or "") == "inline":
                continue
            changed = graph.refresh_readiness()
            if changed:
                try:
                    self.save_task_graph(graph)
                except TaskStoreError:
                    pass
            ready.extend(graph.ready_tasks())
        ready.sort(key=lambda task: (-task.priority, task.created_at, task.task_id))
        return ready[: max(0, int(limit))]

    # -- lease helpers (kept here so callers share the locking) ----------
    def claim_task(
        self,
        root_job_id: str,
        task_id: str,
        *,
        worker_id: str,
        lease_seconds: float = 120.0,
    ) -> Optional[TaskRecord]:
        with self._locked(root_job_id):
            graph = self.load_task_graph(root_job_id)
            if graph is None:
                return None
            graph.refresh_readiness()
            try:
                task = graph.get(task_id)
            except Exception:
                return None
            if task.status != "ready":
                return None
            task.fencing_token += 1
            task.lease_owner = worker_id
            task.lease_expiry = _now() + max(1.0, float(lease_seconds))
            task.transition("running")
            self._save_unlocked(graph)
            return task

    def renew_lease(
        self,
        root_job_id: str,
        task_id: str,
        *,
        worker_id: str,
        lease_seconds: float = 120.0,
    ) -> bool:
        """Extend a live lease; returns False when this worker no longer owns it."""

        with self._locked(root_job_id):
            graph = self.load_task_graph(root_job_id)
            if graph is None:
                return False
            try:
                task = graph.get(task_id)
            except Exception:  # noqa: BLE001 - missing task means lost lease
                return False
            if task.lease_owner != worker_id:
                return False
            task.lease_expiry = _now() + max(1.0, float(lease_seconds))
            self._save_unlocked(graph)
            return True

    def release_lease(
        self,
        root_job_id: str,
        task_id: str,
        *,
        worker_id: str,
    ) -> bool:
        """Give a claimed task back without finishing it.

        (2026-12-09) Used by the worker when it wins the task-graph lease but
        loses the authoritative per-Job claim: the task must go back to
        ``ready`` so another worker can take it, instead of sitting in
        ``running`` until the lease expires (that window was the "double
        owner" hole between the Job mirror and the task graph).
        """

        with self._locked(root_job_id):
            graph = self.load_task_graph(root_job_id)
            if graph is None:
                return False
            try:
                task = graph.get(task_id)
            except Exception:  # noqa: BLE001 - unknown task means nothing to release
                return False
            if task.lease_owner != worker_id:
                return False
            task.lease_owner = ""
            task.lease_expiry = 0.0
            if task.status == "running":
                task.transition("ready")
            graph.refresh_readiness()
            self._save_unlocked(graph)
            return True

    def finish_task(
        self,
        root_job_id: str,
        task_id: str,
        status: str,
        *,
        output: Optional[Dict[str, Any]] = None,
        evidence: Any = None,
        error: str = "",
        worker_id: str = "",
    ) -> Optional[TaskGraph]:
        with self._locked(root_job_id):
            graph = self.load_task_graph(root_job_id)
            if graph is None:
                return None
            task = graph.get(task_id)
            if worker_id and task.lease_owner and task.lease_owner != worker_id:
                raise TaskStoreError(f"task {task_id} is leased by {task.lease_owner}")
            task.transition(status, error=error or None)
            if output:
                task.output.update(output)
            if evidence is not None:
                task.evidence = evidence
            graph.refresh_readiness()
            self._save_unlocked(graph)
            return graph

    def recover_expired_leases(self, *, now: Optional[float] = None) -> int:
        """Requeue or fail tasks whose lease expired (worker crash recovery)."""

        stamp = _now() if now is None else float(now)
        recovered = 0
        for candidate in self.list_graphs():
            touched = False
            with self._locked(candidate.root_job_id):
                graph = self.load_task_graph(candidate.root_job_id)
                if graph is None:
                    continue
                for task in graph.tasks.values():
                    if task.status != "running" or not task.lease_owner:
                        # Tasks mirrored from a legacy Job carry no scheduler
                        # lease; the Job queue owns their recovery.
                        continue
                    expiry = float(task.lease_expiry or 0.0)
                    if expiry > stamp:
                        continue
                    max_attempts = max(1, int(task.budget.max_attempts or 1))
                    if task.attempts >= max_attempts:
                        task.transition("failed", error="lease expired: worker lost")
                    else:
                        task.transition("ready", error="lease expired: requeued")
                    recovered += 1
                    touched = True
                if touched:
                    graph.refresh_readiness()
                    self._save_unlocked(graph)
        return recovered


__all__ = ["DEFAULT_TASKS_DIR", "JsonTaskStore", "TaskStoreError"]
