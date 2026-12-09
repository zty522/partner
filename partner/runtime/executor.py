"""Single execution process for one workspace.

The product no longer exposes "worker processes" as a user concept.  There is
exactly one executor process; it owns a small, configurable pool of concurrent
workers.  Concurrency comes from (highest priority first):

1. ``Executor(concurrency=...)`` argument,
2. ``PARTNER_EXECUTOR_CONCURRENCY`` environment variable,
3. ``<workspace>/config/partner_config.json`` -> ``runtime.executor_concurrency``,
4. ``DEFAULT_CONCURRENCY`` (2).

The executor stays in its own process so restarting (or closing) the web console
never interrupts a running Job.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable

DEFAULT_CONCURRENCY = 2
MAX_CONCURRENCY = 16
RESTART_DELAY_SECONDS = 2.0
INSTANCE_PREFIX = "exec"


class ExecutorError(RuntimeError):
    """Raised when the executor cannot be configured or started."""


def workspace_root(workspace: str | os.PathLike[str]) -> Path:
    root = Path(workspace).expanduser()
    if not root.is_absolute():
        root = root.resolve()
    return root


def _config_concurrency(root: Path) -> int:
    path = root / "config" / "partner_config.json"
    if not path.is_file():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict):
        return 0
    runtime = data.get("runtime") if isinstance(data.get("runtime"), dict) else {}
    for key in ("executor_concurrency", "shared_worker_count", "worker_count"):
        try:
            value = int(runtime.get(key) or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    return 0


def resolve_concurrency(
    workspace: str | os.PathLike[str],
    value: int | None = None,
) -> int:
    """Resolve the executor's concurrent worker count (always >= 1)."""
    if value is not None:
        try:
            requested = int(value)
        except (TypeError, ValueError) as exc:
            raise ExecutorError("concurrency must be an integer") from exc
    else:
        env = os.environ.get("PARTNER_EXECUTOR_CONCURRENCY", "").strip()
        requested = 0
        if env:
            try:
                requested = int(env)
            except ValueError:
                requested = 0
        if requested <= 0:
            requested = _config_concurrency(workspace_root(workspace))
        if requested <= 0:
            requested = DEFAULT_CONCURRENCY
    return max(1, min(MAX_CONCURRENCY, requested))


def _default_worker_factory(workspace: Path):
    from partner.runtime.event_worker import EventWorker

    def factory(slot: int) -> Any:
        return EventWorker(
            str(workspace),
            instance_id=f"{INSTANCE_PREFIX}-{slot + 1:02d}",
            shared_mode=True,
        )

    return factory


class _Slot:
    def __init__(self, index: int, thread: threading.Thread, worker: Any = None) -> None:
        self.index = index
        self.thread = thread
        self.worker = worker
        self.restarts = 0


class Executor:
    """One process, a small pool of concurrent Job workers."""

    def __init__(
        self,
        workspace: str | os.PathLike[str],
        *,
        concurrency: int | None = None,
        poll_seconds: float = 1.0,
        worker_factory: Callable[[int], Any] | None = None,
        restart_delay: float = RESTART_DELAY_SECONDS,
    ) -> None:
        self.workspace = workspace_root(workspace)
        self.concurrency = resolve_concurrency(self.workspace, concurrency)
        self.poll_seconds = max(0.05, float(poll_seconds))
        self.restart_delay = max(0.0, float(restart_delay))
        self._factory = worker_factory or _default_worker_factory(self.workspace)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._slots: list[_Slot] = []
        self._started = False

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> dict[str, Any]:
        with self._lock:
            if not self._started:
                self._stop.clear()
                self._slots = []
                for index in range(self.concurrency):
                    thread = threading.Thread(
                        target=self._run_slot,
                        args=(index,),
                        name=f"partner-executor-{index + 1}",
                        daemon=True,
                    )
                    self._slots.append(_Slot(index, thread))
                    thread.start()
                self._started = True
        return self.status()

    def stop(self, *, timeout: float = 15.0) -> None:
        self._stop.set()
        with self._lock:
            workers = [slot.worker for slot in self._slots if slot.worker is not None]
            threads = [slot.thread for slot in self._slots]
        for worker in workers:
            try:
                worker.stop()
            except Exception:  # pragma: no cover - defensive
                pass
        deadline = time.monotonic() + max(0.0, timeout)
        for thread in threads:
            remaining = deadline - time.monotonic()
            thread.join(timeout=max(0.0, remaining))
        with self._lock:
            self._started = False

    def wait(self, *, stop_event: threading.Event | None = None) -> None:
        """Block until ``stop()`` is called (or ``stop_event`` fires)."""
        while not self._stop.is_set():
            if stop_event is not None and stop_event.is_set():
                break
            time.sleep(0.25)

    # -- slot loop ---------------------------------------------------------
    def _run_slot(self, index: int) -> None:
        while not self._stop.is_set():
            try:
                worker = self._factory(index)
            except Exception as exc:  # pragma: no cover - defensive
                self._log(index, f"worker construction failed: {exc!r}")
                self._stop.wait(self.restart_delay)
                continue
            with self._lock:
                self._slots[index].worker = worker
            try:
                asyncio.run(worker.run_forever(poll_seconds=self.poll_seconds))
            except Exception as exc:  # pragma: no cover - defensive
                self._log(index, f"worker loop crashed: {exc!r}")
            finally:
                with self._lock:
                    self._slots[index].worker = None
                    self._slots[index].restarts += 1
            if self._stop.is_set():
                break
            self._log(index, f"worker exited; restarting in {self.restart_delay:.0f}s")
            self._stop.wait(self.restart_delay)

    def _log(self, index: int, message: str) -> None:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
        print(f"{stamp} executor slot {index + 1}: {message}", flush=True)

    # -- introspection -----------------------------------------------------
    def status(self) -> dict[str, Any]:
        with self._lock:
            slots = [
                {
                    "slot": slot.index + 1,
                    "instance_id": f"{INSTANCE_PREFIX}-{slot.index + 1:02d}",
                    "alive": slot.thread.is_alive(),
                    "working": slot.worker is not None,
                    "restarts": slot.restarts,
                }
                for slot in self._slots
            ]
        return {
            "concurrency": self.concurrency,
            "started": self._started,
            "poll_seconds": self.poll_seconds,
            "slots": slots,
        }


__all__ = [
    "DEFAULT_CONCURRENCY",
    "Executor",
    "ExecutorError",
    "MAX_CONCURRENCY",
    "resolve_concurrency",
    "workspace_root",
]
