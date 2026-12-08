"""In-process Job executor for the web console.

The web console used to need an external ``run_instance_native_runtime.py``
process plus three ``shared_worker`` processes.  The jobs are just rows in
the shared SQLite queue, so the web process can poll the same queue itself:
:class:`WebExecutor` starts ``N`` daemon threads, each running one
``EventWorker`` in ``shared_mode``.  Duplicate execution and crash recovery
are handled by the worker's own lease/fencing mechanism, so a thread that
dies (or a web restart) simply resumes whatever is still leased or queued.

Defaults: ``runtime.web_worker_count`` in ``<workspace>/config/partner_config.json``
(falling back to 2).  ``PARTNER_WEB_WORKER_COUNT`` overrides it, and ``0``
disables in-process execution entirely (external-worker mode).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("partner.web.executor")

DEFAULT_WORKER_COUNT = 2
MAX_WORKER_COUNT = 8
RESTART_DELAY_SECONDS = 2.0
POLL_SECONDS = 0.5
INSTANCE_PREFIX = "shared"


def _read_configured_count(workspace: Path) -> int | None:
    path = Path(workspace).expanduser().resolve() / "config" / "partner_config.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    runtime = payload.get("runtime")
    if not isinstance(runtime, dict):
        return None
    value = runtime.get("web_worker_count")
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def resolve_worker_count(workspace: Path | str, override: int | None = None) -> int:
    env_value = os.environ.get("PARTNER_WEB_WORKER_COUNT", "").strip()
    if env_value.lstrip("-").isdigit():
        count: int | None = int(env_value)
    elif override is not None:
        count = int(override)
    else:
        count = _read_configured_count(Path(workspace))
    if count is None:
        count = DEFAULT_WORKER_COUNT
    return max(0, min(count, MAX_WORKER_COUNT))


class WebExecutor:
    """Runs the shared Job queue inside the web process."""

    def __init__(self, workspace: Path | str, *, worker_count: int | None = None,
                 poll_seconds: float = POLL_SECONDS,
                 restart_delay: float = RESTART_DELAY_SECONDS) -> None:
        self.workspace = str(Path(workspace).expanduser().resolve())
        self.worker_count = resolve_worker_count(self.workspace, worker_count)
        self.poll_seconds = float(poll_seconds)
        self.restart_delay = float(restart_delay)
        self._stopping = threading.Event()
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self._workers: dict[int, Any] = {}
        self._started = False

    # -- lifecycle ---------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._started and not self._stopping.is_set()

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            self._stopping.clear()
            for index in range(self.worker_count):
                thread = threading.Thread(
                    target=self._slot_loop,
                    args=(index,),
                    name=f"partner-web-worker-{index}",
                    daemon=True,
                )
                self._threads.append(thread)
        for thread in self._threads:
            thread.start()
        logger.info("web executor started: %d in-process worker(s), workspace=%s",
                    self.worker_count, self.workspace)

    def stop(self, timeout: float = 15.0) -> None:
        with self._lock:
            if not self._started:
                return
            self._started = False
            self._stopping.set()
            threads = list(self._threads)
            workers = list(self._workers.values())
            self._threads = []
            self._workers = {}
        for worker in workers:
            try:
                worker.stop()
            except Exception:  # noqa: BLE001
                logger.warning("web executor: worker.stop() failed", exc_info=True)
        deadline = time.monotonic() + max(0.1, float(timeout))
        for thread in threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(timeout=remaining)
        logger.info("web executor stopped (%d worker(s))", len(threads))

    # -- thread body -------------------------------------------------------
    def _slot_loop(self, index: int) -> None:
        from partner.runtime.event_worker import EventWorker

        while not self._stopping.is_set():
            worker = None
            try:
                worker = EventWorker(
                    self.workspace,
                    instance_id=f"{INSTANCE_PREFIX}-{index}",
                    shared_mode=True,
                )
                with self._lock:
                    self._workers[index] = worker
                asyncio.run(worker.run_forever(poll_seconds=self.poll_seconds))
                if not self._stopping.is_set():
                    logger.warning("web executor worker %d exited loop; restarting", index)
            except Exception:  # noqa: BLE001 - one bad job must not kill the web process
                if self._stopping.is_set():
                    break
                logger.exception("web executor worker %d crashed; restarting in %.1fs",
                                 index, self.restart_delay)
            finally:
                with self._lock:
                    self._workers.pop(index, None)
            if self._stopping.is_set():
                break
            self._stopping.wait(self.restart_delay)


__all__ = ["WebExecutor", "resolve_worker_count", "DEFAULT_WORKER_COUNT",
           "POLL_SECONDS", "RESTART_DELAY_SECONDS"]
